"""电芯化成/分容工步曲线业务服务（MongoDB）。

与旧版差异（已通过导入与连接验证后按方案扩展，未推翻已有能力）：
- 业务唯一键由 (cell_code, process_type, step_no) 改为
  (cell_code, process_type, step_no, bind_id)，支持 A 的复测模型；
- 写入改为幂等：同一业务键重复提交返回已有文档，不重复创建；
- 列表接口默认不返回 points，避免一次拉取整批采样点；
- 新增 MongoDB Aggregation 极值/均值/梯形积分分析、批量幂等导入、批次统计。

设计约束：
- 本模块不负责向 Vastbase 登记引用（见 curve_ref_service）；
- 本模块不写正式质检结论，质检与分选结果以 Vastbase 为准。
"""

from datetime import datetime, timezone
from math import ceil
from typing import Any, Dict, List, Optional, Sequence

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import DESCENDING, UpdateOne
from pymongo.errors import BulkWriteError, DuplicateKeyError
from pymongo.results import DeleteResult
from pydantic import ValidationError

from app.core.errors import bad_request, not_found, validation_failed
from app.core.responses import paged
from app.db.indexes import CURVE_COLLECTION
from app.db.mongodb import mongodb
from app.schemas.curve import (
    CurveCreate,
    CurveUpdate,
    ensure_points_payload_size
)


def parse_object_id(value: str) -> ObjectId:
    """把字符串转成 ObjectId，非法格式返回 400。"""

    try:
        return ObjectId(str(value))
    except (InvalidId, TypeError):
        raise bad_request(
            "mongo_doc_id 格式非法，应为 24 位十六进制 ObjectId",
            details={"mongo_doc_id": value}
        )


def _format_validation_error(exc: ValidationError) -> str:
    parts = []
    for item in exc.errors()[:5]:
        loc = ".".join(str(part) for part in item.get("loc", []))
        parts.append("%s: %s" % (loc, item.get("msg", "")))
    return "; ".join(parts)


class CurveService:
    """电芯化成与分容曲线业务服务"""

    COLLECTION = CURVE_COLLECTION
    SCHEMA_VERSION = 1

    # 列表/概要查询投影：不返回 points
    SUMMARY_PROJECTION = {"points": 0}

    # ------------------------------------------------------------------
    # 基础
    # ------------------------------------------------------------------
    @staticmethod
    def get_collection():
        return mongodb.get_collection(CurveService.COLLECTION)

    @staticmethod
    def validate_curve(data: Dict[str, Any]) -> bool:
        """按 Pydantic 契约校验一条曲线数据。"""

        CurveCreate.model_validate(data)
        return True

    @staticmethod
    def _validate(data: Dict[str, Any]) -> CurveCreate:
        try:
            model = CurveCreate.model_validate(data)
        except ValidationError as exc:
            raise validation_failed(
                "曲线数据校验失败：%s" % _format_validation_error(exc),
                details=[
                    {
                        "loc": [str(part) for part in item.get("loc", [])],
                        "msg": item.get("msg", "")
                    }
                    for item in exc.errors()
                ]
            )

        try:
            ensure_points_payload_size(model.points)
        except ValueError as exc:
            raise validation_failed(str(exc))

        return model

    @staticmethod
    def _business_key(model: CurveCreate) -> Dict[str, Any]:
        return {
            "cell_code": model.cell_code,
            "process_type": model.process_type,
            "step_no": model.step_no,
            "bind_id": model.bind_id
        }

    @staticmethod
    def _build_document(
        model: CurveCreate,
        now: datetime
    ) -> Dict[str, Any]:
        points = [point.model_dump() for point in model.points]
        duration = (
            points[-1]["elapsed_s"] - points[0]["elapsed_s"]
            if len(points) > 1 else 0.0
        )

        document: Dict[str, Any] = model.model_dump()
        document["units"] = model.units.model_dump()
        document["points"] = points
        document["point_count"] = len(points)
        document["duration_s"] = round(float(duration), 3)
        document["is_archived"] = False
        document["schema_version"] = CurveService.SCHEMA_VERSION
        document["created_at"] = now
        document["updated_at"] = now
        return document

    @staticmethod
    def _serialize(
        document: Dict[str, Any],
        include_points: bool = False,
        max_points: Optional[int] = None
    ) -> Dict[str, Any]:
        document = dict(document)
        doc_id = str(document.pop("_id"))
        document["id"] = doc_id
        document["mongo_doc_id"] = doc_id

        if not include_points:
            document.pop("points", None)
            return document

        points = document.get("points") or []
        original_count = len(points)

        if max_points and max_points > 0 and original_count > max_points:
            stride = int(ceil(original_count / float(max_points)))
            sampled = points[::stride]
            if sampled[-1] is not points[-1]:
                sampled.append(points[-1])
            document["points"] = sampled
            document["downsampled"] = True
            document["original_point_count"] = original_count
            document["stride"] = stride
            document["max_points"] = max_points
        else:
            document["downsampled"] = False
            document["original_point_count"] = original_count

        return document

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    # ------------------------------------------------------------------
    # 新增 / 幂等
    # ------------------------------------------------------------------
    @staticmethod
    def create_curve(data: Dict[str, Any]) -> Dict[str, Any]:
        """新增曲线；业务键重复时返回已有文档（幂等）。"""

        model = CurveService._validate(data)
        now = CurveService._now()
        document = CurveService._build_document(model, now)

        collection = CurveService.get_collection()

        try:
            result = collection.insert_one(document)
        except DuplicateKeyError:
            existing = collection.find_one(
                CurveService._business_key(model),
                {"_id": 1, "created_at": 1}
            )
            if existing is None:
                raise
            return {
                "id": str(existing["_id"]),
                "mongo_doc_id": str(existing["_id"]),
                "created": False,
                "duplicate": True,
                "message": "该电芯、工序、工步和绑定的曲线已存在，未重复创建"
            }

        return {
            "id": str(result.inserted_id),
            "mongo_doc_id": str(result.inserted_id),
            "created": True,
            "duplicate": False,
            "message": "曲线保存成功"
        }

    @staticmethod
    def _raw_business_key(raw: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(raw, dict):
            return None

        key = {}
        for field in ("cell_code", "process_type", "step_no", "bind_id"):
            if field in raw:
                key[field] = raw[field]
        return key or None

    @staticmethod
    def _find_ids_by_keys(
        collection,
        keys: Sequence[Dict[str, Any]],
        chunk_size: int = 100
    ) -> Dict[tuple, str]:
        """按业务键批量查询 MongoDB 文档 ID。"""

        result: Dict[tuple, str] = {}
        unique_keys = []
        seen = set()

        for key in keys:
            marker = tuple(
                key.get(field)
                for field in ("cell_code", "process_type", "step_no", "bind_id")
            )
            if marker not in seen:
                seen.add(marker)
                unique_keys.append(key)

        for start in range(0, len(unique_keys), chunk_size):
            chunk = unique_keys[start:start + chunk_size]
            cursor = collection.find(
                {"$or": chunk},
                {
                    "_id": 1,
                    "cell_code": 1,
                    "process_type": 1,
                    "step_no": 1,
                    "bind_id": 1
                }
            )
            for document in cursor:
                marker = (
                    document.get("cell_code"),
                    document.get("process_type"),
                    document.get("step_no"),
                    document.get("bind_id")
                )
                result[marker] = str(document["_id"])

        return result

    @staticmethod
    def _key_marker(key: Dict[str, Any]) -> tuple:
        return tuple(
            key.get(field)
            for field in ("cell_code", "process_type", "step_no", "bind_id")
        )

    @staticmethod
    def bulk_upsert(
        curves: Sequence[Dict[str, Any]],
        overwrite: bool = False
    ) -> Dict[str, Any]:
        """批量幂等写入，并返回逐条文档 ID 供引用登记使用。

        overwrite=False: 已存在则跳过（适合重复执行导入脚本）；
        overwrite=True : 用本次数据覆盖 points 与元数据。

        items 中的 action：
        - created: 本次插入
        - updated: overwrite=true 且已有文档
        - skipped: 已存在且未覆盖
        - invalid/error: 校验失败或 bulk_write 写失败
        """

        now = CurveService._now()
        operations = []
        errors: List[Dict[str, Any]] = []
        items: List[Optional[Dict[str, Any]]] = [None] * len(curves)
        records: List[Dict[str, Any]] = []
        keys: List[Dict[str, Any]] = []

        for index, raw in enumerate(curves):
            try:
                model = CurveService._validate(raw)
                document = CurveService._build_document(model, now)
            except Exception as exc:  # 单条失败不影响其他记录
                message = getattr(exc, "msg", str(exc))
                business_key = CurveService._raw_business_key(raw)
                errors.append({
                    "index": index,
                    "business_key": business_key,
                    "error": message
                })
                items[index] = {
                    "index": index,
                    "mongo_doc_id": None,
                    "business_key": business_key,
                    "action": "invalid",
                    "error": message
                }
                continue

            key = CurveService._business_key(model)

            if overwrite:
                updates = {
                    field: value
                    for field, value in document.items()
                    if field != "created_at"
                }
                update = {
                    "$set": updates,
                    "$setOnInsert": {"created_at": now}
                }
            else:
                update = {"$setOnInsert": document}

            records.append({
                "index": index,
                "key": key,
                "op_index": len(operations)
            })
            keys.append(key)
            operations.append(UpdateOne(key, update, upsert=True))

        if not operations:
            return {
                "received": len(curves),
                "created": 0,
                "updated": 0,
                "skipped": 0,
                "invalid": len(errors),
                "errors": errors,
                "items": items
            }

        collection = CurveService.get_collection()

        # 写入前记录已存在的业务键，用于区分 created/skipped/updated
        existing_before = CurveService._find_ids_by_keys(collection, keys)
        upserted_ids: Dict[int, Any] = {}
        write_errors: Dict[int, str] = {}

        try:
            result = collection.bulk_write(operations, ordered=False)
            upserted = result.upserted_count
            matched = result.matched_count
            modified = result.modified_count
            upserted_ids = dict(result.upserted_ids or {})
        except BulkWriteError as exc:
            details = exc.details or {}
            upserted = details.get("upserted_count", details.get("nUpserted", 0))
            matched = details.get("nMatched", 0)
            modified = details.get("nModified", 0)
            for entry in details.get("upserted", []):
                upserted_ids[int(entry.get("index"))] = entry.get("_id")
            for item in details.get("writeErrors", []):
                op_index = int(item.get("index"))
                write_errors[op_index] = str(item.get("errmsg", ""))[:300]

        # 写入后统一查询 ID；覆盖 upserted 与 matched 两种情况
        ids_after = CurveService._find_ids_by_keys(collection, keys)
        ids_after.update(existing_before)

        for record in records:
            index = record["index"]
            key = record["key"]
            op_index = record["op_index"]
            marker = CurveService._key_marker(key)
            doc_id = upserted_ids.get(op_index) or ids_after.get(marker)

            if op_index in write_errors:
                action = "error"
                error = write_errors[op_index]
                errors.append({
                    "index": index,
                    "business_key": key,
                    "error": error
                })
            else:
                error = None
                if op_index in upserted_ids:
                    action = "created"
                elif marker in existing_before:
                    action = "updated" if overwrite else "skipped"
                else:
                    # 并发写入导致未在写入前查到：按 matched 处理
                    action = "updated" if overwrite else "skipped"

            items[index] = {
                "index": index,
                "mongo_doc_id": str(doc_id) if doc_id else None,
                "business_key": key,
                "action": action,
                "error": error
            }

        for index, item in enumerate(items):
            if item is None:
                items[index] = {
                    "index": index,
                    "mongo_doc_id": None,
                    "business_key": None,
                    "action": "error",
                    "error": "未生成写入结果"
                }

        if overwrite:
            created = upserted
            updated = modified
            skipped = max(matched - modified, 0)
        else:
            created = upserted
            updated = 0
            skipped = matched

        return {
            "received": len(curves),
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "invalid": len(errors),
            "errors": errors,
            "items": items
        }

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    @staticmethod
    def get_by_id(
        doc_id: str,
        include_points: bool = True,
        max_points: Optional[int] = None
    ) -> Dict[str, Any]:
        document = CurveService.get_collection().find_one(
            {"_id": parse_object_id(doc_id)}
        )
        if document is None:
            raise not_found(
                "曲线文档不存在", details={"mongo_doc_id": doc_id}
            )

        return CurveService._serialize(
            document,
            include_points=include_points,
            max_points=max_points
        )

    @staticmethod
    def get_meta(doc_id: str) -> Dict[str, Any]:
        return CurveService.get_by_id(doc_id, include_points=False)

    @staticmethod
    def get_curve(
        cell_code: str,
        process_type: str,
        step_no: int,
        bind_id: Optional[int] = None,
        include_points: bool = False
    ) -> Optional[Dict[str, Any]]:
        """按业务键查询；未指定 bind_id 时返回最新一条。"""

        query: Dict[str, Any] = {
            "cell_code": cell_code,
            "process_type": process_type,
            "step_no": step_no
        }
        if bind_id is not None:
            query["bind_id"] = bind_id

        document = CurveService.get_collection().find_one(
            query,
            sort=[("created_at", DESCENDING)]
        )
        if document is None:
            return None

        return CurveService._serialize(
            document, include_points=include_points
        )

    @staticmethod
    def list_curves(
        cell_code: Optional[str] = None,
        batch_no: Optional[str] = None,
        process_type: Optional[str] = None,
        step_no: Optional[int] = None,
        bind_id: Optional[int] = None,
        step_status: Optional[str] = None,
        include_archived: bool = False,
        page: int = 1,
        page_size: int = 20
    ) -> Dict[str, Any]:
        """分页查询曲线概要（不含 points）。"""

        if page < 1:
            raise bad_request("page 必须大于等于 1")
        if page_size < 1 or page_size > 200:
            raise bad_request("page_size 必须在 1 到 200 之间")

        query: Dict[str, Any] = {}
        if cell_code:
            query["cell_code"] = cell_code
        if batch_no:
            query["batch_no"] = batch_no
        if process_type:
            query["process_type"] = process_type
        if step_no is not None:
            query["step_no"] = step_no
        if bind_id is not None:
            query["bind_id"] = bind_id
        if step_status:
            query["step_status"] = step_status
        if not include_archived:
            query["is_archived"] = {"$ne": True}

        collection = CurveService.get_collection()
        total = collection.count_documents(query)
        cursor = (
            collection.find(query, CurveService.SUMMARY_PROJECTION)
            .sort([("created_at", DESCENDING), ("_id", DESCENDING)])
            .skip((page - 1) * page_size)
            .limit(page_size)
        )

        items = [CurveService._serialize(document) for document in cursor]

        return paged(items, total, page, page_size)

    @staticmethod
    def list_cell_curves(
        cell_code: str,
        process_type: Optional[str] = None,
        include_archived: bool = False,
        include_analysis: bool = False
    ) -> Dict[str, Any]:
        """按电芯查询全部工步概要，供 C 的追溯页/曲线选择使用。"""

        query: Dict[str, Any] = {"cell_code": cell_code}
        if process_type:
            query["process_type"] = process_type
        if not include_archived:
            query["is_archived"] = {"$ne": True}

        collection = CurveService.get_collection()
        cursor = collection.find(
            query, CurveService.SUMMARY_PROJECTION
        ).sort([
            ("process_type", 1),
            ("step_no", 1),
            ("bind_id", 1)
        ])

        documents = list(cursor)
        items = [CurveService._serialize(document) for document in documents]

        if include_analysis and documents:
            analyses = CurveService._analyze_many({"_id": {"$in": [
                document["_id"] for document in documents
            ]}})
            for item in items:
                item["analysis"] = analyses.get(item["id"])

        return {
            "cell_code": cell_code,
            "total": len(items),
            "curves": items
        }

    # ------------------------------------------------------------------
    # 修改 / 归档 / 删除
    # ------------------------------------------------------------------
    @staticmethod
    def update_curve(doc_id: str, update_data: Dict[str, Any]) -> Dict[str, Any]:
        """修改工步状态或测试元数据；points 可按需替换。"""

        try:
            payload = CurveUpdate.model_validate(update_data)
        except ValidationError as exc:
            raise validation_failed(
                "更新数据校验失败：%s" % _format_validation_error(exc)
            )

        collection = CurveService.get_collection()
        object_id = parse_object_id(doc_id)
        current = collection.find_one(
            {"_id": object_id},
            {"step_status": 1, "point_count": 1}
        )
        if current is None:
            raise not_found(
                "曲线文档不存在", details={"mongo_doc_id": doc_id}
            )

        updates = {
            key: value
            for key, value in payload.model_dump(exclude_unset=True).items()
            if value is not None
        }

        if "points" in updates:
            points = updates["points"]
            updates["points"] = [
                point.model_dump() if hasattr(point, "model_dump") else point
                for point in points
            ]
            updates["point_count"] = len(updates["points"])
            updates["duration_s"] = round(
                float(updates["points"][-1]["elapsed_s"]
                      - updates["points"][0]["elapsed_s"]),
                3
            )
            target_status = updates.get(
                "step_status", current.get("step_status", "COMPLETED")
            )
            if len(updates["points"]) == 1 and target_status == "COMPLETED":
                raise validation_failed(
                    "只有 1 个采样点的曲线不能标记为 COMPLETED"
                )

        if not updates:
            raise validation_failed("没有提供允许更新的字段")

        updates["updated_at"] = CurveService._now()

        result = collection.update_one(
            {"_id": object_id},
            {"$set": updates}
        )

        return {
            "id": doc_id,
            "mongo_doc_id": doc_id,
            "matched_count": result.matched_count,
            "modified_count": result.modified_count,
            "message": "曲线更新成功"
        }

    @staticmethod
    def archive_curve(doc_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        """归档曲线（软删除）：数据保留，默认查询不再返回。"""

        collection = CurveService.get_collection()
        object_id = parse_object_id(doc_id)
        now = CurveService._now()

        result = collection.update_one(
            {"_id": object_id},
            {"$set": {
                "is_archived": True,
                "archived_at": now,
                "archive_reason": reason,
                "updated_at": now
            }}
        )
        if result.matched_count == 0:
            raise not_found(
                "曲线文档不存在", details={"mongo_doc_id": doc_id}
            )

        return {
            "id": doc_id,
            "mongo_doc_id": doc_id,
            "archived": True,
            "message": "曲线已归档"
        }

    @staticmethod
    def delete_curve(doc_id: str) -> Dict[str, Any]:
        """物理删除；调用方必须先完成引用检查。"""

        result: DeleteResult = CurveService.get_collection().delete_one(
            {"_id": parse_object_id(doc_id)}
        )
        if result.deleted_count == 0:
            raise not_found(
                "曲线文档不存在", details={"mongo_doc_id": doc_id}
            )

        return {
            "id": doc_id,
            "mongo_doc_id": doc_id,
            "deleted": True,
            "message": "曲线删除成功"
        }

    # ------------------------------------------------------------------
    # 分析（Aggregation Pipeline）
    # ------------------------------------------------------------------
    @staticmethod
    def _analysis_pipeline(match: Dict[str, Any]) -> List[Dict[str, Any]]:
        """极值、均值、梯形积分电量。

        电流符号约定：充电为正、放电为负。
        梯形积分：Ah = Σ (I_i + I_(i-1)) / 2 * Δt / 3600
        """

        has_prev = {
            "$ne": [{"$ifNull": ["$prev_elapsed", None]}, None]
        }
        term = {
            "$divide": [
                {
                    "$multiply": [
                        {"$add": [
                            "$points.current_a",
                            {"$ifNull": ["$prev_current", 0]}
                        ]},
                        {"$subtract": [
                            "$points.elapsed_s",
                            {"$ifNull": ["$prev_elapsed", "$points.elapsed_s"]}
                        ]}
                    ]
                },
                7200
            ]
        }
        segment_sum = {
            "$add": [
                "$points.current_a",
                {"$ifNull": ["$prev_current", 0]}
            ]
        }

        return [
            {"$match": match},
            {"$unwind": "$points"},
            {
                "$setWindowFields": {
                    "partitionBy": "$_id",
                    "sortBy": {"points.elapsed_s": 1},
                    "output": {
                        "prev_elapsed": {
                            "$shift": {"output": "$points.elapsed_s", "by": -1}
                        },
                        "prev_current": {
                            "$shift": {"output": "$points.current_a", "by": -1}
                        }
                    }
                }
            },
            {
                "$group": {
                    "_id": "$_id",
                    "point_count": {"$sum": 1},
                    "duration_start_s": {"$min": "$points.elapsed_s"},
                    "duration_end_s": {"$max": "$points.elapsed_s"},
                    "voltage_min_v": {"$min": "$points.voltage_v"},
                    "voltage_max_v": {"$max": "$points.voltage_v"},
                    "voltage_avg_v": {"$avg": "$points.voltage_v"},
                    "voltage_min_at_s": {
                        "$top": {
                            "sortBy": {
                                "points.voltage_v": 1,
                                "points.elapsed_s": 1
                            },
                            "output": "$points.elapsed_s"
                        }
                    },
                    "voltage_max_at_s": {
                        "$top": {
                            "sortBy": {
                                "points.voltage_v": -1,
                                "points.elapsed_s": 1
                            },
                            "output": "$points.elapsed_s"
                        }
                    },
                    "current_min_a": {"$min": "$points.current_a"},
                    "current_max_a": {"$max": "$points.current_a"},
                    "current_avg_a": {"$avg": "$points.current_a"},
                    "temperature_min_c": {"$min": "$points.temperature_c"},
                    "temperature_max_c": {"$max": "$points.temperature_c"},
                    "temperature_avg_c": {"$avg": "$points.temperature_c"},
                    "temperature_min_at_s": {
                        "$top": {
                            "sortBy": {
                                "points.temperature_c": 1,
                                "points.elapsed_s": 1
                            },
                            "output": "$points.elapsed_s"
                        }
                    },
                    "temperature_max_at_s": {
                        "$top": {
                            "sortBy": {
                                "points.temperature_c": -1,
                                "points.elapsed_s": 1
                            },
                            "output": "$points.elapsed_s"
                        }
                    },
                    "net_ah": {
                        "$sum": {"$cond": [has_prev, term, 0]}
                    },
                    "charge_ah": {
                        "$sum": {
                            "$cond": [
                                {"$and": [has_prev, {"$gt": [segment_sum, 0]}]},
                                term,
                                0
                            ]
                        }
                    },
                    "discharge_ah": {
                        "$sum": {
                            "$cond": [
                                {"$and": [has_prev, {"$lt": [segment_sum, 0]}]},
                                term,
                                0
                            ]
                        }
                    }
                }
            }
        ]

    @staticmethod
    def _round(value: Any, digits: int) -> Optional[float]:
        if value is None:
            return None
        return round(float(value), digits)

    @classmethod
    def _format_analysis(cls, raw: Dict[str, Any]) -> Dict[str, Any]:
        point_count = int(raw.get("point_count") or 0)
        start = raw.get("duration_start_s") or 0
        end = raw.get("duration_end_s") or 0
        duration = float(end - start)

        return {
            "point_count": point_count,
            "duration_s": cls._round(duration, 3),
            "sampling_interval_avg_ms": (
                cls._round(duration * 1000.0 / (point_count - 1), 1)
                if point_count > 1 else 0.0
            ),
            "voltage": {
                "min_v": cls._round(raw.get("voltage_min_v"), 4),
                "max_v": cls._round(raw.get("voltage_max_v"), 4),
                "avg_v": cls._round(raw.get("voltage_avg_v"), 4),
                "min_at_s": cls._round(raw.get("voltage_min_at_s"), 3),
                "max_at_s": cls._round(raw.get("voltage_max_at_s"), 3)
            },
            "current": {
                "min_a": cls._round(raw.get("current_min_a"), 3),
                "max_a": cls._round(raw.get("current_max_a"), 3),
                "avg_a": cls._round(raw.get("current_avg_a"), 3)
            },
            "temperature": {
                "min_c": cls._round(raw.get("temperature_min_c"), 2),
                "max_c": cls._round(raw.get("temperature_max_c"), 2),
                "avg_c": cls._round(raw.get("temperature_avg_c"), 2),
                "min_at_s": cls._round(raw.get("temperature_min_at_s"), 3),
                "max_at_s": cls._round(raw.get("temperature_max_at_s"), 3)
            },
            "integral": {
                "charge_ah": cls._round(raw.get("charge_ah"), 4),
                "discharge_ah": abs(
                    cls._round(raw.get("discharge_ah"), 4) or 0.0
                ),
                "net_ah": cls._round(raw.get("net_ah"), 4)
            }
        }

    @staticmethod
    def _analyze_many(match: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        collection = CurveService.get_collection()
        cursor = collection.aggregate(
            CurveService._analysis_pipeline(match),
            allowDiskUse=True
        )
        result: Dict[str, Dict[str, Any]] = {}
        for raw in cursor:
            result[str(raw["_id"])] = CurveService._format_analysis(raw)
        return result

    @staticmethod
    def analyze(doc_id: str) -> Dict[str, Any]:
        """对单个工步曲线执行聚合分析。"""

        meta = CurveService.get_by_id(doc_id, include_points=False)

        if not meta.get("point_count"):
            return {
                "id": doc_id,
                "mongo_doc_id": doc_id,
                "cell_code": meta.get("cell_code"),
                "batch_no": meta.get("batch_no"),
                "bind_id": meta.get("bind_id"),
                "process_type": meta.get("process_type"),
                "step_no": meta.get("step_no"),
                "analysis": {
                    "point_count": 0,
                    "duration_s": 0.0,
                    "sampling_interval_avg_ms": 0.0,
                    "voltage": {},
                    "current": {},
                    "temperature": {},
                    "integral": {
                        "charge_ah": 0.0,
                        "discharge_ah": 0.0,
                        "net_ah": 0.0
                    }
                }
            }

        analyses = CurveService._analyze_many({"_id": parse_object_id(doc_id)})
        analysis = analyses.get(doc_id)

        if analysis is None:
            raise not_found(
                "曲线采样点为空，无法分析", details={"mongo_doc_id": doc_id}
            )

        return {
            "id": doc_id,
            "mongo_doc_id": doc_id,
            "cell_code": meta.get("cell_code"),
            "batch_no": meta.get("batch_no"),
            "bind_id": meta.get("bind_id"),
            "process_type": meta.get("process_type"),
            "step_no": meta.get("step_no"),
            "step_name": meta.get("step_name"),
            "analysis": analysis
        }

    @staticmethod
    def stats_by_batch(
        batch_no: str,
        process_type: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """批次曲线统计（Aggregation 示例，供 Dashboard 使用）。"""

        match: Dict[str, Any] = {
            "batch_no": batch_no,
            "is_archived": {"$ne": True}
        }
        if process_type:
            match["process_type"] = process_type

        pipeline = [
            {"$match": match},
            {
                "$group": {
                    "_id": "$process_type",
                    "doc_count": {"$sum": 1},
                    "cell_count": {"$addToSet": "$cell_code"},
                    "total_points": {"$sum": "$point_count"},
                    "avg_points": {"$avg": "$point_count"},
                    "avg_duration_s": {"$avg": "$duration_s"},
                    "max_duration_s": {"$max": "$duration_s"}
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "process_type": "$_id",
                    "doc_count": 1,
                    "cell_count": {"$size": "$cell_count"},
                    "total_points": 1,
                    "avg_points": {"$round": ["$avg_points", 1]},
                    "avg_duration_s": {"$round": ["$avg_duration_s", 3]},
                    "max_duration_s": 1
                }
            },
            {"$sort": {"process_type": 1}}
        ]

        return list(
            CurveService.get_collection().aggregate(
                pipeline, allowDiskUse=True
            )
        )

    @staticmethod
    def exists(doc_id: str) -> bool:
        return CurveService.get_collection().count_documents(
            {"_id": parse_object_id(doc_id)}, limit=1
        ) > 0

    @staticmethod
    def list_identities(cell_code: str) -> List[Dict[str, Any]]:
        """列出某电芯的全部 MongoDB 文档标识，供双库一致性校验。"""

        cursor = CurveService.get_collection().find(
            {"cell_code": cell_code},
            {
                "_id": 1,
                "bind_id": 1,
                "process_type": 1,
                "step_no": 1,
                "is_archived": 1
            }
        )

        return [
            {
                "mongo_doc_id": str(document["_id"]),
                "bind_id": document.get("bind_id"),
                "process_type": document.get("process_type"),
                "step_no": document.get("step_no"),
                "is_archived": bool(document.get("is_archived", False))
            }
            for document in cursor
        ]
