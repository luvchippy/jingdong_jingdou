#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jd_bean.py 的单元测试与本地 Mock 服务器集成测试。

运行：python3 -m unittest discover -s tests -v
不依赖真实京东账号或网络。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "jd_bean.py")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import jd_bean  # noqa: E402

COOKIE1 = "pt_key=FAKE_KEY_ONE; pt_pin=jd_demo_account_one;"
COOKIE2 = "pt_key=FAKE_KEY_TWO; pt_pin=jd_demo_account_two;"


class MockState:
    """控制 Mock 京东接口的返回，并记录收到的请求。"""

    def __init__(self, responses):
        self.responses = responses or {}
        self.requests = []
        self.webhooks = []
        self.userinfo_requests = []
        self.userinfo = {"retcode": "0", "msg": "success"}
        self.lock = threading.Lock()

    def next_payload(self, function_id, cookie):
        with self.lock:
            entry = self.responses.get(function_id)
            if callable(entry):
                return entry(function_id, cookie, self.requests)
            if isinstance(entry, list):
                if not entry:
                    return {"code": "0"}
                if len(entry) > 1:
                    return entry.pop(0)
                return entry[0]
            if entry is None:
                return {"code": "0"}
            return entry


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 静默测试服务器日志
        pass

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/userinfo":
            self.server.state.userinfo_requests.append(
                {"cookie": self.headers.get("Cookie", ""), "path": parsed.path}
            )
            data = json.dumps(self.server.state.userinfo, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        length = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        state = self.server.state

        if parsed.path == "/hook":
            headers = {key.lower(): value for key, value in self.headers.items()}
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {"raw": raw}
            state.webhooks.append({"payload": payload, "headers": headers, "raw": raw})
            data = json.dumps({"ok": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        form = parse_qs(raw)
        function_id = qs.get("functionId", [""])[0]
        cookie = self.headers.get("Cookie", "")
        state.requests.append(
            {
                "path": parsed.path,
                "functionId": function_id,
                "params": {key: value[0] for key, value in qs.items()},
                "form": {key: value[0] for key, value in form.items()},
                "cookie": cookie,
                "user_agent": self.headers.get("User-Agent", ""),
            }
        )
        payload = state.next_payload(function_id, cookie)
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class MockServerCase(unittest.TestCase):
    responses = {}

    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
        self.server.state = MockState(self.responses)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmpdir.cleanup()

    def run_cli(self, env=None, args=()):
        full_env = os.environ.copy()
        for key in list(full_env):
            if key.startswith("JD_"):
                full_env.pop(key)
        full_env["JD_USERINFO_URL"] = self.base_url + "/userinfo"
        full_env.update(env or {})
        return subprocess.run(
            [sys.executable, SCRIPT, *args],
            cwd=self.tmpdir.name,
            env=full_env,
            capture_output=True,
            text=True,
            timeout=30,
        )


class TestHelpers(unittest.TestCase):
    def test_parse_cookies_multiple_and_dedup(self):
        raw = f"{COOKIE1}&{COOKIE2}\n{COOKIE1}\n"
        self.assertEqual(jd_bean.parse_cookies(raw), [COOKIE1, COOKIE2])

    def test_get_pin_and_url_decode(self):
        self.assertEqual(jd_bean.get_pin(COOKIE1), "jd_demo_account_one")
        self.assertEqual(jd_bean.get_pin("pt_key=x; pt_pin=%E5%BC%A0%E4%B8%89"), "张三")
        self.assertEqual(jd_bean.get_pin("pt_key=x"), "unknown")

    def test_mask_pin(self):
        self.assertEqual(jd_bean.mask_pin("jd_demo_account_one"), "jd_d***ne")
        self.assertEqual(jd_bean.mask_pin("abc"), "a***")

    def test_has_required_cookie_fields(self):
        self.assertTrue(jd_bean.has_required_cookie_fields(COOKIE1))
        self.assertFalse(jd_bean.has_required_cookie_fields("pt_key=only_key"))
        self.assertFalse(jd_bean.has_required_cookie_fields("pt_pin=only_pin"))

    def test_extract_beans_variants(self):
        self.assertEqual(jd_bean.extract_beans({"code": "0", "data": {"beanNum": 5}}), 5)
        self.assertEqual(
            jd_bean.extract_beans(
                {"code": "0", "data": {"dailyAward": {"beanAward": {"beanCount": 10}}}}
            ),
            10,
        )
        self.assertEqual(jd_bean.extract_beans({"data": {"msg": "已获得 3 京豆"}}), 3)
        self.assertIsNone(jd_bean.extract_beans({"code": "0", "data": {}}))

    def test_classify_payloads(self):
        self.assertEqual(jd_bean.classify_payload({"code": "0", "data": {"beanNum": 5}})[0], "success")
        self.assertEqual(jd_bean.classify_payload({"code": "0", "data": {"msg": "今日已签到"}})[0], "already_signed")
        self.assertEqual(jd_bean.classify_payload({"code": "402", "message": "活动现在挤不进去呀"})[0], "throttled")
        self.assertEqual(jd_bean.classify_payload({"code": "0", "errorCode": "VH304"})[0], "throttled")
        self.assertEqual(jd_bean.classify_payload({"code": "3", "errorMessage": "用户未登录"})[0], "auth_error")
        self.assertEqual(jd_bean.classify_payload({"code": "999", "message": "未知问题"})[0], "failed")
        self.assertEqual(jd_bean.classify_payload(None)[0], "failed")

    def test_build_summary(self):
        results = [
            jd_bean.AccountResult(pin="a***", status="success"),
            jd_bean.AccountResult(pin="b***", status="already_signed"),
            jd_bean.AccountResult(pin="c***", status="throttled"),
        ]
        summary = jd_bean.build_summary(results)
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["success"], 1)
        self.assertEqual(summary["already_signed"], 1)
        self.assertEqual(summary["throttled"], 1)
        self.assertFalse(summary["all_ok"])

    def test_default_userinfo_endpoint_is_query_jd_user_info(self):
        self.assertIn("functionId=queryJDUserInfo", jd_bean.DEFAULT_USERINFO_URL)
        self.assertIn("appid=jd-cphdeveloper-m", jd_bean.DEFAULT_USERINFO_URL)


class TestSignFlow(MockServerCase):
    responses = {
        "signBeanIndex": [{"code": "0", "data": {"signed": False}}],
        "signBeanAct": [{"code": "0", "data": {"beanNum": 5, "msg": "签到成功"}}],
    }

    def test_success_end_to_end(self):
        result = self.run_cli(
            env={"JD_COOKIE": COOKIE1, "JD_API_URL": self.base_url + "/client.action"},
            args=["--retries", "1", "--retry-delay", "0", "--retry-jitter", "0", "--account-delay", "0"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("签到成功，获得 5 京豆", result.stdout)
        self.assertIn("jd_d***ne", result.stdout)
        # 不泄露 Cookie 原值或完整 pin
        combined = result.stdout + result.stderr
        self.assertNotIn("FAKE_KEY_ONE", combined)
        self.assertNotIn("jd_demo_account_one", combined)

        function_ids = [item["functionId"] for item in self.server.state.requests]
        self.assertEqual(function_ids, ["signBeanIndex", "signBeanAct"])
        self.assertEqual(len(self.server.state.userinfo_requests), 1)
        self.assertEqual(self.server.state.userinfo_requests[0]["cookie"], COOKIE1)
        act_request = self.server.state.requests[1]
        self.assertEqual(act_request["cookie"], COOKIE1)
        self.assertEqual(act_request["params"]["appid"], "ld")
        sent_body = json.loads(act_request["form"]["body"])
        self.assertEqual(sent_body, {"flag": "cp_sign", "version": 2, "channel": "签到领京豆"})

    def test_json_output(self):
        result = self.run_cli(
            env={"JD_COOKIE": COOKIE1, "JD_API_URL": self.base_url + "/client.action"},
            args=["--retries", "1", "--retry-delay", "0", "--retry-jitter", "0", "--json"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["summary"]["success"], 1)
        self.assertEqual(data["results"][0]["status"], "success")
        self.assertEqual(data["results"][0]["beans"], 5)
        self.assertEqual(data["results"][0]["pin"], "jd_d***ne")
        self.assertNotIn("FAKE_KEY_ONE", result.stdout)

    def test_webhook_notification(self):
        secret = "test-webhook-secret"
        result = self.run_cli(
            env={"JD_COOKIE": COOKIE1, "JD_API_URL": self.base_url + "/client.action"},
            args=[
                "--retries", "1", "--retry-delay", "0", "--retry-jitter", "0",
                "--webhook", self.base_url + "/hook",
                "--webhook-secret", secret,
                "--webhook-user-id", "jd-bean-checkin",
            ],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.server.state.webhooks), 1)
        hook = self.server.state.webhooks[0]
        payload = hook["payload"]
        self.assertEqual(payload["userId"], "jd-bean-checkin")
        self.assertEqual(payload["contentType"], "text/markdown")
        self.assertEqual(payload["attachments"], [])
        self.assertIn("## 京东每日签到", payload["content"])
        self.assertIn("签到成功，获得 5 京豆", payload["content"])
        self.assertNotIn("FAKE_KEY_ONE", json.dumps(payload, ensure_ascii=False))

        headers = hook["headers"]
        timestamp = headers["x-webhook-timestamp"]
        expected_signature = "sha256=" + hmac.new(
            secret.encode("utf-8"),
            f"{timestamp}.{hook['raw']}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        self.assertEqual(headers["x-webhook-signature"], expected_signature)
        self.assertTrue(headers.get("x-delivery-id"))

    def test_webhook_without_secret_has_no_signature(self):
        result = self.run_cli(
            env={"JD_COOKIE": COOKIE1, "JD_API_URL": self.base_url + "/client.action"},
            args=[
                "--retries", "1", "--retry-delay", "0", "--retry-jitter", "0",
                "--webhook", self.base_url + "/hook",
            ],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        hook = self.server.state.webhooks[0]
        self.assertNotIn("x-webhook-signature", hook["headers"])
        self.assertEqual(hook["payload"]["userId"], "jd-bean-checkin")


class TestRetryAndErrors(MockServerCase):
    responses = {
        "signBeanIndex": [{"code": "0", "data": {"signed": False}}],
        "signBeanAct": [
            {"code": "402", "message": "活动现在挤不进去呀，待会再来试试吧"},
            {"code": "0", "data": {"beanNum": 8}},
        ],
    }

    def test_retry_throttled_then_success(self):
        result = self.run_cli(
            env={"JD_COOKIE": COOKIE1, "JD_API_URL": self.base_url + "/client.action"},
            args=["--retries", "2", "--retry-delay", "0", "--retry-jitter", "0"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("获得 8 京豆", result.stdout)
        acts = [r for r in self.server.state.requests if r["functionId"] == "signBeanAct"]
        self.assertEqual(len(acts), 2)
        self.assertEqual(json.loads(acts[0]["form"]["body"])["flag"], "cp_sign")
        self.assertEqual(json.loads(acts[1]["form"]["body"]), {"rpFlag": "{}", "pbErrBody": True})


class TestAlreadySigned(MockServerCase):
    responses = {
        "signBeanIndex": [{"code": "0", "data": {"msg": "今日已签到"}}],
        "signBeanAct": [{"code": "0", "data": {"beanNum": 5}}],
    }

    def test_already_signed_from_index_skips_act(self):
        result = self.run_cli(
            env={"JD_COOKIE": COOKIE1, "JD_API_URL": self.base_url + "/client.action"},
            args=["--retries", "1", "--retry-delay", "0", "--retry-jitter", "0"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("已签到", result.stdout)
        function_ids = [item["functionId"] for item in self.server.state.requests]
        self.assertEqual(function_ids, ["signBeanIndex"])


class TestAlreadySignedByAct(MockServerCase):
    responses = {
        "signBeanIndex": [{"code": "0", "data": {"signed": False}}],
        "signBeanAct": [{"code": "0", "data": {"msg": "已签到"}}],
    }

    def test_already_signed_from_act(self):
        result = self.run_cli(
            env={"JD_COOKIE": COOKIE1, "JD_API_URL": self.base_url + "/client.action"},
            args=["--retries", "1", "--retry-delay", "0", "--retry-jitter", "0"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("已签到", result.stdout)


class TestAuthError(MockServerCase):
    responses = {
        "signBeanIndex": [{"code": "0", "data": {"signed": False}}],
        "signBeanAct": [{"code": "3", "errorMessage": "用户未登录"}],
    }

    def test_expired_cookie_no_retry(self):
        result = self.run_cli(
            env={"JD_COOKIE": COOKIE1, "JD_API_URL": self.base_url + "/client.action"},
            args=["--retries", "3", "--retry-delay", "0", "--retry-jitter", "0", "--json"],
        )
        self.assertEqual(result.returncode, 1)
        data = json.loads(result.stdout)
        self.assertEqual(data["results"][0]["status"], "auth_error")
        self.assertEqual(data["results"][0]["attempts"], 1)
        self.assertIn("Cookie 已失效", result.stderr)
        acts = [r for r in self.server.state.requests if r["functionId"] == "signBeanAct"]
        self.assertEqual(len(acts), 1)


class TestExpiredByUserinfo(MockServerCase):
    responses = {
        "signBeanIndex": [{"code": "0", "data": {"signed": False}}],
        "signBeanAct": [{"code": "0", "data": {"beanNum": 5}}],
    }

    def test_userinfo_not_login_stops_before_sign(self):
        self.server.state.userinfo = {"retcode": "13", "msg": "not login"}
        result = self.run_cli(
            env={"JD_COOKIE": COOKIE1, "JD_API_URL": self.base_url + "/client.action"},
            args=["--retries", "3", "--retry-delay", "0", "--retry-jitter", "0", "--json"],
        )
        self.assertEqual(result.returncode, 1)
        data = json.loads(result.stdout)
        self.assertEqual(data["results"][0]["status"], "auth_error")
        self.assertIn("Cookie 已失效", result.stderr)
        self.assertEqual(len(self.server.state.userinfo_requests), 1)
        self.assertEqual(self.server.state.requests, [])

    def test_no_login_check_flag(self):
        self.server.state.userinfo = {"retcode": "13", "msg": "not login"}
        result = self.run_cli(
            env={"JD_COOKIE": COOKIE1, "JD_API_URL": self.base_url + "/client.action"},
            args=["--no-login-check", "--retries", "1", "--retry-delay", "0", "--retry-jitter", "0"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("获得 5 京豆", result.stdout)
        self.assertEqual(len(self.server.state.userinfo_requests), 0)

    def test_legacy_retcode_1001_also_treated_as_not_login(self):
        self.server.state.userinfo = {"retcode": "1001", "msg": "not login"}
        result = self.run_cli(
            env={"JD_COOKIE": COOKIE1, "JD_API_URL": self.base_url + "/client.action"},
            args=["--retries", "1", "--retry-delay", "0", "--retry-jitter", "0", "--json"],
        )
        self.assertEqual(result.returncode, 1)
        data = json.loads(result.stdout)
        self.assertEqual(data["results"][0]["status"], "auth_error")
        self.assertEqual(self.server.state.requests, [])


class TestThrottledExhausted(MockServerCase):
    responses = {
        "signBeanIndex": [{"code": "0", "data": {"signed": False}}],
        "signBeanAct": [{"code": "402", "message": "活动现在挤不进去呀，待会再来试试吧"}],
    }

    def test_throttled_exhausts_retries(self):
        result = self.run_cli(
            env={"JD_COOKIE": COOKIE1, "JD_API_URL": self.base_url + "/client.action"},
            args=["--retries", "2", "--retry-delay", "0", "--retry-jitter", "0", "--json"],
        )
        self.assertEqual(result.returncode, 1)
        data = json.loads(result.stdout)
        self.assertEqual(data["results"][0]["status"], "throttled")
        self.assertEqual(data["results"][0]["attempts"], 2)
        acts = [r for r in self.server.state.requests if r["functionId"] == "signBeanAct"]
        self.assertEqual(len(acts), 2)


class TestMultipleAccounts(MockServerCase):
    @staticmethod
    def _route(function_id, cookie, requests):
        if function_id == "signBeanIndex":
            return {"code": "0", "data": {"signed": False}}
        if "jd_demo_account_two" in cookie:
            return {"code": "0", "data": {"msg": "今日已签到"}}
        return {"code": "0", "data": {"beanNum": 6}}

    responses = {
        "signBeanIndex": _route.__func__,
        "signBeanAct": _route.__func__,
    }

    def test_two_accounts(self):
        result = self.run_cli(
            env={
                "JD_COOKIE": COOKIE1 + "&" + COOKIE2,
                "JD_API_URL": self.base_url + "/client.action",
            },
            args=["--retries", "1", "--retry-delay", "0", "--retry-jitter", "0", "--account-delay", "0", "--json"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["summary"]["total"], 2)
        self.assertEqual(data["summary"]["success"], 1)
        self.assertEqual(data["summary"]["already_signed"], 1)
        self.assertEqual(data["results"][0]["pin"], "jd_d***ne")
        self.assertEqual(data["results"][1]["pin"], "jd_d***wo")


class TestConfigHandling(MockServerCase):
    responses = {
        "signBeanIndex": [{"code": "0", "data": {"signed": False}}],
        "signBeanAct": [{"code": "0", "data": {"beanNum": 5}}],
    }

    def test_missing_cookie_exits_2(self):
        result = self.run_cli(env={})
        self.assertEqual(result.returncode, 2)
        self.assertIn("JD_COOKIE", result.stderr)

    def test_dry_run_no_requests(self):
        result = self.run_cli(
            env={"JD_COOKIE": COOKIE1, "JD_API_URL": self.base_url + "/client.action"},
            args=["--dry-run"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("dry-run", result.stdout)
        self.assertEqual(self.server.state.requests, [])

    def test_cookie_file(self):
        path = os.path.join(self.tmpdir.name, "cookies.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(COOKIE1 + "&" + COOKIE2 + "\n")
        result = self.run_cli(
            env={"JD_API_URL": self.base_url + "/client.action"},
            args=["--cookie-file", path, "--retries", "1", "--retry-delay", "0", "--retry-jitter", "0", "--account-delay", "0"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("共 2 个账号", result.stdout)

    def test_env_file(self):
        path = os.path.join(self.tmpdir.name, "test.env")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(f"JD_COOKIE={COOKIE1}\nJD_API_URL={self.base_url}/client.action\n")
        result = self.run_cli(
            env={},
            args=["--env-file", path, "--retries", "1", "--retry-delay", "0", "--retry-jitter", "0"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("获得 5 京豆", result.stdout)

    def test_invalid_cookie_format_fails_without_request(self):
        result = self.run_cli(
            env={"JD_COOKIE": "not_a_cookie", "JD_API_URL": self.base_url + "/client.action"},
            args=["--retries", "1", "--retry-delay", "0", "--retry-jitter", "0"],
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("缺少 pt_key 或 pt_pin", result.stderr)
        self.assertEqual(self.server.state.requests, [])


if __name__ == "__main__":
    unittest.main()
