"""OpenAI 兼容协议的 LLM 客户端与配置自检。

- 只用标准库 urllib，不引入 openai / httpx / requests；
- 单次调用不做重试：重试、修复与总时限预算由 ai_brief_service 统一控制；
- 密钥只从配置读取，异常信息与日志不回显密钥。
"""

import http.client
import json
import logging
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from app.config import settings

logger = logging.getLogger(__name__)

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")

Transport = Callable[[str, Dict[str, Any], Dict[str, str], float], Tuple[int, bytes]]


class LLMError(Exception):
    """LLM 调用失败。reason 用于接口的 details.reason，retryable 表示可重试。"""

    def __init__(
        self, reason: str, message: str,
        http_status: Optional[int] = None, retryable: bool = False
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.http_status = http_status
        self.retryable = retryable


class LLMResult:
    """一次成功调用的结果。"""

    def __init__(
        self,
        content: str,
        finish_reason: Optional[str] = None,
        usage: Optional[Dict[str, Any]] = None,
        latency_ms: int = 0
    ) -> None:
        self.content = content
        self.finish_reason = finish_reason
        self.usage = usage or {}
        self.latency_ms = latency_ms


# ----------------------------------------------------------------------
# HTTP 传输（独立成函数便于测试替换）
# ----------------------------------------------------------------------
def _connection_class(base: type, read_timeout: float) -> type:
    """连接阶段沿用 http.client 的 timeout（较短），连上后换成完整的读写超时。"""

    class TimedConnection(base):  # type: ignore[misc, valid-type]
        def connect(self) -> None:
            super().connect()
            self.sock.settimeout(read_timeout)

    return TimedConnection


def _build_opener(read_timeout: float) -> urllib.request.OpenerDirector:
    http_class = _connection_class(http.client.HTTPConnection, read_timeout)
    https_class = _connection_class(http.client.HTTPSConnection, read_timeout)

    class TimeoutHTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(http_class, req)

    class TimeoutHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(https_class, req, context=self._context)

    return urllib.request.build_opener(TimeoutHTTPHandler(), TimeoutHTTPSHandler())


def _send(request: urllib.request.Request, timeout: float) -> Tuple[int, bytes]:
    # urllib 的单次 timeout 同时作用于连接与读取，这里拆成两段：
    # 连接阶段用 AI_CONNECT_TIMEOUT_SECONDS 快速失败，把时间预算留给重试；
    # 读取阶段（模型生成较慢）用调用方给的完整超时。
    connect_timeout = max(
        min(settings.AI_CONNECT_TIMEOUT_SECONDS, timeout), 0.1
    )
    read_timeout = max(timeout, connect_timeout)
    try:
        with _build_opener(read_timeout).open(
            request, timeout=connect_timeout
        ) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        # 4xx / 5xx 也当作一次正常返回交给上层分类，不抛异常
        body = b""
        try:
            body = exc.read()
        except Exception:  # pragma: no cover - 读取错误体失败不影响分类
            body = b""
        return int(exc.code), body


def http_post_json(
    url: str, payload: Dict[str, Any], headers: Dict[str, str], timeout: float
) -> Tuple[int, bytes]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers=headers, method="POST"
    )
    return _send(request, timeout)


def http_get_json(
    url: str, payload: None, headers: Dict[str, str], timeout: float
) -> Tuple[int, bytes]:
    request = urllib.request.Request(url, headers=headers, method="GET")
    return _send(request, timeout)


def redact(text: str) -> str:
    """把误入文本的密钥替换掉（防御性，正常情况下不会出现）。"""
    key = settings.AI_API_KEY
    if key and key in text:
        return text.replace(key, "***")
    return text


def _excerpt(body: bytes, limit: int = 200) -> str:
    try:
        text = body.decode("utf-8", errors="replace")
    except Exception:  # pragma: no cover
        return ""
    return redact(" ".join(text.split())[:limit])


# ----------------------------------------------------------------------
# 配置自检
# ----------------------------------------------------------------------
def is_secure_base_url(url: str) -> bool:
    """密钥只能发往 https 地址；本机地址（本地推理服务）除外。"""
    parsed = urlparse(url)
    if parsed.scheme == "https":
        return True
    return parsed.hostname in LOCAL_HOSTS


def describe_configuration() -> Dict[str, Any]:
    """供 /api/ai/status 与启动日志使用；不包含密钥本身。"""
    enabled = bool(settings.AI_ENABLED)
    base_url = settings.AI_BASE_URL
    problems: List[str] = []
    if enabled:
        for name in ("AI_BASE_URL", "AI_API_KEY", "AI_MODEL"):
            if not getattr(settings, name, ""):
                problems.append("已启用但缺少 %s" % name)
        if base_url and not is_secure_base_url(base_url):
            problems.append("AI_BASE_URL 必须为 https 地址（本机地址除外）")

    configured = bool(
        base_url and settings.AI_API_KEY and settings.AI_MODEL
        and is_secure_base_url(base_url)
    )
    mode = "online" if (enabled and configured and not problems) else "rules_only"
    return {
        "enabled": enabled,
        "configured": configured,
        "mode": mode,
        "provider": settings.AI_PROVIDER,
        "base_url_host": urlparse(base_url).hostname if base_url else None,
        "model": settings.AI_MODEL or None,
        "json_mode": settings.AI_JSON_MODE.lower(),
        "timeout_seconds": settings.AI_TIMEOUT_SECONDS,
        "budget_seconds": settings.AI_BRIEF_BUDGET_SECONDS,
        "allowed_roles": list(settings.AI_BRIEF_ALLOWED_ROLES),
        "problems": problems
    }


def readiness() -> Tuple[bool, Optional[str], Optional[str]]:
    """调用前检查：返回 (是否可用, reason, 说明)。"""
    if not settings.AI_ENABLED:
        return False, "disabled", "AI_ENABLED=false，当前只生成规则版简报"
    missing = [
        name for name in ("AI_BASE_URL", "AI_API_KEY", "AI_MODEL")
        if not getattr(settings, name, "")
    ]
    if missing:
        return False, "not_configured", "未配置 %s，当前只生成规则版简报" % "、".join(missing)
    if not is_secure_base_url(settings.AI_BASE_URL):
        return False, "insecure_endpoint", (
            "AI_BASE_URL 不是 https 地址，已拒绝发送密钥"
        )
    return True, None, None


def probe(timeout: float = 5.0) -> Dict[str, Any]:
    """探测模型服务连通性（GET /models）；不返回响应体。"""
    base_url = settings.AI_BASE_URL.rstrip("/")
    if not base_url or not settings.AI_API_KEY:
        return {"reachable": False, "error": "缺少 AI_BASE_URL 或 AI_API_KEY"}
    started = time.perf_counter()
    try:
        status, _body = http_get_json(
            base_url + "/models", None,
            {"Authorization": "Bearer %s" % settings.AI_API_KEY},
            timeout
        )
    except Exception as exc:  # 探测失败不抛出，只归类
        return {
            "reachable": False,
            "error": _classify_exception(exc).reason,
            "latency_ms": int((time.perf_counter() - started) * 1000)
        }
    result = {
        "reachable": status < 400,
        "http_status": status,
        "latency_ms": int((time.perf_counter() - started) * 1000)
    }
    if status >= 400:
        result["error"] = _classify_status(status)
    return result


def _classify_status(status: int) -> str:
    if status in (401, 403):
        return "auth_failed"
    if status == 404:
        return "model_not_found"
    if status == 429:
        return "rate_limited"
    if status >= 500:
        return "upstream_error"
    return "bad_response"


def _classify_exception(exc: Exception) -> LLMError:
    if isinstance(exc, socket.timeout) or isinstance(exc, TimeoutError):
        return LLMError("upstream_timeout", "模型服务响应超时", retryable=True)
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return LLMError("upstream_timeout", "模型服务响应超时", retryable=True)
        return LLMError(
            "upstream_error",
            "无法连接模型服务：%s" % redact(str(reason)[:120]),
            retryable=True
        )
    return LLMError(
        "upstream_error",
        "模型服务连接中断：%s" % redact(str(exc)[:120]),
        retryable=True
    )


# ----------------------------------------------------------------------
# 客户端
# ----------------------------------------------------------------------
def _extract_content(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    message = first.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # 部分服务返回内容片段数组
        parts = [
            str(item.get("text")) for item in content
            if isinstance(item, dict) and item.get("text") is not None
        ]
        return "".join(parts)
    return ""


class OpenAICompatClient:
    """OpenAI 兼容的 chat/completions 客户端。"""

    provider = "openai_compat"

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        transport: Optional[Transport] = None
    ) -> None:
        self.base_url = (
            base_url if base_url is not None else settings.AI_BASE_URL
        ).rstrip("/")
        self.api_key = api_key if api_key is not None else settings.AI_API_KEY
        self.model = model if model is not None else settings.AI_MODEL
        self._transport = transport or http_post_json

    def _headers(self) -> Dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": "Bearer %s" % self.api_key,
            "User-Agent": "battery-mes-qc-ai/1.0"
        }

    def _request(
        self, url: str, payload: Dict[str, Any], timeout: float
    ) -> Tuple[int, bytes]:
        try:
            return self._transport(url, payload, self._headers(), timeout)
        except LLMError:
            raise
        except Exception as exc:
            raise _classify_exception(exc) from exc

    def chat(
        self, messages: List[Dict[str, str]], *, timeout: float
    ) -> LLMResult:
        """单次调用；失败抛 LLMError（不在客户端内重试）。"""
        if not self.base_url:
            raise LLMError("not_configured", "缺少 AI_BASE_URL")
        if not self.api_key:
            raise LLMError("not_configured", "缺少 AI_API_KEY")
        if not self.model:
            raise LLMError("not_configured", "缺少 AI_MODEL")

        started = time.perf_counter()
        url = self.base_url + "/chat/completions"
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": settings.AI_TEMPERATURE,
            "max_tokens": settings.AI_MAX_TOKENS,
            "stream": False
        }
        json_mode = settings.AI_JSON_MODE.lower()
        if json_mode in ("auto", "on"):
            payload["response_format"] = {"type": "json_object"}
        # 服务商特有参数（如思考型模型 {"enable_thinking": false}）：配置化透传
        payload.update(settings.AI_EXTRA_BODY)

        status, body = self._request(url, payload, timeout)
        # JSON 输出模式不被支持（400 且错误信息提到 response_format）：去掉后重发一次
        if status == 400 and json_mode == "auto" and "response_format" in payload:
            if "response_format" in _excerpt(body, 600).lower():
                payload.pop("response_format", None)
                status, body = self._request(url, payload, timeout)

        latency_ms = int((time.perf_counter() - started) * 1000)
        if status in (401, 403):
            raise LLMError(
                "auth_failed",
                "模型服务拒绝了密钥（HTTP %d），请检查 AI_API_KEY" % status,
                http_status=status
            )
        if status == 404:
            raise LLMError(
                "model_not_found",
                "模型或接口地址不存在（HTTP 404），请检查 AI_MODEL 与 AI_BASE_URL",
                http_status=status
            )
        if status == 429:
            raise LLMError(
                "rate_limited",
                "模型服务限流（HTTP 429），请稍后重试",
                http_status=status, retryable=True
            )
        if status >= 500:
            raise LLMError(
                "upstream_error",
                "模型服务内部错误（HTTP %d）：%s" % (status, _excerpt(body)),
                http_status=status, retryable=True
            )
        if status >= 400:
            raise LLMError(
                "bad_response",
                "模型服务拒绝了请求（HTTP %d）：%s" % (status, _excerpt(body)),
                http_status=status
            )

        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise LLMError("bad_response", "模型服务返回的内容不是合法 JSON")

        content = _extract_content(data)
        if not content.strip():
            raise LLMError("bad_response", "模型服务没有返回内容")

        first = (data.get("choices") or [{}])[0] if isinstance(data, dict) else {}
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return LLMResult(
            content=redact(content),
            finish_reason=first.get("finish_reason") if isinstance(first, dict) else None,
            usage={
                key: usage.get(key) for key in
                ("prompt_tokens", "completion_tokens", "total_tokens")
            },
            latency_ms=latency_ms
        )


def create_client() -> OpenAICompatClient:
    return OpenAICompatClient()
