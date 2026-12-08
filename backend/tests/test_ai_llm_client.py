"""LLM 客户端与配置自检测试（不访问网络与数据库）。

HTTP 传输层用假函数替换，记录请求并返回预置响应；
覆盖：请求组装、响应解析、错误分类、JSON 输出模式回退、密钥不外泄、连通性探测。
"""

import copy
import json
import socket
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from app.ai import llm_client
from app.config import settings

API_KEY = "sk-test-secret-000000"
BASE_URL = "https://api.example.com/v1"

ONLINE = dict(
    AI_ENABLED=True, AI_BASE_URL=BASE_URL, AI_API_KEY=API_KEY,
    AI_MODEL="test-model", AI_JSON_MODE="auto", AI_TIMEOUT_SECONDS=20.0,
    AI_MAX_TOKENS=1200, AI_TEMPERATURE=0.2
)


def completion(content, finish_reason="stop"):
    return {
        "choices": [{
            "message": {"role": "assistant", "content": content},
            "finish_reason": finish_reason
        }],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50,
                  "total_tokens": 150}
    }


class TransportRecorder:
    """假的 HTTP 传输：按顺序返回预置响应，并记录每个请求。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, url, payload, headers, timeout):
        self.requests.append({
            "url": url,
            "payload": copy.deepcopy(payload),
            "headers": dict(headers),
            "timeout": timeout
        })
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        status, body = item
        if not isinstance(body, bytes):
            body = json.dumps(body).encode("utf-8")
        return status, body


def client_with(responses, **client_kwargs):
    transport = TransportRecorder(responses)
    client = llm_client.OpenAICompatClient(transport=transport, **client_kwargs)
    return client, transport


class SecureUrlTest(unittest.TestCase):
    def test_only_https_or_loopback(self):
        for url in ("https://api.example.com/v1", "http://127.0.0.1:8000/v1",
                    "http://localhost:1234/v1", "http://[::1]:8000/v1"):
            self.assertTrue(llm_client.is_secure_base_url(url), url)
        for url in ("http://api.example.com/v1", "http://192.168.1.10/v1", ""):
            self.assertFalse(llm_client.is_secure_base_url(url), url)


class ConfigurationTest(unittest.TestCase):
    def describe(self, **overrides):
        values = dict(ONLINE)
        values.update(overrides)
        with mock.patch.multiple(settings, **values):
            described = llm_client.describe_configuration()
            readiness = llm_client.readiness()
        return described, readiness

    def test_disabled_by_default(self):
        described, readiness = self.describe(AI_ENABLED=False)
        self.assertEqual(described["mode"], "rules_only")
        self.assertFalse(described["enabled"])
        self.assertTrue(described["configured"])
        self.assertEqual(described["problems"], [])
        self.assertEqual(readiness[0], False)
        self.assertEqual(readiness[1], "disabled")

    def test_missing_key_is_reported(self):
        described, readiness = self.describe(AI_API_KEY="")
        self.assertFalse(described["configured"])
        self.assertEqual(described["mode"], "rules_only")
        self.assertIn("已启用但缺少 AI_API_KEY", described["problems"])
        self.assertEqual(readiness[1], "not_configured")
        self.assertIn("AI_API_KEY", readiness[2])

    def test_missing_model_is_reported(self):
        described, readiness = self.describe(AI_MODEL="")
        self.assertEqual(readiness[1], "not_configured")
        self.assertIn("AI_MODEL", readiness[2])

    def test_plain_http_endpoint_is_refused(self):
        described, readiness = self.describe(
            AI_BASE_URL="http://api.example.com/v1"
        )
        self.assertFalse(described["configured"])
        self.assertTrue(described["problems"])
        self.assertEqual(readiness[1], "insecure_endpoint")

    def test_complete_configuration_is_online(self):
        described, readiness = self.describe()
        self.assertEqual(described["mode"], "online")
        self.assertTrue(described["enabled"])
        self.assertEqual(described["base_url_host"], "api.example.com")
        self.assertEqual(described["model"], "test-model")
        self.assertEqual(readiness, (True, None, None))

    def test_status_never_contains_the_key(self):
        for overrides in ({}, {"AI_API_KEY": ""}, {"AI_ENABLED": False},
                          {"AI_BASE_URL": "http://api.example.com/v1"}):
            described, _ = self.describe(**overrides)
            self.assertNotIn(API_KEY, json.dumps(described, ensure_ascii=False))

    def test_redact(self):
        with mock.patch.object(settings, "AI_API_KEY", API_KEY):
            self.assertEqual(
                llm_client.redact("错误：key=%s 结束" % API_KEY),
                "错误：key=*** 结束"
            )
            self.assertEqual(llm_client.redact("没有密钥"), "没有密钥")


class ChatRequestTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.multiple(settings, **ONLINE)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_request_is_assembled_as_designed(self):
        client, transport = client_with([(200, completion("你好"))])
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "u"}]
        result = client.chat(messages, timeout=12.5)

        request = transport.requests[0]
        self.assertEqual(request["url"], BASE_URL + "/chat/completions")
        self.assertEqual(request["headers"]["Authorization"], "Bearer " + API_KEY)
        self.assertEqual(request["headers"]["Content-Type"], "application/json")
        self.assertEqual(request["timeout"], 12.5)
        payload = request["payload"]
        self.assertEqual(payload["model"], "test-model")
        self.assertEqual(payload["messages"], messages)
        # 温度与输出上限从配置读取（真实联调时可能调大，不要写死数字）
        self.assertEqual(payload["temperature"], settings.AI_TEMPERATURE)
        self.assertEqual(payload["max_tokens"], settings.AI_MAX_TOKENS)
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["response_format"], {"type": "json_object"})

        self.assertEqual(result.content, "你好")
        self.assertEqual(result.finish_reason, "stop")
        self.assertEqual(result.usage["total_tokens"], 150)
        self.assertGreaterEqual(result.latency_ms, 0)

    def test_json_mode_can_be_forced_off_and_on(self):
        for mode, expected in (("off", False), ("on", True), ("auto", True)):
            client, transport = client_with([(200, completion("x"))])
            with mock.patch.object(settings, "AI_JSON_MODE", mode):
                client.chat([{"role": "user", "content": "u"}], timeout=5)
            self.assertEqual(
                "response_format" in transport.requests[0]["payload"], expected,
                mode
            )

    def test_extra_body_is_merged_into_payload(self):
        client, transport = client_with([(200, completion("x"))])
        with mock.patch.object(
            settings, "AI_EXTRA_BODY", {"enable_thinking": False}
        ):
            client.chat([{"role": "user", "content": "u"}], timeout=5)
        self.assertEqual(
            transport.requests[0]["payload"].get("enable_thinking"), False
        )

    def test_extra_body_empty_by_default_keeps_payload_clean(self):
        client, transport = client_with([(200, completion("x"))])
        # 显式置空，避免受本机 .env（真实联调）里配置值的影响
        with mock.patch.object(settings, "AI_EXTRA_BODY", {}):
            client.chat([{"role": "user", "content": "u"}], timeout=5)
        self.assertNotIn("enable_thinking", transport.requests[0]["payload"])

    def test_content_may_be_a_list_of_parts(self):
        body = completion(None)
        body["choices"][0]["message"]["content"] = [
            {"type": "text", "text": "甲"}, {"type": "text", "text": "乙"}
        ]
        client, _ = client_with([(200, body)])
        self.assertEqual(client.chat([], timeout=5).content, "甲乙")

    def test_not_configured_client_never_calls_transport(self):
        client, transport = client_with([(200, completion("x"))], api_key="")
        with self.assertRaises(llm_client.LLMError) as caught:
            client.chat([], timeout=5)
        self.assertEqual(caught.exception.reason, "not_configured")
        self.assertEqual(transport.requests, [])

    def test_create_client_follows_configuration(self):
        client = llm_client.create_client()
        self.assertEqual(client.base_url, BASE_URL)
        self.assertEqual(client.model, "test-model")


class ChatErrorClassificationTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.multiple(settings, **ONLINE)
        patcher.start()
        self.addCleanup(patcher.stop)

    def chat_failing(self, responses, mode="auto"):
        client, transport = client_with(responses)
        with mock.patch.object(settings, "AI_JSON_MODE", mode):
            with self.assertRaises(llm_client.LLMError) as caught:
                client.chat([{"role": "user", "content": "u"}], timeout=5)
        return caught.exception, transport

    def test_http_status_mapping(self):
        cases = (
            (401, "auth_failed", False), (403, "auth_failed", False),
            (404, "model_not_found", False), (429, "rate_limited", True),
            (500, "upstream_error", True), (503, "upstream_error", True),
            (400, "bad_response", False), (422, "bad_response", False),
        )
        for status, reason, retryable in cases:
            error, transport = self.chat_failing([
                (status, {"error": {"message": "boom %d" % status}})
            ])
            self.assertEqual(error.reason, reason, status)
            self.assertEqual(error.retryable, retryable, status)
            self.assertEqual(error.http_status, status)
            self.assertEqual(len(transport.requests), 1, status)

    def test_json_mode_falls_back_when_unsupported(self):
        unsupported = (400, {"error": {
            "message": "response_format is not supported by this model"}})
        client, transport = client_with([unsupported, (200, completion("好"))])
        result = client.chat([{"role": "user", "content": "u"}], timeout=5)
        self.assertEqual(result.content, "好")
        self.assertEqual(len(transport.requests), 2)
        self.assertIn("response_format", transport.requests[0]["payload"])
        self.assertNotIn("response_format", transport.requests[1]["payload"])

    def test_json_mode_fallback_is_not_tried_when_forced_on(self):
        unsupported = (400, {"error": {"message": "response_format unsupported"}})
        error, transport = self.chat_failing([unsupported], mode="on")
        self.assertEqual(error.reason, "bad_response")
        self.assertEqual(len(transport.requests), 1)

    def test_other_400_is_not_retried(self):
        error, transport = self.chat_failing([
            (400, {"error": {"message": "messages must not be empty"}})
        ])
        self.assertEqual(error.reason, "bad_response")
        self.assertEqual(len(transport.requests), 1)

    def test_unreadable_success_body(self):
        for body in (b"not json at all", b"", {"choices": []},
                     completion("   "), {"choices": "oops"}):
            error, _ = self.chat_failing([(200, body)])
            self.assertEqual(error.reason, "bad_response", body)

    def test_network_errors_are_retryable(self):
        timeout = socket.timeout("timed out")
        refused = urllib.error.URLError(ConnectionRefusedError("refused"))
        url_timeout = urllib.error.URLError(socket.timeout("timed out"))
        cases = (
            (timeout, "upstream_timeout"),
            (url_timeout, "upstream_timeout"),
            (refused, "upstream_error"),
            (ConnectionResetError("reset"), "upstream_error"),
        )
        for exception, reason in cases:
            error, _ = self.chat_failing([exception])
            self.assertEqual(error.reason, reason, exception)
            self.assertTrue(error.retryable, exception)

    def test_key_never_appears_in_messages_or_payload(self):
        leak = (401, {"error": {"message": "Incorrect API key: " + API_KEY}})
        error, transport = self.chat_failing([leak])
        self.assertNotIn(API_KEY, error.message)
        self.assertNotIn(API_KEY, str(error))
        request = transport.requests[0]
        self.assertEqual(request["headers"]["Authorization"], "Bearer " + API_KEY)
        self.assertNotIn(API_KEY, json.dumps(request["payload"]))


class ProbeTest(unittest.TestCase):
    def probe_with(self, responses, **overrides):
        values = dict(ONLINE)
        values.update(overrides)
        transport = TransportRecorder(responses)
        with mock.patch.multiple(settings, **values), \
                mock.patch.object(llm_client, "http_get_json", transport):
            result = llm_client.probe(timeout=3)
        return result, transport

    def test_reachable(self):
        result, transport = self.probe_with([(200, {"data": []})])
        self.assertTrue(result["reachable"])
        self.assertEqual(result["http_status"], 200)
        self.assertGreaterEqual(result["latency_ms"], 0)
        self.assertEqual(transport.requests[0]["url"], BASE_URL + "/models")
        self.assertEqual(transport.requests[0]["headers"]["Authorization"],
                         "Bearer " + API_KEY)
        self.assertEqual(sorted(result), ["http_status", "latency_ms", "reachable"])

    def test_unauthorized(self):
        result, _ = self.probe_with([
            (401, {"error": {"message": "bad key " + API_KEY}})
        ])
        self.assertFalse(result["reachable"])
        self.assertEqual(result["error"], "auth_failed")
        self.assertNotIn(API_KEY, json.dumps(result))

    def test_not_found_model_endpoint(self):
        result, _ = self.probe_with([(404, {"error": "nope"})])
        self.assertEqual(result["error"], "model_not_found")

    def test_connection_failure(self):
        result, _ = self.probe_with([urllib.error.URLError("down")])
        self.assertFalse(result["reachable"])
        self.assertEqual(result["error"], "upstream_error")
        self.assertIn("latency_ms", result)

    def test_missing_configuration(self):
        result, transport = self.probe_with([(200, {})], AI_API_KEY="")
        self.assertFalse(result["reachable"])
        self.assertEqual(transport.requests, [])


class RealTransportTest(unittest.TestCase):
    """真实 HTTP 传输（本机回环服务），验证 _send 的两段超时与错误返回。"""

    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            def _reply(self, body):
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    # 读取超时的用例里，客户端已主动断开，属预期现象
                    pass

            def do_GET(self):
                if self.path == "/slow":
                    time.sleep(1.0)
                if self.path == "/missing":
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(b'{"error": "not found"}')
                    return
                self._reply(b'{"ok": true}')

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                self._reply(b'{"received": %d}' % length)

            def log_message(self, *args):
                pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def test_post_body_is_sent_and_response_read(self):
        status, body = llm_client.http_post_json(
            self.base_url + "/chat/completions", {"model": "m"}, {}, 5.0
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"received": len(json.dumps({"model": "m"}))})

    def test_get_over_http(self):
        status, body = llm_client.http_get_json(
            self.base_url + "/models", None, {"Authorization": "Bearer x"}, 5.0
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True})

    def test_error_status_is_returned_not_raised(self):
        status, body = llm_client.http_get_json(
            self.base_url + "/missing", None, {}, 5.0
        )
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body), {"error": "not found"})

    def test_read_timeout_applies_after_connect(self):
        started = time.perf_counter()
        with mock.patch.object(settings, "AI_CONNECT_TIMEOUT_SECONDS", 5.0):
            with self.assertRaises(socket.timeout):
                llm_client.http_get_json(self.base_url + "/slow", None, {}, 0.3)
        # 连接很快建立；卡住的是读取，所以应在读取超时（0.3 秒）附近返回，
        # 而不是等到连接超时（5 秒）或服务端睡醒（1 秒）
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 0.9)
        reason = llm_client._classify_exception(socket.timeout())
        self.assertEqual(reason.reason, "upstream_timeout")

    def test_connect_timeout_never_exceeds_call_timeout(self):
        # 调用超时比连接超时配置更短时，以调用超时为准（否则会超出时间预算）
        with mock.patch.object(settings, "AI_CONNECT_TIMEOUT_SECONDS", 30.0):
            with self.assertRaises(socket.timeout):
                llm_client.http_get_json(self.base_url + "/slow", None, {}, 0.3)

    def test_connection_refused_is_reported_as_upstream_error(self):
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        closed.close()
        with self.assertRaises(urllib.error.URLError) as caught:
            llm_client.http_get_json("http://127.0.0.1:%d/models" % port,
                                     None, {}, 5.0)
        reason = llm_client._classify_exception(caught.exception)
        self.assertEqual(reason.reason, "upstream_error")
        self.assertTrue(reason.retryable)


if __name__ == "__main__":
    unittest.main()
