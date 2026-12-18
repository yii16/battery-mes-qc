"""MongoDB 连接管理。

设计要点：
- 延迟连接：进程启动时不强制建立网络连接，避免数据库暂时不可用时后端起不来；
- 连接失败时重置 client，下一次调用可以重新尝试；
- use_database() 供测试切换到独立测试库，避免污染业务库。
"""

import time
from typing import Dict, List, Optional

from pymongo import MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError

from app.config import settings


class MongoDB:
    """MongoDB 连接管理类"""

    def __init__(self):
        self.client: Optional[MongoClient] = None
        self.database: Optional[Database] = None
        self._database_name: Optional[str] = None

    # ------------------------------------------------------------------
    # 连接生命周期
    # ------------------------------------------------------------------
    def connect(self) -> None:
        """建立 MongoDB 连接（惰性，不立即握手）。"""

        if self.client is not None:
            return

        self.client = MongoClient(
            settings.MONGODB_URI,
            serverSelectionTimeoutMS=settings.MONGODB_SERVER_SELECTION_TIMEOUT_MS,
            connectTimeoutMS=settings.MONGODB_CONNECT_TIMEOUT_MS,
            maxPoolSize=settings.MONGODB_MAX_POOL_SIZE,
            appname="battery-mes-qc"
        )

        self.database = self.client[
            self._database_name or settings.MONGODB_DATABASE
        ]

    def use_database(self, name: Optional[str]) -> None:
        """切换目标数据库（测试专用；传 None 恢复配置值）。"""

        self._database_name = name
        if self.client is not None:
            self.database = self.client[name or settings.MONGODB_DATABASE]

    def reset(self) -> None:
        """丢弃当前 client，下一次访问重新建连。"""

        if self.client is not None:
            try:
                self.client.close()
            except Exception:  # pragma: no cover - 关闭失败不影响后续重建
                pass
        self.client = None
        self.database = None

    def close(self) -> None:
        """关闭连接（应用退出时调用）。"""

        self.reset()

    # ------------------------------------------------------------------
    # 访问
    # ------------------------------------------------------------------
    def get_database(self) -> Database:
        """获取数据库对象"""

        if self.database is None:
            self.connect()

        return self.database

    def get_collection(self, name: str):
        """获取集合对象"""

        return self.get_database()[name]

    def list_collection_names(self) -> List[str]:
        return self.get_database().list_collection_names()

    # ------------------------------------------------------------------
    # 健康检查
    # ------------------------------------------------------------------
    def check_connection(self) -> Dict[str, object]:
        """检查 MongoDB 是否可用，不抛异常。"""

        started = time.time()
        try:
            self.connect()
            self.client.admin.command("ping")

            return {
                "status": "connected",
                "database": self._database_name or settings.MONGODB_DATABASE,
                "latency_ms": round((time.time() - started) * 1000, 1)
            }

        except PyMongoError as exc:
            # 连接失败后丢弃 client，便于下次请求重新尝试
            self.reset()
            return {
                "status": "disconnected",
                "database": self._database_name or settings.MONGODB_DATABASE,
                "error": str(exc)[:300]
            }

        except Exception as exc:  # pragma: no cover - 防御性
            self.reset()
            return {
                "status": "disconnected",
                "database": self._database_name or settings.MONGODB_DATABASE,
                "error": str(exc)[:300]
            }


mongodb = MongoDB()
