"""pushrelay 单测：全程 mock，不联网、不读取真实凭据。"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pushrelay  # noqa: E402


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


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


if __name__ == "__main__":
    unittest.main()
