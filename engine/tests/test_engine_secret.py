"""The engine trusts only the secret it shares with LibreChat, never a missing one."""
import os
import time
import unittest
from unittest.mock import patch

import jwt
from starlette.testclient import TestClient

from engine import access, server

ENGINE = "engine-secret-that-is-long-enough-for-hs256"
REPORTS = "reports-secret-that-is-long-enough-for-hs256"
PROJECT = "507f1f77bcf86cd799439012"


def project_token(secret):
    claims = {"aud": "omicsbase-openhands", "iss": "librechat", "purpose": "project",
              "project_id": PROJECT, "sub": "u1", "exp": int(time.time()) + 60}
    return jwt.encode(claims, secret, algorithm="HS256")


class EngineSecretTests(unittest.TestCase):
    def test_engine_secret_takes_precedence_over_the_reports_secret(self):
        env = {"OMICSBASE_ENGINE_SECRET": ENGINE, "OMICSBASE_AUTH_SECRET": REPORTS}
        with patch.dict(os.environ, env):
            self.assertTrue(access.verify_project(project_token(ENGINE), PROJECT))
            self.assertFalse(access.verify_project(project_token(REPORTS), PROJECT))

    def test_reports_secret_is_used_when_no_engine_secret_is_set(self):
        with patch.dict(os.environ, {"OMICSBASE_AUTH_SECRET": REPORTS}):
            os.environ.pop("OMICSBASE_ENGINE_SECRET", None)
            self.assertTrue(access.verify_project(project_token(REPORTS), PROJECT))

    def test_execute_and_cancel_refuse_when_no_secret_is_configured(self):
        client = TestClient(server.app)
        with patch.object(server, "INTERNAL_SECRET", ""):
            for path in ("/api/execute", "/api/cancel"):
                self.assertEqual(client.post(path, json={"code": "1"}).status_code, 401)

    def test_execute_refuses_a_wrong_secret(self):
        client = TestClient(server.app)
        with patch.object(server, "INTERNAL_SECRET", ENGINE):
            res = client.post("/api/execute", json={"code": "1"}, headers={"X-Internal-Secret": REPORTS})
            self.assertEqual(res.status_code, 401)

    def test_the_notes_tool_connection_needs_the_secret(self):
        client = TestClient(server.app)
        with patch.dict(os.environ, {"OMICSBASE_ENGINE_SECRET": ENGINE}):
            for headers in ({}, {"X-Internal-Secret": REPORTS}):
                self.assertEqual(client.get("/sse", headers=headers).status_code, 401)
                self.assertEqual(client.post("/messages/?session_id=x", headers=headers).status_code, 401)
            # With the secret the request reaches MCP, which rejects the unknown session.
            res = client.post("/messages/?session_id=x", headers={"X-Internal-Secret": ENGINE})
            self.assertNotEqual(res.status_code, 401)

    def test_the_project_cookie_is_https_only_when_the_engine_is_reached_over_https(self):
        client = TestClient(server.app)
        url = f"/api/projects/{PROJECT}/status"
        for base, secure in (("http://localhost:8001", False), ("https://omics.example.org/omics-engine", True)):
            env = {"OMICSBASE_ENGINE_SECRET": ENGINE, "BASE_URL": base}
            with patch.dict(os.environ, env):
                res = client.get(url, headers={"Authorization": f"Bearer {project_token(ENGINE)}"})
                self.assertEqual(res.status_code, 200)
                self.assertEqual("secure" in res.headers["set-cookie"].lower(), secure)

    def test_a_project_token_in_the_address_is_not_accepted(self):
        # A token in a URL ends up in logs, browser history and Referer headers.
        client = TestClient(server.app)
        with patch.dict(os.environ, {"OMICSBASE_ENGINE_SECRET": ENGINE}):
            token = project_token(ENGINE)
            for name in ("token", "ticket"):
                res = client.get(f"/projects/{PROJECT}/_site/index.html?{name}={token}")
                self.assertEqual(res.status_code, 401)
            res = client.get(f"/projects/{PROJECT}/_site/index.html", headers={"Authorization": f"Bearer {token}"})
            self.assertNotEqual(res.status_code, 401)


if __name__ == "__main__":
    unittest.main()
