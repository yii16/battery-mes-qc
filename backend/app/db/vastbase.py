"""Vastbase G100（PostgreSQL 兼容）连接管理。

边界说明：
- 表结构、索引、触发器、审计规则由 A 维护，B 只读/按约定写入引用表；
- 未配置 VASTBASE_* 时，关系库相关接口返回 503，MongoDB 业务不受影响；
- 所有 SQL 必须参数化，禁止拼接用户输入。
"""

import re
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Sequence

import psycopg2
from psycopg2 import pool as pg_pool
from psycopg2.extensions import make_dsn
from psycopg2.extras import RealDictCursor

from app.config import settings
from app.core.errors import AppError, vastbase_unavailable

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class Vastbase:
    """Vastbase 连接池封装。"""

    def __init__(self) -> None:
        self._pool: Optional[pg_pool.ThreadedConnectionPool] = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------
    def is_configured(self) -> bool:
        return bool(
            settings.VASTBASE_HOST
            and settings.VASTBASE_DATABASE
            and settings.VASTBASE_USER
        )

    def missing_settings(self) -> List[str]:
        missing = []
        if not settings.VASTBASE_HOST:
            missing.append("VASTBASE_HOST")
        if not settings.VASTBASE_DATABASE:
            missing.append("VASTBASE_DATABASE")
        if not settings.VASTBASE_USER:
            missing.append("VASTBASE_USER")
        return missing

    def _dsn(self) -> str:
        kwargs = {
            "host": settings.VASTBASE_HOST,
            "port": settings.VASTBASE_PORT,
            "dbname": settings.VASTBASE_DATABASE,
            "user": settings.VASTBASE_USER,
            "password": settings.VASTBASE_PASSWORD,
            "connect_timeout": settings.VASTBASE_CONNECT_TIMEOUT,
            "application_name": "battery-mes-qc"
        }

        options = ["-c statement_timeout=%d" % settings.VASTBASE_STATEMENT_TIMEOUT_MS]
        if settings.VASTBASE_SCHEMA:
            if not _IDENTIFIER_RE.match(settings.VASTBASE_SCHEMA):
                raise vastbase_unavailable(
                    "VASTBASE_SCHEMA 配置非法，只允许字母、数字和下划线"
                )
            options.append(
                "-c search_path=%s,public" % settings.VASTBASE_SCHEMA
            )
        kwargs["options"] = " ".join(options)

        return make_dsn(**kwargs)

    # ------------------------------------------------------------------
    # 连接池
    # ------------------------------------------------------------------
    def _get_pool(self) -> pg_pool.ThreadedConnectionPool:
        if not self.is_configured():
            raise vastbase_unavailable(
                "Vastbase 未配置，缺少环境变量：%s；等待 A 提供连接信息"
                % ", ".join(self.missing_settings()),
                details={"missing": self.missing_settings()}
            )

        with self._lock:
            if self._pool is None:
                try:
                    self._pool = pg_pool.ThreadedConnectionPool(
                        settings.VASTBASE_POOL_MIN,
                        settings.VASTBASE_POOL_MAX,
                        dsn=self._dsn(),
                        cursor_factory=RealDictCursor
                    )
                except (psycopg2.Error, pg_pool.PoolError) as exc:
                    raise vastbase_unavailable(
                        "Vastbase 连接失败：%s" % str(exc).strip()[:300]
                    )
            return self._pool

    @contextmanager
    def connection(self) -> Iterator[Any]:
        """从池中取连接，正常返回时提交，异常时回滚。"""

        pool = self._get_pool()
        conn = None
        try:
            conn = pool.getconn()
            yield conn
            conn.commit()
        except Exception:
            if conn is not None:
                try:
                    conn.rollback()
                except psycopg2.Error:  # pragma: no cover
                    pass
            raise
        finally:
            if conn is not None:
                pool.putconn(conn)

    @contextmanager
    def transaction(self, user_id: Optional[str] = None) -> Iterator[Any]:
        """显式事务；可设置 app.user_id 供 A 的审计触发器读取。"""

        with self.connection() as conn:
            with conn.cursor() as cursor:
                if user_id:
                    # set_config 支持参数绑定，避免拼接 SQL
                    cursor.execute(
                        "SELECT set_config('app.user_id', %s, true)",
                        (str(user_id),)
                    )
                yield cursor

    # ------------------------------------------------------------------
    # 查询封装
    # ------------------------------------------------------------------
    def query_all(
        self,
        sql: str,
        params: Optional[Sequence[Any]] = None
    ) -> List[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(sql, params)
                return list(cursor.fetchall())

    def query_one(
        self,
        sql: str,
        params: Optional[Sequence[Any]] = None
    ) -> Optional[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(sql, params)
                return cursor.fetchone()

    def execute(
        self,
        sql: str,
        params: Optional[Sequence[Any]] = None
    ) -> int:
        with self.connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(sql, params)
                return cursor.rowcount

    # ------------------------------------------------------------------
    # 健康检查
    # ------------------------------------------------------------------
    def check_connection(self) -> Dict[str, Any]:
        if not self.is_configured():
            return {
                "status": "not_configured",
                "detail": "缺少环境变量：%s" % ", ".join(self.missing_settings())
            }

        started = time.time()
        try:
            row = self.query_one(
                "SELECT current_database() AS database, "
                "current_schema() AS schema, version() AS version"
            )
            return {
                "status": "connected",
                "database": row["database"],
                "schema": row["schema"],
                "server": str(row["version"]).split(",")[0][:80],
                "latency_ms": round((time.time() - started) * 1000, 1)
            }
        except AppError as exc:
            return {"status": "error", "error": exc.msg}
        except Exception as exc:
            return {"status": "error", "error": str(exc).strip()[:300]}

    def reset(self) -> None:
        with self._lock:
            if self._pool is not None:
                try:
                    self._pool.closeall()
                except Exception:  # pragma: no cover
                    pass
                self._pool = None

    def close(self) -> None:
        self.reset()


vastbase = Vastbase()
