"""统一响应信封与全局异常处理。

成功：
    {"code": 200, "msg": "success", "data": {...}}

分页：
    {"code": 200, "msg": "success",
     "data": {"total": N, "page": 1, "page_size": 20, "pages": 5, "items": []}}
"""

import logging
import math
from typing import Any, Dict, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import settings
from app.core.errors import AppError, ErrorCode

logger = logging.getLogger(__name__)


def success(data: Any = None, msg: str = "success", code: int = 200) -> Dict[str, Any]:
    return {
        "code": code,
        "msg": msg,
        "data": {} if data is None else data
    }


def paged(
    items: Any,
    total: int,
    page: int,
    page_size: int,
    extra: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """构造分页信封内容（调用方再套 success）。"""

    payload: Dict[str, Any] = {
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": int(math.ceil(total / page_size)) if page_size else 0,
        "items": items
    }
    if extra:
        payload.update(extra)
    return payload


def register_exception_handlers(app: FastAPI) -> None:
    """把各类异常统一转换为 {code, msg, data} 结构。"""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError):
        return JSONResponse(status_code=exc.http_status, content=exc.to_dict())

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request,
        exc: RequestValidationError
    ):
        details = []
        for item in exc.errors():
            details.append({
                "loc": [str(part) for part in item.get("loc", [])],
                "msg": item.get("msg", ""),
                "type": item.get("type", "")
            })
        return JSONResponse(
            status_code=422,
            content={
                "code": ErrorCode.VALIDATION_FAILED,
                "msg": "请求参数校验失败",
                "data": {},
                "details": details
            }
        )

    @app.exception_handler(PyMongoError)
    async def handle_pymongo_error(request: Request, exc: PyMongoError):
        logger.exception("MongoDB 操作失败: %s", exc)
        return JSONResponse(
            status_code=503,
            content={
                "code": ErrorCode.MONGODB_UNAVAILABLE,
                "msg": "MongoDB 暂时不可用，请稍后重试",
                "data": {}
            }
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(
        request: Request,
        exc: StarletteHTTPException
    ):
        code = ErrorCode.NOT_FOUND if exc.status_code == 404 else exc.status_code
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": code,
                "msg": str(exc.detail),
                "data": {}
            }
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception):
        logger.exception("未捕获异常: %s", exc)
        msg = "服务器内部错误"
        if settings.DEBUG:
            msg = "服务器内部错误: %s" % exc
        return JSONResponse(
            status_code=500,
            content={
                "code": ErrorCode.INTERNAL,
                "msg": msg,
                "data": {}
            }
        )
