"""基础主数据服务（Vastbase）：型号 / 分选规则 / 批次 / 机柜 / 通道。

设计约束（与 B 的服务层同构）：
- 路由层只做参数接收，业务与 SQL 全部在本层；
- 兼容云端 PG 9.2.4：不使用 ON CONFLICT / FILTER / LATERAL，
  唯一冲突用"先查后写"，并以 psycopg2 异常兜底；
- 删除前先查引用（学 curve_ref_service 的删除保护），被引用抛 4006；
- 所有 SQL 参数化，禁止拼接用户输入；列名仅来自代码内白名单。
"""

from typing import Any, Dict, Optional

from psycopg2 import errors as pg_errors

from app.core.errors import (
    bad_request,
    conflict,
    not_found,
    referenced
)
from app.core.responses import paged
from app.db.vastbase import vastbase

# 允许被 UPDATE 的列白名单（列名不来自用户输入）
_MODEL_FIELDS = (
    "model_name", "nominal_capacity", "nominal_voltage",
    "charge_cutoff_voltage", "discharge_cutoff_volt", "max_acir_threshold"
)
_RULE_FIELDS = (
    "min_capacity", "max_capacity", "max_acir",
    "max_k_value", "priority", "is_active"
)
_BATCH_FIELDS = ("planned_quantity", "batch_status", "planned_start_time")

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 200


def _clamp_page(page: int, page_size: int):
    page = max(1, page)
    page_size = min(max(1, page_size), MAX_PAGE_SIZE)
    return page, page_size


def _translate(exc: Exception) -> Exception:
    """把 psycopg2 异常翻译为业务错误（唯一/外键/检查约束/触发器）。"""

    if isinstance(exc, pg_errors.UniqueViolation):
        return conflict("唯一键冲突：%s" % str(exc).split("\n")[0][:200])
    if isinstance(exc, pg_errors.ForeignKeyViolation):
        return bad_request("外键校验失败，关联的主数据不存在：%s"
                           % str(exc).split("\n")[0][:200])
    if isinstance(exc, pg_errors.CheckViolation):
        return bad_request("字段取值违反业务约束：%s" % str(exc).split("\n")[0][:200])
    return bad_request("数据库拒绝该操作：%s" % str(exc).split("\n")[0][:200])


def _update_row(
    table: str,
    allowed_fields,
    data: Dict[str, Any],
    key_column: str,
    key_value: Any,
    not_found_msg: str,
    user_id: Optional[str] = None
) -> Dict[str, Any]:
    """白名单构造 UPDATE ... RETURNING *；没有任何可更新字段时报 400。
    经 vastbase.transaction(user_id) 执行，写入 app.user_id 供审计触发器记录。"""

    sets, params = [], []
    for column in allowed_fields:
        if column in data and data[column] is not None:
            sets.append("%s = %%s" % column)
            params.append(data[column])
    if not sets:
        raise bad_request("请求体中没有可更新字段")

    params.append(key_value)
    sql = "UPDATE %s SET %s WHERE %s = %%s RETURNING *" % (
        table, ", ".join(sets), key_column
    )
    with vastbase.transaction(user_id=user_id) as cursor:
        cursor.execute(sql, params)
        row = cursor.fetchone()
    if row is None:
        raise not_found(not_found_msg)
    return row


class BaseDataService:

    # ------------------------------------------------------------------
    # 电芯型号
    # ------------------------------------------------------------------
    @staticmethod
    def list_models(page: int, page_size: int):
        page, page_size = _clamp_page(page, page_size)
        total = vastbase.query_one("SELECT COUNT(*) AS c FROM base_cell_model")["c"]
        items = vastbase.query_all(
            "SELECT * FROM base_cell_model ORDER BY model_id LIMIT %s OFFSET %s",
            (page_size, (page - 1) * page_size)
        )
        return paged(items, total, page, page_size)

    @staticmethod
    def get_model(model_id: str):
        row = vastbase.query_one(
            "SELECT * FROM base_cell_model WHERE model_id = %s", (model_id,)
        )
        if row is None:
            raise not_found("型号不存在：%s" % model_id)
        return row

    @staticmethod
    def create_model(data: Dict[str, Any], user_id: Optional[str] = None):
        if vastbase.query_one(
            "SELECT 1 FROM base_cell_model WHERE model_id = %s",
            (data["model_id"],)
        ):
            raise conflict("型号已存在：%s" % data["model_id"])
        try:
            with vastbase.transaction(user_id=user_id) as cursor:
                cursor.execute(
                """INSERT INTO base_cell_model
                   (model_id, model_name, nominal_capacity, nominal_voltage,
                    charge_cutoff_voltage, discharge_cutoff_volt, max_acir_threshold)
                   VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (data["model_id"], data["model_name"], data["nominal_capacity"],
                 data["nominal_voltage"], data["charge_cutoff_voltage"],
                 data["discharge_cutoff_volt"], data["max_acir_threshold"]))
                return cursor.fetchone()
        except pg_errors.Error as exc:
            raise _translate(exc)

    @staticmethod
    def update_model(model_id: str, data: Dict[str, Any], user_id: Optional[str] = None):
        return _update_row(
            "base_cell_model", _MODEL_FIELDS, data,
            "model_id", model_id, "型号不存在：%s" % model_id, user_id
        )

    @staticmethod
    def delete_model(model_id: str, user_id: Optional[str] = None):
        BaseDataService.get_model(model_id)
        used_by_rule = vastbase.query_one(
            "SELECT COUNT(*) AS c FROM qms_sorting_rule WHERE model_id = %s",
            (model_id,)
        )["c"]
        used_by_batch = vastbase.query_one(
            "SELECT COUNT(*) AS c FROM mes_production_batch WHERE model_id = %s",
            (model_id,)
        )["c"]
        if used_by_rule or used_by_batch:
            raise referenced(
                "型号被引用，禁止删除（规则 %s 条、批次 %s 条）"
                % (used_by_rule, used_by_batch)
            )
        with vastbase.transaction(user_id=user_id) as cursor:
            cursor.execute(
                "DELETE FROM base_cell_model WHERE model_id = %s", (model_id,))
        return {"model_id": model_id, "deleted": True}

    # ------------------------------------------------------------------
    # 分选规则
    # ------------------------------------------------------------------
    @staticmethod
    def list_rules(page: int, page_size: int, model_id: Optional[str] = None):
        page, page_size = _clamp_page(page, page_size)
        where, params = "", []
        if model_id:
            where = " WHERE model_id = %s"
            params.append(model_id)
        total = vastbase.query_one(
            "SELECT COUNT(*) AS c FROM qms_sorting_rule%s" % where, params
        )["c"]
        items = vastbase.query_all(
            "SELECT * FROM qms_sorting_rule%s ORDER BY model_id, priority%s"
            % (where, " LIMIT %s OFFSET %s"),
            params + [page_size, (page - 1) * page_size]
        )
        return paged(items, total, page, page_size)

    @staticmethod
    def get_rule(rule_id: str):
        row = vastbase.query_one(
            "SELECT * FROM qms_sorting_rule WHERE rule_id = %s", (rule_id,)
        )
        if row is None:
            raise not_found("分选规则不存在：%s" % rule_id)
        return row

    @staticmethod
    def create_rule(data: Dict[str, Any], user_id: Optional[str] = None):
        BaseDataService.get_model(data["model_id"])  # 404 型号不存在
        if vastbase.query_one(
            "SELECT 1 FROM qms_sorting_rule WHERE rule_id = %s", (data["rule_id"],)
        ):
            raise conflict("规则 ID 已存在：%s" % data["rule_id"])
        if vastbase.query_one(
            "SELECT 1 FROM qms_sorting_rule WHERE model_id = %s AND grade_name = %s",
            (data["model_id"], data["grade_name"])
        ):
            raise conflict("该型号已存在档位 %s 的规则（每型号每档位唯一）"
                           % data["grade_name"])
        cols = ["rule_id", "model_id", "grade_name", "min_capacity",
                "max_capacity", "max_acir", "max_k_value", "priority", "is_active"]
        vals = [data["rule_id"], data["model_id"], data["grade_name"],
                data["min_capacity"], data["max_capacity"], data["max_acir"],
                data["max_k_value"], data.get("priority", 100),
                data.get("is_active", True)]
        if data.get("effective_from"):
            cols += ["effective_from", "effective_to"]
            vals += [data["effective_from"], data.get("effective_to")]
        elif data.get("effective_to"):
            cols += ["effective_to"]
            vals += [data["effective_to"]]
        placeholders = ", ".join(["%s"] * len(cols))
        try:
            with vastbase.transaction(user_id=user_id) as cursor:
                cursor.execute(
                    "INSERT INTO qms_sorting_rule (%s) VALUES (%s) RETURNING *"
                    % (", ".join(cols), placeholders),
                    vals
                )
                return cursor.fetchone()
        except pg_errors.Error as exc:
            raise _translate(exc)

    @staticmethod
    def update_rule(rule_id: str, data: Dict[str, Any], user_id: Optional[str] = None):
        return _update_row(
            "qms_sorting_rule", _RULE_FIELDS, data,
            "rule_id", rule_id, "分选规则不存在：%s" % rule_id, user_id
        )

    @staticmethod
    def delete_rule(rule_id: str, user_id: Optional[str] = None):
        BaseDataService.get_rule(rule_id)
        used = vastbase.query_one(
            "SELECT COUNT(*) AS c FROM qms_inspection_result WHERE rule_id = %s",
            (rule_id,)
        )["c"]
        if used:
            raise referenced("规则已被 %s 条检测记录引用，禁止删除（可改为停用）" % used)
        with vastbase.transaction(user_id=user_id) as cursor:
            cursor.execute(
                "DELETE FROM qms_sorting_rule WHERE rule_id = %s", (rule_id,))
        return {"rule_id": rule_id, "deleted": True}

    # ------------------------------------------------------------------
    # 生产批次
    # ------------------------------------------------------------------
    @staticmethod
    def list_batches(page: int, page_size: int):
        page, page_size = _clamp_page(page, page_size)
        total = vastbase.query_one(
            "SELECT COUNT(*) AS c FROM mes_production_batch")["c"]
        items = vastbase.query_all(
            "SELECT * FROM mes_production_batch ORDER BY batch_no LIMIT %s OFFSET %s",
            (page_size, (page - 1) * page_size)
        )
        return paged(items, total, page, page_size)

    @staticmethod
    def get_batch(batch_no: str):
        row = vastbase.query_one(
            "SELECT * FROM mes_production_batch WHERE batch_no = %s", (batch_no,)
        )
        if row is None:
            raise not_found("批次不存在：%s" % batch_no)
        return row

    @staticmethod
    def create_batch(data: Dict[str, Any], user_id: Optional[str] = None):
        BaseDataService.get_model(data["model_id"])  # 404 型号不存在
        if vastbase.query_one(
            "SELECT 1 FROM mes_production_batch WHERE batch_no = %s",
            (data["batch_no"],)
        ):
            raise conflict("批次已存在：%s" % data["batch_no"])
        try:
            with vastbase.transaction(user_id=user_id) as cursor:
                cursor.execute(
                """INSERT INTO mes_production_batch
                   (batch_no, model_id, planned_quantity, planned_start_time)
                   VALUES (%s,%s,%s,%s) RETURNING *""",
                (data["batch_no"], data["model_id"],
                 data["planned_quantity"], data.get("planned_start_time")))
                return cursor.fetchone()
        except pg_errors.Error as exc:
            raise _translate(exc)

    @staticmethod
    def update_batch(batch_no: str, data: Dict[str, Any], user_id: Optional[str] = None):
        return _update_row(
            "mes_production_batch", _BATCH_FIELDS, data,
            "batch_no", batch_no, "批次不存在：%s" % batch_no, user_id
        )

    @staticmethod
    def delete_batch(batch_no: str, user_id: Optional[str] = None):
        BaseDataService.get_batch(batch_no)
        used = vastbase.query_one(
            "SELECT COUNT(*) AS c FROM mes_production_order WHERE batch_no = %s",
            (batch_no,)
        )["c"]
        if used:
            raise referenced("批次下仍有 %s 张工单，禁止删除" % used)
        with vastbase.transaction(user_id=user_id) as cursor:
            cursor.execute(
                "DELETE FROM mes_production_batch WHERE batch_no = %s", (batch_no,))
        return {"batch_no": batch_no, "deleted": True}

    # ------------------------------------------------------------------
    # 机柜与通道（只读）
    # ------------------------------------------------------------------
    @staticmethod
    def list_cabinets(page: int, page_size: int):
        page, page_size = _clamp_page(page, page_size)
        total = vastbase.query_one(
            "SELECT COUNT(*) AS c FROM equ_formation_cabinet")["c"]
        items = vastbase.query_all(
            "SELECT * FROM equ_formation_cabinet ORDER BY cabinet_id LIMIT %s OFFSET %s",
            (page_size, (page - 1) * page_size)
        )
        return paged(items, total, page, page_size)

    @staticmethod
    def list_channels(cabinet_id: Optional[str], page: int, page_size: int):
        page, page_size = _clamp_page(page, page_size)
        if cabinet_id:
            total = vastbase.query_one(
                "SELECT COUNT(*) AS c FROM equ_cabinet_channel WHERE cabinet_id = %s",
                (cabinet_id,)
            )["c"]
            items = vastbase.query_all(
                "SELECT * FROM equ_cabinet_channel WHERE cabinet_id = %s "
                "ORDER BY channel_index LIMIT %s OFFSET %s",
                (cabinet_id, page_size, (page - 1) * page_size)
            )
        else:
            total = vastbase.query_one(
                "SELECT COUNT(*) AS c FROM equ_cabinet_channel")["c"]
            items = vastbase.query_all(
                "SELECT * FROM equ_cabinet_channel ORDER BY cabinet_id, channel_index "
                "LIMIT %s OFFSET %s",
                (page_size, (page - 1) * page_size)
            )
        return paged(items, total, page, page_size)
