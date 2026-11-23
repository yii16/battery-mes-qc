"""生产流程与质检服务（Vastbase）：工单状态机 / 上架绑定 / 复测事务 / 分选 / 追溯。

生命周期联动（数据库触发器 trg_guard_cell_step 强制逐级 +1，本服务只发起合法流转）：
    INIT --化成上架--> FORMATION --化成下机--> AGING --分容上架--> GRADING
         --检测录入--> INSPECTED --fn_apply_sorting--> SORTED

其余约束：
- 工单状态机 CREATED→RELEASED→PROD→DONE 由 trg_guard_order_status 守护，
  非法流转的 RAISE EXCEPTION 在此翻译为 400 业务错误；
- 上架的部分唯一索引（每电芯每工序 / 每通道仅一条进行中）冲突翻译为 4009；
- 复测 = 同一 cell_code 再次录入：旧最终记录置 is_final=FALSE，
  新记录取 max(inspection_no)+1，随后按批次重跑 fn_apply_sorting；
- X-User-Id 经 user_id 参数写入 app.user_id，供审计触发器记录操作人。
"""

from typing import Any, Dict, Optional

from psycopg2 import errors as pg_errors

from app.core.errors import (
    bad_request,
    conflict,
    not_found,
    validation_failed
)
from app.core.responses import paged
from app.db.vastbase import vastbase

MAX_PAGE_SIZE = 200

# 各工序上架要求的电芯当前状态（必须严格逐级）
_BIND_ENTRY_STEP = {"FORMATION": "INIT", "GRADING": "AGING"}
_BIND_TARGET_STEP = {"FORMATION": "FORMATION", "GRADING": "GRADING"}


def _translate(exc: Exception, default_msg: str) -> Exception:
    if isinstance(exc, pg_errors.UniqueViolation):
        return conflict("唯一键冲突（进行中的绑定重复？）：%s"
                        % str(exc).split("\n")[0][:200])
    if isinstance(exc, pg_errors.ForeignKeyViolation):
        return bad_request("外键校验失败：%s" % str(exc).split("\n")[0][:200])
    if isinstance(exc, pg_errors.CheckViolation):
        return bad_request("字段取值违反业务约束：%s" % str(exc).split("\n")[0][:200])
    # 触发器 RAISE EXCEPTION 在不同驱动版本映射为 RaiseException/InternalError，
    # 统一按"数据库拒绝操作"处理并透传触发器消息。
    return bad_request("%s：%s" % (default_msg, str(exc).split("\n")[0][:200]))


class ProductionService:

    # ------------------------------------------------------------------
    # 工单
    # ------------------------------------------------------------------
    @staticmethod
    def create_order(data: Dict[str, Any], user_id: Optional[str] = None):
        batch = vastbase.query_one(
            "SELECT batch_no, model_id FROM mes_production_batch WHERE batch_no = %s",
            (data["batch_no"],)
        )
        if batch is None:
            raise not_found("批次不存在：%s" % data["batch_no"])
        if batch["model_id"] != data["model_id"]:
            raise bad_request(
                "型号与批次不一致：批次 %s 的型号为 %s"
                % (data["batch_no"], batch["model_id"])
            )

        order_id = "ORDER-" + data["order_no"]
        if vastbase.query_one(
            "SELECT 1 FROM mes_production_order WHERE order_no = %s "
            "OR order_id = %s",
            (data["order_no"], order_id)
        ):
            raise conflict("工单号已存在：%s" % data["order_no"])
        try:
            with vastbase.transaction(user_id=user_id) as cursor:
                cursor.execute(
                    """INSERT INTO mes_production_order
                       (order_id, order_no, batch_no, model_id, target_quantity)
                       VALUES (%s,%s,%s,%s,%s) RETURNING *""",
                    (order_id, data["order_no"], data["batch_no"],
                     data["model_id"], data["target_quantity"])
                )
                return cursor.fetchone()
        except pg_errors.Error as exc:
            raise _translate(exc, "工单创建失败")

    @staticmethod
    def _get_order(order_id: str):
        row = vastbase.query_one(
            "SELECT * FROM mes_production_order WHERE order_id = %s", (order_id,)
        )
        if row is None:
            raise not_found("工单不存在：%s" % order_id)
        return row

    @staticmethod
    def _transition(order_id: str, from_status: str, to_status: str,
                    user_id: Optional[str]):
        ProductionService._get_order(order_id)
        try:
            with vastbase.transaction(user_id=user_id) as cursor:
                cursor.execute(
                    "UPDATE mes_production_order SET order_status = %s "
                    "WHERE order_id = %s AND order_status = %s",
                    (to_status, order_id, from_status)
                )
                if cursor.rowcount == 0:
                    raise bad_request(
                        "工单 %s 当前状态不允许流转到 %s（要求处于 %s）"
                        % (order_id, to_status, from_status)
                    )
                cursor.execute(
                    "SELECT * FROM mes_production_order WHERE order_id = %s",
                    (order_id,)
                )
                return cursor.fetchone()
        except pg_errors.Error as exc:
            # 非法流转被 trg_guard_order_status 拒绝（含 DONE 前未开工等场景）
            raise _translate(exc, "工单状态流转被拒绝")

    @staticmethod
    def release_order(order_id: str, user_id: Optional[str] = None):
        return ProductionService._transition(
            order_id, "CREATED", "RELEASED", user_id
        )

    @staticmethod
    def start_order(order_id: str, user_id: Optional[str] = None):
        return ProductionService._transition(
            order_id, "RELEASED", "PROD", user_id
        )

    @staticmethod
    def finish_order(order_id: str, user_id: Optional[str] = None):
        return ProductionService._transition(
            order_id, "PROD", "DONE", user_id
        )

    # ------------------------------------------------------------------
    # 上架绑定
    # ------------------------------------------------------------------
    @staticmethod
    def create_bind(data: Dict[str, Any], user_id: Optional[str] = None):
        cell = vastbase.query_one(
            "SELECT cell_code, current_step FROM mes_cell_instance "
            "WHERE cell_code = %s",
            (data["cell_code"],)
        )
        if cell is None:
            raise not_found("电芯不存在：%s" % data["cell_code"])

        # 先查"进行中"占用（部分唯一索引的业务化前置提示，优先于状态校验）
        if vastbase.query_one(
            "SELECT 1 FROM mes_channel_bind_log "
            "WHERE cell_code = %s AND process_type = %s AND end_time IS NULL",
            (data["cell_code"], data["process_type"])
        ):
            raise conflict("电芯 %s 已有进行中的 %s 绑定"
                           % (data["cell_code"], data["process_type"]))
        if vastbase.query_one(
            "SELECT 1 FROM mes_channel_bind_log "
            "WHERE channel_id = %s AND end_time IS NULL",
            (data["channel_id"],)
        ):
            raise conflict("通道 %s 已有进行中的绑定，不可重复占用" % data["channel_id"])

        channel = vastbase.query_one(
            "SELECT channel_id, channel_status FROM equ_cabinet_channel "
            "WHERE channel_id = %s",
            (data["channel_id"],)
        )
        if channel is None:
            raise not_found("通道不存在：channel_id=%s" % data["channel_id"])
        if channel["channel_status"] != "NORMAL":
            raise bad_request(
                "通道当前状态为 %s，不可上架" % channel["channel_status"]
            )

        entry = _BIND_ENTRY_STEP[data["process_type"]]
        if cell["current_step"] != entry:
            raise validation_failed(
                "电芯 %s 当前状态为 %s，%s 上架要求 %s"
                % (cell["cell_code"], cell["current_step"],
                   data["process_type"], entry)
            )

        try:
            with vastbase.transaction(user_id=user_id) as cursor:
                cursor.execute(
                    """INSERT INTO mes_channel_bind_log
                       (cell_code, channel_id, process_type)
                       VALUES (%s,%s,%s) RETURNING bind_id, start_time""",
                    (data["cell_code"], data["channel_id"],
                     data["process_type"])
                )
                bind = cursor.fetchone()
                cursor.execute(
                    "UPDATE mes_cell_instance SET current_step = %s "
                    "WHERE cell_code = %s AND current_step = %s",
                    (_BIND_TARGET_STEP[data["process_type"]],
                     data["cell_code"], entry)
                )
        except pg_errors.Error as exc:
            raise _translate(exc, "上架失败")

        return {
            "bind_id": bind["bind_id"],
            "cell_code": data["cell_code"],
            "channel_id": data["channel_id"],
            "process_type": data["process_type"],
            "cell_step": _BIND_TARGET_STEP[data["process_type"]],
            "start_time": bind["start_time"]
        }

    @staticmethod
    def complete_bind(bind_id: int, user_id: Optional[str] = None):
        bind = vastbase.query_one(
            "SELECT bind_id, cell_code, process_type, end_time "
            "FROM mes_channel_bind_log WHERE bind_id = %s",
            (bind_id,)
        )
        if bind is None:
            raise not_found("绑定记录不存在：bind_id=%s" % bind_id)
        if bind["end_time"] is not None:
            raise bad_request("该绑定已结束（end_time 非空）")

        try:
            with vastbase.transaction(user_id=user_id) as cursor:
                cursor.execute(
                    "UPDATE mes_channel_bind_log SET end_time = CURRENT_TIMESTAMP "
                    "WHERE bind_id = %s AND end_time IS NULL",
                    (bind_id,)
                )
                # 化成下机 -> 进入老化；分容下机不推进（检测录入时推进）
                if bind["process_type"] == "FORMATION":
                    cursor.execute(
                        "UPDATE mes_cell_instance SET current_step = 'AGING' "
                        "WHERE cell_code = %s AND current_step = 'FORMATION'",
                        (bind["cell_code"],)
                    )
        except pg_errors.Error as exc:
            raise _translate(exc, "下机失败")

        row = vastbase.query_one(
            "SELECT bind_id, cell_code, process_type, start_time, end_time "
            "FROM mes_channel_bind_log WHERE bind_id = %s",
            (bind_id,)
        )
        return dict(row)

    # ------------------------------------------------------------------
    # 检测录入（支持复测）
    # ------------------------------------------------------------------
    @staticmethod
    def add_inspection(data: Dict[str, Any], user_id: Optional[str] = None):
        cell = vastbase.query_one(
            "SELECT cell_code, batch_no, current_step FROM mes_cell_instance "
            "WHERE cell_code = %s",
            (data["cell_code"],)
        )
        if cell is None:
            raise not_found("电芯不存在：%s" % data["cell_code"])
        # 最终检测录入要求电芯已完成分容上架；INIT~AGING 的中间态会令
        # fn_apply_sorting 的整批推进撞上逐级状态机触发器，必须前置拦截
        if cell["current_step"] not in ("GRADING", "INSPECTED", "SORTED"):
            raise bad_request(
                "电芯 %s 当前状态为 %s，需完成分容上架（GRADING）后才能录入最终检测"
                % (data["cell_code"], cell["current_step"])
            )

        try:
            with vastbase.transaction(user_id=user_id) as cursor:
                cursor.execute(
                    "UPDATE qms_inspection_result SET is_final = FALSE "
                    "WHERE cell_code = %s AND is_final = TRUE",
                    (data["cell_code"],)
                )
                cursor.execute(
                    "SELECT COALESCE(MAX(inspection_no), 0) + 1 AS next_no "
                    "FROM qms_inspection_result WHERE cell_code = %s",
                    (data["cell_code"],)
                )
                next_no = cursor.fetchone()["next_no"]

                cursor.execute(
                    """INSERT INTO qms_inspection_result
                       (cell_code, inspection_no, actual_capacity, ocv1_voltage,
                        ocv2_voltage, acir_value, calculated_k_val,
                        allocated_grade, is_qualified, disposal_action,
                        is_final, inspected_by)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,'PENDING',FALSE,'RETEST',
                               TRUE,%s)""",
                    (data["cell_code"], next_no, data["actual_capacity"],
                     data["ocv1_voltage"], data["ocv2_voltage"],
                     data["acir_value"], data["calculated_k_val"], user_id)
                )
                # 全新走 API 流程的电芯：GRADING -> INSPECTED；
                # 存量已 SORTED 电芯的复测不推进状态（触发器禁止逆向）
                cursor.execute(
                    "UPDATE mes_cell_instance SET current_step = 'INSPECTED' "
                    "WHERE cell_code = %s AND current_step = 'GRADING'",
                    (data["cell_code"],)
                )
                cursor.execute(
                    "SELECT fn_apply_sorting(%s) AS resorted",
                    (cell["batch_no"],)
                )
                resorted = cursor.fetchone()["resorted"]
        except pg_errors.Error as exc:
            raise _translate(exc, "检测录入失败")

        final = vastbase.query_one(
            """SELECT inspection_no, allocated_grade, is_qualified,
                      disposal_action, rule_id
               FROM qms_inspection_result
               WHERE cell_code = %s AND inspection_no = %s""",
            (data["cell_code"], next_no)
        )
        return {
            "cell_code": data["cell_code"],
            "inspection_no": next_no,
            "batch_no": cell["batch_no"],
            "resorted_rows": resorted,
            "result": final
        }

    # ------------------------------------------------------------------
    # 手动触发全量分选
    # ------------------------------------------------------------------
    @staticmethod
    def run_sorting(batch_no: str, user_id: Optional[str] = None):
        if vastbase.query_one(
            "SELECT 1 FROM mes_production_batch WHERE batch_no = %s",
            (batch_no,)
        ) is None:
            raise not_found("批次不存在：%s" % batch_no)
        try:
            with vastbase.transaction(user_id=user_id) as cursor:
                cursor.execute(
                    "SELECT fn_apply_sorting(%s) AS resorted", (batch_no,)
                )
                resorted = cursor.fetchone()["resorted"]
        except pg_errors.Error as exc:
            raise _translate(exc, "分选执行失败")

        grades = vastbase.query_all(
            """SELECT i.allocated_grade AS grade, COUNT(*) AS cnt,
                      ROUND(100.0*COUNT(*)/SUM(COUNT(*)) OVER (), 2) AS pct
               FROM qms_inspection_result i
               JOIN mes_cell_instance c ON c.cell_code = i.cell_code
               WHERE c.batch_no = %s AND i.is_final = TRUE
               GROUP BY i.allocated_grade
               ORDER BY i.allocated_grade""",
            (batch_no,)
        )
        return {"batch_no": batch_no, "resorted_rows": resorted,
                "grades": grades}

    # ------------------------------------------------------------------
    # 电芯列表与追溯
    # ------------------------------------------------------------------
    @staticmethod
    def list_cells(page: int, page_size: int, batch_no: Optional[str] = None,
                   current_step: Optional[str] = None,
                   allocated_grade: Optional[str] = None):
        if not (batch_no or current_step or allocated_grade):
            raise bad_request(
                "10 万行大表必须带筛选条件：batch_no / current_step / allocated_grade "
                "至少提供一个"
            )
        where, params = [], []
        if batch_no:
            where.append("c.batch_no = %s")
            params.append(batch_no)
        if current_step:
            where.append("c.current_step = %s")
            params.append(current_step)
        if allocated_grade:
            where.append("i.allocated_grade = %s")
            params.append(allocated_grade)
        where_sql = " WHERE " + " AND ".join(where)

        page = max(1, page)
        page_size = min(max(1, page_size), MAX_PAGE_SIZE)

        base_sql = ("FROM mes_cell_instance c "
                    "LEFT JOIN qms_inspection_result i "
                    "ON i.cell_code = c.cell_code AND i.is_final = TRUE")
        total = vastbase.query_one(
            "SELECT COUNT(*) AS c " + base_sql + where_sql, params
        )["c"]
        items = vastbase.query_all(
            "SELECT c.cell_code, c.batch_no, c.current_step, c.created_at, "
            "i.allocated_grade, i.is_qualified, i.disposal_action " + base_sql
            + where_sql + " ORDER BY c.cell_code LIMIT %s OFFSET %s",
            params + [page_size, (page - 1) * page_size]
        )
        return paged(items, total, page, page_size)

    @staticmethod
    def list_inspections(
        page: int,
        page_size: int,
        batch_no: Optional[str] = None,
        cell_code: Optional[str] = None,
        allocated_grade: Optional[str] = None,
        is_final: Optional[bool] = None
    ):
        """分选/检测明细分页查询（qms_inspection_result + 电芯/工单）。"""

        page = max(1, page)
        page_size = min(max(1, page_size), MAX_PAGE_SIZE)

        where = []
        params = []
        if batch_no:
            where.append("c.batch_no = %s")
            params.append(batch_no)
        if cell_code:
            where.append("i.cell_code = %s")
            params.append(cell_code)
        if allocated_grade:
            where.append("i.allocated_grade = %s")
            params.append(allocated_grade)
        if is_final is not None:
            where.append("i.is_final = %s")
            params.append(is_final)

        where_sql = (" WHERE " + " AND ".join(where)) if where else ""

        base_sql = (
            "FROM qms_inspection_result i "
            "JOIN mes_cell_instance c ON c.cell_code = i.cell_code "
            "LEFT JOIN mes_production_order o ON o.order_id = c.order_id"
        )

        total = vastbase.query_one(
            "SELECT COUNT(*) AS c " + base_sql + where_sql, params
        )["c"]

        items = vastbase.query_all(
            """SELECT i.result_id, i.cell_code, c.batch_no, o.order_no,
                      o.model_id, i.inspection_no, i.actual_capacity,
                      i.ocv1_voltage, i.ocv2_voltage, i.acir_value,
                      i.calculated_k_val, i.allocated_grade, i.is_qualified,
                      i.disposal_action, i.is_final, i.rule_id,
                      i.inspected_by, i.inspected_time
               """
            + base_sql + where_sql
            + " ORDER BY i.inspected_time DESC, i.result_id DESC "
              "LIMIT %s OFFSET %s",
            params + [page_size, (page - 1) * page_size]
        )

        return paged(items, total, page, page_size)

    @staticmethod
    def list_orders(
        page: int,
        page_size: int,
        batch_no: Optional[str] = None,
        order_status: Optional[str] = None
    ):
        """工单分页查询。

        数据库没有 completed_quantity 原字段：
        - cell_count：该工单已建电芯数；
        - completed_quantity：current_step='SORTED' 的电芯数；
        - target_quantity 为原表计划数量。
        """

        page = max(1, page)
        page_size = min(max(1, page_size), MAX_PAGE_SIZE)

        where = []
        params = []
        if batch_no:
            where.append("o.batch_no = %s")
            params.append(batch_no)
        if order_status:
            where.append("o.order_status = %s")
            params.append(order_status)

        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        base_sql = (
            "FROM mes_production_order o "
            "LEFT JOIN mes_cell_instance c ON c.order_id = o.order_id"
        )

        total = vastbase.query_one(
            "SELECT COUNT(*) AS c FROM mes_production_order o" + where_sql,
            params
        )["c"]

        items = vastbase.query_all(
            """SELECT o.order_id, o.order_no, o.batch_no, o.model_id,
                      o.target_quantity, o.order_status, o.start_time,
                      o.finish_time, o.created_at,
                      COUNT(c.cell_code) AS cell_count,
                      COALESCE(SUM(CASE WHEN c.current_step='SORTED'
                                        THEN 1 ELSE 0 END),0)
                        AS completed_quantity
               """
               + base_sql + where_sql
               + """ GROUP BY o.order_id, o.order_no, o.batch_no, o.model_id,
                         o.target_quantity, o.order_status, o.start_time,
                         o.finish_time, o.created_at
                  ORDER BY o.order_no ASC, o.order_id ASC
                  LIMIT %s OFFSET %s""",
            params + [page_size, (page - 1) * page_size]
        )

        return paged(items, total, page, page_size)

    @staticmethod
    def cell_trace(cell_code: str):
        base = vastbase.query_one(
            "SELECT * FROM v_cell_trace WHERE cell_code = %s", (cell_code,)
        )
        if base is None:
            raise not_found("电芯不存在：%s" % cell_code)

        inspections = vastbase.query_all(
            """SELECT inspection_no, actual_capacity, ocv1_voltage, ocv2_voltage,
                      acir_value, calculated_k_val, allocated_grade, is_qualified,
                      disposal_action, rule_id, is_final, inspected_by, inspected_time
               FROM qms_inspection_result WHERE cell_code = %s
               ORDER BY inspection_no""",
            (cell_code,)
        )
        bind_rows = vastbase.query_all(
            """SELECT b.bind_id, b.process_type, b.start_time, b.end_time,
                      ch.channel_index, cab.cabinet_code,
                      r.step_no, r.step_name, r.mongo_doc_id, r.curve_status
               FROM mes_channel_bind_log b
               LEFT JOIN equ_cabinet_channel ch ON ch.channel_id = b.channel_id
               LEFT JOIN equ_formation_cabinet cab
                      ON cab.cabinet_id = ch.cabinet_id
               LEFT JOIN mes_process_curve_ref r ON r.bind_id = b.bind_id
               WHERE b.cell_code = %s
               ORDER BY b.start_time, r.step_no""",
            (cell_code,)
        )

        binds: Dict[int, Dict[str, Any]] = {}
        for row in bind_rows:
            entry = binds.setdefault(row["bind_id"], {
                "bind_id": row["bind_id"],
                "process_type": row["process_type"],
                "start_time": row["start_time"],
                "end_time": row["end_time"],
                "channel_index": row["channel_index"],
                "cabinet_code": row["cabinet_code"],
                "curve_refs": []
            })
            if row["mongo_doc_id"] is not None:
                entry["curve_refs"].append({
                    "step_no": row["step_no"],
                    "step_name": row["step_name"],
                    "mongo_doc_id": row["mongo_doc_id"],
                    "curve_status": row["curve_status"]
                })

        return {
            "cell": base,
            "inspections": inspections,
            "binds": list(binds.values())
        }

    # ------------------------------------------------------------------
    # 批次质量
    # ------------------------------------------------------------------
    @staticmethod
    def batch_quality(batch_no: str):
        rows = vastbase.query_all(
            "SELECT * FROM v_batch_grade_summary WHERE batch_no = %s",
            (batch_no,)
        )
        if not rows:
            raise not_found("批次不存在或尚无最终检测数据：%s" % batch_no)
        return rows[0]
