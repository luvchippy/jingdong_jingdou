#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""京东每日签到领京豆（signBeanIndex + signBeanAct）。

只依赖 Python 标准库，可单独运行，也可放进青龙面板或 systemd timer。
Cookie 只从环境变量 / 受保护的文件读取，日志只输出脱敏后的账号名。
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_API_URL = "https://api.m.jd.com/client.action"
DEFAULT_USERINFO_URL = (
    "https://api.m.jd.com/client.action"
    "?functionId=queryJDUserInfo&appid=jd-cphdeveloper-m&body=%7B%7D"
)
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 15_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/15.0 "
    "Mobile/15E148 Safari/604.1"
)
CST = timezone(timedelta(hours=8))

# 请求体：优先 App 签到体，失败后下一次尝试切换 H5 体。
SIGN_BODIES: Tuple[Dict[str, Any], ...] = (
    {"flag": "cp_sign", "version": 2, "channel": "签到领京豆"},
    {"rpFlag": "{}", "pbErrBody": True},
)

STATUS_SUCCESS = "success"
STATUS_ALREADY = "already_signed"
STATUS_THROTTLED = "throttled"
STATUS_AUTH = "auth_error"
STATUS_FAILED = "failed"
STATUS_DRY_RUN = "dry_run"
OK_STATUSES = {STATUS_SUCCESS, STATUS_ALREADY, STATUS_DRY_RUN}

AUTH_KEYWORDS = (
    "用户未登录", "未登录", "登录失效", "登录已过期", "登录过期",
    "请重新登录", "not login", "login expired", "not logged in",
)
ALREADY_KEYWORDS = (
    "已签到", "已经签到", "今日已签到", "已领取", "重复签到",
    "already signed", "already signed in", "already checked",
)
THROTTLE_KEYWORDS = (
    "挤不进去", "活动太火爆", "火爆", "参与人数较多", "人数较多",
    "稍后再试", "请求过于频繁", "操作频繁", "系统繁忙", "too many requests",
    "busy", "try again later",
)


@dataclass
class ApiResponse:
    http_status: Optional[int] = None
    payload: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


@dataclass
class AccountResult:
    pin: str
    status: str
    beans: Optional[int] = None
    message: str = ""
    attempts: int = 0
    http_status: Optional[int] = None
    api_code: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Cookie 处理
# ---------------------------------------------------------------------------

def parse_cookies(raw: str) -> List[str]:
    """把 JD_COOKIE 拆成账号列表，支持 & 和换行分隔，并按原文去重。"""
    result: List[str] = []
    seen = set()
    for part in re.split(r"[&\n\r]+", raw or ""):
        cookie = part.strip()
        if not cookie or cookie in seen:
            continue
        seen.add(cookie)
        result.append(cookie)
    return result


def get_pin(cookie: str) -> str:
    match = re.search(r"(?:^|;\s*)pt_pin=([^;]+)", cookie or "")
    if not match:
        return "unknown"
    return urllib.parse.unquote(match.group(1).strip())


def mask_pin(pin: str) -> str:
    """日志脱敏：jd_demo_account_one -> jd_d***ne。"""
    pin = pin or "unknown"
    if pin == "unknown":
        return pin
    if len(pin) <= 6:
        return f"{pin[:1]}***"
    return f"{pin[:4]}***{pin[-2:]}"


def has_required_cookie_fields(cookie: str) -> bool:
    return bool(re.search(r"(?:^|;\s*)pt_key=[^;]+", cookie or "")) and bool(
        re.search(r"(?:^|;\s*)pt_pin=[^;]+", cookie or "")
    )


def load_env_file(path: str, override: bool = False) -> None:
    """读取 KEY=VALUE 形式的 .env 文件，默认不覆盖已有环境变量。"""
    if not path or not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8", errors="ignore") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip("'").strip('"')
            if key and (override or key not in os.environ):
                os.environ[key] = value


# ---------------------------------------------------------------------------
# 京东接口
# ---------------------------------------------------------------------------

def gen_uuid() -> str:
    return "".join(random.choices("0123456789abcdef", k=16))


def call_api(
    api_url: str,
    cookie: str,
    function_id: str,
    body: Dict[str, Any],
    timeout: float = 15.0,
) -> ApiResponse:
    """调用 api.m.jd.com/client.action，返回 HTTP 状态与解析后的 JSON。"""
    params = {
        "functionId": function_id,
        "appid": "ld",
        "client": "android",
        "clientVersion": "11.0.0",
        "networkType": "wifi",
        "osVersion": "31",
        "uuid": gen_uuid(),
        "timestamp": str(int(time.time() * 1000)),
    }
    separator = "&" if "?" in api_url else "?"
    url = api_url + separator + urllib.parse.urlencode(params)
    form = urllib.parse.urlencode(
        {
            "body": json.dumps(body, separators=(",", ":"), ensure_ascii=False),
            "build": "167728",
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=form,
        method="POST",
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Accept": "*/*",
            "Cookie": cookie,
            "Referer": "https://h5.m.jd.com/",
            "Origin": "https://h5.m.jd.com",
        },
    )
    status: Optional[int] = None
    raw = ""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            raw = response.read(1024 * 1024).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read(1024 * 1024).decode("utf-8", "replace")
        except Exception:
            raw = ""
    except Exception as exc:  # noqa: BLE001 - 网络错误统一转成可重试结果
        return ApiResponse(error=f"{type(exc).__name__}: {exc}")

    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return ApiResponse(
            http_status=status,
            error=f"non-JSON response: {raw[:200]}",
        )
    if not isinstance(payload, dict):
        return ApiResponse(http_status=status, error="unexpected JSON type")
    return ApiResponse(http_status=status, payload=payload)


def _collect_text(payload: Dict[str, Any]) -> str:
    parts: List[str] = []
    for key in ("code", "errorCode", "msg", "message", "errorMessage", "echo"):
        value = payload.get(key)
        if value is not None:
            parts.append(str(value))
    data = payload.get("data")
    if isinstance(data, dict):
        for key in ("code", "errorCode", "msg", "message", "errorMessage", "title"):
            value = data.get(key)
            if value is not None:
                parts.append(str(value))
    return " ".join(parts)


def _find_first_number(obj: Any, keys: Tuple[str, ...]) -> Optional[int]:
    if isinstance(obj, dict):
        for key in keys:
            value = obj.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return int(value)
            if isinstance(value, str) and value.strip().isdigit():
                return int(value.strip())
        for value in obj.values():
            found = _find_first_number(value, keys)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_first_number(item, keys)
            if found is not None:
                return found
    return None


def extract_beans(payload: Dict[str, Any]) -> Optional[int]:
    """从不同版本的返回中提取京豆数量。"""
    if not isinstance(payload, dict):
        return None
    value = _find_first_number(payload, ("beanNum", "beanCount", "rewardNum"))
    if value is not None:
        return value
    match = re.search(r"(\d+)\s*京豆", _collect_text(payload))
    if match:
        return int(match.group(1))
    return None


def extract_message(payload: Dict[str, Any]) -> str:
    if not isinstance(payload, dict):
        return ""
    for key in ("message", "msg", "errorMessage", "echo"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    data = payload.get("data")
    if isinstance(data, dict):
        for key in ("msg", "message", "errorMessage", "title"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    error_code = payload.get("errorCode")
    if error_code:
        return f"errorCode={error_code}"
    return ""


def check_login(
    userinfo_url: str,
    cookie: str,
    timeout: float = 15.0,
) -> Optional[bool]:
    """只读校验登录态：True=已登录，False=明确未登录，None=无法判断。

    使用 queryJDUserInfo（appid=jd-cphdeveloper-m）。2026-12 起旧的
    me-api.jd.com/GetJDUserInfoUnion 对有效 Cookie 也会返回 1001 not login。
    """
    request = urllib.request.Request(
        userinfo_url,
        method="GET",
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Cookie": cookie,
            "Referer": "https://home.m.jd.com/",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(512 * 1024).decode("utf-8", "replace")
        payload = json.loads(raw)
    except Exception:  # noqa: BLE001 - 校验接口不可用时不影响主流程
        return None
    if not isinstance(payload, dict):
        return None
    retcode = str(payload.get("retcode", ""))
    message = str(payload.get("msg", ""))
    if retcode == "0":
        return True
    if retcode in ("13", "1001") or "not login" in message.lower() or "未登录" in message:
        return False
    return None


def is_auth_error(payload: Dict[str, Any]) -> bool:
    text = _collect_text(payload)
    if any(keyword in text for keyword in AUTH_KEYWORDS):
        return True
    return str(payload.get("code", "")) == "3"


def is_already_signed(payload: Dict[str, Any]) -> bool:
    text = _collect_text(payload)
    if any(keyword in text for keyword in ALREADY_KEYWORDS):
        return True
    data = payload.get("data")
    if isinstance(data, dict) and data.get("signed") is True:
        return True
    return False


def is_throttled(payload: Dict[str, Any]) -> bool:
    if str(payload.get("code", "")) in ("402", "429", "503"):
        return True
    if str(payload.get("errorCode", "")) in ("VH304", "TI120"):
        return True
    text = _collect_text(payload)
    return any(keyword in text.lower() for keyword in THROTTLE_KEYWORDS)


def is_success(payload: Dict[str, Any]) -> bool:
    if payload.get("success") is True:
        return True
    if str(payload.get("code", "")) != "0" or payload.get("errorCode"):
        return False
    data = payload.get("data")
    if isinstance(data, dict):
        data_code = data.get("code")
        if data_code not in (None, 0, "0") and not data.get("success"):
            return False
    return True


def classify_payload(payload: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    """返回 (状态, 原因/说明)。"""
    if not isinstance(payload, dict):
        return STATUS_FAILED, "empty response"
    if is_auth_error(payload):
        return STATUS_AUTH, extract_message(payload) or "cookie 已失效"
    if is_already_signed(payload):
        return STATUS_ALREADY, extract_message(payload) or "今日已签到"
    if is_throttled(payload):
        return STATUS_THROTTLED, extract_message(payload) or "被风控限流"
    if is_success(payload):
        return STATUS_SUCCESS, "ok"
    return STATUS_FAILED, extract_message(payload) or "未知错误"


# ---------------------------------------------------------------------------
# 签到流程
# ---------------------------------------------------------------------------

def sign_account(
    api_url: str,
    cookie: str,
    *,
    retries: int = 3,
    retry_delay: float = 30.0,
    retry_jitter: float = 5.0,
    timeout: float = 15.0,
    userinfo_url: Optional[str] = DEFAULT_USERINFO_URL,
    logger: Optional[logging.Logger] = None,
    dry_run: bool = False,
) -> AccountResult:
    logger = logger or logging.getLogger("jd_bean")
    pin = mask_pin(get_pin(cookie))

    if dry_run:
        return AccountResult(
            pin=pin,
            status=STATUS_DRY_RUN,
            message="dry-run：将依次调用 signBeanIndex 和 signBeanAct",
        )

    if not has_required_cookie_fields(cookie):
        logger.error("[%s] Cookie 格式不正确：缺少 pt_key 或 pt_pin", pin)
        return AccountResult(
            pin=pin,
            status=STATUS_AUTH,
            message="Cookie 缺少 pt_key 或 pt_pin",
        )

    # 0) 只读校验登录态；明确失效时不再调用签到接口
    if userinfo_url:
        login_state = check_login(userinfo_url, cookie, timeout)
        if login_state is False:
            logger.error("[%s] Cookie 已失效：京东用户信息接口返回未登录", pin)
            return AccountResult(
                pin=pin,
                status=STATUS_AUTH,
                message="Cookie 已失效（用户信息接口返回未登录）",
            )
        if login_state is True:
            logger.debug("[%s] 登录态校验通过", pin)
        else:
            logger.debug("[%s] 登录态校验不可用，继续签到流程", pin)

    # 1) 查询今日状态（仅作参考，不代替 signBeanAct 的最终结果）
    index_resp = call_api(api_url, cookie, "signBeanIndex", SIGN_BODIES[0], timeout)
    if index_resp.payload is not None:
        index_status, index_reason = classify_payload(index_resp.payload)
        if index_status == STATUS_ALREADY:
            logger.info("[%s] 今日已签到（%s）", pin, index_reason)
            return AccountResult(
                pin=pin,
                status=STATUS_ALREADY,
                message=index_reason,
                attempts=1,
                http_status=index_resp.http_status,
                api_code=str(index_resp.payload.get("code", "")),
            )
        if index_status == STATUS_AUTH:
            logger.warning("[%s] 状态查询提示 %s，继续调用 signBeanAct 确认", pin, index_reason)
        elif index_status == STATUS_THROTTLED:
            logger.warning("[%s] 状态查询被风控（%s），继续尝试签到", pin, index_reason)
    elif index_resp.error:
        logger.warning("[%s] 状态查询异常：%s，继续尝试签到", pin, index_resp.error)

    # 2) 执行签到，失败或限流时按指数退避重试，并轮换请求体
    last = AccountResult(pin=pin, status=STATUS_FAILED, message="未执行")
    for attempt in range(1, max(1, retries) + 1):
        body = SIGN_BODIES[(attempt - 1) % len(SIGN_BODIES)]
        response = call_api(api_url, cookie, "signBeanAct", body, timeout)
        last.attempts = attempt
        last.http_status = response.http_status

        if response.error:
            last.status = STATUS_FAILED
            last.message = f"网络/解析错误：{response.error}"
            logger.warning(
                "[%s] 第 %d/%d 次签到失败：%s", pin, attempt, retries, last.message
            )
        else:
            payload = response.payload or {}
            status, reason = classify_payload(payload)
            last.status = status
            last.api_code = str(payload.get("code", "")) if payload.get("code") is not None else None

            if status == STATUS_SUCCESS:
                beans = extract_beans(payload)
                raw_msg = extract_message(payload)
                last.beans = beans
                if beans is not None:
                    last.message = f"签到成功，获得 {beans} 京豆"
                elif raw_msg:
                    last.message = f"签到成功（{raw_msg}）"
                else:
                    last.message = "签到成功"
                logger.info("[%s] %s", pin, last.message)
                return last

            if status == STATUS_ALREADY:
                last.message = reason
                logger.info("[%s] 今日已签到（%s）", pin, reason)
                return last

            if status == STATUS_AUTH:
                last.message = reason
                logger.error("[%s] Cookie 已失效：%s", pin, reason)
                return last

            last.message = reason
            logger.warning(
                "[%s] 第 %d/%d 次签到未成功（%s）：%s",
                pin, attempt, retries, status, reason,
            )

        if attempt < retries:
            delay = retry_delay * (2 ** (attempt - 1)) + random.uniform(0, max(0.0, retry_jitter))
            logger.info("[%s] %.1f 秒后重试……", pin, delay)
            if delay > 0:
                time.sleep(delay)

    return last


def send_webhook(
    url: str,
    title: str,
    content: str,
    timeout: float = 10.0,
    logger: Optional[logging.Logger] = None,
    secret: Optional[str] = None,
    user_id: str = "jd-bean-checkin",
) -> bool:
    """按 Webhook 控制台约定发送 Markdown 通知，配置 secret 时附带 HMAC 签名。"""
    logger = logger or logging.getLogger("jd_bean")
    body_text = json.dumps(
        {
            "userId": user_id or "anonymous",
            "content": f"## {title}\n\n{content}",
            "contentType": "text/markdown",
            "attachments": [],
        },
        ensure_ascii=False,
    )
    body = body_text.encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "jd-bean-checkin/1.0",
        "X-Delivery-Id": str(uuid.uuid4()),
    }
    if secret:
        timestamp = str(int(time.time()))
        signature = hmac.new(
            secret.encode("utf-8"),
            f"{timestamp}.{body_text}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        headers["X-Webhook-Timestamp"] = timestamp
        headers["X-Webhook-Signature"] = f"sha256={signature}"
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers=headers,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response_body = response.read(4096).decode("utf-8", "replace")
            logger.info(
                "通知 Webhook 已发送：HTTP %s %s",
                response.status,
                response_body[:200],
            )
            return True
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(4096).decode("utf-8", "replace")[:300]
        except Exception:  # noqa: BLE001
            pass
        logger.warning("通知 Webhook 返回 HTTP %s：%s", exc.code, detail)
        return False
    except Exception as exc:  # noqa: BLE001 - 通知失败不影响签到结果
        logger.warning("通知 Webhook 发送失败：%s", exc)
        return False


def build_summary(results: List[AccountResult]) -> Dict[str, Any]:
    counts: Dict[str, int] = {}
    for item in results:
        counts[item.status] = counts.get(item.status, 0) + 1
    return {
        "total": len(results),
        "success": counts.get(STATUS_SUCCESS, 0),
        "already_signed": counts.get(STATUS_ALREADY, 0),
        "throttled": counts.get(STATUS_THROTTLED, 0),
        "auth_error": counts.get(STATUS_AUTH, 0),
        "failed": counts.get(STATUS_FAILED, 0),
        "dry_run": counts.get(STATUS_DRY_RUN, 0),
        "all_ok": all(item.status in OK_STATUSES for item in results),
    }


def format_human_report(results: List[AccountResult], summary: Dict[str, Any]) -> str:
    labels = {
        STATUS_SUCCESS: "成功",
        STATUS_ALREADY: "已签到",
        STATUS_THROTTLED: "风控限流",
        STATUS_AUTH: "Cookie失效",
        STATUS_FAILED: "失败",
        STATUS_DRY_RUN: "演练",
    }
    lines = ["===== 京东每日签到结果 ====="]
    for item in results:
        label = labels.get(item.status, item.status)
        extra = f"（尝试 {item.attempts} 次）" if item.attempts > 1 else ""
        lines.append(f"[{item.pin}] {label}：{item.message}{extra}")
    lines.append(
        "汇总：共 {total} 个账号，成功 {success}，已签到 {already_signed}，"
        "失败 {failed}，风控 {throttled}，Cookie失效 {auth_error}".format(**summary)
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 命令行入口
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="京东每日签到领京豆（signBeanIndex + signBeanAct）",
    )
    parser.add_argument("--version", action="version", version="jd-bean-checkin 1.0.0")
    parser.add_argument(
        "--cookie", default=None,
        help="直接传入 Cookie（不推荐，进程列表会可见）；默认读取 JD_COOKIE 环境变量",
    )
    parser.add_argument(
        "--cookie-file", default=None,
        help="从文件读取 Cookie（文件内可用 & 或换行分隔多个账号）",
    )
    parser.add_argument(
        "--env-file", default=None,
        help="从 KEY=VALUE 文件读取配置（如 .env）；默认会在当前目录存在 .env 时读取",
    )
    parser.add_argument(
        "--api-url", default=None,
        help=f"接口地址，默认读取 JD_API_URL 或 {DEFAULT_API_URL}",
    )
    parser.add_argument(
        "--userinfo-url", default=None,
        help=f"登录态校验地址，默认读取 JD_USERINFO_URL 或 {DEFAULT_USERINFO_URL}",
    )
    parser.add_argument(
        "--no-login-check", action="store_true",
        help="跳过签到前的只读登录态校验",
    )
    parser.add_argument("--retries", type=int, default=None, help="每个账号最多尝试次数（默认 3）")
    parser.add_argument("--retry-delay", type=float, default=None, help="首次重试等待秒数（默认 30）")
    parser.add_argument("--retry-jitter", type=float, default=None, help="重试随机抖动秒数（默认 5）")
    parser.add_argument("--timeout", type=float, default=None, help="单次请求超时秒数（默认 15）")
    parser.add_argument(
        "--random-delay-max", type=int, default=None,
        help="启动前随机等待的最大秒数（默认 0，适合配合定时任务防风控）",
    )
    parser.add_argument(
        "--account-delay", type=float, default=None,
        help="多账号之间的等待秒数（默认 3）",
    )
    parser.add_argument("--log-file", default=None, help="追加写入日志文件的路径")
    parser.add_argument("--json", action="store_true", help="stdout 输出 JSON 结果")
    parser.add_argument("--dry-run", action="store_true", help="只检查配置，不发起请求")
    parser.add_argument("--verbose", action="store_true", help="输出调试日志")
    parser.add_argument(
        "--webhook", default=None,
        help="可选的通知 Webhook，默认读取 JD_NOTIFY_WEBHOOK",
    )
    parser.add_argument(
        "--webhook-secret", default=None,
        help="Webhook HMAC 签名密钥，默认读取 JD_NOTIFY_SECRET",
    )
    parser.add_argument(
        "--webhook-user-id", default=None,
        help="Webhook userId，默认读取 JD_NOTIFY_USER_ID 或 jd-bean-checkin",
    )
    return parser


def setup_logger(verbose: bool = False, log_file: Optional[str] = None) -> logging.Logger:
    logger = logging.getLogger("jd_bean")
    logger.handlers.clear()
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.propagate = False
    formatter = logging.Formatter(
        "[%(asctime)s] %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    stream_handler = logging.StreamHandler(sys.stderr)
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)
    if log_file:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    return logger


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    # 配置文件：显式 --env-file 优先，其次当前目录的 .env（不覆盖已设置的环境变量）
    if args.env_file:
        load_env_file(args.env_file)
    elif os.path.isfile(".env"):
        load_env_file(".env")

    logger = setup_logger(args.verbose, args.log_file)

    raw_cookie = args.cookie
    if raw_cookie is None and args.cookie_file:
        try:
            with open(args.cookie_file, "r", encoding="utf-8") as handle:
                raw_cookie = handle.read().strip()
        except OSError as exc:
            logger.error("无法读取 Cookie 文件：%s", exc)
            return 2
    if raw_cookie is None:
        raw_cookie = os.environ.get("JD_COOKIE", "")

    cookies = parse_cookies(raw_cookie or "")
    if not cookies:
        logger.error("未配置 JD_COOKIE：请通过环境变量、--cookie-file 或 --env-file 提供京东 Cookie")
        return 2

    api_url = args.api_url or os.environ.get("JD_API_URL") or DEFAULT_API_URL
    userinfo_url = args.userinfo_url or os.environ.get("JD_USERINFO_URL") or DEFAULT_USERINFO_URL
    if args.no_login_check:
        userinfo_url = None
    retries = args.retries if args.retries is not None else _env_int("JD_RETRIES", 3)
    retry_delay = args.retry_delay if args.retry_delay is not None else _env_float("JD_RETRY_DELAY", 30.0)
    retry_jitter = args.retry_jitter if args.retry_jitter is not None else _env_float("JD_RETRY_JITTER", 5.0)
    timeout = args.timeout if args.timeout is not None else _env_float("JD_TIMEOUT", 15.0)
    random_delay_max = (
        args.random_delay_max
        if args.random_delay_max is not None
        else _env_int("JD_RANDOM_DELAY", 0)
    )
    account_delay = args.account_delay if args.account_delay is not None else _env_float("JD_ACCOUNT_DELAY", 3.0)
    webhook = args.webhook or os.environ.get("JD_NOTIFY_WEBHOOK", "")
    webhook_secret = args.webhook_secret or os.environ.get("JD_NOTIFY_SECRET", "")
    webhook_user_id = (
        args.webhook_user_id
        or os.environ.get("JD_NOTIFY_USER_ID", "")
        or "jd-bean-checkin"
    )

    logger.info("京东每日签到开始：共 %d 个账号", len(cookies))

    if random_delay_max > 0 and not args.dry_run:
        delay = random.uniform(0, random_delay_max)
        logger.info("防风控：随机等待 %.1f 秒后开始", delay)
        time.sleep(delay)

    results: List[AccountResult] = []
    for index, cookie in enumerate(cookies, start=1):
        pin = mask_pin(get_pin(cookie))
        logger.info("(%d/%d) 开始处理账号 [%s]", index, len(cookies), pin)
        result = sign_account(
            api_url,
            cookie,
            retries=retries,
            retry_delay=retry_delay,
            retry_jitter=retry_jitter,
            timeout=timeout,
            userinfo_url=userinfo_url,
            logger=logger,
            dry_run=args.dry_run,
        )
        results.append(result)
        if index < len(cookies) and account_delay > 0 and not args.dry_run:
            time.sleep(account_delay)

    summary = build_summary(results)
    report = format_human_report(results, summary)

    if args.json:
        output = {
            "time": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S %z"),
            "results": [item.to_dict() for item in results],
            "summary": summary,
        }
        print(json.dumps(output, ensure_ascii=False, indent=2))
    else:
        print(report)

    if webhook and not args.dry_run:
        send_webhook(
            webhook,
            "京东每日签到",
            report,
            timeout=timeout,
            logger=logger,
            secret=webhook_secret or None,
            user_id=webhook_user_id,
        )

    return 0 if summary["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
