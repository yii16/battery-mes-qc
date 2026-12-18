"""工艺参数模板服务（MongoDB）。

版本规则：
- 同一 (template_code, process_type) 的版本号单调递增，不覆盖历史；
- 模板内容一旦创建不可修改，只能新增版本；
- 启用某版本时自动停用同编号的其他版本，并维护 effective_from/effective_to。
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pymongo import DESCENDING
from pymongo.errors import DuplicateKeyError
from pydantic import ValidationError

from app.core.errors import bad_request, conflict, not_found, validation_failed
from app.core.responses import paged
from app.db.indexes import TEMPLATE_COLLECTION
from app.db.mongodb import mongodb
from app.schemas.template import TemplateCreate, TemplateMetadataUpdate


def _format_validation_error(exc: ValidationError) -> str:
    parts = []
    for item in exc.errors()[:5]:
        loc = ".".join(str(part) for part in item.get("loc", []))
        parts.append("%s: %s" % (loc, item.get("msg", "")))
    return "; ".join(parts)


class TemplateService:
    """工艺模板业务服务"""

    COLLECTION = TEMPLATE_COLLECTION
    SCHEMA_VERSION = 1

    @staticmethod
    def get_collection():
        return mongodb.get_collection(TemplateService.COLLECTION)

    # ------------------------------------------------------------------
    # 校验与构造
    # ------------------------------------------------------------------
    @staticmethod
    def _validate(data: Dict[str, Any]) -> TemplateCreate:
        try:
            return TemplateCreate.model_validate(data)
        except ValidationError as exc:
            raise validation_failed(
                "模板数据校验失败：%s" % _format_validation_error(exc)
            )

    @staticmethod
    def _build_document(
        model: TemplateCreate,
        version: int,
        now: datetime
    ) -> Dict[str, Any]:
        document = model.model_dump()
        document["version"] = version
        document["steps"] = [step.model_dump() for step in model.steps]
        document["is_active"] = bool(model.is_active)
        document["effective_from"] = model.effective_from
        document["effective_to"] = None
        document["schema_version"] = TemplateService.SCHEMA_VERSION
        document["created_at"] = now
        document["updated_at"] = now
        return document

    @staticmethod
    def _serialize(
        document: Dict[str, Any],
        include_steps: bool = True
    ) -> Dict[str, Any]:
        document = dict(document)
        document["id"] = str(document.pop("_id"))
        if not include_steps:
            document.pop("steps", None)
        return document

    @staticmethod
    def _query_key(
        template_code: str,
        version: int,
        process_type: Optional[str]
    ) -> Dict[str, Any]:
        query: Dict[str, Any] = {
            "template_code": template_code,
            "version": version
        }
        if process_type:
            query["process_type"] = process_type
        return query

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    # ------------------------------------------------------------------
    # 新增版本
    # ------------------------------------------------------------------
    @staticmethod
    def create_template(data: Dict[str, Any]) -> Dict[str, Any]:
        model = TemplateService._validate(data)
        collection = TemplateService.get_collection()
        now = TemplateService._now()

        if model.version is None:
            latest = collection.find_one(
                {
                    "template_code": model.template_code,
                    "process_type": model.process_type
                },
                {"version": 1},
                sort=[("version", DESCENDING)]
            )
            version = int(latest["version"]) + 1 if latest else 1
        else:
            version = model.version
            if collection.count_documents(
                TemplateService._query_key(
                    model.template_code, version, model.process_type
                ),
                limit=1
            ) > 0:
                raise conflict(
                    "模板版本已存在，历史版本不可覆盖",
                    details={
                        "template_code": model.template_code,
                        "process_type": model.process_type,
                        "version": version
                    }
                )

        document = TemplateService._build_document(model, version, now)

        try:
            result = collection.insert_one(document)
        except DuplicateKeyError:
            raise conflict(
                "模板版本已存在（并发写入），请重试",
                details={
                    "template_code": model.template_code,
                    "process_type": model.process_type,
                    "version": version
                }
            )

        if model.is_active:
            TemplateService._activate_document(
                template_code=model.template_code,
                process_type=model.process_type,
                version=version,
                exclude_id=None
            )

        return {
            "id": str(result.inserted_id),
            "template_code": model.template_code,
            "process_type": model.process_type,
            "version": version,
            "is_active": bool(model.is_active),
            "message": "模板版本创建成功"
        }

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    @staticmethod
    def get_by_id(doc_id: str, include_steps: bool = True) -> Dict[str, Any]:
        from app.services.curve_service import parse_object_id

        document = TemplateService.get_collection().find_one(
            {"_id": parse_object_id(doc_id)}
        )
        if document is None:
            raise not_found("模板不存在", details={"id": doc_id})
        return TemplateService._serialize(document, include_steps)

    @staticmethod
    def get_version(
        template_code: str,
        version: int,
        process_type: Optional[str] = None,
        include_steps: bool = True
    ) -> Dict[str, Any]:
        document = TemplateService.get_collection().find_one(
            TemplateService._query_key(template_code, version, process_type)
        )
        if document is None:
            raise not_found(
                "模板版本不存在",
                details={
                    "template_code": template_code,
                    "process_type": process_type,
                    "version": version
                }
            )
        return TemplateService._serialize(document, include_steps)

    @staticmethod
    def get_active(
        model_id: Optional[str] = None,
        process_type: Optional[str] = None,
        template_code: Optional[str] = None,
        include_steps: bool = True
    ) -> Optional[Dict[str, Any]]:
        query: Dict[str, Any] = {"is_active": True}
        if model_id:
            query["model_id"] = model_id
        if process_type:
            query["process_type"] = process_type
        if template_code:
            query["template_code"] = template_code

        document = TemplateService.get_collection().find_one(
            query, sort=[("version", DESCENDING)]
        )
        if document is None:
            return None
        return TemplateService._serialize(document, include_steps)

    @staticmethod
    def list_templates(
        template_code: Optional[str] = None,
        model_id: Optional[str] = None,
        process_type: Optional[str] = None,
        is_active: Optional[bool] = None,
        latest_only: bool = False,
        include_steps: bool = False,
        page: int = 1,
        page_size: int = 20
    ) -> Dict[str, Any]:
        if page < 1:
            raise bad_request("page 必须大于等于 1")
        if page_size < 1 or page_size > 200:
            raise bad_request("page_size 必须在 1 到 200 之间")

        query: Dict[str, Any] = {}
        if template_code:
            query["template_code"] = template_code
        if model_id:
            query["model_id"] = model_id
        if process_type:
            query["process_type"] = process_type
        if is_active is not None:
            query["is_active"] = is_active

        collection = TemplateService.get_collection()

        if not latest_only:
            total = collection.count_documents(query)
            cursor = (
                collection.find(query)
                .sort([("template_code", 1), ("version", DESCENDING)])
                .skip((page - 1) * page_size)
                .limit(page_size)
            )
            items = [
                TemplateService._serialize(document, include_steps)
                for document in cursor
            ]
            return paged(items, total, page, page_size)

        pipeline = [
            {"$match": query},
            {"$sort": {
                "template_code": 1,
                "process_type": 1,
                "version": DESCENDING
            }},
            {
                "$group": {
                    "_id": {
                        "template_code": "$template_code",
                        "process_type": "$process_type"
                    },
                    "doc": {"$first": "$$ROOT"}
                }
            },
            {"$replaceRoot": {"newRoot": "$doc"}},
            {"$sort": {"template_code": 1, "process_type": 1}},
            {"$skip": (page - 1) * page_size},
            {"$limit": page_size}
        ]

        # 分组后的总数需要单独统计
        count_pipeline = [
            {"$match": query},
            {"$sort": {
                "template_code": 1,
                "process_type": 1,
                "version": DESCENDING
            }},
            {
                "$group": {
                    "_id": {
                        "template_code": "$template_code",
                        "process_type": "$process_type"
                    }
                }
            },
            {"$count": "total"}
        ]

        items = [
            TemplateService._serialize(document, include_steps)
            for document in collection.aggregate(pipeline)
        ]
        count_rows = list(collection.aggregate(count_pipeline))
        total = count_rows[0]["total"] if count_rows else 0

        return paged(items, total, page, page_size)

    @staticmethod
    def list_versions(
        template_code: str,
        process_type: Optional[str] = None,
        include_steps: bool = False
    ) -> Dict[str, Any]:
        query: Dict[str, Any] = {"template_code": template_code}
        if process_type:
            query["process_type"] = process_type

        cursor = TemplateService.get_collection().find(query).sort(
            [("version", DESCENDING)]
        )
        items = [
            TemplateService._serialize(document, include_steps)
            for document in cursor
        ]

        return {
            "template_code": template_code,
            "process_type": process_type,
            "total": len(items),
            "versions": items
        }

    # ------------------------------------------------------------------
    # 启用 / 停用 / 元数据
    # ------------------------------------------------------------------
    @staticmethod
    def _activate_document(
        template_code: str,
        process_type: str,
        version: int,
        exclude_id: Optional[Any]
    ) -> None:
        collection = TemplateService.get_collection()
        now = TemplateService._now()

        deactivate_filter: Dict[str, Any] = {
            "template_code": template_code,
            "process_type": process_type,
            "is_active": True
        }
        if exclude_id is not None:
            deactivate_filter["_id"] = {"$ne": exclude_id}

        collection.update_many(
            deactivate_filter,
            {"$set": {
                "is_active": False,
                "effective_to": now,
                "updated_at": now
            }}
        )

        activate_filter: Dict[str, Any] = {
            "template_code": template_code,
            "process_type": process_type,
            "version": version
        }
        if exclude_id is not None:
            activate_filter["_id"] = exclude_id

        target = collection.find_one(activate_filter, {"effective_from": 1})
        if target is None:
            raise not_found(
                "模板版本不存在",
                details={
                    "template_code": template_code,
                    "process_type": process_type,
                    "version": version
                }
            )

        update: Dict[str, Any] = {
            "is_active": True,
            "effective_to": None,
            "updated_at": now
        }
        if not target.get("effective_from"):
            update["effective_from"] = now

        collection.update_one(activate_filter, {"$set": update})

    @staticmethod
    def activate_version(
        template_code: str,
        version: int,
        process_type: Optional[str] = None
    ) -> Dict[str, Any]:
        document = TemplateService.get_collection().find_one(
            TemplateService._query_key(template_code, version, process_type)
        )
        if document is None:
            raise not_found(
                "模板版本不存在",
                details={
                    "template_code": template_code,
                    "process_type": process_type,
                    "version": version
                }
            )

        TemplateService._activate_document(
            template_code=document["template_code"],
            process_type=document["process_type"],
            version=version,
            exclude_id=document["_id"]
        )

        return {
            "template_code": template_code,
            "process_type": document["process_type"],
            "version": version,
            "is_active": True,
            "message": "模板版本已启用，同编号其他版本已停用"
        }

    @staticmethod
    def retire_version(
        template_code: str,
        version: int,
        process_type: Optional[str] = None
    ) -> Dict[str, Any]:
        query = TemplateService._query_key(template_code, version, process_type)
        if TemplateService.get_collection().count_documents(query, limit=1) == 0:
            raise not_found(
                "模板版本不存在",
                details={
                    "template_code": template_code,
                    "process_type": process_type,
                    "version": version
                }
            )

        now = TemplateService._now()
        TemplateService.get_collection().update_one(
            query,
            {"$set": {
                "is_active": False,
                "effective_to": now,
                "updated_at": now
            }}
        )

        return {
            "template_code": template_code,
            "process_type": process_type,
            "version": version,
            "is_active": False,
            "message": "模板版本已停用"
        }

    @staticmethod
    def update_metadata(
        template_code: str,
        version: int,
        update_data: Dict[str, Any],
        process_type: Optional[str] = None
    ) -> Dict[str, Any]:
        try:
            payload = TemplateMetadataUpdate.model_validate(update_data)
        except ValidationError as exc:
            raise validation_failed(
                "更新数据校验失败：%s" % _format_validation_error(exc)
            )

        query = TemplateService._query_key(template_code, version, process_type)
        updates = {
            key: value
            for key, value in payload.model_dump(exclude_unset=True).items()
            if value is not None
        }
        if not updates:
            raise validation_failed("没有提供允许更新的字段")

        updates["updated_at"] = TemplateService._now()

        result = TemplateService.get_collection().update_one(
            query, {"$set": updates}
        )
        if result.matched_count == 0:
            raise not_found(
                "模板版本不存在",
                details={
                    "template_code": template_code,
                    "process_type": process_type,
                    "version": version
                }
            )

        return {
            "template_code": template_code,
            "version": version,
            "message": "模板元数据更新成功"
        }

    @staticmethod
    def list_active_templates(
        model_id: Optional[str] = None,
        process_type: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        query: Dict[str, Any] = {"is_active": True}
        if model_id:
            query["model_id"] = model_id
        if process_type:
            query["process_type"] = process_type

        cursor = TemplateService.get_collection().find(query).sort(
            [("template_code", 1)]
        )
        return [
            TemplateService._serialize(document, include_steps=False)
            for document in cursor
        ]
