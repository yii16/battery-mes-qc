"""批量曲线引用登记（顺序版）。

边界与语义：
- 不修改单条 `CurveRefService.register_document` 的行为；
- 同 doc + 同业务键：复用已有引用；
- 同业务键 + 不同 doc：返回 4009，不覆盖；
- 同 doc + 不同业务键：返回 4009，不修改；
- 每 100 条一个 Vastbase 事务；分块失败完整回滚；
- 仅可恢复异常（连接/超时/服务不可用）进入 Outbox；
- 数据/约束错误返回逐条 error，不进入 Outbox；
- 成功登记不新建 DONE 任务；已有 PENDING/FAILED 任务成功补偿后置 DONE。
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

from bson import ObjectId
from bson.errors import InvalidId
import psycopg2
from psycopg2 import pool as pg_pool
from psycopg2.errors import UniqueViolation

from app.core.errors import (
    AppError, ErrorCode, vastbase_unavailable, validation_failed
)
from app.db.mongodb import mongodb
from app.db.vastbase import vastbase
from app.services.curve_service import CurveService
from app.services.outbox_service import OutboxService

MAX_BATCH = 500
CHUNK_SIZE = 100

RECOVERABLE_EXCEPTIONS = (
    psycopg2.OperationalError,
    psycopg2.InterfaceError,
    pg_pool.PoolError,
    TimeoutError
)


def _business_key(document: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "cell_code": document.get("cell_code"),
        "process_type": document.get("process_type"),
        "step_no": document.get("step_no"),
        "bind_id": document.get("bind_id")
    }


def _key_marker(document: Dict[str, Any]) -> Tuple[Any, Any, Any]:
    return (
        int(document["bind_id"]),
        document["process_type"],
        int(document["step_no"])
    )


class BatchReferenceService:
    """批量登记编排：逐条结果 + 分块事务 + Outbox 补偿。"""

    @staticmethod
    def _normalize(index: int, document: Dict[str, Any]) -> Dict[str, Any]:
        doc_id = document.get("mongo_doc_id") or document.get("id")
        if not doc_id:
            raise validation_failed("曲线文档缺少 mongo_doc_id")
        if document.get("bind_id") is None:
            raise validation_failed("曲线文档缺少 bind_id")
        if not document.get("process_type"):
            raise validation_failed("曲线文档缺少 process_type")
        if document.get("step_no") is None:
            raise validation_failed("曲线文档缺少 step_no")

        process_type = str(document.get("process_type") or "").upper()
        if process_type not in ("FORMATION", "GRADING"):
            raise validation_failed(
                "process_type 必须是 FORMATION 或 GRADING，实际为 %r"
                % document.get("process_type")
            )

        try:
            bind_id = int(document["bind_id"])
            step_no = int(document["step_no"])
        except (TypeError, ValueError):
            raise validation_failed("bind_id / step_no 必须是整数")

        if bind_id <= 0 or step_no <= 0:
            raise validation_failed("bind_id / step_no 必须大于 0")

        normalized = dict(document)
        normalized["index"] = index
        normalized["mongo_doc_id"] = str(doc_id)
        normalized["bind_id"] = bind_id
        normalized["process_type"] = process_type
        normalized["step_no"] = step_no
        return normalized

    @staticmethod
    def _error_item(
        index: int,
        document: Optional[Dict[str, Any]],
        message: str,
        code: int
    ) -> Dict[str, Any]:
        return {
            "index": index,
            "mongo_doc_id": (
                str(document.get("mongo_doc_id") or document.get("id"))
                if document else None
            ),
            "business_key": _business_key(document) if document else None,
            "status": "error",
            "curve_ref_id": None,
            "outbox_id": None,
            "error_code": code,
            "error": message
        }

    @staticmethod
    def _queued_item(
        index: int,
        document: Dict[str, Any],
        message: str
    ) -> Dict[str, Any]:
        return {
            "index": index,
            "mongo_doc_id": document["mongo_doc_id"],
            "business_key": _business_key(document),
            "status": "queued",
            "curve_ref_id": None,
            "outbox_id": None,
            "error_code": None,
            "error": message
        }

    @staticmethod
    def _registered_item(
        index: int,
        document: Dict[str, Any],
        curve_ref_id: int
    ) -> Dict[str, Any]:
        return {
            "index": index,
            "mongo_doc_id": document["mongo_doc_id"],
            "business_key": _business_key(document),
            "status": "registered",
            "curve_ref_id": int(curve_ref_id),
            "outbox_id": None,
            "error_code": None,
            "error": None
        }

    @staticmethod
    def _fetch_refs(
        cursor,
        documents: Sequence[Dict[str, Any]]
    ) -> Tuple[Dict[str, Dict[str, Any]], Dict[Tuple[Any, Any, Any], Dict[str, Any]]]:
        doc_ids = [document["mongo_doc_id"] for document in documents]
        bind_ids = sorted({int(document["bind_id"]) for document in documents})

        doc_placeholders = ", ".join(["%s"] * len(doc_ids))
        bind_placeholders = ", ".join(["%s"] * len(bind_ids))

        cursor.execute(
            "SELECT curve_ref_id, mongo_doc_id, bind_id, process_type, step_no "
            "FROM mes_process_curve_ref "
            "WHERE mongo_doc_id IN (%s) OR bind_id IN (%s)"
            % (doc_placeholders, bind_placeholders),
            list(doc_ids) + list(bind_ids)
        )
        rows = cursor.fetchall()

        by_doc: Dict[str, Dict[str, Any]] = {}
        by_key: Dict[Tuple[Any, Any, Any], Dict[str, Any]] = {}
        for row in rows:
            by_doc[str(row["mongo_doc_id"])] = row
            by_key[(
                int(row["bind_id"]),
                row["process_type"],
                int(row["step_no"])
            )] = row
        return by_doc, by_key

    def _register_chunk(
        self,
        documents: Sequence[Dict[str, Any]],
        allow_fallback: bool = True
    ) -> List[Dict[str, Any]]:
        """在一个事务内处理最多 CHUNK_SIZE 条；失败完整回滚。"""

        if not vastbase.is_configured():
            return [
                self._queued_item(
                    document["index"], document,
                    "Vastbase 未配置，暂不登记引用"
                )
                for document in documents
            ]

        try:
            with vastbase.transaction() as cursor:
                by_doc, by_key = self._fetch_refs(cursor, documents)
                items: List[Dict[str, Any]] = []

                for document in documents:
                    index = document["index"]
                    doc_id = document["mongo_doc_id"]
                    marker = _key_marker(document)

                    ref_doc = by_doc.get(doc_id)
                    if ref_doc is not None:
                        same_key = (
                            int(ref_doc["bind_id"]) == marker[0]
                            and ref_doc["process_type"] == marker[1]
                            and int(ref_doc["step_no"]) == marker[2]
                        )
                        if not same_key:
                            items.append(self._error_item(
                                index, document,
                                "同一 MongoDB 文档已登记到其他业务键，拒绝修改",
                                ErrorCode.CONFLICT
                            ))
                            continue

                        cursor.execute(
                            "UPDATE mes_process_curve_ref "
                            "SET curve_status = 'AVAILABLE', "
                            "step_name = COALESCE(%s, step_name) "
                            "WHERE curve_ref_id = %s",
                            (document.get("step_name"), ref_doc["curve_ref_id"])
                        )
                        items.append(self._registered_item(
                            index, document, ref_doc["curve_ref_id"]
                        ))
                        continue

                    ref_key = by_key.get(marker)
                    if ref_key is not None:
                        items.append(self._error_item(
                            index, document,
                            "业务键已被其他 MongoDB 文档占用，拒绝覆盖",
                            ErrorCode.CONFLICT
                        ))
                        continue

                    cursor.execute(
                        "INSERT INTO mes_process_curve_ref "
                        "(bind_id, process_type, step_no, step_name, "
                        " mongo_doc_id, curve_status) "
                        "VALUES (%s, %s, %s, %s, %s, 'AVAILABLE') "
                        "RETURNING curve_ref_id",
                        (
                            document["bind_id"],
                            document["process_type"],
                            document["step_no"],
                            document.get("step_name"),
                            document["mongo_doc_id"]
                        )
                    )
                    row = cursor.fetchone()
                    ref_id = int(row["curve_ref_id"])
                    items.append(self._registered_item(
                        index, document, ref_id
                    ))
                    # 同批后续重复键可被识别为冲突
                    by_doc[doc_id] = {
                        "curve_ref_id": ref_id,
                        "mongo_doc_id": doc_id,
                        "bind_id": document["bind_id"],
                        "process_type": document["process_type"],
                        "step_no": document["step_no"]
                    }
                    by_key[marker] = by_doc[doc_id]

                return items

        except AppError as exc:
            if 5000 <= exc.code < 6000:
                return [
                    self._queued_item(document["index"], document, exc.msg)
                    for document in documents
                ]
            return [
                self._error_item(document["index"], document, exc.msg, exc.code)
                for document in documents
            ]

        except RECOVERABLE_EXCEPTIONS as exc:
            message = str(exc).strip().splitlines()[0][:300]
            return [
                self._queued_item(document["index"], document, message)
                for document in documents
            ]

        except psycopg2.IntegrityError as exc:
            message = str(exc).strip().splitlines()[0][:300]
            code = ErrorCode.CONFLICT if isinstance(exc, UniqueViolation) else ErrorCode.VALIDATION_FAILED
            if allow_fallback and len(documents) > 1:
                results: List[Dict[str, Any]] = []
                for document in documents:
                    results.extend(self._register_chunk([document], allow_fallback=False))
                return results
            return [
                self._error_item(document["index"], document, message, code)
                for document in documents
            ]

        except psycopg2.Error as exc:
            message = str(exc).strip().splitlines()[0][:300]
            return [
                self._error_item(
                    document["index"], document, message,
                    ErrorCode.VALIDATION_FAILED
                )
                for document in documents
            ]

        except Exception as exc:
            message = str(exc).strip().splitlines()[0][:300]
            return [
                self._error_item(
                    document["index"], document, message,
                    ErrorCode.INTERNAL
                )
                for document in documents
            ]

    @staticmethod
    def _apply_outbox(outcomes: List[Dict[str, Any]], documents: Dict[int, Dict[str, Any]]):
        """成功置 DONE；可恢复失败入 PENDING；永久错误标记已有任务 FAILED。"""

        for item in outcomes:
            document = documents.get(item["index"])
            if document is None:
                continue

            if item["status"] == "registered":
                # upsert=False：没有任务时不会新建 DONE
                OutboxService.mark_done(
                    document["mongo_doc_id"], item.get("curve_ref_id")
                )
                continue

            if item["status"] == "queued":
                task = OutboxService.enqueue(
                    document, item.get("error") or "登记失败，等待补偿"
                )
                item["outbox_id"] = task.get("id")
                continue

            # 永久错误：不新建 outbox；若已有未完成任务，标为 FAILED
            task = OutboxService.get_by_doc(document["mongo_doc_id"])
            if task is not None and task.get("status") != "DONE":
                OutboxService.record_failure(
                    document["mongo_doc_id"],
                    item.get("error") or "不可恢复的登记错误",
                    max_attempts=1
                )

    def register_documents(
        self,
        documents: Sequence[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """批量登记入口；返回逐条结果。"""

        if len(documents) > MAX_BATCH:
            raise validation_failed(
                "单次批量登记最多 %d 条，实际 %d 条"
                % (MAX_BATCH, len(documents))
            )

        normalized: List[Dict[str, Any]] = []
        outcomes: List[Dict[str, Any]] = []
        doc_by_index: Dict[int, Dict[str, Any]] = {}

        for index, document in enumerate(documents):
            try:
                item = self._normalize(index, document)
            except AppError as exc:
                outcomes.append(self._error_item(
                    index, document, exc.msg, exc.code
                ))
                continue
            normalized.append(item)
            doc_by_index[index] = item

        for start in range(0, len(normalized), CHUNK_SIZE):
            outcomes.extend(
                self._register_chunk(normalized[start:start + CHUNK_SIZE])
            )

        self._apply_outbox(outcomes, doc_by_index)
        outcomes.sort(key=lambda item: item["index"])

        registered = sum(1 for item in outcomes if item["status"] == "registered")
        queued = sum(1 for item in outcomes if item["status"] == "queued")
        errors = sum(1 for item in outcomes if item["status"] == "error")

        return {
            "total": len(documents),
            "registered": registered,
            "queued": queued,
            "errors": errors,
            "chunks": (len(normalized) + CHUNK_SIZE - 1) // CHUNK_SIZE,
            "items": outcomes
        }

    # ------------------------------------------------------------------
    # reconcile / 按 ID 登记
    # ------------------------------------------------------------------
    @staticmethod
    def _fetch_scoped_refs(
        batch_no: Optional[str],
        cell_code: Optional[str],
        doc_ids: Sequence[str]
    ) -> List[Dict[str, Any]]:
        """读取范围内引用：batch/cell 用 join 过滤，否则按扫描到的 doc ID 过滤。"""

        if batch_no or cell_code:
            sql = (
                "SELECT r.curve_ref_id, r.mongo_doc_id, r.bind_id, "
                "r.process_type, r.step_no "
                "FROM mes_process_curve_ref r "
                "JOIN mes_channel_bind_log b ON b.bind_id = r.bind_id "
                "JOIN mes_cell_instance c ON c.cell_code = b.cell_code "
                "WHERE 1=1"
            )
            params: List[Any] = []
            if batch_no:
                sql += " AND c.batch_no = %s"
                params.append(batch_no)
            if cell_code:
                sql += " AND c.cell_code = %s"
                params.append(cell_code)
            return vastbase.query_all(sql, params)

        if not doc_ids:
            return []

        rows: List[Dict[str, Any]] = []
        for start in range(0, len(doc_ids), CHUNK_SIZE):
            chunk = list(doc_ids[start:start + CHUNK_SIZE])
            placeholders = ", ".join(["%s"] * len(chunk))
            rows.extend(vastbase.query_all(
                "SELECT curve_ref_id, mongo_doc_id, bind_id, process_type, step_no "
                "FROM mes_process_curve_ref WHERE mongo_doc_id IN (%s)"
                % placeholders,
                chunk
            ))
        return rows

    @staticmethod
    def _mongo_existing_ids(doc_ids: Sequence[str]) -> set:
        if not doc_ids:
            return set()

        object_ids = []
        for doc_id in doc_ids:
            try:
                object_ids.append(ObjectId(str(doc_id)))
            except (InvalidId, TypeError):
                continue

        existing = set()
        collection = mongodb.get_collection("cell_step_curves")
        for start in range(0, len(object_ids), CHUNK_SIZE):
            chunk = object_ids[start:start + CHUNK_SIZE]
            for row in collection.find({"_id": {"$in": chunk}}, {"_id": 1}):
                existing.add(str(row["_id"]))
        return existing

    @staticmethod
    def _outbox_counts() -> Dict[str, int]:
        collection = mongodb.get_collection("curve_ref_outbox")
        return {
            "pending": collection.count_documents({"status": "PENDING"}),
            "failed": collection.count_documents({"status": "FAILED"}),
            "done": collection.count_documents({"status": "DONE"})
        }

    def _inspect(
        self,
        batch_no: Optional[str] = None,
        cell_code: Optional[str] = None,
        limit: int = 1000
    ) -> Dict[str, Any]:
        limit = max(1, min(int(limit), 5000))
        query: Dict[str, Any] = {}
        if batch_no:
            query["batch_no"] = batch_no
        if cell_code:
            query["cell_code"] = cell_code

        projection = {
            "_id": 1, "cell_code": 1, "batch_no": 1, "bind_id": 1,
            "process_type": 1, "step_no": 1, "step_name": 1
        }
        collection = mongodb.get_collection("cell_step_curves")
        documents = list(
            collection.find(query, projection).sort([("_id", 1)]).limit(limit)
        )
        doc_map = {str(document["_id"]): document for document in documents}
        doc_ids = list(doc_map.keys())

        refs = self._fetch_scoped_refs(batch_no, cell_code, doc_ids)
        refs_by_doc: Dict[str, Dict[str, Any]] = {}
        for ref in refs:
            refs_by_doc[str(ref["mongo_doc_id"])] = ref

        missing = [
            {
                "mongo_doc_id": doc_id,
                "cell_code": document.get("cell_code"),
                "batch_no": document.get("batch_no"),
                "bind_id": document.get("bind_id"),
                "process_type": document.get("process_type"),
                "step_no": document.get("step_no"),
                "step_name": document.get("step_name")
            }
            for doc_id, document in doc_map.items()
            if doc_id not in refs_by_doc
        ]

        key_mismatch = []
        for doc_id, document in doc_map.items():
            ref = refs_by_doc.get(doc_id)
            if ref is None:
                continue
            if (
                int(document.get("bind_id") or -1) != int(ref.get("bind_id") or -2)
                or document.get("process_type") != ref.get("process_type")
                or int(document.get("step_no") or -1) != int(ref.get("step_no") or -2)
            ):
                key_mismatch.append({
                    "mongo_doc_id": doc_id,
                    "mongo": {
                        "bind_id": document.get("bind_id"),
                        "process_type": document.get("process_type"),
                        "step_no": document.get("step_no")
                    },
                    "vastbase": {
                        "bind_id": int(ref.get("bind_id")),
                        "process_type": ref.get("process_type"),
                        "step_no": int(ref.get("step_no"))
                    }
                })

        candidates = [
            doc_id for doc_id in refs_by_doc
            if doc_id not in doc_map
        ]
        existing_outside = self._mongo_existing_ids(candidates)
        dangling = [
            {
                "curve_ref_id": ref["curve_ref_id"],
                "mongo_doc_id": doc_id,
                "bind_id": int(ref["bind_id"]),
                "process_type": ref["process_type"],
                "step_no": int(ref["step_no"])
            }
            for doc_id, ref in refs_by_doc.items()
            if doc_id not in doc_map and doc_id not in existing_outside
        ]

        return {
            "scope": {
                "batch_no": batch_no,
                "cell_code": cell_code,
                "limit": limit,
                "dangling_check": "batch_or_cell" if (batch_no or cell_code)
                else "scanned_doc_ids_only"
            },
            "checked": len(documents),
            "counts": {
                "missing_refs": len(missing),
                "dangling_refs": len(dangling),
                "key_mismatch": len(key_mismatch)
            },
            "missing_refs": missing,
            "dangling_refs": dangling,
            "key_mismatch": key_mismatch,
            "outbox": self._outbox_counts()
        }

    def reconcile(
        self,
        batch_no: Optional[str] = None,
        cell_code: Optional[str] = None,
        limit: int = 1000,
        apply: bool = False
    ) -> Dict[str, Any]:
        """检查 Mongo 曲线与引用差异；默认只读，apply=True 才补齐 missing。"""

        if not vastbase.is_configured():
            raise vastbase_unavailable("Vastbase 未配置，无法执行 reconcile")

        before = self._inspect(batch_no, cell_code, limit)
        result: Dict[str, Any] = {
            "applied": False,
            "before": before,
            "after": before
        }

        if apply and before["missing_refs"]:
            registrations = []
            all_items = []
            for start in range(0, len(before["missing_refs"]), MAX_BATCH):
                part = before["missing_refs"][start:start + MAX_BATCH]
                registration = self.register_documents(part)
                registrations.append(registration)
                all_items.extend(registration.get("items", []))

            merged = {
                "total": sum(item.get("total", 0) for item in registrations),
                "registered": sum(item.get("registered", 0) for item in registrations),
                "queued": sum(item.get("queued", 0) for item in registrations),
                "errors": sum(item.get("errors", 0) for item in registrations),
                "chunks": sum(item.get("chunks", 0) for item in registrations),
                "items": all_items
            }
            result["applied"] = True
            result["registration"] = merged
            result["after"] = self._inspect(batch_no, cell_code, limit)

        return result

    def register_by_ids(self, mongo_doc_ids: Sequence[str]) -> Dict[str, Any]:
        """按 MongoDB 文档 ID 批量登记。"""

        unique_ids = []
        seen = set()
        for doc_id in mongo_doc_ids:
            doc_id = str(doc_id)
            if doc_id not in seen:
                seen.add(doc_id)
                unique_ids.append(doc_id)

        if len(unique_ids) > MAX_BATCH:
            raise validation_failed(
                "单次批量登记最多 %d 条，实际 %d 条"
                % (MAX_BATCH, len(unique_ids))
            )

        documents = []
        missing = []
        from bson import ObjectId
        from bson.errors import InvalidId

        collection = mongodb.get_collection("cell_step_curves")
        for doc_id in unique_ids:
            try:
                object_id = ObjectId(doc_id)
            except (InvalidId, TypeError):
                missing.append((doc_id, "mongo_doc_id 格式非法"))
                continue

            document = collection.find_one(
                {"_id": object_id},
                {
                    "_id": 1, "cell_code": 1, "batch_no": 1, "bind_id": 1,
                    "process_type": 1, "step_no": 1, "step_name": 1
                }
            )
            if document is None:
                missing.append((doc_id, "曲线文档不存在"))
                continue

            documents.append({
                "mongo_doc_id": str(document["_id"]),
                "cell_code": document.get("cell_code"),
                "batch_no": document.get("batch_no"),
                "bind_id": document.get("bind_id"),
                "process_type": document.get("process_type"),
                "step_no": document.get("step_no"),
                "step_name": document.get("step_name")
            })

        result = self.register_documents(documents)
        if missing:
            base_index = len(documents)
            for offset, (doc_id, message) in enumerate(missing):
                result["items"].append({
                    "index": base_index + offset,
                    "mongo_doc_id": doc_id,
                    "business_key": None,
                    "status": "error",
                    "curve_ref_id": None,
                    "outbox_id": None,
                    "error_code": ErrorCode.NOT_FOUND,
                    "error": message
                })
            result["total"] += len(missing)
            result["errors"] += len(missing)
        return result
