"""Per-launch API token (desktop shell) + start-up recovery wiring.

Threat model: the backend listens on loopback with no authentication for the
bundled WebUI. On a desktop install the shell therefore injects a random
``XIANGHUA_API_TOKEN`` into the backend's environment and opens the entry page
with ``?t=<token>``, which plants an HttpOnly cookie. This module locks down two
contracts:

* **unset token = no behaviour change at all** (dev server, browser, tests,
  every pre-existing client keeps working);
* when set, only *state-changing* requests need proof, so the shell's readiness
  probe (``GET /api/overview``) still works.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import backend.app as app_module
from backend.services import media_sessions, training

TOKEN = "5d8f0f7a4c2b4f1e9a3d6c8b7e0f1a2b"


class ApiTokenGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app_module.create_app())

    def _delete_history(self, headers: dict | None = None) -> object:
        return self.client.delete("/api/history", headers=headers or {})

    def test_unset_token_keeps_legacy_behaviour(self) -> None:
        with patch.dict(os.environ):
            os.environ.pop("XIANGHUA_API_TOKEN", None)
            self.assertEqual(self._delete_history().status_code, 204)
            self.assertEqual(self.client.get("/api/overview").status_code, 200)

    def test_state_changing_request_without_token_is_403(self) -> None:
        with patch.dict(os.environ, {"XIANGHUA_API_TOKEN": TOKEN}):
            response = self._delete_history()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "API_TOKEN_REQUIRED")
        self.assertIn("令牌", response.json()["detail"])

    def test_header_token_is_accepted(self) -> None:
        with patch.dict(os.environ, {"XIANGHUA_API_TOKEN": TOKEN}):
            response = self._delete_history({"X-XiangHua-Token": TOKEN})
        self.assertEqual(response.status_code, 204)

    def test_cookie_token_is_accepted(self) -> None:
        with patch.dict(os.environ, {"XIANGHUA_API_TOKEN": TOKEN}):
            self.client.cookies.set("t", TOKEN)
            try:
                response = self._delete_history()
            finally:
                self.client.cookies.clear()
        self.assertEqual(response.status_code, 204)

    def test_wrong_token_is_403(self) -> None:
        with patch.dict(os.environ, {"XIANGHUA_API_TOKEN": TOKEN}):
            response = self._delete_history({"X-XiangHua-Token": "not-the-token"})
        self.assertEqual(response.status_code, 403)

    def test_read_only_requests_are_never_gated(self) -> None:
        """The shell's readiness probe is a GET; gating it would break boot."""
        with patch.dict(os.environ, {"XIANGHUA_API_TOKEN": TOKEN}):
            self.assertEqual(self.client.get("/api/overview").status_code, 200)
            self.assertEqual(self.client.get("/api/config").status_code, 200)

    def test_same_origin_browser_fetch_is_allowed(self) -> None:
        headers = {"Origin": "http://127.0.0.1:7860", "Sec-Fetch-Site": "same-origin"}
        with patch.dict(os.environ, {"XIANGHUA_API_TOKEN": TOKEN}):
            response = self._delete_history(headers)
        self.assertEqual(response.status_code, 204)

    def test_foreign_origin_without_token_is_still_403(self) -> None:
        headers = {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}
        with patch.dict(os.environ, {"XIANGHUA_API_TOKEN": TOKEN}):
            response = self._delete_history(headers)
        self.assertEqual(response.status_code, 403)


class EntryPageCookieTests(unittest.TestCase):
    """``GET /?t=<token>`` 只在 token 与服务端 env 一致时种 cookie。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dist = Path(self._tmp.name) / "dist"
        self.dist.mkdir()
        (self.dist / "index.html").write_text("<html>app</html>", encoding="utf-8")
        patcher = patch.dict(os.environ, {"XIANGHUA_FRONTEND_DIST": str(self.dist)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(app_module.create_app())

    def test_matching_token_plants_httponly_strict_cookie(self) -> None:
        with patch.dict(os.environ, {"XIANGHUA_API_TOKEN": TOKEN}):
            response = self.client.get(f"/?t={TOKEN}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.cookies.get("t"), TOKEN)
        set_cookie = response.headers.get("set-cookie", "").lower()
        self.assertIn("httponly", set_cookie)
        self.assertIn("samesite=strict", set_cookie)

    def test_wrong_token_does_not_plant_a_cookie(self) -> None:
        with patch.dict(os.environ, {"XIANGHUA_API_TOKEN": TOKEN}):
            response = self.client.get("/?t=wrong")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.cookies.get("t"))

    def test_unset_token_never_sets_a_cookie(self) -> None:
        with patch.dict(os.environ):
            os.environ.pop("XIANGHUA_API_TOKEN", None)
            response = self.client.get(f"/?t={TOKEN}")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.cookies.get("t"))


class ApiKeyRegistryUnavailableRouteTests(unittest.TestCase):
    """多租户注册表被占用时必须 503，而不是把每个租户都判成 401。"""

    def test_locked_registry_returns_503_not_401(self) -> None:
        from backend.services.api_keys import ApiKeyRegistry

        with tempfile.TemporaryDirectory() as tmp:
            keys_path = Path(tmp) / "api_keys.json"
            created = ApiKeyRegistry(keys_path).create_key("tenant-a")
            client = TestClient(app_module.create_app())
            reader = Path.read_text
            target_name = keys_path.name

            def failing(self, *args, **kwargs):
                if self.name == target_name:
                    raise PermissionError(13, "另一个程序正在使用此文件，进程无法访问。")
                return reader(self, *args, **kwargs)

            with (
                patch.dict(os.environ, {"XIANGHUA_API_KEYS_FILE": str(keys_path)}),
                patch.object(Path, "read_text", failing),
            ):
                response = client.get(
                    "/v1/health", headers={"Authorization": f"Bearer {created['token']}"}
                )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "API_KEY_REGISTRY_UNAVAILABLE")


class StartupRecoveryTests(unittest.TestCase):
    """lifespan 必须调用各服务的恢复钩子，但钩子缺失/失败都不能挡住启动。"""

    def test_hooks_are_called_and_failures_are_swallowed(self) -> None:
        with (
            patch.object(training, "recover_interrupted_steps", side_effect=RuntimeError("boom")),
            patch.object(media_sessions, "recover_interrupted", return_value=2) as recover,
        ):
            app_module._recover_interrupted_work()  # 不抛
        self.assertTrue(recover.called)

    def test_missing_hook_is_skipped(self) -> None:
        with (
            patch.object(training, "recover_interrupted_steps", None),
            patch.object(media_sessions, "recover_interrupted", None),
        ):
            app_module._recover_interrupted_work()


if __name__ == "__main__":
    unittest.main()
