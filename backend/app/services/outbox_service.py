"""曲线引用登记 outbox。

背景：MongoDB 与 Vastbase 之间没有跨库原子事务。写曲线时先落 MongoDB，
再登记 `mes_process_curve_ref`；如果关系库暂不可用或登记失败，就把待办
任务写入本 outbox 集合，由重试接口/脚本补偿。

状态流转：
    PENDING --成功--> DONE
    PENDING --失败且未超上限--> PENDING（带退避时间）
    PENDING --失败超过上限--> FAILED（需人工处理）
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.config import settings
from app.db.indexes import OUTBOX_COLLECTION
from app.db.mongodb import mongodb

PENDING = "PENDING"
DONE = "DONE"
FAILED = "FAILED"

MAX_BACKOFF_SECONDS = 3600


class OutboxService:
    COLLECTION = OUTBOX_COLLECTION

    @staticmethod
    def get_collection():
        return mongodb.get_collection(OutboxService.COLLECTION)

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def enqueue(document: Dict[str, Any], error: str) -> Dict[str, Any]:
        """登记/刷新一条待补偿任务（同一文档只保留一条）。"""

        now = OutboxService._now()
        mongo_doc_id = document.get("mongo_doc_id") or document.get("id")

        if not mongo_doc_id:
            raise ValueError("document 缺少 mongo_doc_id")

        task = {
            "mongo_doc_id": str(mongo_doc_id),
            "cell_code": document.get("cell_code"),
            "batch_no": document.get("batch_no"),
            "bind_id": document.get("bind_id"),
            "process_type": document.get("process_type"),
            "step_no": document.get("step_no"),
            "step_name": document.get("step_name"),
            "status": PENDING,
            "attempt_count": 0,
            "last_error": str(error)[:500] if error else None,
            "next_retry_at": now,
            "created_at": now,
            "updated_at": now
        }

        OutboxService.get_collection().update_one(
            {"mongo_doc_id": task["mongo_doc_id"]},
            {
                "$setOnInsert": {
                    "created_at": now,
                    "attempt_count": 0
                },
                "$set": {
                    key: value
                    for key, value in task.items()
                    if key not in ("created_at", "attempt_count")
                },
                "$unset": {"completed_at": "", "curve_ref_id": ""}
            },
            upsert=True
        )

        return OutboxService.get_by_doc(str(mongo_doc_id)) or task

    @staticmethod
    def mark_done(
        mongo_doc_id: str,
        curve_ref_id: Optional[int] = None
    ) -> None:
        now = OutboxService._now()
        updates: Dict[str, Any] = {
            "status": DONE,
            "last_error": None,
            "updated_at": now,
            "completed_at": now
        }
        if curve_ref_id is not None:
            updates["curve_ref_id"] = curve_ref_id

        OutboxService.get_collection().update_one(
            {"mongo_doc_id": str(mongo_doc_id)},
            {"$set": updates},
            upsert=False
        )

    @staticmethod
    def record_failure(
        mongo_doc_id: str,
        error: str,
        max_attempts: Optional[int] = None
    ) -> Dict[str, Any]:
        max_attempts = max_attempts or settings.CURVE_REF_MAX_ATTEMPTS
        collection = OutboxService.get_collection()
        now = OutboxService._now()

        current = collection.find_one(
            {"mongo_doc_id": str(mongo_doc_id)},
            {"attempt_count": 1}
        )
        attempt = int((current or {}).get("attempt_count", 0)) + 1
        status = FAILED if attempt >= max_attempts else PENDING
        backoff = min(30 * (2 ** min(attempt, 6)), MAX_BACKOFF_SECONDS)

        collection.update_one(
            {"mongo_doc_id": str(mongo_doc_id)},
            {
                "$set": {
                    "status": status,
                    "last_error": str(error)[:500],
                    "next_retry_at": now + timedelta(seconds=backoff),
                    "updated_at": now
                },
                "$inc": {"attempt_count": 1}
            }
        )

        return OutboxService.get_by_doc(str(mongo_doc_id)) or {}

    @staticmethod
    def get_by_doc(mongo_doc_id: str) -> Optional[Dict[str, Any]]:
        document = OutboxService.get_collection().find_one(
            {"mongo_doc_id": str(mongo_doc_id)}
        )
        if document is None:
            return None
        document = dict(document)
        document["id"] = str(document.pop("_id"))
        return document

    @staticmethod
    def list_pending(
        limit: int = 50,
        due_only: bool = False
    ) -> List[Dict[str, Any]]:
        query: Dict[str, Any] = {"status": PENDING}
        if due_only:
            query["next_retry_at"] = {"$lte": OutboxService._now()}

        cursor = (
            OutboxService.get_collection()
            .find(query)
            .sort([("next_retry_at", 1), ("created_at", 1)])
            .limit(max(1, min(limit, 500)))
        )

        items = []
        for document in cursor:
            document = dict(document)
            document["id"] = str(document.pop("_id"))
            items.append(document)
        return items

    @staticmethod
    def pending_count() -> int:
        return OutboxService.get_collection().count_documents(
            {"status": PENDING}
        )

    @staticmethod
    def failed_count() -> int:
        return OutboxService.get_collection().count_documents(
            {"status": FAILED}
        )
