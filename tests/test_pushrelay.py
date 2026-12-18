"""pushrelay 单测：全程 mock，不联网、不读取真实凭据。"""

import io
import json
import os
import shlex
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pushrelay  # noqa: E402


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def write_config(path, groups):
    write_json(
        path,
        {"appId": "YOUR_APP_ID", "clientSecret": "YOUR_APP_SECRET", "groups": groups},
    )


class ConfigAndGroupTests(unittest.TestCase):
    def test_resolve_group_by_name(self):
        config = {"groups": {"daily": "G1"}}
        self.assertEqual(pushrelay.resolve_group(config, "daily", None), "G1")

    def test_group_openid_overrides_name(self):
        config = {"groups": {"daily": "G1"}}
        self.assertEqual(pushrelay.resolve_group(config, "daily", "G2"), "G2")

    def test_unknown_group_raises(self):
        with self.assertRaises(pushrelay.PushError):
            pushrelay.resolve_group({"groups": {}}, "nope", None)

    def test_resolve_groups_by_names(self):
        config = {"groups": {"daily": "G1", "news": "G2"}}
        self.assertEqual(
            pushrelay.resolve_groups(config, ["daily", "news"], None),
            [("daily", "G1"), ("news", "G2")],
        )

    def test_resolve_groups_requires_exactly_one_source(self):
        config = {"groups": {"daily": "G1"}}
        with self.assertRaises(pushrelay.PushError):
            pushrelay.resolve_groups(config, [], None)
        with self.assertRaises(pushrelay.PushError):
            pushrelay.resolve_groups(config, ["daily"], ["G1"])

    def test_resolve_groups_dedupes_duplicate_openids(self):
        config = {"groups": {"daily": "G1", "alias": "G1"}}
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(
                pushrelay.resolve_groups(config, ["daily", "alias"], None),
                [("daily", "G1")],
            )
            self.assertEqual(
                pushrelay.resolve_groups(config, None, ["G1", "G1"]),
                [("openid", "G1")],
            )
        self.assertIn("已忽略重复目标", err.getvalue())

    def test_resolve_groups_rejects_empty_or_padded_args(self):
        config = {"groups": {"daily": "G1"}}
        for names, openids in (
            (["daily", ""], None),
            (None, ["G1", ""]),
            (["   "], None),
            (None, ["   "]),
            ([" daily "], None),
            (None, [" G1 "]),
        ):
            with self.subTest(names=names, openids=openids):
                with self.assertRaises(pushrelay.PushError):
                    pushrelay.resolve_groups(config, names, openids)

    def test_resolve_group_rejects_non_string_or_blank_openid(self):
        config = {"groups": {"daily": 123, "blank": " ", "padded": " G1 "}}
        for name in ("daily", "blank", "padded"):
            with self.subTest(name=name):
                with self.assertRaises(pushrelay.PushError):
                    pushrelay.resolve_group(config, name, None)
                with self.assertRaises(pushrelay.PushError):
                    pushrelay.resolve_groups(config, [name], None)
        with self.assertRaises(pushrelay.PushError):
            pushrelay.resolve_group({"groups": {"daily": "G1"}}, None, " G1 ")

    def test_env_overrides_config_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            write_json(config_path, {"appId": "file-id", "clientSecret": "file-secret", "groups": {}})
            with mock.patch.dict(os.environ, {"PUSHRELAY_APP_ID": "env-id"}, clear=False):
                config = pushrelay.load_config(config_path)
            self.assertEqual(config["appId"], "env-id")
            self.assertEqual(config["clientSecret"], "file-secret")

    def test_missing_config_without_env_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope.json"
            with mock.patch.dict(
                os.environ, {"PUSHRELAY_APP_ID": "", "PUSHRELAY_APP_SECRET": ""}, clear=False
            ):
                with self.assertRaises(pushrelay.PushError):
                    pushrelay.load_config(missing)


class TokenTests(unittest.TestCase):
    def test_fetch_token_success(self):
        with mock.patch.object(
            pushrelay, "_request_with_retry", return_value=(200, {"access_token": "tok", "expires_in": "7200"})
        ):
            token, expires = pushrelay.fetch_access_token("app", "secret")
        self.assertEqual(token, "tok")
        self.assertEqual(expires, "7200")

    def test_fetch_token_error_by_code(self):
        with mock.patch.object(
            pushrelay,
            "_request_with_retry",
            return_value=(200, {"code": 100016, "message": "invalid appid or secret"}),
        ):
            with self.assertRaises(pushrelay.PushError) as ctx:
                pushrelay.fetch_access_token("app", "secret")
        self.assertEqual(ctx.exception.err_code, 100016)
        self.assertIn("invalid appid or secret", str(ctx.exception))


class SendTests(unittest.TestCase):
    def test_send_payload_is_active_text_message(self):
        with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
            with mock.patch.object(
                pushrelay,
                "_request_with_retry",
                return_value=(200, {"id": "m1", "timestamp": "t1"}),
            ) as request:
                result = pushrelay.send_group_text("app", "secret", "G1", "hello")
        self.assertEqual(result["id"], "m1")
        url, payload, headers, _timeout = request.call_args.args
        self.assertEqual(url, "https://api.bot.qq.com/v2/groups/G1/messages")
        self.assertEqual(payload, {"msg_type": 0, "content": "hello"})
        self.assertNotIn("msg_id", payload)
        self.assertNotIn("event_id", payload)
        self.assertEqual(headers["Authorization"], "QQBot tok")

    def test_business_err_code_raises_with_code(self):
        with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
            with mock.patch.object(
                pushrelay,
                "_request_with_retry",
                return_value=(200, {"err_code": 40034105, "message": "no permission", "trace_id": "tr"}),
            ):
                with self.assertRaises(pushrelay.PushError) as ctx:
                    pushrelay.send_group_text("app", "secret", "G1", "hello")
        self.assertEqual(ctx.exception.err_code, 40034105)
        self.assertEqual(ctx.exception.trace_id, "tr")
        self.assertIn("40034105", str(ctx.exception))

    def test_empty_content_raises_without_request(self):
        with mock.patch.object(pushrelay, "_request_with_retry", side_effect=AssertionError("不应联网")):
            with self.assertRaises(pushrelay.PushError):
                pushrelay.send_group_text("app", "secret", "G1", "   ")


class RetryTests(unittest.TestCase):
    def test_retry_on_5xx_then_success(self):
        responses = [(502, {"message": "bad gateway"}), (200, {"ok": 1})]
        with mock.patch.object(pushrelay, "_http_json", side_effect=responses):
            with mock.patch.object(pushrelay, "RETRY_BACKOFF", 0.0):
                status, data = pushrelay._request_with_retry("u", {}, {}, 1.0)
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": 1})

    def test_no_retry_on_4xx(self):
        with mock.patch.object(pushrelay, "_http_json", return_value=(400, {"err_code": 123})) as http:
            with mock.patch.object(pushrelay, "RETRY_BACKOFF", 0.0):
                status, _data = pushrelay._request_with_retry("u", {}, {}, 1.0)
        self.assertEqual(status, 400)
        self.assertEqual(http.call_count, 1)

    def test_network_error_retries_then_raises(self):
        error = pushrelay.PushError("boom", retryable=True)
        with mock.patch.object(pushrelay, "_http_json", side_effect=error) as http:
            with mock.patch.object(pushrelay, "RETRY_BACKOFF", 0.0):
                with self.assertRaises(pushrelay.PushError):
                    pushrelay._request_with_retry("u", {}, {}, 1.0)
        self.assertEqual(http.call_count, pushrelay.MAX_RETRIES + 1)


class DryRunTests(unittest.TestCase):
    def test_preview_contains_no_real_token(self):
        preview = pushrelay.build_send_preview("G1", "hello")
        self.assertEqual(preview["headers"]["Authorization"], "QQBot <ACCESS_TOKEN>")
        self.assertEqual(preview["body"], {"msg_type": 0, "content": "hello"})
        self.assertNotIn("msg_id", preview["body"])

    def test_cli_dry_run_makes_no_network_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            write_json(
                config_path,
                {"appId": "YOUR_APP_ID", "clientSecret": "YOUR_APP_SECRET", "groups": {"daily": "GROUP_G1"}},
            )
            out = io.StringIO()
            with mock.patch.dict(
                os.environ, {"PUSHRELAY_APP_ID": "", "PUSHRELAY_APP_SECRET": ""}, clear=False
            ):
                with mock.patch.object(pushrelay, "_http_json", side_effect=AssertionError("不应联网")):
                    with redirect_stdout(out):
                        code = pushrelay.main(
                            ["send", "--dry-run", "--config", str(config_path), "--group", "daily", "--text", "hello"]
                        )
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("POST", text)
        self.assertIn("hello", text)
        self.assertNotIn("YOUR_APP_SECRET", text)


class DrainTests(unittest.TestCase):
    def _config_file(self, tmp):
        path = Path(tmp) / "config.json"
        write_json(
            path,
            {"appId": "YOUR_APP_ID", "clientSecret": "YOUR_APP_SECRET", "groups": {"news": "GROUP_G1"}},
        )
        return path

    def _dirs(self, tmp):
        root = Path(tmp)
        inbox = root / "inbox"
        inbox.mkdir()
        return inbox, root / "sent", root / "failed"

    def test_drain_sends_in_order_moves_to_sent_and_reuses_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "b.txt").write_text("msg b\n", encoding="utf-8")
            (inbox / "a.txt").write_text("msg a\n", encoding="utf-8")
            (inbox / ".hidden.txt").write_text("hidden", encoding="utf-8")
            (inbox / "note.tmp").write_text("tmp", encoding="utf-8")
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)) as token:
                with mock.patch.object(
                    pushrelay,
                    "_send_group_payload",
                    side_effect=[{"id": "m1", "timestamp": "t1"}, {"id": "m2", "timestamp": "t2"}],
                ) as send:
                    stats = pushrelay.drain_inbox(
                        "app", "secret", "G1", inbox_dir=str(inbox),
                        sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                    )
            self.assertEqual(stats, {"total": 2, "sent": 2, "failed": 0, "deferred": 0})
            self.assertEqual(token.call_count, 1)
            self.assertEqual([call.args[2] for call in send.call_args_list], ["msg a", "msg b"])
            self.assertEqual([path.name for path in sorted(sent.iterdir())], ["a.txt", "b.txt"])
            self.assertTrue((inbox / ".hidden.txt").exists())
            self.assertTrue((inbox / "note.tmp").exists())

    def test_drain_limit_and_interval(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            for name in ("a.txt", "b.txt", "c.txt"):
                (inbox / name).write_text(name, encoding="utf-8")
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload", return_value={"id": "m", "timestamp": "t"}
                ) as send:
                    stats = pushrelay.drain_inbox(
                        "app", "secret", "G1", inbox_dir=str(inbox), sent_dir=str(sent),
                        failed_dir=str(failed), limit=2, interval=0,
                    )
            self.assertEqual(stats["sent"], 2)
            self.assertEqual(send.call_count, 2)
            self.assertEqual([path.name for path in inbox.iterdir()], ["c.txt"])
            self.assertEqual([path.name for path in sorted(sent.iterdir())], ["a.txt", "b.txt"])

    def test_business_error_moves_to_failed_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("a", encoding="utf-8")
            (inbox / "b.txt").write_text("b", encoding="utf-8")
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay,
                    "_send_group_payload",
                    side_effect=[pushrelay.PushError("bad", err_code=40034105), {"id": "m", "timestamp": "t"}],
                ):
                    stats = pushrelay.drain_inbox(
                        "app", "secret", "G1", inbox_dir=str(inbox),
                        sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                    )
            self.assertEqual(stats["sent"], 1)
            self.assertEqual(stats["failed"], 1)
            self.assertEqual(stats["deferred"], 0)
            self.assertEqual([path.name for path in failed.iterdir()], ["a.txt"])
            self.assertEqual([path.name for path in sent.iterdir()], ["b.txt"])
            self.assertFalse((inbox / "a.txt").exists())

    def test_retryable_error_keeps_file_in_inbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("a", encoding="utf-8")
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload", side_effect=pushrelay.PushError("net", retryable=True)
                ):
                    stats = pushrelay.drain_inbox(
                        "app", "secret", "G1", inbox_dir=str(inbox),
                        sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                    )
            self.assertEqual(stats["deferred"], 1)
            self.assertEqual(stats["failed"], 0)
            self.assertTrue((inbox / "a.txt").exists())
            self.assertFalse(sent.exists())
            self.assertFalse(failed.exists())

    def test_empty_file_moves_to_failed_without_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text(" \n", encoding="utf-8")
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(pushrelay, "_send_group_payload", side_effect=AssertionError("不应发送")):
                    stats = pushrelay.drain_inbox(
                        "app", "secret", "G1", inbox_dir=str(inbox),
                        sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                    )
            self.assertEqual(stats["failed"], 1)
            self.assertEqual([path.name for path in failed.iterdir()], ["a.txt"])

    def test_missing_inbox_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope"
            with self.assertRaises(pushrelay.PushError):
                pushrelay.drain_inbox(
                    "app", "secret", "G1", inbox_dir=str(missing),
                    sent_dir=str(Path(tmp) / "sent"), failed_dir=str(Path(tmp) / "failed"),
                )

    def test_negative_limit_or_interval_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            with self.assertRaises(pushrelay.PushError):
                pushrelay.drain_inbox(
                    "app", "secret", "G1", inbox_dir=str(inbox),
                    sent_dir=str(sent), failed_dir=str(failed), limit=-1,
                )
            with self.assertRaises(pushrelay.PushError):
                pushrelay.drain_inbox(
                    "app", "secret", "G1", inbox_dir=str(inbox),
                    sent_dir=str(sent), failed_dir=str(failed), interval=-1,
                )

    def test_dry_run_makes_no_network_or_file_moves(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = self._config_file(tmp)
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("hello", encoding="utf-8")
            out = io.StringIO()
            with mock.patch.dict(
                os.environ, {"PUSHRELAY_APP_ID": "", "PUSHRELAY_APP_SECRET": ""}, clear=False
            ):
                with mock.patch.object(pushrelay, "_http_json", side_effect=AssertionError("不应联网")):
                    with redirect_stdout(out):
                        code = pushrelay.main([
                            "drain", "--dry-run", "--config", str(config_path), "--group", "news",
                            "--inbox", str(inbox), "--sent", str(sent), "--failed", str(failed),
                        ])
            self.assertEqual(code, 0)
            self.assertIn("hello", out.getvalue())
            self.assertNotIn("YOUR_APP_SECRET", out.getvalue())
            self.assertTrue((inbox / "a.txt").exists())
            self.assertFalse(sent.exists())
            self.assertFalse(failed.exists())

    def test_symlink_in_inbox_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            secret = Path(tmp) / "secret.txt"
            secret.write_text("SECRET-VALUE", encoding="utf-8")
            link = inbox / "leak.txt"
            try:
                link.symlink_to(secret)
            except (OSError, NotImplementedError):
                self.skipTest("当前环境不支持符号链接")
            with mock.patch.object(
                pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
            ):
                with mock.patch.object(
                    pushrelay, "_send_group_payload", side_effect=AssertionError("不应发送")
                ):
                    with redirect_stderr(io.StringIO()):
                        stats = pushrelay.drain_inbox(
                            "app", "secret", "G1", inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats["total"], 0)
            self.assertTrue(link.is_symlink())
            self.assertFalse(sent.exists())

    def test_concurrent_drain_skips_when_lock_busy(self):
        class BusyFcntl:
            LOCK_EX = 2
            LOCK_NB = 4
            LOCK_UN = 8

            @staticmethod
            def flock(fd, op):
                raise OSError("lock held")

        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("a", encoding="utf-8")
            with mock.patch.object(pushrelay, "fcntl", BusyFcntl()):
                with mock.patch.object(
                    pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
                ):
                    with mock.patch.object(
                        pushrelay, "_send_group_payload", side_effect=AssertionError("不应发送")
                    ):
                        stats = pushrelay.drain_inbox(
                            "app", "secret", "G1", inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertTrue(stats.get("skipped"))
            self.assertTrue((inbox / "a.txt").exists())

    @unittest.skipIf(pushrelay.fcntl is None, "需要 POSIX flock")
    def test_real_flock_blocks_second_drain(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("a", encoding="utf-8")
            handle = pushrelay._acquire_drain_lock(inbox)
            try:
                with mock.patch.object(
                    pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
                ):
                    stats = pushrelay.drain_inbox(
                        "app", "secret", "G1", inbox_dir=str(inbox),
                        sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                    )
                self.assertTrue(stats.get("skipped"))
            finally:
                pushrelay._release_drain_lock(handle)

    @unittest.skipIf(pushrelay.fcntl is None, "需要 POSIX flock")
    def test_sibling_inboxes_use_independent_locks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "inbox-a"
            second = root / "inbox-b"
            first.mkdir()
            second.mkdir()
            handle_a = pushrelay._acquire_drain_lock(first)
            handle_b = pushrelay._acquire_drain_lock(second)
            try:
                self.assertIsNotNone(handle_a)
                self.assertIsNotNone(handle_b)
                self.assertTrue((root / ".inbox-a.pushrelay-drain.lock").exists())
                self.assertTrue((root / ".inbox-b.pushrelay-drain.lock").exists())
                self.assertIsNone(pushrelay._acquire_drain_lock(first))
            finally:
                pushrelay._release_drain_lock(handle_a)
                pushrelay._release_drain_lock(handle_b)

    def test_invalid_utf8_moves_to_failed_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_bytes(b"\xff\xfe")
            (inbox / "b.txt").write_text("ok", encoding="utf-8")
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload", return_value={"id": "m", "timestamp": "t"}
                ) as send:
                    stats = pushrelay.drain_inbox(
                        "app", "secret", "G1", inbox_dir=str(inbox),
                        sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                    )
            self.assertEqual(stats, {"total": 2, "sent": 1, "failed": 1, "deferred": 0})
            self.assertEqual([path.name for path in failed.iterdir()], ["a.txt"])
            self.assertEqual([path.name for path in sent.iterdir()], ["b.txt"])
            self.assertEqual(send.call_count, 1)

    def test_interval_applied_after_failed_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("a", encoding="utf-8")
            (inbox / "b.txt").write_text("b", encoding="utf-8")
            events = []
            responses = iter([
                (200, {"err_code": 40034105, "message": "no permission"}),
                (200, {"id": "m", "timestamp": "t"}),
            ])

            def fake_http(url, payload, headers, timeout):
                events.append("post")
                return next(responses)

            def fake_sleep(seconds):
                events.append(f"sleep:{seconds:g}")

            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(pushrelay, "_http_json", side_effect=fake_http):
                    with mock.patch.object(pushrelay.time, "sleep", side_effect=fake_sleep):
                        stats = pushrelay.drain_inbox(
                            "app", "secret", "G1", inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=2.5,
                        )
            self.assertEqual(stats["sent"], 1)
            self.assertEqual(stats["failed"], 1)
            self.assertEqual(events, ["post", "sleep:2.5", "post"])

    def test_non_finite_interval_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            for bad in (float("nan"), float("inf"), float("-inf")):
                with self.assertRaises(pushrelay.PushError):
                    pushrelay.drain_inbox(
                        "app", "secret", "G1", inbox_dir=str(inbox),
                        sent_dir=str(sent), failed_dir=str(failed), interval=bad,
                    )

    def test_archive_collision_does_not_overwrite_existing_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            sent.mkdir()
            (sent / "a.txt").write_text("old", encoding="utf-8")
            (inbox / "a.txt").write_text("new msg", encoding="utf-8")
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload", return_value={"id": "m", "timestamp": "t"}
                ):
                    stats = pushrelay.drain_inbox(
                        "app", "secret", "G1", inbox_dir=str(inbox),
                        sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                    )
            self.assertEqual(stats["sent"], 1)
            self.assertEqual((sent / "a.txt").read_text(encoding="utf-8"), "old")
            archived = [path for path in sent.iterdir() if path.name != "a.txt"]
            self.assertEqual(len(archived), 1)
            self.assertEqual(archived[0].read_text(encoding="utf-8"), "new msg")

    def test_same_inbox_and_archive_dir_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            with self.assertRaises(pushrelay.PushError):
                pushrelay.drain_inbox(
                    "app", "secret", "G1", inbox_dir=str(inbox),
                    sent_dir=str(inbox), failed_dir=str(failed),
                )
            with self.assertRaises(pushrelay.PushError):
                pushrelay.drain_inbox(
                    "app", "secret", "G1", inbox_dir=str(inbox),
                    sent_dir=str(sent), failed_dir=str(inbox),
                )

    def test_dry_run_skips_empty_file_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text(" \n", encoding="utf-8")
            (inbox / "b.txt").write_text("hello", encoding="utf-8")
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                stats = pushrelay.drain_inbox(
                    "app", "secret", "G1", inbox_dir=str(inbox), sent_dir=str(sent),
                    failed_dir=str(failed), dry_run=True,
                )
            self.assertEqual(stats["total"], 2)
            self.assertIn("hello", out.getvalue())
            self.assertEqual(out.getvalue().count('"method": "POST"'), 1)
            self.assertIn("消息内容为空", err.getvalue())

    def test_multi_group_sends_to_all_targets_and_moves_to_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            out = io.StringIO()
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)) as token:
                with mock.patch.object(
                    pushrelay,
                    "_send_group_payload",
                    side_effect=[{"id": "m1", "timestamp": "t1"},
                                 {"id": "m2", "timestamp": "t2"}],
                ) as send:
                    with redirect_stdout(out):
                        stats = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats, {"total": 1, "sent": 1, "failed": 0, "deferred": 0})
            self.assertEqual(token.call_count, 1)
            self.assertEqual([call.args[1] for call in send.call_args_list], ["G1", "G2"])
            self.assertEqual([path.name for path in sent.iterdir()], ["a.txt"])
            self.assertIn("ok group=g1", out.getvalue())
            self.assertIn("ok group=g2", out.getvalue())

    def test_multi_group_partial_retryable_failure_resumes_only_remaining(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay,
                    "_send_group_payload",
                    side_effect=[{"id": "m1", "timestamp": "t1"},
                                 pushrelay.PushError("net", retryable=True)],
                ) as first:
                    with redirect_stderr(io.StringIO()):
                        stats = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats["deferred"], 1)
            self.assertTrue((inbox / "a.txt").exists())
            self.assertEqual([call.args[1] for call in first.call_args_list], ["G1", "G2"])
            state_dir = Path(tmp) / ".inbox.pushrelay-state"
            state_files = [path for path in state_dir.iterdir() if path.suffix == ".json"]
            self.assertEqual(len(state_files), 1)
            state = json.loads(state_files[0].read_text(encoding="utf-8"))
            self.assertEqual(state["sent"], ["G1"])

            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m2", "timestamp": "t2"},
                ) as second:
                    stats2 = pushrelay.drain_inbox(
                        "app", "secret", targets, inbox_dir=str(inbox),
                        sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                    )
            self.assertEqual(stats2["sent"], 1)
            self.assertEqual([call.args[1] for call in second.call_args_list], ["G2"])
            self.assertTrue((sent / "a.txt").exists())
            self.assertFalse(state_files[0].exists())

    def test_multi_group_non_retryable_failure_tries_all_and_archives_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2"), ("g3", "G3")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay,
                    "_send_group_payload",
                    side_effect=[{"id": "m1", "timestamp": "t1"},
                                 pushrelay.PushError("bad", err_code=40034105),
                                 {"id": "m3", "timestamp": "t3"}],
                ) as send:
                    with redirect_stderr(io.StringIO()):
                        stats = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats["failed"], 1)
            self.assertEqual([call.args[1] for call in send.call_args_list], ["G1", "G2", "G3"])
            self.assertEqual([path.name for path in failed.iterdir()], ["a.txt"])
            self.assertFalse(sent.exists())

    def test_multi_group_interval_applied_between_group_sends(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            events = []
            responses = iter([
                (200, {"id": "m1", "timestamp": "t1"}),
                (200, {"id": "m2", "timestamp": "t2"}),
            ])

            def fake_http(url, payload, headers, timeout):
                events.append("post")
                return next(responses)

            def fake_sleep(seconds):
                events.append(f"sleep:{seconds:g}")

            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(pushrelay, "_http_json", side_effect=fake_http):
                    with mock.patch.object(pushrelay.time, "sleep", side_effect=fake_sleep):
                        stats = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=2.5,
                        )
            self.assertEqual(stats["sent"], 1)
            self.assertEqual(events, ["post", "sleep:2.5", "post"])

    def test_interval_applied_before_retry_post(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            events = []
            responses = iter([
                (429, {"message": "rate limited"}),
                (200, {"id": "m", "timestamp": "t"}),
            ])

            def fake_http(url, payload, headers, timeout):
                events.append("post")
                return next(responses)

            def fake_sleep(seconds):
                events.append(f"sleep:{seconds:g}")

            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(pushrelay, "_http_json", side_effect=fake_http):
                    with mock.patch.object(pushrelay, "RETRY_BACKOFF", 0.0):
                        with mock.patch.object(pushrelay.time, "sleep", side_effect=fake_sleep):
                            stats = pushrelay.drain_inbox(
                                "app", "secret", "G1", inbox_dir=str(inbox),
                                sent_dir=str(sent), failed_dir=str(failed),
                                limit=5, interval=2.5,
                            )
            self.assertEqual(stats["sent"], 1)
            self.assertEqual(events, ["post", "sleep:0", "sleep:2.5", "post"])

    def test_token_request_is_not_paced(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            with mock.patch.object(
                pushrelay,
                "_http_json",
                side_effect=[
                    (200, {"access_token": "tok", "expires_in": "7200"}),
                    (200, {"id": "m", "timestamp": "t"}),
                ],
            ) as http:
                with mock.patch.object(pushrelay.time, "sleep") as sleep:
                    stats = pushrelay.drain_inbox(
                        "app", "secret", "G1", inbox_dir=str(inbox),
                        sent_dir=str(sent), failed_dir=str(failed),
                        limit=5, interval=2.5,
                    )
            self.assertEqual(stats["sent"], 1)
            self.assertEqual(http.call_count, 2)
            self.assertEqual(sleep.call_args_list, [])

    def test_cli_drain_dry_run_accepts_repeated_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            write_json(
                config_path,
                {"appId": "YOUR_APP_ID", "clientSecret": "YOUR_APP_SECRET",
                 "groups": {"news": "GROUP_G1", "other": "GROUP_G2"}},
            )
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("hello", encoding="utf-8")
            out = io.StringIO()
            with mock.patch.dict(
                os.environ, {"PUSHRELAY_APP_ID": "", "PUSHRELAY_APP_SECRET": ""}, clear=False
            ):
                with mock.patch.object(pushrelay, "_http_json", side_effect=AssertionError("不应联网")):
                    with redirect_stdout(out):
                        code = pushrelay.main([
                            "drain", "--dry-run", "--config", str(config_path),
                            "--group", "news", "--group", "other",
                            "--inbox", str(inbox), "--sent", str(sent), "--failed", str(failed),
                        ])
            self.assertEqual(code, 0)
            self.assertEqual(out.getvalue().count('"method": "POST"'), 2)
            self.assertTrue((inbox / "a.txt").exists())
            self.assertFalse(pushrelay._inbox_state_dir(inbox).exists())
            self.assertFalse((inbox.parent / f".{inbox.name}.pushrelay-drain.lock").exists())

    def test_cli_drain_openid_overrides_group_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            write_json(
                config_path,
                {"appId": "YOUR_APP_ID", "clientSecret": "YOUR_APP_SECRET",
                 "groups": {"news": "GROUP_G1", "other": "GROUP_G2"}},
            )
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("hello", encoding="utf-8")
            out = io.StringIO()
            with mock.patch.object(pushrelay, "_http_json", side_effect=AssertionError("不应联网")):
                with redirect_stdout(out):
                    code = pushrelay.main([
                        "drain", "--dry-run", "--config", str(config_path),
                        "--group", "news", "--group", "other",
                        "--group-openid", "GROUP_G2",
                        "--inbox", str(inbox), "--sent", str(sent), "--failed", str(failed),
                    ])
            self.assertEqual(code, 0)
            self.assertEqual(out.getvalue().count('"method": "POST"'), 1)
            self.assertIn("GROUP_G2", out.getvalue())
            self.assertNotIn("GROUP_G1", out.getvalue())

    def test_cli_drain_empty_single_openid_falls_back_to_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            write_json(
                config_path,
                {"appId": "YOUR_APP_ID", "clientSecret": "YOUR_APP_SECRET",
                 "groups": {"news": "GROUP_G1", "other": "GROUP_G2"}},
            )
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("hello", encoding="utf-8")
            out = io.StringIO()
            with mock.patch.object(pushrelay, "_http_json", side_effect=AssertionError("不应联网")):
                with redirect_stdout(out):
                    code = pushrelay.main([
                        "drain", "--dry-run", "--config", str(config_path),
                        "--group", "news", "--group-openid", "",
                        "--inbox", str(inbox), "--sent", str(sent), "--failed", str(failed),
                    ])
            self.assertEqual(code, 0)
            self.assertEqual(out.getvalue().count('"method": "POST"'), 1)
            self.assertIn("GROUP_G1", out.getvalue())
            self.assertNotIn("GROUP_G2", out.getvalue())

            with mock.patch.object(pushrelay, "_http_json", side_effect=AssertionError("不应联网")):
                with redirect_stderr(io.StringIO()):
                    code2 = pushrelay.main([
                        "drain", "--dry-run", "--config", str(config_path),
                        "--group", "news",
                        "--group-openid", "", "--group-openid", "GROUP_G2",
                        "--inbox", str(inbox), "--sent", str(sent), "--failed", str(failed),
                    ])
            self.assertEqual(code2, 1)

    def test_state_filename_is_bounded(self):
        state_path = pushrelay._state_path(Path("state"), "a" * 300 + ".txt")
        self.assertTrue(state_path.name.endswith(".json"))
        self.assertLessEqual(len(state_path.name), 80)
        self.assertNotIn("aaaa", state_path.name)
        # POSIX 非 UTF-8 文件名解码后会带 surrogate，哈希不能因此抛 UnicodeEncodeError
        self.assertTrue(pushrelay._state_path(Path("state"), "a\udcff.txt").name.endswith(".json"))

    def test_state_roundtrip_with_non_utf8_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / ".inbox.pushrelay-state"
            filename = "a\udcff.txt"
            digest = pushrelay._content_digest("news")
            pushrelay._save_state(state_dir, filename, digest, (4, 100, 7, 8, 9),
                                  ["G1", "G2"], {"G1"})
            state_files = list(state_dir.iterdir())
            self.assertEqual(len(state_files), 1)
            raw = state_files[0].read_text(encoding="utf-8")
            self.assertIn("\\udcff", raw)
            sent, rejected, failed, targets_changed, unreadable = pushrelay._load_state(
                state_dir, filename, digest, (4, 100, 7, 8, 9), ["G1", "G2"]
            )
        self.assertEqual(sent, {"G1"})
        self.assertEqual(rejected, set())
        self.assertFalse(failed)
        self.assertFalse(targets_changed)
        self.assertFalse(unreadable)

    def test_load_state_handles_invalid_utf8(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / ".inbox.pushrelay-state"
            state_dir.mkdir()
            pushrelay._state_path(state_dir, "a.txt").write_bytes(b"\xff\xfe")
            err = io.StringIO()
            with redirect_stderr(err):
                sent, rejected, failed, targets_changed, unreadable = pushrelay._load_state(
                    state_dir, "a.txt", "digest", (0, 0, 0, 0, 0), ["G1"]
                )
        self.assertEqual(sent, set())
        self.assertEqual(rejected, set())
        self.assertFalse(failed)
        self.assertFalse(targets_changed)
        self.assertFalse(unreadable)
        self.assertIn("读取多群发送状态失败", err.getvalue())

    def test_invalid_utf8_state_does_not_abort_drain(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news a", encoding="utf-8")
            (inbox / "b.txt").write_text("news b", encoding="utf-8")
            state_dir = pushrelay._inbox_state_dir(inbox)
            state_dir.mkdir()
            bad_state = pushrelay._state_path(state_dir, "a.txt")
            bad_state.write_bytes(b"\xff\xfe")
            err = io.StringIO()
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m", "timestamp": "t"},
                ) as send:
                    with redirect_stderr(err):
                        stats = pushrelay.drain_inbox(
                            "app", "secret", [("g1", "G1"), ("g2", "G2")],
                            inbox_dir=str(inbox), sent_dir=str(sent),
                            failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats, {"total": 2, "sent": 2, "failed": 0, "deferred": 0})
            self.assertEqual(send.call_count, 4)
            self.assertEqual([path.name for path in sorted(sent.iterdir())], ["a.txt", "b.txt"])
            self.assertIn("状态文件无法读取", err.getvalue())
            self.assertFalse(bad_state.exists())

    def test_state_read_error_keeps_progress_and_skips_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay,
                    "_send_group_payload",
                    side_effect=[
                        {"id": "m1", "timestamp": "t1"},
                        pushrelay.PushError("net", retryable=True),
                    ],
                ):
                    with redirect_stderr(io.StringIO()):
                        stats1 = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats1["deferred"], 1)
            state_path = pushrelay._state_path(pushrelay._inbox_state_dir(inbox), "a.txt")
            self.assertTrue(state_path.exists())

            real_read_text = Path.read_text

            def deny_state_read(path_self, *args, **kwargs):
                if path_self == state_path:
                    raise PermissionError("denied")
                return real_read_text(path_self, *args, **kwargs)

            with mock.patch.object(Path, "read_text", deny_state_read):
                with mock.patch.object(
                    pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
                ):
                    with mock.patch.object(
                        pushrelay, "_send_group_payload", side_effect=AssertionError("不应发送")
                    ) as send:
                        with redirect_stderr(io.StringIO()) as err2:
                            stats2 = pushrelay.drain_inbox(
                                "app", "secret", targets, inbox_dir=str(inbox),
                                sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertFalse(send.called)
            self.assertEqual(stats2["failed"], 1)
            self.assertEqual(stats2.get("errors"), 1)
            self.assertIn("保留消息与状态不发送", err2.getvalue())
            self.assertTrue((inbox / "a.txt").exists())
            self.assertTrue(state_path.exists())

            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m2", "timestamp": "t2"},
                ) as send2:
                    stats3 = pushrelay.drain_inbox(
                        "app", "secret", targets, inbox_dir=str(inbox),
                        sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                    )
            self.assertEqual(stats3["sent"], 1)
            self.assertEqual([call.args[1] for call in send2.call_args_list], ["G2"])
            self.assertTrue((sent / "a.txt").exists())
            self.assertFalse(state_path.exists())

    def test_message_state_read_error_counted_when_cleanup_succeeded(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay,
                    "_send_group_payload",
                    side_effect=[
                        {"id": "m1", "timestamp": "t1"},
                        pushrelay.PushError("net", retryable=True),
                    ],
                ):
                    with redirect_stderr(io.StringIO()):
                        pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            state_path = pushrelay._state_path(pushrelay._inbox_state_dir(inbox), "a.txt")
            real_read_text = Path.read_text
            reads = {"state": 0}

            def fail_after_cleanup(path_self, *args, **kwargs):
                if path_self == state_path:
                    reads["state"] += 1
                    if reads["state"] >= 2:
                        raise PermissionError("denied")
                return real_read_text(path_self, *args, **kwargs)

            with mock.patch.object(Path, "read_text", fail_after_cleanup):
                with mock.patch.object(
                    pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
                ):
                    with mock.patch.object(
                        pushrelay, "_send_group_payload", side_effect=AssertionError("不应发送")
                    ) as send:
                        with redirect_stderr(io.StringIO()):
                            stats = pushrelay.drain_inbox(
                                "app", "secret", targets, inbox_dir=str(inbox),
                                sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertFalse(send.called)
            self.assertEqual(stats["failed"], 1)
            self.assertEqual(stats.get("errors"), 1)
            self.assertTrue((inbox / "a.txt").exists())
            self.assertTrue(state_path.exists())
            self.assertEqual(reads["state"], 2)

    def test_terminal_failure_is_persisted_and_only_archives_failed_next_round(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    side_effect=[{"id": "m1", "timestamp": "t1"},
                                 pushrelay.PushError("bad", err_code=40034105)],
                ):
                    with mock.patch.object(pushrelay, "_move_file", side_effect=OSError("disk full")):
                        with redirect_stderr(io.StringIO()):
                            stats1 = pushrelay.drain_inbox(
                                "app", "secret", targets, inbox_dir=str(inbox),
                                sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertEqual(stats1["failed"], 1)
            self.assertTrue((inbox / "a.txt").exists())
            state_path = pushrelay._state_path(pushrelay._inbox_state_dir(inbox), "a.txt")
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertTrue(state["failed"])
            self.assertEqual(state["sent"], ["G1"])

            with mock.patch.object(
                pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
            ):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    side_effect=AssertionError("不应重发"),
                ) as send:
                    with redirect_stderr(io.StringIO()):
                        stats2 = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats2["failed"], 1)
            self.assertFalse(send.called)
            self.assertEqual([path.name for path in failed.iterdir()], ["a.txt"])
            self.assertFalse(sent.exists())
            self.assertFalse(state_path.exists())

    def test_rejected_targets_are_persisted_and_recovery_continues_remaining(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2"), ("g3", "G3")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay,
                    "_send_group_payload",
                    side_effect=[
                        {"id": "m1", "timestamp": "t1"},
                        pushrelay.PushError("bad", err_code=40034105),
                        KeyboardInterrupt(),
                    ],
                ):
                    with self.assertRaises(KeyboardInterrupt):
                        with redirect_stderr(io.StringIO()):
                            pushrelay.drain_inbox(
                                "app", "secret", targets, inbox_dir=str(inbox),
                                sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                            )
            state_path = pushrelay._state_path(pushrelay._inbox_state_dir(inbox), "a.txt")
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["sent"], ["G1"])
            self.assertEqual(state["rejected"], ["G2"])
            self.assertFalse(state["failed"])
            self.assertTrue((inbox / "a.txt").exists())

            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m3", "timestamp": "t3"},
                ) as send:
                    with redirect_stderr(io.StringIO()) as err2:
                        stats = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual([call.args[1] for call in send.call_args_list], ["G3"])
            self.assertIn("本轮补发剩余目标后仍归档到 failed", err2.getvalue())
            self.assertNotIn("本轮只补归档到 failed", err2.getvalue())
            self.assertEqual(stats["failed"], 1)
            self.assertEqual([path.name for path in failed.iterdir()], ["a.txt"])
            self.assertFalse(sent.exists())
            self.assertFalse(state_path.exists())

    def test_rejected_save_failure_stops_remaining_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    side_effect=pushrelay.PushError("bad", err_code=40034105),
                ) as send:
                    with mock.patch.object(
                        pushrelay, "_save_state", side_effect=OSError("disk full")
                    ):
                        with redirect_stderr(io.StringIO()) as err:
                            stats = pushrelay.drain_inbox(
                                "app", "secret", targets, inbox_dir=str(inbox),
                                sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertEqual([call.args[1] for call in send.call_args_list], ["G1"])
            self.assertEqual(stats["failed"], 1)
            self.assertEqual(stats.get("errors"), 1)
            self.assertIn("保存多群发送状态失败", err.getvalue())
            self.assertEqual([path.name for path in failed.iterdir()], ["a.txt"])
            self.assertFalse(sent.exists())

    def test_state_is_bound_to_message_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("old", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    side_effect=[{"id": "m1", "timestamp": "t1"},
                                 pushrelay.PushError("net", retryable=True)],
                ):
                    with redirect_stderr(io.StringIO()):
                        stats1 = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats1["deferred"], 1)

            (inbox / "a.txt").write_text("new", encoding="utf-8")
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m2", "timestamp": "t2"},
                ) as send:
                    with redirect_stderr(io.StringIO()):
                        stats2 = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats2["sent"], 1)
            self.assertEqual(
                [(call.args[1], call.args[2]) for call in send.call_args_list],
                [("G1", "new"), ("G2", "new")],
            )
            self.assertEqual([path.name for path in sent.iterdir()], ["a.txt"])

    def test_target_set_change_keeps_message_for_original_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            full_targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay,
                    "_send_group_payload",
                    side_effect=[{"id": "m1", "timestamp": "t1"},
                                 pushrelay.PushError("net", retryable=True)],
                ):
                    with redirect_stderr(io.StringIO()):
                        stats1 = pushrelay.drain_inbox(
                            "app", "secret", full_targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats1["deferred"], 1)
            state_path = pushrelay._state_path(pushrelay._inbox_state_dir(inbox), "a.txt")

            with mock.patch.object(
                pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
            ):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    side_effect=AssertionError("目标集合变化时不应发送"),
                ):
                    with redirect_stderr(io.StringIO()):
                        with self.assertRaises(pushrelay.PushError) as ctx:
                            pushrelay.drain_inbox(
                                "app", "secret", [("g1", "G1")], inbox_dir=str(inbox),
                                sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertIn("目标群集合与当前任务不一致", str(ctx.exception))
            self.assertTrue((inbox / "a.txt").exists())
            self.assertTrue(state_path.exists())
            self.assertFalse(sent.exists())

            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m2", "timestamp": "t2"},
                ) as send:
                    with redirect_stderr(io.StringIO()):
                        stats3 = pushrelay.drain_inbox(
                            "app", "secret", full_targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats3["sent"], 1)
            self.assertEqual([call.args[1] for call in send.call_args_list], ["G2"])
            self.assertTrue((sent / "a.txt").exists())
            self.assertFalse(state_path.exists())

    def test_terminal_failure_does_not_archive_under_changed_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    side_effect=[{"id": "m1", "timestamp": "t1"},
                                 pushrelay.PushError("bad", err_code=40034105)],
                ):
                    with mock.patch.object(pushrelay, "_move_file", side_effect=OSError("disk full")):
                        with redirect_stderr(io.StringIO()):
                            stats1 = pushrelay.drain_inbox(
                                "app", "secret", targets, inbox_dir=str(inbox),
                                sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertEqual(stats1["failed"], 1)
            state_path = pushrelay._state_path(pushrelay._inbox_state_dir(inbox), "a.txt")
            with mock.patch.object(
                pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
            ):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    side_effect=AssertionError("目标集合变化时不应发送"),
                ):
                    with redirect_stderr(io.StringIO()):
                        with self.assertRaises(pushrelay.PushError) as ctx:
                            pushrelay.drain_inbox(
                                "app", "secret", [("g2", "G2")], inbox_dir=str(inbox),
                                sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertIn("目标群集合与当前任务不一致", str(ctx.exception))
            self.assertTrue((inbox / "a.txt").exists())
            self.assertTrue(state_path.exists())
            self.assertFalse(failed.exists())

    def test_target_mismatch_without_binding_keeps_partial_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay,
                    "_send_group_payload",
                    side_effect=[
                        {"id": "m1", "timestamp": "t1"},
                        pushrelay.PushError("net", retryable=True),
                    ],
                ):
                    with redirect_stderr(io.StringIO()):
                        stats1 = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats1["deferred"], 1)
            state_dir = pushrelay._inbox_state_dir(inbox)
            state_path = pushrelay._state_path(state_dir, "a.txt")
            binding_path = pushrelay._target_binding_path(state_dir)
            self.assertTrue(binding_path.exists())
            binding_path.unlink()

            with mock.patch.object(
                pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
            ):
                with mock.patch.object(
                    pushrelay, "_send_group_payload", side_effect=AssertionError("目标集合变化时不应发送")
                ) as send:
                    with redirect_stderr(io.StringIO()) as err:
                        stats2 = pushrelay.drain_inbox(
                            "app", "secret", [("g1", "G1")], inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertFalse(send.called)
            self.assertEqual(stats2["failed"], 1)
            self.assertIn("状态记录的目标群集合与当前任务不一致", err.getvalue())
            self.assertTrue((inbox / "a.txt").exists())
            self.assertTrue(state_path.exists())
            self.assertEqual(
                json.loads(state_path.read_text(encoding="utf-8"))["sent"], ["G1"]
            )
            self.assertFalse(sent.exists())

    def test_target_mismatch_without_binding_keeps_terminal_failure_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay,
                    "_send_group_payload",
                    side_effect=[
                        {"id": "m1", "timestamp": "t1"},
                        pushrelay.PushError("bad", err_code=40034105),
                    ],
                ):
                    with mock.patch.object(pushrelay, "_move_file", side_effect=OSError("disk full")):
                        with redirect_stderr(io.StringIO()):
                            stats1 = pushrelay.drain_inbox(
                                "app", "secret", targets, inbox_dir=str(inbox),
                                sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertEqual(stats1["failed"], 1)
            state_dir = pushrelay._inbox_state_dir(inbox)
            state_path = pushrelay._state_path(state_dir, "a.txt")
            binding_path = pushrelay._target_binding_path(state_dir)
            self.assertTrue(binding_path.exists())
            binding_path.unlink()
            failed_state = state_path.read_text(encoding="utf-8")

            with mock.patch.object(
                pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
            ):
                with mock.patch.object(
                    pushrelay, "_send_group_payload", side_effect=AssertionError("目标集合变化时不应发送")
                ) as send:
                    with redirect_stderr(io.StringIO()) as err:
                        stats2 = pushrelay.drain_inbox(
                            "app", "secret", [("g2", "G2")], inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertFalse(send.called)
            self.assertEqual(stats2["failed"], 1)
            self.assertIn("状态记录的目标群集合与当前任务不一致", err.getvalue())
            self.assertTrue((inbox / "a.txt").exists())
            self.assertTrue(state_path.exists())
            self.assertEqual(state_path.read_text(encoding="utf-8"), failed_state)
            self.assertFalse(failed.exists())
            self.assertFalse(sent.exists())

    def test_progress_is_saved_after_each_group_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    side_effect=[{"id": "m1", "timestamp": "t1"}, KeyboardInterrupt()],
                ):
                    with self.assertRaises(KeyboardInterrupt):
                        pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            state_path = pushrelay._state_path(pushrelay._inbox_state_dir(inbox), "a.txt")
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["sent"], ["G1"])
            self.assertEqual(state["targets"], ["G1", "G2"])
            self.assertFalse(state["failed"])

            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m2", "timestamp": "t2"},
                ) as send:
                    stats = pushrelay.drain_inbox(
                        "app", "secret", targets, inbox_dir=str(inbox),
                        sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                    )
            self.assertEqual(stats["sent"], 1)
            self.assertEqual([call.args[1] for call in send.call_args_list], ["G2"])
            self.assertTrue((sent / "a.txt").exists())

    def test_binding_persists_and_protects_new_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("first", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m", "timestamp": "t"},
                ):
                    with redirect_stderr(io.StringIO()):
                        stats = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats["sent"], 1)
            binding_path = pushrelay._target_binding_path(pushrelay._inbox_state_dir(inbox))
            self.assertTrue(binding_path.exists())

            (inbox / "b.txt").write_text("second", encoding="utf-8")
            with mock.patch.object(
                pushrelay, "_http_json", side_effect=AssertionError("不应联网")
            ):
                with redirect_stderr(io.StringIO()):
                    with self.assertRaises(pushrelay.PushError):
                        pushrelay.drain_inbox(
                            "app", "secret", [("g1", "G1")], inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                            dry_run=True,
                        )
            with mock.patch.object(
                pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
            ):
                with mock.patch.object(
                    pushrelay, "_send_group_payload", side_effect=AssertionError("不应发送")
                ):
                    with redirect_stderr(io.StringIO()):
                        with self.assertRaises(pushrelay.PushError) as ctx:
                            pushrelay.drain_inbox(
                                "app", "secret", [("g1", "G1")], inbox_dir=str(inbox),
                                sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertIn("已绑定目标群集合", str(ctx.exception))
            self.assertTrue((inbox / "b.txt").exists())
            self.assertFalse((sent / "b.txt").exists())

            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m2", "timestamp": "t2"},
                ):
                    with redirect_stderr(io.StringIO()):
                        stats2 = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats2["sent"], 1)
            self.assertTrue((sent / "b.txt").exists())

    def test_all_retryable_failures_still_bind_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    side_effect=[pushrelay.PushError("net", retryable=True)] * 2,
                ):
                    with redirect_stderr(io.StringIO()):
                        stats = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats["deferred"], 1)
            binding_path = pushrelay._target_binding_path(pushrelay._inbox_state_dir(inbox))
            self.assertTrue(binding_path.exists())
            with mock.patch.object(
                pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
            ):
                with mock.patch.object(
                    pushrelay, "_send_group_payload", side_effect=AssertionError("不应发送")
                ):
                    with redirect_stderr(io.StringIO()):
                        with self.assertRaises(pushrelay.PushError):
                            pushrelay.drain_inbox(
                                "app", "secret", [("g1", "G1")], inbox_dir=str(inbox),
                                sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertTrue((inbox / "a.txt").exists())

    def test_binding_write_failure_blocks_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            with mock.patch.object(
                pushrelay, "_save_target_binding", side_effect=OSError("read-only")
            ):
                with mock.patch.object(
                    pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
                ):
                    with mock.patch.object(
                        pushrelay, "_send_group_payload", side_effect=AssertionError("不应发送")
                    ):
                        with redirect_stderr(io.StringIO()):
                            with self.assertRaises(pushrelay.PushError):
                                pushrelay.drain_inbox(
                                    "app", "secret", [("g1", "G1"), ("g2", "G2")],
                                    inbox_dir=str(inbox), sent_dir=str(sent),
                                    failed_dir=str(failed), limit=5, interval=0,
                                )
            self.assertTrue((inbox / "a.txt").exists())
            self.assertFalse(sent.exists())

    def test_binding_not_written_when_retained_state_targets_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            full_targets = [("g1", "G1"), ("g2", "G2"), ("g3", "G3")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay,
                    "_send_group_payload",
                    side_effect=[
                        {"id": "m1", "timestamp": "t1"},
                        {"id": "m2", "timestamp": "t2"},
                        pushrelay.PushError("net", retryable=True),
                    ],
                ):
                    with redirect_stderr(io.StringIO()):
                        stats1 = pushrelay.drain_inbox(
                            "app", "secret", full_targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats1["deferred"], 1)
            state_dir = pushrelay._inbox_state_dir(inbox)
            state_path = pushrelay._state_path(state_dir, "a.txt")
            binding_path = pushrelay._target_binding_path(state_dir)
            self.assertTrue(binding_path.exists())
            binding_path.unlink()

            with mock.patch.object(
                pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
            ):
                with mock.patch.object(
                    pushrelay, "_send_group_payload", side_effect=AssertionError("不应发送")
                ):
                    with redirect_stderr(io.StringIO()):
                        with self.assertRaises(pushrelay.PushError) as ctx:
                            pushrelay.drain_inbox(
                                "app", "secret", [("g1", "G1"), ("g2", "G2")],
                                inbox_dir=str(inbox), sent_dir=str(sent),
                                failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertIn("未写入新的目标群绑定", str(ctx.exception))
            self.assertFalse(binding_path.exists())
            self.assertTrue((inbox / "a.txt").exists())
            self.assertTrue(state_path.exists())

            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m3", "timestamp": "t3"},
                ) as send:
                    with redirect_stderr(io.StringIO()):
                        stats2 = pushrelay.drain_inbox(
                            "app", "secret", full_targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual([call.args[1] for call in send.call_args_list], ["G3"])
            self.assertEqual(stats2["sent"], 1)
            self.assertTrue(binding_path.exists())
            self.assertTrue((sent / "a.txt").exists())

    def test_binding_precheck_covers_pending_messages_beyond_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            (inbox / "b.txt").write_text("news", encoding="utf-8")
            state_dir = pushrelay._inbox_state_dir(inbox)
            b_stat = (inbox / "b.txt").stat()
            pushrelay._save_state(
                state_dir, "b.txt", pushrelay._content_digest("news"),
                pushrelay._file_identity(b_stat), ["G1", "G2", "G3"], {"G1"},
            )
            with mock.patch.object(
                pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
            ):
                with mock.patch.object(
                    pushrelay, "_send_group_payload", side_effect=AssertionError("不应发送")
                ):
                    with redirect_stderr(io.StringIO()):
                        with self.assertRaises(pushrelay.PushError) as ctx:
                            pushrelay.drain_inbox(
                                "app", "secret", [("g1", "G1"), ("g2", "G2")],
                                inbox_dir=str(inbox), sent_dir=str(sent),
                                failed_dir=str(failed), limit=1, interval=0,
                            )
            self.assertIn("未写入新的目标群绑定", str(ctx.exception))
            self.assertFalse(pushrelay._target_binding_path(state_dir).exists())
            self.assertTrue((inbox / "a.txt").exists())
            self.assertTrue((inbox / "b.txt").exists())

    def test_unrelated_unreadable_state_does_not_block_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            state_dir = pushrelay._inbox_state_dir(inbox)
            state_dir.mkdir()
            orphan = pushrelay._state_path(state_dir, "archived.txt")
            orphan.write_text("{}", encoding="utf-8")
            real_read_text = Path.read_text

            def deny_orphan_read(path_self, *args, **kwargs):
                if path_self == orphan:
                    raise PermissionError("denied")
                return real_read_text(path_self, *args, **kwargs)

            with mock.patch.object(Path, "read_text", deny_orphan_read):
                with mock.patch.object(
                    pushrelay, "fetch_access_token", return_value=("tok", 7200)
                ):
                    with mock.patch.object(
                        pushrelay, "_send_group_payload",
                        return_value={"id": "m", "timestamp": "t"},
                    ) as send:
                        with redirect_stderr(io.StringIO()) as err:
                            stats = pushrelay.drain_inbox(
                                "app", "secret", [("g1", "G1"), ("g2", "G2")],
                                inbox_dir=str(inbox), sent_dir=str(sent),
                                failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertEqual(stats["sent"], 1)
            self.assertEqual(stats.get("errors"), 1)
            self.assertTrue(pushrelay._target_binding_path(state_dir).exists())
            self.assertTrue(orphan.exists())
            self.assertEqual(send.call_count, 2)
            self.assertIn("已保留", err.getvalue())

    def test_terminal_failure_archive_does_not_need_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    side_effect=[{"id": "m1", "timestamp": "t1"},
                                 pushrelay.PushError("bad", err_code=40034105)],
                ):
                    with mock.patch.object(pushrelay, "_move_file", side_effect=OSError("disk full")):
                        with redirect_stderr(io.StringIO()):
                            pushrelay.drain_inbox(
                                "app", "secret", targets, inbox_dir=str(inbox),
                                sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                            )
            with mock.patch.object(
                pushrelay, "fetch_access_token", side_effect=AssertionError("不应取 token")
            ):
                with redirect_stderr(io.StringIO()):
                    stats = pushrelay.drain_inbox(
                        "app", "secret", targets, inbox_dir=str(inbox),
                        sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                    )
            self.assertEqual(stats["failed"], 1)
            self.assertTrue((failed / "a.txt").exists())

    def test_remove_state_failure_is_counted_as_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            real_unlink = Path.unlink

            def fail_state_unlink(path_self, *args, **kwargs):
                if path_self.parent.name == ".inbox.pushrelay-state":
                    raise OSError("denied")
                return real_unlink(path_self, *args, **kwargs)

            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m", "timestamp": "t"},
                ):
                    with mock.patch.object(Path, "unlink", fail_state_unlink):
                        with redirect_stderr(io.StringIO()) as err:
                            stats = pushrelay.drain_inbox(
                                "app", "secret", [("g1", "G1"), ("g2", "G2")],
                                inbox_dir=str(inbox), sent_dir=str(sent),
                                failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertEqual(stats["sent"], 1)
            self.assertEqual(stats.get("errors"), 1)
            self.assertIn("删除多群发送状态失败", err.getvalue())

    def test_cli_drain_returns_nonzero_on_state_remove_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            write_json(
                config_path,
                {"appId": "YOUR_APP_ID", "clientSecret": "YOUR_APP_SECRET",
                 "groups": {"g1": "G1", "g2": "G2"}},
            )
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            real_unlink = Path.unlink

            def fail_state_unlink(path_self, *args, **kwargs):
                if path_self.parent.name == ".inbox.pushrelay-state":
                    raise OSError("denied")
                return real_unlink(path_self, *args, **kwargs)

            out = io.StringIO()
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m", "timestamp": "t"},
                ):
                    with mock.patch.object(Path, "unlink", fail_state_unlink):
                        with mock.patch.object(
                            pushrelay, "_http_json", side_effect=AssertionError("不应联网")
                        ):
                            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                                code = pushrelay.main([
                                    "drain", "--config", str(config_path),
                                    "--group", "g1", "--group", "g2",
                                    "--inbox", str(inbox), "--sent", str(sent),
                                    "--failed", str(failed), "--interval", "0",
                                ])
            self.assertEqual(code, 1)
            self.assertIn("状态错误 1", out.getvalue())

    def test_cleanup_stale_state_failure_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, _sent, _failed = self._dirs(tmp)
            state_dir = pushrelay._inbox_state_dir(inbox)
            state_dir.mkdir()
            stale = pushrelay._state_path(state_dir, "missing.txt")
            stale.write_text(
                json.dumps({"file": "missing.txt", "sent": [], "failed": False,
                            "targets": ["G1"]}),
                encoding="utf-8",
            )
            real_unlink = Path.unlink

            def fail_state_unlink(path_self, *args, **kwargs):
                if path_self.parent.name == ".inbox.pushrelay-state":
                    raise OSError("denied")
                return real_unlink(path_self, *args, **kwargs)

            with mock.patch.object(Path, "unlink", fail_state_unlink):
                with redirect_stderr(io.StringIO()) as err:
                    failures = pushrelay._cleanup_stale_states(inbox, state_dir)
            self.assertEqual(failures, 1)
            self.assertIn("清理过期状态失败", err.getvalue())

    def test_cleanup_keeps_unreadable_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, _sent, _failed = self._dirs(tmp)
            state_dir = pushrelay._inbox_state_dir(inbox)
            state_dir.mkdir()
            state_path = pushrelay._state_path(state_dir, "a.txt")
            state_path.write_text("{}", encoding="utf-8")
            real_read_text = Path.read_text

            def deny_state_read(path_self, *args, **kwargs):
                if path_self == state_path:
                    raise PermissionError("denied")
                return real_read_text(path_self, *args, **kwargs)

            with mock.patch.object(Path, "read_text", deny_state_read):
                with redirect_stderr(io.StringIO()) as err:
                    failures = pushrelay._cleanup_stale_states(inbox, state_dir)
            self.assertEqual(failures, 1)
            self.assertTrue(state_path.exists())
            self.assertIn("已保留", err.getvalue())

    def test_state_identity_mismatch_is_treated_as_new_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / ".inbox.pushrelay-state"
            digest = pushrelay._content_digest("news")
            pushrelay._save_state(state_dir, "a.txt", digest, (4, 100, 7, 8, 9),
                                  ["G1"], {"G1"})
            err = io.StringIO()
            with redirect_stderr(err):
                sent, rejected, failed, changed, unreadable = pushrelay._load_state(
                    state_dir, "a.txt", digest, (4, 200, 7, 8, 9), ["G1"]
                )
            self.assertEqual(sent, set())
            self.assertEqual(rejected, set())
            self.assertFalse(failed)
            self.assertFalse(changed)
            self.assertFalse(unreadable)
            self.assertIn("不匹配", err.getvalue())

    def test_reused_inbox_name_with_same_content_and_mtime_starts_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            message = inbox / "a.txt"
            message.write_text("news", encoding="utf-8")
            targets = [("g1", "G1"), ("g2", "G2")]
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay,
                    "_send_group_payload",
                    side_effect=[
                        {"id": "m1", "timestamp": "t1"},
                        pushrelay.PushError("net", retryable=True),
                    ],
                ):
                    with redirect_stderr(io.StringIO()):
                        stats1 = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual(stats1["deferred"], 1)
            old_stat = message.stat()
            state_path = pushrelay._state_path(pushrelay._inbox_state_dir(inbox), "a.txt")
            self.assertTrue(state_path.exists())
            sent.mkdir()
            os.replace(message, sent / "a.txt")
            message.write_text("news", encoding="utf-8")
            os.utime(message, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
            self.assertEqual(message.read_text(encoding="utf-8"), "news")
            self.assertEqual(message.stat().st_mtime_ns, old_stat.st_mtime_ns)

            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m2", "timestamp": "t2"},
                ) as send:
                    with redirect_stderr(io.StringIO()):
                        stats2 = pushrelay.drain_inbox(
                            "app", "secret", targets, inbox_dir=str(inbox),
                            sent_dir=str(sent), failed_dir=str(failed), limit=5, interval=0,
                        )
            self.assertEqual([call.args[1] for call in send.call_args_list], ["G1", "G2"])
            self.assertEqual(stats2["sent"], 1)
            self.assertFalse(state_path.exists())

    def test_load_state_detects_target_set_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / ".inbox.pushrelay-state"
            digest = pushrelay._content_digest("news")
            pushrelay._save_state(state_dir, "a.txt", digest, (4, 100, 7, 8, 9),
                                  ["G1", "G2"], {"G1"})
            sent, rejected, failed, changed, unreadable = pushrelay._load_state(
                state_dir, "a.txt", digest, (4, 100, 7, 8, 9), ["G1"]
            )
        self.assertEqual(sent, set())
        self.assertEqual(rejected, set())
        self.assertFalse(failed)
        self.assertTrue(changed)
        self.assertFalse(unreadable)

    def test_load_state_handles_malformed_structure(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / ".inbox.pushrelay-state"
            state_dir.mkdir()
            digest = pushrelay._content_digest("news")
            pushrelay._state_path(state_dir, "a.txt").write_text(
                json.dumps({
                    "file": "a.txt", "content_sha256": digest,
                    "file_size": 4, "file_mtime_ns": 100,
                    "file_dev": 7, "file_ino": 8, "file_ctime_ns": 9,
                    "targets": ["G1"], "sent": "not-a-list", "failed": False,
                }),
                encoding="utf-8",
            )
            err = io.StringIO()
            with redirect_stderr(err):
                sent, rejected, failed, changed, unreadable = pushrelay._load_state(
                    state_dir, "a.txt", digest, (4, 100, 7, 8, 9), ["G1"]
                )
            self.assertEqual(sent, set())
            self.assertEqual(rejected, set())
            self.assertFalse(failed)
            self.assertFalse(changed)
            self.assertFalse(unreadable)
            self.assertIn("格式错误", err.getvalue())

    @unittest.skipIf(os.name != "posix", "需要 POSIX 文件名字节")
    def test_posix_non_utf8_filename_drains(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            raw_name = b"a\xff.txt"
            fd = os.open(
                os.path.join(os.fsencode(str(inbox)), raw_name),
                os.O_WRONLY | os.O_CREAT,
                0o600,
            )
            try:
                os.write(fd, "news".encode("utf-8"))
            finally:
                os.close(fd)
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m", "timestamp": "t"},
                ):
                    stats = pushrelay.drain_inbox(
                        "app", "secret", "G1",
                        inbox_dir=str(inbox), sent_dir=str(sent),
                        failed_dir=str(failed), limit=5, interval=0,
                    )
            self.assertEqual(stats["sent"], 1)
            self.assertEqual(len(list(sent.iterdir())), 1)

    def test_display_name_escapes_control_chars(self):
        self.assertEqual(pushrelay._display_name("a\nb\tc"), "a\\x0ab\\x09c")
        self.assertEqual(pushrelay._display_name("a\udcff.txt"), "a\\udcff.txt")

    def test_state_save_failure_is_counted_as_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, sent, failed = self._dirs(tmp)
            (inbox / "a.txt").write_text("news", encoding="utf-8")
            with mock.patch.object(pushrelay, "fetch_access_token", return_value=("tok", 7200)):
                with mock.patch.object(
                    pushrelay, "_send_group_payload",
                    return_value={"id": "m", "timestamp": "t"},
                ):
                    with mock.patch.object(pushrelay, "_save_state", side_effect=OSError("disk full")):
                        with redirect_stderr(io.StringIO()) as err:
                            stats = pushrelay.drain_inbox(
                                "app", "secret", [("g1", "G1"), ("g2", "G2")],
                                inbox_dir=str(inbox), sent_dir=str(sent),
                                failed_dir=str(failed), limit=5, interval=0,
                            )
            self.assertEqual(stats["sent"], 1)
            self.assertEqual(stats.get("errors"), 2)
            self.assertIn("保存多群发送状态失败", err.getvalue())

    def test_cleanup_removes_stale_temp_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, _sent, _failed = self._dirs(tmp)
            state_dir = pushrelay._inbox_state_dir(inbox)
            state_dir.mkdir()
            state_tmp = state_dir / ".state-1-2.tmp"
            targets_tmp = state_dir / ".targets-1-2.tmp"
            other_tmp = state_dir / "other.tmp"
            binding = pushrelay._target_binding_path(state_dir)
            for path in (state_tmp, targets_tmp, other_tmp, binding):
                path.write_text("x", encoding="utf-8")
            failures = pushrelay._cleanup_stale_states(inbox, state_dir)
            self.assertEqual(failures, 0)
            self.assertFalse(state_tmp.exists())
            self.assertFalse(targets_tmp.exists())
            self.assertTrue(other_tmp.exists())
            self.assertTrue(binding.exists())

    def test_drain_help_describes_per_request_interval(self):
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit):
                pushrelay.main(["drain", "--help"])
        self.assertIn("相邻两次发送请求", out.getvalue())

class CrontabTests(unittest.TestCase):
    def test_build_crontab_uses_absolute_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jobs_path = tmp_path / "jobs.json"
            write_json(
                jobs_path,
                {"jobs": [{"name": "morning", "cron": "0 8 * * *", "group": "daily",
                           "messageFile": "messages/morning.txt"}]},
            )
            crontab = pushrelay.build_crontab(
                jobs_path, "/data/config.json", python="python3",
                script_path="/app/pushrelay.py", workdir="/app",
            )
        lines = crontab.splitlines()
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertTrue(line.startswith("0 8 * * * "))
        self.assertIn("python3 /app/pushrelay.py send", line)
        self.assertIn("--config /data/config.json", line)
        expected_msg = str((tmp_path / "messages" / "morning.txt").resolve())
        self.assertIn(expected_msg, line)
        self.assertTrue(crontab.endswith("\n"))

    def test_build_crontab_rejects_bad_cron(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs_path = Path(tmp) / "jobs.json"
            write_json(
                jobs_path,
                {"jobs": [{"name": "bad", "cron": "0 8 * *", "group": "daily", "messageFile": "m.txt"}]},
            )
            with self.assertRaises(pushrelay.PushError):
                pushrelay.build_crontab(jobs_path, "/data/config.json")

    def test_build_crontab_rejects_empty_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs_path = Path(tmp) / "jobs.json"
            write_json(jobs_path, {"jobs": []})
            with self.assertRaises(pushrelay.PushError):
                pushrelay.build_crontab(jobs_path, "/data/config.json")

    def test_build_crontab_inbox_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs_path = Path(tmp) / "jobs.json"
            write_json(
                jobs_path,
                {"jobs": [{
                    "name": "news", "cron": "*/2 * * * *", "type": "inbox", "group": "news",
                    "inbox": "/notify/inbox", "sent": "/notify/sent", "failed": "/notify/failed",
                    "limit": 5, "interval": 1,
                }]},
            )
            crontab = pushrelay.build_crontab(
                jobs_path, "/data/config.json", python="python3",
                script_path="/app/pushrelay.py", workdir="/app",
            )
        line = crontab.splitlines()[0]
        self.assertTrue(line.startswith("*/2 * * * * "))
        self.assertIn("python3 /app/pushrelay.py drain", line)
        self.assertIn("--group=news", line)
        self.assertIn("--inbox /notify/inbox", line)
        self.assertIn("--sent /notify/sent", line)
        self.assertIn("--failed /notify/failed", line)
        self.assertIn("--limit 5", line)
        self.assertIn("--interval 1", line)

    def test_build_crontab_rejects_unknown_job_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs_path = Path(tmp) / "jobs.json"
            write_json(
                jobs_path,
                {"jobs": [{"name": "bad", "cron": "0 8 * * *", "type": "weird", "group": "news"}]},
            )
            with self.assertRaises(pushrelay.PushError):
                pushrelay.build_crontab(jobs_path, "/data/config.json")

    def test_build_crontab_rejects_non_finite_interval(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs_path = Path(tmp) / "jobs.json"
            write_json(
                jobs_path,
                {"jobs": [{
                    "name": "news", "cron": "*/2 * * * *", "type": "inbox", "group": "news",
                    "interval": float("inf"),
                }]},
            )
            with self.assertRaises(pushrelay.PushError):
                pushrelay.build_crontab(jobs_path, "/data/config.json")

    def test_build_crontab_rejects_shared_inbox_for_different_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs_path = Path(tmp) / "jobs.json"
            write_json(
                jobs_path,
                {"jobs": [
                    {"name": "news", "cron": "*/2 * * * *", "type": "inbox", "group": "news"},
                    {"name": "other", "cron": "*/3 * * * *", "type": "inbox", "group": "other",
                     "inbox": "/notify/inbox/"},
                ]},
            )
            with self.assertRaises(pushrelay.PushError) as ctx:
                pushrelay.build_crontab(jobs_path, "/data/config.json")
            self.assertIn("/notify/inbox", str(ctx.exception))

    def test_build_crontab_allows_shared_inbox_for_same_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs_path = Path(tmp) / "jobs.json"
            write_json(
                jobs_path,
                {"jobs": [
                    {"name": "news-a", "cron": "*/2 * * * *", "type": "inbox", "group": "news"},
                    {"name": "news-b", "cron": "*/3 * * * *", "type": "inbox", "group": "news"},
                ]},
            )
            crontab = pushrelay.build_crontab(jobs_path, "/data/config.json")
        self.assertEqual(len(crontab.splitlines()), 2)

    def test_build_crontab_rejects_relative_and_absolute_same_inbox_for_different_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs_path = Path(tmp) / "jobs.json"
            write_json(
                jobs_path,
                {"jobs": [
                    {"name": "news", "cron": "*/2 * * * *", "type": "inbox", "group": "news",
                     "inbox": "queue"},
                    {"name": "other", "cron": "*/3 * * * *", "type": "inbox", "group": "other",
                     "inbox": "/srv/app/queue"},
                ]},
            )
            with self.assertRaises(pushrelay.PushError):
                pushrelay.build_crontab(jobs_path, "/data/config.json", workdir="/srv/app")

    def test_build_crontab_allows_relative_and_absolute_same_inbox_for_same_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs_path = Path(tmp) / "jobs.json"
            write_json(
                jobs_path,
                {"jobs": [
                    {"name": "news-a", "cron": "*/2 * * * *", "type": "inbox", "group": "news",
                     "inbox": "queue"},
                    {"name": "news-b", "cron": "*/3 * * * *", "type": "inbox", "group": "news",
                     "inbox": "/app/queue"},
                ]},
            )
            crontab = pushrelay.build_crontab(jobs_path, "/data/config.json")
        self.assertEqual(len(crontab.splitlines()), 2)

    def test_build_crontab_rejects_inbox_job_with_message_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs_path = Path(tmp) / "jobs.json"
            write_json(
                jobs_path,
                {"jobs": [{
                    "name": "legacy", "cron": "0 8 * * *", "type": "inbox", "group": "daily",
                    "messageFile": "messages/morning.txt",
                }]},
            )
            with self.assertRaises(pushrelay.PushError) as ctx:
                pushrelay.build_crontab(jobs_path, "/data/config.json")
            self.assertIn("messageFile", str(ctx.exception))

    def test_build_crontab_rejects_symlink_alias_for_different_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            inbox = tmp_path / "inbox"
            inbox.mkdir()
            alias = tmp_path / "alias"
            try:
                os.symlink(inbox, alias, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"无法创建目录符号链接: {exc}")
            jobs_path = tmp_path / "jobs.json"
            write_json(
                jobs_path,
                {"jobs": [
                    {"name": "news", "cron": "*/2 * * * *", "type": "inbox", "group": "news",
                     "inbox": str(inbox)},
                    {"name": "other", "cron": "*/3 * * * *", "type": "inbox", "group": "other",
                     "inbox": str(alias)},
                ]},
            )
            with self.assertRaises(pushrelay.PushError):
                pushrelay.build_crontab(jobs_path, "/data/config.json")
            write_json(
                jobs_path,
                {"jobs": [
                    {"name": "news-a", "cron": "*/2 * * * *", "type": "inbox", "group": "news",
                     "inbox": str(inbox)},
                    {"name": "news-b", "cron": "*/3 * * * *", "type": "inbox", "group": "news",
                     "inbox": str(alias)},
                ]},
            )
            crontab = pushrelay.build_crontab(jobs_path, "/data/config.json")
            self.assertEqual(len(crontab.splitlines()), 2)

    def test_build_crontab_expands_multi_group_message_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jobs_path = tmp_path / "jobs.json"
            config_path = tmp_path / "config.json"
            write_config(config_path, {"daily": "G1", "news": "G2"})
            write_json(
                jobs_path,
                {"jobs": [{
                    "name": "morning", "cron": "0 8 * * *", "groups": ["daily", "news"],
                    "messageFile": "messages/morning.txt",
                }]},
            )
            crontab = pushrelay.build_crontab(
                jobs_path, config_path, python="python3",
                script_path="/app/pushrelay.py", workdir="/app",
            )
        lines = crontab.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(line.startswith("0 8 * * * ") for line in lines))
        self.assertTrue(any("--group=daily " in line for line in lines))
        self.assertTrue(any("--group=news " in line for line in lines))
        self.assertTrue(all("pushrelay.py send" in line for line in lines))

    def test_build_crontab_multi_group_inbox_uses_repeated_group_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jobs_path = tmp_path / "jobs.json"
            config_path = tmp_path / "config.json"
            write_config(config_path, {"news": "G1", "other": "G2"})
            write_json(
                jobs_path,
                {"jobs": [{
                    "name": "news", "cron": "*/2 * * * *", "type": "inbox",
                    "groups": ["news", "other"], "inbox": "/notify/inbox",
                }]},
            )
            crontab = pushrelay.build_crontab(jobs_path, config_path, python="python3",
                                              script_path="/app/pushrelay.py", workdir="/app")
        lines = crontab.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("--group=news --group=other", lines[0])
        self.assertIn("--inbox /notify/inbox", lines[0])

    def test_build_crontab_rejects_group_and_groups_together(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs_path = Path(tmp) / "jobs.json"
            write_json(
                jobs_path,
                {"jobs": [{
                    "name": "bad", "cron": "0 8 * * *", "group": "daily",
                    "groups": ["news"], "messageFile": "m.txt",
                }]},
            )
            with self.assertRaises(pushrelay.PushError):
                pushrelay.build_crontab(jobs_path, "/data/config.json")

    def test_build_crontab_rejects_falsy_group_key_together_with_groups(self):
        for bad_group in (None, "", False):
            with self.subTest(group=bad_group):
                with tempfile.TemporaryDirectory() as tmp:
                    jobs_path = Path(tmp) / "jobs.json"
                    write_json(
                        jobs_path,
                        {"jobs": [{
                            "name": "bad", "cron": "0 8 * * *",
                            "group": bad_group, "groups": ["news"],
                            "messageFile": "m.txt",
                        }]},
                    )
                    with self.assertRaises(pushrelay.PushError):
                        pushrelay.build_crontab(jobs_path, "/data/config.json")

    def test_build_crontab_rejects_bad_groups_values(self):
        for bad_groups in (None, [], "daily", ["daily", "daily"], ["daily", ""], [1]):
            with self.subTest(groups=bad_groups):
                with tempfile.TemporaryDirectory() as tmp:
                    jobs_path = Path(tmp) / "jobs.json"
                    write_json(
                        jobs_path,
                        {"jobs": [{
                            "name": "bad", "cron": "0 8 * * *",
                            "groups": bad_groups, "messageFile": "m.txt",
                        }]},
                    )
                    with self.assertRaises(pushrelay.PushError):
                        pushrelay.build_crontab(jobs_path, "/data/config.json")

    def test_build_crontab_rejects_group_non_string_or_whitespace(self):
        for bad_group in (123, ["daily"], "   ", " daily "):
            with self.subTest(group=bad_group):
                with tempfile.TemporaryDirectory() as tmp:
                    jobs_path = Path(tmp) / "jobs.json"
                    write_json(
                        jobs_path,
                        {"jobs": [{
                            "name": "bad", "cron": "0 8 * * *",
                            "group": bad_group, "messageFile": "m.txt",
                        }]},
                    )
                    with self.assertRaises(pushrelay.PushError):
                        pushrelay.build_crontab(jobs_path, "/data/config.json")

    def test_build_crontab_rejects_cron_unsafe_values(self):
        for unsafe in ("bad\nname", "bad\rname", "bad%name"):
            with self.subTest(value=unsafe):
                with tempfile.TemporaryDirectory() as tmp:
                    jobs_path = Path(tmp) / "jobs.json"
                    write_json(
                        jobs_path,
                        {"jobs": [{
                            "name": "bad", "cron": "0 8 * * *",
                            "group": unsafe, "messageFile": "m.txt",
                        }]},
                    )
                    with self.assertRaises(pushrelay.PushError):
                        pushrelay.build_crontab(jobs_path, "/data/config.json")

    def test_build_crontab_rejects_inbox_message_file_falsy_values(self):
        for bad_value in (None, "", False, 0):
            with self.subTest(messageFile=bad_value):
                with tempfile.TemporaryDirectory() as tmp:
                    jobs_path = Path(tmp) / "jobs.json"
                    write_json(
                        jobs_path,
                        {"jobs": [{
                            "name": "bad", "cron": "0 8 * * *", "type": "inbox",
                            "group": "daily", "messageFile": bad_value,
                        }]},
                    )
                    with self.assertRaises(pushrelay.PushError):
                        pushrelay.build_crontab(jobs_path, "/data/config.json")

    def test_build_crontab_dedupes_groups_with_same_openid(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jobs_path = tmp_path / "jobs.json"
            config_path = tmp_path / "config.json"
            write_config(config_path, {"daily": "G1", "alias": "G1"})
            write_json(
                jobs_path,
                {"jobs": [{
                    "name": "morning", "cron": "0 8 * * *",
                    "groups": ["daily", "alias"], "messageFile": "m.txt",
                }]},
            )
            err = io.StringIO()
            with redirect_stderr(err):
                crontab = pushrelay.build_crontab(
                    jobs_path, config_path, python="python3",
                    script_path="/app/pushrelay.py", workdir="/app",
                )
            self.assertEqual(len(crontab.splitlines()), 1)
            self.assertIn("--group=daily ", crontab)
            self.assertNotIn("--group=alias ", crontab)
            self.assertIn("已忽略重复目标", err.getvalue())

            write_json(
                jobs_path,
                {"jobs": [{
                    "name": "news", "cron": "*/2 * * * *", "type": "inbox",
                    "groups": ["daily", "alias"], "inbox": "/notify/inbox",
                }]},
            )
            with redirect_stderr(io.StringIO()):
                crontab = pushrelay.build_crontab(
                    jobs_path, config_path, python="python3",
                    script_path="/app/pushrelay.py", workdir="/app",
                )
            self.assertEqual(len(crontab.splitlines()), 1)
            self.assertIn("--group=daily --inbox", crontab)
            self.assertNotIn("--group=alias", crontab)

    def test_build_crontab_rejects_unknown_group_for_multi_group_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jobs_path = tmp_path / "jobs.json"
            config_path = tmp_path / "config.json"
            write_config(config_path, {"daily": "G1"})
            write_json(
                jobs_path,
                {"jobs": [{
                    "name": "morning", "cron": "0 8 * * *",
                    "groups": ["daily", "missing"], "messageFile": "m.txt",
                }]},
            )
            with self.assertRaises(pushrelay.PushError):
                pushrelay.build_crontab(jobs_path, config_path)

    def test_build_crontab_validates_single_element_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jobs_path = tmp_path / "jobs.json"
            config_path = tmp_path / "config.json"
            write_config(config_path, {"daily": "G1"})
            for job in (
                {"name": "send", "cron": "0 8 * * *", "groups": ["missing"],
                 "messageFile": "m.txt"},
                {"name": "drain", "cron": "*/2 * * * *", "type": "inbox",
                 "groups": ["missing"]},
            ):
                with self.subTest(job=job["name"]):
                    write_json(jobs_path, {"jobs": [job]})
                    with self.assertRaises(pushrelay.PushError):
                        pushrelay.build_crontab(jobs_path, config_path)

            write_json(jobs_path, {"jobs": [
                {"name": "send", "cron": "0 8 * * *", "groups": ["daily"],
                 "messageFile": "m.txt"},
                {"name": "drain", "cron": "*/2 * * * *", "type": "inbox",
                 "groups": ["daily"]},
            ]})
            crontab = pushrelay.build_crontab(jobs_path, config_path)
            self.assertEqual(len(crontab.splitlines()), 2)
            self.assertIn("--group=daily ", crontab)

            write_json(jobs_path, {"jobs": [{
                "name": "legacy", "cron": "0 8 * * *", "group": "missing",
                "messageFile": "m.txt",
            }]})
            crontab = pushrelay.build_crontab(jobs_path, config_path)
            self.assertEqual(len(crontab.splitlines()), 1)
            self.assertIn("--group=missing ", crontab)

    def test_build_crontab_group_flag_parses_dash_and_space_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jobs_path = tmp_path / "jobs.json"
            config_path = tmp_path / "config.json"
            write_config(config_path, {"--news": "G1", "with space": "G2"})
            write_json(
                jobs_path,
                {"jobs": [
                    {"name": "send", "cron": "0 8 * * *", "groups": ["--news", "with space"],
                     "messageFile": "m.txt"},
                    {"name": "drain", "cron": "*/2 * * * *", "type": "inbox",
                     "groups": ["--news", "with space"], "inbox": "/notify/inbox"},
                ]},
            )
            crontab = pushrelay.build_crontab(
                jobs_path, config_path, python="python3",
                script_path="/app/pushrelay.py", workdir="/app",
            )
        lines = crontab.splitlines()
        self.assertEqual(len(lines), 3)
        parsed = []
        for line in lines:
            command = line.split(" && ", 1)[1].rsplit(" >> /proc/1/fd/1 2>&1", 1)[0]
            args = pushrelay.build_parser().parse_args(shlex.split(command)[2:])
            parsed.append(args.group)
        self.assertEqual(parsed[:2], ["--news", "with space"])
        self.assertEqual(parsed[2], ["--news", "with space"])

    def test_build_crontab_rejects_non_utf8_config_for_multi_group_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jobs_path = tmp_path / "jobs.json"
            config_path = tmp_path / "config.json"
            config_path.write_bytes(b"\xff\xfe")
            write_json(
                jobs_path,
                {"jobs": [{
                    "name": "morning", "cron": "0 8 * * *",
                    "groups": ["daily", "news"], "messageFile": "m.txt",
                }]},
            )
            with self.assertRaises(pushrelay.PushError):
                pushrelay.build_crontab(jobs_path, config_path)

    def test_build_crontab_shared_inbox_allows_alias_names_same_openid(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jobs_path = tmp_path / "jobs.json"
            config_path = tmp_path / "config.json"
            write_config(config_path, {"daily": "G1", "alias": "G1"})
            write_json(
                jobs_path,
                {"jobs": [
                    {"name": "news-a", "cron": "*/2 * * * *", "type": "inbox",
                     "groups": ["daily", "alias"], "inbox": "/notify/inbox"},
                    {"name": "news-b", "cron": "*/3 * * * *", "type": "inbox",
                     "groups": ["alias", "daily"], "inbox": "/notify/inbox"},
                ]},
            )
            with redirect_stderr(io.StringIO()):
                crontab = pushrelay.build_crontab(jobs_path, config_path)
            self.assertEqual(len(crontab.splitlines()), 2)

    def test_build_crontab_rejects_null_groups_even_with_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs_path = Path(tmp) / "jobs.json"
            write_json(
                jobs_path,
                {"jobs": [{
                    "name": "bad", "cron": "0 8 * * *", "group": "daily",
                    "groups": None, "messageFile": "m.txt",
                }]},
            )
            with self.assertRaises(pushrelay.PushError):
                pushrelay.build_crontab(jobs_path, "/data/config.json")

    def test_build_crontab_shared_inbox_requires_same_group_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            jobs_path = tmp_path / "jobs.json"
            config_path = tmp_path / "config.json"
            write_config(config_path, {"news": "G1", "other": "G2"})
            write_json(
                jobs_path,
                {"jobs": [
                    {"name": "news-a", "cron": "*/2 * * * *", "type": "inbox",
                     "groups": ["news", "other"]},
                    {"name": "news-b", "cron": "*/3 * * * *", "type": "inbox",
                     "groups": ["other", "news"]},
                ]},
            )
            crontab = pushrelay.build_crontab(jobs_path, config_path)
            self.assertEqual(len(crontab.splitlines()), 2)
            write_json(
                jobs_path,
                {"jobs": [
                    {"name": "news-a", "cron": "*/2 * * * *", "type": "inbox",
                     "groups": ["news", "other"]},
                    {"name": "news-b", "cron": "*/3 * * * *", "type": "inbox",
                     "groups": ["news"]},
                ]},
            )
            with self.assertRaises(pushrelay.PushError):
                pushrelay.build_crontab(jobs_path, config_path)


if __name__ == "__main__":
    unittest.main()
