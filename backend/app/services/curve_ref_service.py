"""双库联动：MongoDB 曲线文档 <-> Vastbase mes_process_curve_ref。

职责边界：
- A 负责引用表结构、外键与索引；
- B 负责在曲线写入后登记 `mongo_doc_id`，并处理失败补偿。

一致性策略（不声称跨库原子事务）：
1. 先写 MongoDB；
2. 再登记关系库引用；
3. 关系库不可用或登记失败 -> 写入 MongoDB outbox，返回 queued；
4. 重试成功 -> outbox 置 DONE；超过上限 -> FAILED，需人工处理；
5. 删除曲线前必须确认未被引用（outbox 有记录或关系库有引用都拒绝）。
"""

from typing import Any, Dict, Optional

import psycopg2
from psycopg2.errors import UniqueViolation

from app.core.errors import (
    AppError,
    bad_request,
    conflict,
    referenced,
    vastbase_unavailable
)
from app.db.vastbase import vastbase
from app.services import curve_service
from app.services.outbox_service import OutboxService

REF_TABLE_HINT = (
    "需要 A 提供 mes_process_curve_ref 与可用的 Vastbase 连接信息"
)


class CurveRefService:
    """MongoDB 文档与关系库引用登记服务。"""

    # ------------------------------------------------------------------
    # 基础
    # ------------------------------------------------------------------
    @staticmethod
    def _require_vastbase() -> None:
        if not vastbase.is_configured():
            raise vastbase_unavailable(
                "Vastbase 未配置，无法访问曲线引用表。%s" % REF_TABLE_HINT,
                details={"missing": vastbase.missing_settings()}
            )

    @staticmethod
    def _map_db_error(exc: Exception, action: str) -> AppError:
        message = str(exc).strip().splitlines()[0][:300]
        return AppError(
            5031,
            "%s失败：%s" % (action, message),
            http_status=503
        )

    @staticmethod
    def _upsert_reference(
        mongo_doc_id: str,
        bind_id: int,
        process_type: str,
        step_no: int,
        step_name: Optional[str]
    ) -> Dict[str, Any]:
        """在关系库登记引用（幂等），返回引用行。"""

        with vastbase.transaction() as cursor:
            # 1) 该文档是否已登记
            cursor.execute(
                "SELECT curve_ref_id, bind_id, process_type, step_no, curve_status "
                "FROM mes_process_curve_ref WHERE mongo_doc_id = %s",
                (mongo_doc_id,)
            )
            existing_doc = cursor.fetchone()

            if existing_doc is not None:
                same_key = (
                    int(existing_doc["bind_id"]) == int(bind_id)
                    and existing_doc["process_type"] == process_type
                    and int(existing_doc["step_no"]) == int(step_no)
                )
                if not same_key:
                    raise conflict(
                        "该 MongoDB 文档已登记到另一条绑定/工步，拒绝覆盖",
                        details={
                            "mongo_doc_id": mongo_doc_id,
                            "registered": {
                                "bid": int(existing_doc["bind_id"]),
                                "process_type": existing_doc["process_type"],
                                "step_no": int(existing_doc["step_no"])
                            }
                        }
                    )

                cursor.execute(
                    "UPDATE mes_process_curve_ref "
                    "SET curve_status = 'AVAILABLE', step_name = COALESCE(%s, step_name) "
                    "WHERE curve_ref_id = %s "
                    "RETURNING curve_ref_id, bind_id, process_type, step_no, curve_status",
                    (step_name, existing_doc["curve_ref_id"])
                )
                row = cursor.fetchone()
                return {
                    "curve_ref_id": int(row["curve_ref_id"]),
                    "mongo_doc_id": mongo_doc_id,
                    "bind_id": int(row["bind_id"]),
                    "process_type": row["process_type"],
                    "step_no": int(row["step_no"]),
                    "curve_status": row["curve_status"],
                    "created": False
                }

            # 2) 同一 (bind_id, process_type, step_no) 是否已被其它文档占用
            cursor.execute(
                "SELECT curve_ref_id, mongo_doc_id FROM mes_process_curve_ref "
                "WHERE bind_id = %s AND process_type = %s AND step_no = %s",
                (bind_id, process_type, step_no)
            )
            existing_key = cursor.fetchone()

            if existing_key is not None:
                cursor.execute(
                    "UPDATE mes_process_curve_ref "
                    "SET mongo_doc_id = %s, step_name = COALESCE(%s, step_name), "
                    "curve_status = 'AVAILABLE' "
                    "WHERE curve_ref_id = %s "
                    "RETURNING curve_ref_id, bind_id, process_type, step_no, curve_status",
                    (mongo_doc_id, step_name, existing_key["curve_ref_id"])
                )
                row = cursor.fetchone()
                return {
                    "curve_ref_id": int(row["curve_ref_id"]),
                    "mongo_doc_id": mongo_doc_id,
                    "bind_id": int(row["bind_id"]),
                    "process_type": row["process_type"],
                    "step_no": int(row["step_no"]),
                    "curve_status": row["curve_status"],
                    "created": False,
                    "replaced_doc_id": str(existing_key["mongo_doc_id"])
                }

            # 3) 新增引用
            cursor.execute(
                "INSERT INTO mes_process_curve_ref "
                "(bind_id, process_type, step_no, step_name, mongo_doc_id, curve_status) "
                "VALUES (%s, %s, %s, %s, %s, 'AVAILABLE') "
                "RETURNING curve_ref_id, bind_id, process_type, step_no, curve_status",
                (bind_id, process_type, step_no, step_name, mongo_doc_id)
            )
            row = cursor.fetchone()
            return {
                "curve_ref_id": int(row["curve_ref_id"]),
                "mongo_doc_id": mongo_doc_id,
                "bind_id": int(row["bind_id"]),
                "process_type": row["process_type"],
                "step_no": int(row["step_no"]),
                "curve_status": row["curve_status"],
                "created": True
            }

    # ------------------------------------------------------------------
    # 登记
    # ------------------------------------------------------------------
    def register_document(self, document: Dict[str, Any]) -> Dict[str, Any]:
        """把一条已序列化的曲线文档登记到关系库。

        成功返回 {"status": "registered", "reference": {...}}；
        Vastbase 未配置或登记失败返回 {"status": "queued", ...}，不抛异常，
        由 outbox 负责后续补偿。
        """

        mongo_doc_id = document.get("mongo_doc_id") or document.get("id")
        if not mongo_doc_id:
            raise bad_request("曲线文档缺少 mongo_doc_id")

        bind_id = document.get("bind_id")
        process_type = document.get("process_type")
        step_no = document.get("step_no")

        if bind_id is None or step_no is None or not process_type:
            raise bad_request(
                "曲线文档缺少 bind_id / process_type / step_no，无法登记引用",
                details={
                    "mongo_doc_id": mongo_doc_id,
                    "bind_id": bind_id,
                    "process_type": process_type,
                    "step_no": step_no
                }
            )

        if not vastbase.is_configured():
            task = OutboxService.enqueue(
                document, "Vastbase 未配置，暂不登记引用"
            )
            return {
                "status": "queued",
                "reason": "vastbase_not_configured",
                "mongo_doc_id": mongo_doc_id,
                "task": task
            }

        try:
            reference = self._upsert_reference(
                mongo_doc_id=str(mongo_doc_id),
                bind_id=int(bind_id),
                process_type=process_type,
                step_no=int(step_no),
                step_name=document.get("step_name")
            )
        except AppError as exc:
            # 4xxx 是数据/契约错误，重试不会自愈，直接返回给调用方；
            # 5xxx 是依赖不可用，交给 outbox 退避重试。
            if 4000 <= exc.code < 5000:
                raise
            task = OutboxService.enqueue(document, exc.msg)
            return {
                "status": "queued",
                "reason": "register_failed",
                "error": exc.msg,
                "mongo_doc_id": mongo_doc_id,
                "task": task
            }
        except (psycopg2.Error, UniqueViolation) as exc:
            task = OutboxService.enqueue(document, str(exc))
            return {
                "status": "queued",
                "reason": "register_failed",
                "error": str(exc).strip()[:300],
                "mongo_doc_id": mongo_doc_id,
                "task": task
            }

        OutboxService.mark_done(
            str(mongo_doc_id), reference.get("curve_ref_id")
        )

        return {
            "status": "registered",
            "mongo_doc_id": mongo_doc_id,
            "reference": reference
        }

    def register_by_id(self, mongo_doc_id: str) -> Dict[str, Any]:
        meta = curve_service.CurveService.get_meta(mongo_doc_id)
        return self.register_document(meta)

    # ------------------------------------------------------------------
    # 重试 / 查询 / 删除保护
    # ------------------------------------------------------------------
    def retry_pending(self, limit: int = 20) -> Dict[str, Any]:
        """重试到期的 outbox 任务。Vastbase 未配置时返回 503。"""

        self._require_vastbase()

        tasks = OutboxService.list_pending(limit=limit, due_only=True)
        succeeded = 0
        failed = 0

        for task in tasks:
            mongo_doc_id = task.get("mongo_doc_id")
            try:
                meta = curve_service.CurveService.get_meta(mongo_doc_id)
            except AppError:
                # MongoDB 文档已不存在，任务无法完成
                OutboxService.record_failure(
                    mongo_doc_id, "MongoDB 曲线文档不存在，无法登记引用"
                )
                failed += 1
                continue

            if meta.get("bind_id") is None:
                OutboxService.record_failure(
                    mongo_doc_id, "曲线文档缺少 bind_id"
                )
                failed += 1
                continue

            try:
                reference = self._upsert_reference(
                    mongo_doc_id=str(mongo_doc_id),
                    bind_id=int(meta["bind_id"]),
                    process_type=meta["process_type"],
                    step_no=int(meta["step_no"]),
                    step_name=meta.get("step_name")
                )
            except AppError as exc:
                OutboxService.record_failure(mongo_doc_id, exc.msg)
                failed += 1
                continue
            except psycopg2.Error as exc:
                OutboxService.record_failure(
                    mongo_doc_id, str(exc).strip()[:300]
                )
                failed += 1
                continue

            OutboxService.mark_done(
                str(mongo_doc_id), reference.get("curve_ref_id")
            )
            succeeded += 1

        return {
            "attempted": len(tasks),
            "succeeded": succeeded,
            "failed": failed,
            "remaining_pending": OutboxService.pending_count()
        }

    def list_references(self, mongo_doc_id: str) -> Dict[str, Any]:
        self._require_vastbase()
        try:
            rows = vastbase.query_all(
                "SELECT curve_ref_id, bind_id, process_type, step_no, step_name, "
                "mongo_doc_id, curve_status, created_at "
                "FROM mes_process_curve_ref WHERE mongo_doc_id = %s",
                (str(mongo_doc_id),)
            )
        except psycopg2.Error as exc:
            raise self._map_db_error(exc, "查询曲线引用")

        return {
            "mongo_doc_id": str(mongo_doc_id),
            "total": len(rows),
            "references": rows
        }

    def assert_deletable(self, document: Dict[str, Any]) -> None:
        """删除前的引用检查；无法核验时拒绝删除（fail closed）。"""

        mongo_doc_id = str(
            document.get("mongo_doc_id") or document.get("id")
        )

        task = OutboxService.get_by_doc(mongo_doc_id)
        if task is not None:
            raise referenced(
                "该曲线存在引用登记记录（outbox），禁止删除；请改用归档接口",
                details={
                    "mongo_doc_id": mongo_doc_id,
                    "outbox_status": task.get("status")
                }
            )

        if not vastbase.is_configured():
            raise vastbase_unavailable(
                "Vastbase 未配置，无法核验曲线是否已被引用，拒绝删除；"
                "请改用归档接口。%s" % REF_TABLE_HINT,
                details={"missing": vastbase.missing_settings()}
            )

        try:
            rows = vastbase.query_all(
                "SELECT curve_ref_id FROM mes_process_curve_ref "
                "WHERE mongo_doc_id = %s LIMIT 1",
                (mongo_doc_id,)
            )
        except psycopg2.Error as exc:
            raise self._map_db_error(exc, "核验曲线引用")

        if rows:
            raise referenced(
                "曲线已被关系库引用，禁止删除；请先由 A 解除引用或改用归档",
                details={
                    "mongo_doc_id": mongo_doc_id,
                    "curve_ref_id": rows[0].get("curve_ref_id")
                }
            )

    def verify_cell_integrity(self, cell_code: str) -> Dict[str, Any]:
        """校验一颗电芯的 MongoDB 文档与关系库引用是否一致。"""

        self._require_vastbase()

        mongo_docs = curve_service.CurveService.list_identities(cell_code)

        try:
            refs = vastbase.query_all(
                "SELECT r.curve_ref_id, r.mongo_doc_id, r.bind_id, "
                "r.process_type, r.step_no, r.curve_status "
                "FROM mes_process_curve_ref r "
                "JOIN mes_channel_bind_log b ON b.bind_id = r.bind_id "
                "JOIN mes_cell_instance c ON c.cell_code = b.cell_code "
                "WHERE c.cell_code = %s",
                (cell_code,)
            )
        except psycopg2.Error as exc:
            raise self._map_db_error(exc, "校验双库一致性")

        doc_map = {
            item["mongo_doc_id"]: item for item in mongo_docs
        }
        ref_map = {
            str(item["mongo_doc_id"]): item for item in refs
        }

        missing_refs = [
            item for doc_id, item in doc_map.items()
            if doc_id not in ref_map
        ]
        dangling_refs = [
            item for doc_id, item in ref_map.items()
            if doc_id not in doc_map
        ]
        key_mismatch = []
        for doc_id in set(doc_map) & set(ref_map):
            doc = doc_map[doc_id]
            ref = ref_map[doc_id]
            if (
                int(doc.get("bind_id") or -1) != int(ref.get("bind_id") or -2)
                or doc.get("process_type") != ref.get("process_type")
                or int(doc.get("step_no") or -1) != int(ref.get("step_no") or -2)
            ):
                key_mismatch.append({
                    "mongo_doc_id": doc_id,
                    "mongo": {
                        "bind_id": doc.get("bind_id"),
                        "process_type": doc.get("process_type"),
                        "step_no": doc.get("step_no")
                    },
                    "vastbase": {
                        "bind_id": int(ref.get("bind_id")),
                        "process_type": ref.get("process_type"),
                        "step_no": int(ref.get("step_no"))
                    }
                })

        return {
            "cell_code": cell_code,
            "mongo_document_count": len(mongo_docs),
            "vastbase_reference_count": len(refs),
            "missing_refs": missing_refs,
            "dangling_refs": dangling_refs,
            "key_mismatch": key_mismatch,
            "consistent": not (missing_refs or dangling_refs or key_mismatch)
        }


curve_ref_service = CurveRefService()
