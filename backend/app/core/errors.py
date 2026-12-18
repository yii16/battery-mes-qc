"""统一错误码与业务异常。

约定：
- 成功响应 code 固定为 200；
- 4xxx 为客户端/业务错误，5xxx 为依赖不可用或内部错误；
- HTTP 状态码与 code 分开：HTTP 表达传输语义，code 表达业务语义。
"""

from typing import Any, Dict, Optional


class ErrorCode:
    OK = 200

    BAD_REQUEST = 4000
    VALIDATION_FAILED = 4001
    NOT_FOUND = 4004
    REFERENCED = 4006
    CONFLICT = 4009
    # AI 简报：身份有效但角色不在允许范围
    FORBIDDEN = 4003

    INTERNAL = 5000
    MONGODB_UNAVAILABLE = 5030
    VASTBASE_UNAVAILABLE = 5031
    AI_UNAVAILABLE = 5032


class AppError(Exception):
    """业务异常，由 main.py 中的异常处理器统一转换为响应信封。"""

    def __init__(
        self,
        code: int,
        msg: str,
        http_status: int = 400,
        details: Optional[Any] = None
    ):
        super().__init__(msg)
        self.code = code
        self.msg = msg
        self.http_status = http_status
        self.details = details

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "code": self.code,
            "msg": self.msg,
            "data": {}
        }
        if self.details is not None:
            payload["details"] = self.details
        return payload


def bad_request(msg: str, details: Optional[Any] = None) -> AppError:
    return AppError(
        ErrorCode.BAD_REQUEST, msg, http_status=400, details=details
    )


def validation_failed(msg: str, details: Optional[Any] = None) -> AppError:
    return AppError(
        ErrorCode.VALIDATION_FAILED, msg, http_status=422, details=details
    )


def not_found(msg: str, details: Optional[Any] = None) -> AppError:
    return AppError(
        ErrorCode.NOT_FOUND, msg, http_status=404, details=details
    )


def conflict(msg: str, details: Optional[Any] = None) -> AppError:
    return AppError(
        ErrorCode.CONFLICT, msg, http_status=409, details=details
    )


def referenced(msg: str, details: Optional[Any] = None) -> AppError:
    return AppError(
        ErrorCode.REFERENCED, msg, http_status=409, details=details
    )


def mongodb_unavailable(msg: str, details: Optional[Any] = None) -> AppError:
    return AppError(
        ErrorCode.MONGODB_UNAVAILABLE, msg, http_status=503, details=details
    )


def vastbase_unavailable(msg: str, details: Optional[Any] = None) -> AppError:
    return AppError(
        ErrorCode.VASTBASE_UNAVAILABLE, msg, http_status=503, details=details
    )


def forbidden(msg: str, details: Optional[Any] = None) -> AppError:
    """角色无权限（AI 简报生成接口使用）。"""
    return AppError(
        ErrorCode.FORBIDDEN, msg, http_status=403, details=details
    )


def ai_unavailable(msg: str, details: Optional[Any] = None) -> AppError:
    """AI 服务不可用：未配置、上游失败或输出不合格。

    details 中约定携带 reason（not_configured / upstream_timeout /
    invalid_output / busy 等），便于调用方区分原因。
    """
    return AppError(
        ErrorCode.AI_UNAVAILABLE, msg, http_status=503, details=details
    )
