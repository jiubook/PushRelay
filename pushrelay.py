#!/usr/bin/env python3
"""pushrelay：用 AppID/AppSecret 向指定群主动推送纯文本消息的命令行工具。

仅使用 Python 标准库；不做对话、不做 AI、不做常驻轮询。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API_BASE = "https://api.bot.qq.com"
TOKEN_PATH = "/app/getAppAccessToken"
DEFAULT_CONFIG = "/data/config.json"
DEFAULT_TIMEOUT = 15.0
MAX_RETRIES = 2
RETRY_BACKOFF = 1.0

_CRON_FIELD_RE = re.compile(r"^[0-9A-Za-z*/,\-]+$")


class PushError(Exception):
    """请求失败。保留平台原始 err_code 与 trace_id 便于排查。"""

    def __init__(self, message, *, err_code=None, trace_id=None, retryable=False):
        super().__init__(message)
        self.err_code = err_code
        self.trace_id = trace_id
        self.retryable = retryable


def resolve_config_path(explicit=None):
    """确定配置文件路径：显式参数 > 环境变量 > /data/config.json > 当前目录 config.json。"""
    if explicit:
        return Path(explicit)
    env = os.environ.get("PUSHRELAY_CONFIG")
    if env:
        return Path(env)
    default = Path(DEFAULT_CONFIG)
    if default.exists():
        return default
    return Path("config.json")


def load_config(path):
    """读取配置；AppID/AppSecret 允许被环境变量覆盖，环境变量优先。"""
    path = Path(path)
    data = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise PushError(f"配置文件不是合法 JSON: {path}: {exc}")
        except OSError as exc:
            raise PushError(f"读取配置文件失败: {path}: {exc}")
        if not isinstance(loaded, dict):
            raise PushError("配置文件顶层必须是 JSON 对象")
        data = loaded

    app_id = os.environ.get("PUSHRELAY_APP_ID") or data.get("appId")
    secret = os.environ.get("PUSHRELAY_APP_SECRET") or data.get("clientSecret")
    groups = data.get("groups") or {}
    if not isinstance(groups, dict):
        raise PushError("配置项 groups 必须是对象（群名称 -> group_openid）")
    if not path.exists() and not (app_id and secret):
        raise PushError(f"配置文件不存在: {path}")
    return {"appId": app_id, "clientSecret": secret, "groups": groups}


def resolve_group(config, group, group_openid):
    """优先用显式 openid；否则按群名称查配置。"""
    if group_openid:
        return group_openid
    if not group:
        raise PushError("必须提供 --group 或 --group-openid")
    groups = config.get("groups") or {}
    if group not in groups:
        raise PushError(f"未知的群名称: {group}")
    return groups[group]


def _http_json(url, payload, headers, timeout):
    """发一次 POST 并解析 JSON；不打印任何请求内容。"""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
    except urllib.error.URLError as exc:
        raise PushError(f"网络请求失败: {exc.reason}", retryable=True)
    except (TimeoutError, OSError) as exc:
        raise PushError(f"网络请求失败: {exc}", retryable=True)

    try:
        data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        data = {"raw": raw}
    if not isinstance(data, dict):
        data = {"raw": data}
    return status, data


def _request_with_retry(url, payload, headers, timeout):
    """仅对网络错误 / 429 / 5xx 做有限重试；业务错误直接抛出。"""
    attempts = MAX_RETRIES + 1
    for attempt in range(attempts):
        try:
            status, data = _http_json(url, payload, headers, timeout)
        except PushError as exc:
            if not exc.retryable or attempt == attempts - 1:
                raise
            time.sleep(RETRY_BACKOFF * (2 ** attempt))
            continue

        if status == 429 or status >= 500:
            exc = PushError(
                f"HTTP {status}: {data.get('message', '')}",
                err_code=data.get("err_code"),
                trace_id=data.get("trace_id"),
                retryable=True,
            )
            if attempt == attempts - 1:
                raise exc
            time.sleep(RETRY_BACKOFF * (2 ** attempt))
            continue

        return status, data

    raise PushError("请求重试耗尽")


def fetch_access_token(app_id, client_secret, *, timeout=DEFAULT_TIMEOUT):
    """用 AppID/AppSecret 换取 access_token。"""
    if not app_id or not client_secret:
        raise PushError("缺少 AppID 或 AppSecret（请检查配置或环境变量）")
    url = API_BASE + TOKEN_PATH
    payload = {"appId": app_id, "clientSecret": client_secret}
    headers = {"Content-Type": "application/json"}
    _status, data = _request_with_retry(url, payload, headers, timeout)
    token = data.get("access_token")
    if not token:
        raise PushError(
            f"获取 access_token 失败: code={data.get('code')} message={data.get('message')}",
            err_code=data.get("code"),
        )
    return token, data.get("expires_in")


def build_send_preview(group_openid, content):
    """构造 dry-run 预览；不包含真实 token。"""
    return {
        "method": "POST",
        "url": f"{API_BASE}/v2/groups/{urllib.parse.quote(group_openid, safe='')}/messages",
        "headers": {
            "Authorization": "QQBot <ACCESS_TOKEN>",
            "Content-Type": "application/json; charset=utf-8",
        },
        "body": {"msg_type": 0, "content": content},
    }


def send_group_text(app_id, client_secret, group_openid, content, *, timeout=DEFAULT_TIMEOUT):
    """向指定群发送一条主动纯文本消息。"""
    if not content or not content.strip():
        raise PushError("消息内容为空")
    token, _expires_in = fetch_access_token(app_id, client_secret, timeout=timeout)
    url = f"{API_BASE}/v2/groups/{urllib.parse.quote(group_openid, safe='')}/messages"
    payload = {"msg_type": 0, "content": content}
    headers = {
        "Authorization": f"QQBot {token}",
        "Content-Type": "application/json; charset=utf-8",
    }
    status, data = _request_with_retry(url, payload, headers, timeout)
    if data.get("err_code"):
        raise PushError(
            f"发送失败: err_code={data.get('err_code')} "
            f"message={data.get('message')} trace_id={data.get('trace_id')}",
            err_code=data.get("err_code"),
            trace_id=data.get("trace_id"),
        )
    if status >= 400:
        raise PushError(f"发送失败: HTTP {status}")
    return data


def build_crontab(jobs_path, config_path, *, python=sys.executable,
                  script_path="/app/pushrelay.py", workdir="/app"):
    """把 jobs.json 展开为 busybox crond 可用的 crontab 行。"""
    jobs_file = Path(jobs_path)
    try:
        data = json.loads(jobs_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PushError(f"任务文件不存在: {jobs_file}")
    except json.JSONDecodeError as exc:
        raise PushError(f"任务文件不是合法 JSON: {jobs_file}: {exc}")
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list) or not data["jobs"]:
        raise PushError("jobs.json 需要非空的 jobs 数组")

    raw_config = str(config_path)
    if raw_config.startswith("/"):
        # 容器内 POSIX 绝对路径，原样保留（Windows 上 Path 会把它变成盘符相对路径）
        config_text = raw_config
    else:
        config_file = Path(raw_config)
        if not config_file.is_absolute():
            config_file = config_file.resolve()
        config_text = str(config_file)

    base = jobs_file.resolve().parent
    lines = []
    for index, job in enumerate(data["jobs"]):
        if not isinstance(job, dict):
            raise PushError(f"jobs[{index}] 必须是对象")
        name = str(job.get("name") or f"job-{index}")
        cron = str(job.get("cron") or "").strip()
        fields = cron.split()
        if len(fields) != 5 or not all(_CRON_FIELD_RE.match(field) for field in fields):
            raise PushError(f"jobs[{index}] ({name}) 的 cron 必须是 5 段: {cron!r}")
        group = job.get("group")
        message_file = job.get("messageFile")
        if not group or not message_file:
            raise PushError(f"jobs[{index}] ({name}) 缺少 group 或 messageFile")

        message_path = Path(str(message_file))
        if not message_path.is_absolute():
            message_path = base / message_path
        message_path = message_path.resolve()

        command = (
            f"cd {shlex.quote(str(workdir))} && "
            f"{shlex.quote(str(python))} {shlex.quote(str(script_path))} send "
            f"--config {shlex.quote(config_text)} "
            f"--group {shlex.quote(str(group))} "
            f"--text-file {shlex.quote(str(message_path))} "
            f">> /proc/1/fd/1 2>&1"
        )
        lines.append(f"{cron} {command}")
    return "\n".join(lines) + "\n"


def build_parser():
    parser = argparse.ArgumentParser(prog="pushrelay", description="向指定群主动推送纯文本消息")
    sub = parser.add_subparsers(dest="command", required=True)

    send_parser = sub.add_parser("send", help="发送一条群消息")
    send_parser.add_argument("--config", default=None, help="配置文件路径")
    send_parser.add_argument("--group", default=None, help="配置中的群名称")
    send_parser.add_argument("--group-openid", dest="group_openid", default=None, help="群 openid")
    source = send_parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--text", default=None, help="消息文本")
    source.add_argument("--text-file", dest="text_file", default=None, help="从文件读取消息文本")
    send_parser.add_argument("--dry-run", action="store_true", help="只打印请求结构，不联网")
    send_parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="请求超时秒数")

    cron_parser = sub.add_parser("crontab", help="从 jobs.json 生成 crontab 行")
    cron_parser.add_argument("--jobs", required=True, help="jobs.json 路径")
    cron_parser.add_argument("--config", default=DEFAULT_CONFIG, help="cron 任务使用的配置文件路径")

    return parser


def _read_content(args):
    if args.text is not None:
        content = args.text
    else:
        try:
            content = Path(args.text_file).read_text(encoding="utf-8").rstrip("\r\n")
        except OSError as exc:
            raise PushError(f"读取消息文件失败: {args.text_file}: {exc}")
    if not content or not content.strip():
        raise PushError("消息内容为空")
    return content


def cmd_send(args):
    config = load_config(resolve_config_path(args.config))
    group_openid = resolve_group(config, args.group, args.group_openid)
    content = _read_content(args)

    if args.dry_run:
        preview = build_send_preview(group_openid, content)
        print(json.dumps(preview, ensure_ascii=False, indent=2))
        return 0

    result = send_group_text(
        config.get("appId"),
        config.get("clientSecret"),
        group_openid,
        content,
        timeout=args.timeout,
    )
    label = args.group if args.group else "openid"
    print(f"ok group={label} id={result.get('id')} timestamp={result.get('timestamp')}")
    return 0


def cmd_crontab(args):
    sys.stdout.write(build_crontab(args.jobs, args.config))
    return 0


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "send":
            return cmd_send(args)
        if args.command == "crontab":
            return cmd_crontab(args)
        parser.error("未知子命令")
    except PushError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        _reconfigure = getattr(_stream, "reconfigure", None)
        if _reconfigure is not None:
            try:
                _reconfigure(encoding="utf-8")
            except Exception:
                pass
    sys.exit(main())
