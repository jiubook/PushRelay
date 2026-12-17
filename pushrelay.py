#!/usr/bin/env python3
"""pushrelay：用 AppID/AppSecret 向指定群主动推送纯文本消息的命令行工具。

仅使用 Python 标准库；不做对话、不做 AI、不做常驻轮询。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shlex
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

try:
    import fcntl
except ImportError:  # 仅容器（Linux/Alpine）需要文件锁；Windows 本地单测退化为无锁
    fcntl = None

API_BASE = "https://api.bot.qq.com"
TOKEN_PATH = "/app/getAppAccessToken"
DEFAULT_CONFIG = "/data/config.json"
DEFAULT_INBOX_DIR = "/notify/inbox"
DEFAULT_SENT_DIR = "/notify/sent"
DEFAULT_FAILED_DIR = "/notify/failed"
DEFAULT_DRAIN_LIMIT = 5
DEFAULT_DRAIN_INTERVAL = 1.0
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
        if not isinstance(group_openid, str) or not group_openid.strip():
            raise PushError("--group-openid 必须是非空字符串")
        return group_openid
    if not group:
        raise PushError("必须提供 --group 或 --group-openid")
    groups = config.get("groups") or {}
    if group not in groups:
        raise PushError(f"未知的群名称: {group}")
    openid = groups[group]
    if not isinstance(openid, str) or not openid.strip():
        raise PushError(f"群 {group} 的 group_openid 必须是非空字符串")
    return openid


def resolve_groups(config, groups=None, group_openids=None):
    """解析一组目标群，返回 [(标签, openid), ...]。

    只能按群名称或按 openid 指定，二者不能混用；不同名称指向同一 openid
    或重复 openid 会被拒绝，避免同一条消息重复发到同一群。
    """
    names = [str(group) for group in (groups or []) if group]
    openids = [str(openid) for openid in (group_openids or []) if openid]
    if not names and not openids:
        raise PushError("必须提供 --group 或 --group-openid")
    if names and openids:
        raise PushError("--group 与 --group-openid 不能同时使用")
    if names:
        targets = [(name, resolve_group(config, name, None)) for name in names]
    else:
        targets = [("openid", openid) for openid in openids]
    seen = set()
    for label, openid in targets:
        if not isinstance(openid, str) or not openid.strip():
            raise PushError(f"群 {label} 的 group_openid 必须是非空字符串")
        if openid in seen:
            raise PushError(f"重复的目标群: {label}")
        seen.add(openid)
    return targets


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


def _send_group_payload(token, group_openid, content, *, timeout=DEFAULT_TIMEOUT):
    """用已获取的 token 发送一条主动纯文本消息，避免批量发送时重复取 token。"""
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


def send_group_text(app_id, client_secret, group_openid, content, *, timeout=DEFAULT_TIMEOUT):
    """向指定群发送一条主动纯文本消息。"""
    if not content or not content.strip():
        raise PushError("消息内容为空")
    token, _expires_in = fetch_access_token(app_id, client_secret, timeout=timeout)
    return _send_group_payload(token, group_openid, content, timeout=timeout)


def _move_file(src, dest_dir):
    """把已处理的 inbox 文件移到 sent/failed 目录；重名时加时间戳后缀，不覆盖已有归档。"""
    src = Path(src)
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / src.name
    if target.exists() or target.is_symlink():
        stamp = time.strftime("%Y%m%d%H%M%S")
        target = dest / f"{src.stem}.{stamp}{src.suffix}"
        counter = 1
        while target.exists() or target.is_symlink():
            target = dest / f"{src.stem}.{stamp}-{counter}{src.suffix}"
            counter += 1
    os.replace(src, target)


def _read_inbox_text(path):
    """读取 inbox 消息文本：拒绝符号链接，只接受普通文件。"""
    path = Path(path)
    if path.is_symlink():
        raise OSError("拒绝读取符号链接")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("不是普通文件")
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        return handle.read().rstrip("\r\n")


def _inbox_files(inbox_dir, limit):
    """列出待发文本：按文件名排序，跳过隐藏文件、临时文件与符号链接。"""
    inbox = Path(inbox_dir)
    if not inbox.is_dir():
        raise PushError(f"inbox 目录不存在: {inbox}")
    try:
        entries = list(inbox.iterdir())
    except OSError as exc:
        raise PushError(f"读取 inbox 目录失败: {inbox}: {exc}")
    files = []
    for path in entries:
        if path.name.startswith(".") or path.suffix != ".txt":
            continue
        if path.is_symlink():
            print(f"warn file={path.name}: 跳过符号链接", file=sys.stderr)
            continue
        if path.is_file():
            files.append(path)
    files.sort()
    if limit and limit > 0:
        files = files[:limit]
    return files


_NO_LOCK = object()


def _acquire_drain_lock(inbox_dir):
    """给同一 inbox 的 drain 加排他锁；已有 drain 运行时返回 None。

    锁文件放在 inbox 的同级目录，避免被当成待发消息；放在共享挂载点上，
    这样 cron 容器与手动 `docker compose run` 的容器也会互相排斥。
    """
    if fcntl is None:
        return _NO_LOCK
    inbox = Path(inbox_dir).resolve()
    lock_name = f".{inbox.name}.pushrelay-drain.lock" if inbox.name else ".pushrelay-drain.lock"
    lock_path = inbox.parent / lock_name
    try:
        handle = open(lock_path, "a+", encoding="utf-8")
    except OSError as exc:
        raise PushError(f"创建 drain 锁文件失败: {lock_path}: {exc}")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _release_drain_lock(handle):
    if handle is None or handle is _NO_LOCK:
        return
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        handle.close()


def _inbox_state_dir(inbox_dir):
    """多群发送状态目录：放在 inbox 同级，避免被 drain 当成待发文件。"""
    inbox = Path(inbox_dir).resolve()
    name = inbox.name or "inbox"
    return inbox.parent / f".{name}.pushrelay-state"


def _state_path(state_dir, filename):
    """状态文件名用消息文件名的哈希，避免长文件名超过单级目录项长度限制。"""
    # POSIX 文件名可能包含无法按 UTF-8 解码的字节（surrogateescape），这里按可往返的方式编码
    digest = hashlib.sha256(filename.encode("utf-8", errors="surrogateescape")).hexdigest()
    return Path(state_dir) / f"{digest}.json"


def _content_digest(content):
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _load_state(state_dir, filename, content_digest, target_openids):
    """读取某条消息的状态，返回 (已发送 openid 集合, 是否终态失败, 目标群集合是否变化)。

    状态缺失、损坏、版本不兼容或内容哈希不匹配时按全新消息处理（可能重复发送）；
    目标群集合变化只返回标记，由调用方保留消息与状态，避免用不同目标群误归档。
    """
    try:
        data = json.loads(_state_path(state_dir, filename).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set(), False, False
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"warn file={filename}: 读取多群发送状态失败，将重新发给全部群: {exc}",
              file=sys.stderr)
        return set(), False, False
    if not isinstance(data, dict):
        print(f"warn file={filename}: 多群发送状态格式错误，将重新发给全部群", file=sys.stderr)
        return set(), False, False
    if data.get("file") != filename or data.get("content_sha256") != content_digest:
        print(f"warn file={filename}: 多群发送状态与当前消息不匹配，丢弃旧进度",
              file=sys.stderr)
        return set(), False, False
    sent = data.get("sent")
    failed = data.get("failed")
    targets = data.get("targets")
    if (not isinstance(sent, list)
            or not all(isinstance(value, str) for value in sent)
            or not isinstance(failed, bool)
            or not isinstance(targets, list)
            or not all(isinstance(value, str) for value in targets)):
        print(f"warn file={filename}: 多群发送状态格式错误，将重新发给全部群", file=sys.stderr)
        return set(), False, False
    if set(targets) != set(target_openids):
        return set(), False, True
    return set(sent), failed, False


def _save_state(state_dir, filename, content_digest, target_openids, sent_openids, *,
                failed=False):
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp = state_dir / f".state-{os.getpid()}-{time.time_ns()}.tmp"
    try:
        tmp.write_text(
            json.dumps({
                "file": filename,
                "content_sha256": content_digest,
                "targets": sorted(set(target_openids)),
                "sent": sorted(sent_openids),
                "failed": failed,
            }),
            encoding="utf-8",
        )
        os.replace(tmp, _state_path(state_dir, filename))
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _try_save_state(state_dir, filename, content_digest, target_openids, sent_openids, *,
                    failed=False):
    """保存进度或终态失败；没有可保存内容时跳过，保存失败只报错，文件仍留在 inbox。"""
    if not sent_openids and not failed:
        return
    try:
        _save_state(state_dir, filename, content_digest, target_openids, sent_openids,
                    failed=failed)
    except OSError as exc:
        print(f"error file={filename}: 保存多群发送状态失败，下一轮可能重复发送: {exc}",
              file=sys.stderr)


def _remove_state(state_dir, filename):
    try:
        _state_path(state_dir, filename).unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        print(f"warn file={filename}: 删除多群发送状态失败: {exc}", file=sys.stderr)


def _cleanup_stale_states(inbox, state_dir):
    """清理 inbox 中已不存在（或无法识别）的消息状态文件。"""
    state_dir = Path(state_dir)
    if not state_dir.is_dir():
        return
    try:
        entries = list(state_dir.iterdir())
    except OSError as exc:
        print(f"warn: 读取多群发送状态目录失败: {exc}", file=sys.stderr)
        return
    for entry in entries:
        if entry.suffix != ".json":
            continue
        try:
            data = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            print(f"warn state={entry.name}: 状态文件无法读取，已删除: {exc}", file=sys.stderr)
            stale = True
        else:
            message_name = data.get("file") if isinstance(data, dict) else None
            stale = not (
                isinstance(message_name, str)
                and Path(message_name).name == message_name
                and (Path(inbox) / message_name).is_file()
            )
        if not stale:
            continue
        try:
            entry.unlink()
        except OSError as exc:
            print(f"warn state={entry.name}: 清理过期状态失败: {exc}", file=sys.stderr)


class _SendPacer:
    """在相邻两次发送请求之间等待 interval 秒；多群任务也按请求节流。"""

    def __init__(self, interval):
        self.interval = interval
        self._started = False

    def wait(self):
        if self._started and self.interval > 0:
            time.sleep(self.interval)
        self._started = True


def _print_send_results(path, sent_results):
    for group_label, result in sent_results:
        print(f"ok group={group_label} file={path.name} "
              f"id={result.get('id')} timestamp={result.get('timestamp')}")


def _print_send_errors(path, errors, *, multi, keep_in_inbox):
    for group_label, exc in errors:
        prefix = (f"error group={group_label} file={path.name}" if multi
                  else f"error file={path.name}")
        if exc.retryable and keep_in_inbox:
            suffix = "（保留在 inbox，下一轮重试）"
        elif exc.retryable:
            suffix = "（同批存在不可重试错误，本批按失败处理）"
        else:
            suffix = ""
        print(f"{prefix}: {exc}{suffix}", file=sys.stderr)


def _drain_one(path, token, targets, *, sent_dir, failed_dir, state_dir, timeout,
               stats, pacer):
    """处理单个 inbox 文件：逐个目标群发送，全部成功才归档到 sent。

    部分群暂时失败时把已成功的群写入状态文件并保留在 inbox，下一轮只补发剩余群；
    任一业务错误则把整条消息归档到 failed。pacer 在每次真正发请求前节流。
    """
    try:
        content = _read_inbox_text(path)
    except UnicodeDecodeError as exc:
        stats["failed"] += 1
        print(f"error file={path.name}: 消息文件不是合法 UTF-8: {exc}", file=sys.stderr)
        _remove_state(state_dir, path.name)
        try:
            _move_file(path, failed_dir)
        except OSError as move_exc:
            print(f"error file={path.name}: 移入 failed 失败: {move_exc}", file=sys.stderr)
        return
    except OSError as exc:
        stats["failed"] += 1
        print(f"error file={path.name}: 读取消息文件失败: {exc}（保留在 inbox）", file=sys.stderr)
        return

    if not content.strip():
        stats["failed"] += 1
        print(f"error file={path.name}: 消息内容为空", file=sys.stderr)
        _remove_state(state_dir, path.name)
        try:
            _move_file(path, failed_dir)
        except OSError as exc:
            print(f"error file={path.name}: 移入 failed 失败: {exc}", file=sys.stderr)
        return

    content_digest = _content_digest(content)
    multi = len(targets) > 1
    target_openids = sorted({group_openid for _label, group_openid in targets})
    sent_openids, terminal_failed, targets_changed = _load_state(
        state_dir, path.name, content_digest, target_openids
    )
    if targets_changed:
        # 目标群集合变化时不能按旧进度补发或归档，否则会漏发并删除进度；留给人工确认后处理
        stats["failed"] += 1
        print(
            f"error file={path.name}: 状态记录的目标群集合与当前任务不一致，已保留在 inbox 未归档；"
            "请用原目标群重试，或停止 drain 后人工清理该状态/移出消息",
            file=sys.stderr,
        )
        return
    if terminal_failed:
        print(f"error file={path.name}: 上次存在不可重试发送失败，本轮只补归档到 failed",
              file=sys.stderr)
        try:
            _move_file(path, failed_dir)
        except OSError as exc:
            stats["failed"] += 1
            print(f"error file={path.name}: 移入 failed 失败: {exc}", file=sys.stderr)
            return
        _remove_state(state_dir, path.name)
        stats["failed"] += 1
        return

    sent_results = []
    errors = []
    for group_label, group_openid in targets:
        if group_openid in sent_openids:
            continue
        pacer.wait()
        try:
            result = _send_group_payload(token, group_openid, content, timeout=timeout)
        except PushError as exc:
            errors.append((group_label, exc))
            continue
        sent_openids.add(group_openid)
        sent_results.append((group_label, result))
        if multi:
            # 每成功一个群就落盘，缩短进程在发送后续群前被终止导致重复发送的窗口
            _try_save_state(state_dir, path.name, content_digest, target_openids, sent_openids)

    fatal_errors = any(not exc.retryable for _label, exc in errors)
    retryable_errors = any(exc.retryable for _label, exc in errors)
    if fatal_errors:
        # 业务错误不可重试，整条消息归档失败；已成功的群进度只在归档失败时还需保留
        _print_send_errors(path, errors, multi=multi, keep_in_inbox=False)
        try:
            _move_file(path, failed_dir)
        except OSError as exc:
            stats["failed"] += 1
            print(f"error file={path.name}: 移入 failed 失败: {exc}", file=sys.stderr)
            _try_save_state(state_dir, path.name, content_digest, target_openids, sent_openids,
                            failed=True)
            _print_send_results(path, sent_results)
            return
        _remove_state(state_dir, path.name)
        stats["failed"] += 1
        _print_send_results(path, sent_results)
        return

    if retryable_errors:
        _print_send_errors(path, errors, multi=multi, keep_in_inbox=True)
        stats["deferred"] += 1
        _try_save_state(state_dir, path.name, content_digest, target_openids, sent_openids)
        _print_send_results(path, sent_results)
        return

    try:
        _move_file(path, sent_dir)
    except OSError as exc:
        # 已发出但归档失败：文件仍在 inbox，下一轮按状态文件只补归档，避免重复发送
        stats["failed"] += 1
        print(f"error file={path.name}: 已发送但移入 sent 失败，下一轮会按发送状态补归档: {exc}",
              file=sys.stderr)
        _try_save_state(state_dir, path.name, content_digest, target_openids, sent_openids)
        _print_send_results(path, sent_results)
        return
    _remove_state(state_dir, path.name)
    stats["sent"] += 1
    _print_send_results(path, sent_results)


def _normalize_targets(group_targets, group_label):
    if isinstance(group_targets, str):
        return [(str(group_label), group_targets)]
    targets = [(str(label), str(openid)) for label, openid in group_targets]
    if not targets:
        raise PushError("至少需要一个目标群")
    return targets


def drain_inbox(app_id, client_secret, group_targets, *, inbox_dir=DEFAULT_INBOX_DIR,
                sent_dir=DEFAULT_SENT_DIR, failed_dir=DEFAULT_FAILED_DIR,
                limit=DEFAULT_DRAIN_LIMIT, interval=DEFAULT_DRAIN_INTERVAL,
                timeout=DEFAULT_TIMEOUT, dry_run=False, group_label="openid"):
    """扫描 inbox 逐条发送：全部目标群成功移 sent，业务错误移 failed，网络错误留在 inbox 下轮重试。

    group_targets 是 (标签, openid) 序列；也接受单个 openid 字符串（标签用 group_label），
    以兼容单群调用。
    """
    if limit < 0:
        raise PushError("limit 不能为负数")
    if not math.isfinite(interval) or interval < 0:
        raise PushError("interval 必须是非负有限数")
    targets = _normalize_targets(group_targets, group_label)
    inbox = Path(inbox_dir)
    if not inbox.is_dir():
        raise PushError(f"inbox 目录不存在: {inbox}")
    inbox_real = os.path.normcase(str(inbox.resolve()))
    for label, archive_dir in (("sent", sent_dir), ("failed", failed_dir)):
        if inbox_real == os.path.normcase(str(Path(archive_dir).resolve())):
            raise PushError(f"inbox 与 {label} 归档目录不能相同: {inbox_dir}")
    state_dir = _inbox_state_dir(inbox_dir)

    if dry_run:
        files = _inbox_files(inbox_dir, limit)
        stats = {"total": len(files), "sent": 0, "failed": 0, "deferred": 0}
        for path in files:
            try:
                content = _read_inbox_text(path)
            except (OSError, UnicodeDecodeError) as exc:
                print(f"error file={path.name}: 读取消息文件失败: {exc}", file=sys.stderr)
                continue
            if not content.strip():
                print(f"error file={path.name}: 消息内容为空", file=sys.stderr)
                continue
            for label, openid in targets:
                preview = build_send_preview(openid, content)
                preview["group"] = label
                preview["file"] = path.name
                print(json.dumps(preview, ensure_ascii=False, indent=2))
        return stats

    lock = _acquire_drain_lock(inbox_dir)
    if lock is None:
        return {"total": 0, "sent": 0, "failed": 0, "deferred": 0, "skipped": True}
    try:
        _cleanup_stale_states(inbox, state_dir)
        files = _inbox_files(inbox_dir, limit)
        stats = {"total": len(files), "sent": 0, "failed": 0, "deferred": 0}
        if not files:
            return stats

        token, _expires_in = fetch_access_token(app_id, client_secret, timeout=timeout)
        pacer = _SendPacer(interval)
        for path in files:
            _drain_one(
                path, token, targets,
                sent_dir=sent_dir, failed_dir=failed_dir, state_dir=state_dir,
                timeout=timeout, stats=stats, pacer=pacer,
            )
        return stats
    finally:
        _release_drain_lock(lock)


def _normalize_job_path(value, workdir):
    """按命令的 workdir 解析 jobs.json 中的目录路径并解析符号链接，用于判断是否指向同一 inbox。"""
    text = str(value)
    if not os.path.isabs(text):
        text = os.path.join(str(workdir), text)
    return os.path.realpath(text)


def _job_group_names(job, index, name):
    """读取任务的群目标：group（字符串）或 groups（非空字符串数组），二选一。"""
    group = job.get("group")
    if "groups" in job:
        groups = job.get("groups")
        if "group" in job:
            raise PushError(f"jobs[{index}] ({name}) 不能同时指定 group 与 groups")
        if not isinstance(groups, list) or not groups:
            raise PushError(f"jobs[{index}] ({name}) 的 groups 必须是非空字符串数组")
        names = []
        for value in groups:
            if not isinstance(value, str) or not value.strip():
                raise PushError(f"jobs[{index}] ({name}) 的 groups 每项必须是非空字符串")
            names.append(value)
        if len(set(names)) != len(names):
            raise PushError(f"jobs[{index}] ({name}) 的 groups 不能重复指定同一个群")
        return names
    if not group:
        raise PushError(f"jobs[{index}] ({name}) 缺少 group 或 groups")
    return [str(group)]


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
    inbox_owners = {}
    for index, job in enumerate(data["jobs"]):
        if not isinstance(job, dict):
            raise PushError(f"jobs[{index}] 必须是对象")
        name = str(job.get("name") or f"job-{index}")
        cron = str(job.get("cron") or "").strip()
        fields = cron.split()
        if len(fields) != 5 or not all(_CRON_FIELD_RE.match(field) for field in fields):
            raise PushError(f"jobs[{index}] ({name}) 的 cron 必须是 5 段: {cron!r}")
        group_names = _job_group_names(job, index, name)
        job_type = str(job.get("type") or "message").strip().lower()

        if job_type == "message":
            message_file = job.get("messageFile")
            if not message_file:
                raise PushError(f"jobs[{index}] ({name}) 缺少 messageFile")

            message_path = Path(str(message_file))
            if not message_path.is_absolute():
                message_path = base / message_path
            message_path = message_path.resolve()

            # 每个群单独起一个 send，某个群失败不影响其他群；消息文件只读不消费
            for group in group_names:
                command = (
                    f"cd {shlex.quote(str(workdir))} && "
                    f"{shlex.quote(str(python))} {shlex.quote(str(script_path))} send "
                    f"--config {shlex.quote(config_text)} "
                    f"--group {shlex.quote(str(group))} "
                    f"--text-file {shlex.quote(str(message_path))} "
                    f">> /proc/1/fd/1 2>&1"
                )
                lines.append(f"{cron} {command}")
        elif job_type == "inbox":
            if job.get("messageFile"):
                raise PushError(
                    f"jobs[{index}] ({name}) 同时指定了 type=inbox 与 messageFile，意图不明确；"
                    "请删除 messageFile 或显式改为 type=message"
                )
            inbox = str(job.get("inbox") or DEFAULT_INBOX_DIR)
            sent = str(job.get("sent") or DEFAULT_SENT_DIR)
            failed = str(job.get("failed") or DEFAULT_FAILED_DIR)
            try:
                limit = int(job.get("limit", DEFAULT_DRAIN_LIMIT))
                interval = float(job.get("interval", DEFAULT_DRAIN_INTERVAL))
            except (TypeError, ValueError) as exc:
                raise PushError(f"jobs[{index}] ({name}) 的 limit/interval 必须是数字")
            if limit < 0 or interval < 0:
                raise PushError(f"jobs[{index}] ({name}) 的 limit/interval 不能为负")
            if not math.isfinite(interval):
                raise PushError(f"jobs[{index}] ({name}) 的 interval 必须是有限数")

            targets = frozenset(group_names)
            inbox_key = _normalize_job_path(inbox, workdir)
            owner = inbox_owners.get(inbox_key)
            if owner is not None and owner != targets:
                raise PushError(
                    f"jobs[{index}] ({name}) 的 inbox {inbox} 已绑定群 "
                    f"{', '.join(sorted(owner))}，不能再配给群 "
                    f"{', '.join(group_names)}；不同群请使用独立目录"
                )
            inbox_owners[inbox_key] = targets

            group_flags = " ".join(f"--group {shlex.quote(str(group))}" for group in group_names)
            command = (
                f"cd {shlex.quote(str(workdir))} && "
                f"{shlex.quote(str(python))} {shlex.quote(str(script_path))} drain "
                f"--config {shlex.quote(config_text)} "
                f"{group_flags} "
                f"--inbox {shlex.quote(inbox)} "
                f"--sent {shlex.quote(sent)} "
                f"--failed {shlex.quote(failed)} "
                f"--limit {limit} "
                f"--interval {interval:g} "
                f">> /proc/1/fd/1 2>&1"
            )
            lines.append(f"{cron} {command}")
        else:
            raise PushError(f"jobs[{index}] ({name}) 的 type 未知: {job_type}")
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

    drain_parser = sub.add_parser("drain", help="扫描 inbox 目录，逐条发送并归档")
    drain_parser.add_argument("--config", default=None, help="配置文件路径")
    drain_parser.add_argument("--group", action="append", default=None,
                              help="配置中的群名称，可重复指定多个")
    drain_parser.add_argument("--group-openid", dest="group_openid", action="append", default=None,
                              help="群 openid，可重复指定多个")
    drain_parser.add_argument("--inbox", default=DEFAULT_INBOX_DIR, help="待发消息目录")
    drain_parser.add_argument("--sent", default=DEFAULT_SENT_DIR, help="发送成功归档目录")
    drain_parser.add_argument("--failed", default=DEFAULT_FAILED_DIR, help="发送失败归档目录")
    drain_parser.add_argument("--limit", type=int, default=DEFAULT_DRAIN_LIMIT,
                              help="单次最多发送条数（0=不限）")
    drain_parser.add_argument("--interval", type=float, default=DEFAULT_DRAIN_INTERVAL,
                              help="相邻两次发送请求之间的等待秒数（多群任务也生效）")
    drain_parser.add_argument("--dry-run", action="store_true", help="只打印请求结构，不联网")
    drain_parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="请求超时秒数")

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


def cmd_drain(args):
    config = load_config(resolve_config_path(args.config))
    targets = resolve_groups(config, args.group, args.group_openid)
    stats = drain_inbox(
        config.get("appId"),
        config.get("clientSecret"),
        targets,
        inbox_dir=args.inbox,
        sent_dir=args.sent,
        failed_dir=args.failed,
        limit=args.limit,
        interval=args.interval,
        timeout=args.timeout,
        dry_run=args.dry_run,
    )
    if stats.get("skipped"):
        print("drain: 已有另一个 drain 在运行，跳过本轮")
        return 0
    if stats["total"] == 0:
        print("drain: inbox 为空")
        return 0
    print(f"drain: 共 {stats['total']} 条，已发 {stats['sent']}，"
          f"失败 {stats['failed']}，待重试 {stats['deferred']}")
    return 1 if (stats["failed"] or stats["deferred"]) else 0


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "send":
            return cmd_send(args)
        if args.command == "crontab":
            return cmd_crontab(args)
        if args.command == "drain":
            return cmd_drain(args)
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
