"""Run inside the disposable Compose API container, with the mock provider."""

import asyncio
import os
import time
import unittest
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import McpError

from hindsight_access.session import valid_session

HOST = "http://127.0.0.1:8888"
ROOT = "/ext/access"
KEYS = ROOT + "/api/keys"
NATIVE = "/v1/default/banks"
BANKS = ROOT + NATIVE
QUERY = {"query": "What color is the workshop?"}


def headers(token):
    return {"Authorization": "Bearer " + token}


class Integration(unittest.TestCase):
    def setUp(self):
        self.assertEqual(os.getenv("HINDSIGHT_API_LLM_PROVIDER"), "mock")
        self.http = httpx.Client(base_url=HOST, timeout=90)
        self.addCleanup(self.http.close)
        self.cp_key = os.environ["HINDSIGHT_CP_ACCESS_KEY"]
        login = httpx.post(
            "http://control-plane:9999/api/auth/login", json={"key": self.cp_key}
        )
        login.raise_for_status()
        self.session = login.cookies["hindsight_cp_access"]
        self.admin = {
            "Cookie": "hindsight_cp_access=" + self.session,
            "Origin": os.environ["HINDSIGHT_API_HTTP_ORIGIN"],
            "X-Hindsight-Access": "1",
        }
        self.native = headers(os.environ["HINDSIGHT_API_TENANT_API_KEY"])
        self.bank = "test-" + uuid4().hex
        self.path = NATIVE + "/" + self.bank
        self.create()
        self.addCleanup(self.remove)

    def create(self):
        self.http.put(self.path, headers=self.native, json={}).raise_for_status()

    def remove(self):
        self.http.delete(self.path, headers=self.native).raise_for_status()

    def issue(self, operations, expires_at=None):
        data = {
            "name": "Integration",
            "grants": {self.bank: operations},
            "expires_at": expires_at,
        }
        result = self.http.post(KEYS, headers=self.admin, json=data)
        self.assertEqual(result.status_code, 201)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.key = result.json()["key"]["id"]
        self.agent = headers(result.json()["token"])
        return result.json()["token"]

    def test_shared_login(self):
        issued = int(self.session.split(".")[0])
        for seconds, accepted in [
            (-61, False),
            (-60, True),
            (86400, True),
            (86401, False),
        ]:
            self.assertEqual(
                valid_session(self.session, self.cp_key.encode(), issued + seconds),
                accepted,
            )
        self.assertFalse(valid_session(self.session, b"rotated", issued))
        self.assertEqual(
            self.http.get(KEYS, headers=headers(self.cp_key)).status_code, 401
        )
        self.assertEqual(
            self.http.get(
                KEYS, headers={**self.admin, "Cookie": "hindsight_cp_access=invalid"}
            ).status_code,
            401,
        )
        no_origin = {k: v for k, v in self.admin.items() if k != "Origin"}
        self.assertEqual(self.http.get(KEYS, headers=no_origin).status_code, 200)
        for change in (
            {"Origin": "https://other.example"},
            {"Sec-Fetch-Site": "cross-site"},
            {"X-Hindsight-Access": ""},
            {"Origin": None},
        ):
            credentials = {
                k: v for k, v in {**self.admin, **change}.items() if v is not None
            }
            self.assertEqual(
                self.http.post(KEYS, headers=credentials, json={}).status_code, 403
            )
            self.assertEqual(
                self.http.delete(
                    KEYS + "/" + str(uuid4()), headers=credentials
                ).status_code,
                403,
            )

    def test_native_mcp_authentication(self):
        self.issue(["recall"])
        init = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        }
        for path in ("/mcp", "/mcp/" + self.bank + "/"):
            self.assertEqual(self.http.get(path).status_code, 200)
            for credentials in ({}, self.agent, self.admin, headers(self.cp_key)):
                self.assertEqual(
                    self.http.post(path, json=init, headers=credentials).status_code,
                    401,
                )
            result = self.http.post(path, json=init, headers=self.native)
            self.assertEqual(result.status_code, 200)
            self.assertIn("serverInfo", result.text)
        self.assertEqual(
            self.http.post(ROOT + "/mcp", json=init, headers=self.admin).status_code,
            401,
        )

    def test_management(self):
        for credentials in ({}, self.native):
            self.assertEqual(self.http.get(KEYS, headers=credentials).status_code, 401)
        for grants in (
            {},
            {"missing-bank": ["recall"]},
            {self.bank: ["delete"]},
            {self.bank: ["recall", "recall"]},
        ):
            response = self.http.post(
                KEYS, headers=self.admin, json={"name": "a", "grants": grants}
            )
            self.assertEqual(response.status_code, 422)
        token = self.issue(["recall"])
        self.assertEqual(self.http.get(KEYS, headers=self.agent).status_code, 401)
        self.assertEqual(self.http.get(BANKS, headers=self.admin).status_code, 401)
        self.assertIn(self.http.get(NATIVE, headers=self.agent).status_code, (401, 403))
        self.assertIn(
            self.http.post("/mcp/", headers=self.agent, json={}).status_code, (401, 403)
        )
        banks = self.http.get(BANKS, headers=self.agent).json()
        self.assertEqual([b["bank_id"] for b in banks["banks"]], [self.bank])
        result = self.http.get(KEYS, headers=self.admin)
        self.assertFalse(token in result.text)
        key = next(k for k in result.json()["keys"] if k["id"] == self.key)
        self.assertNotIn("digest", key)
        self.assertIsNotNone(key["last_used_at"])
        url = KEYS + "/" + self.key
        self.assertEqual(self.http.delete(url, headers=self.agent).status_code, 401)
        self.assertEqual(self.http.delete(url, headers=self.admin).status_code, 204)
        self.assertEqual(self.http.get(BANKS, headers=self.agent).status_code, 401)
        self.assertEqual(
            self.http.post(ROOT + "/mcp", headers=self.agent, json={}).status_code, 401
        )

    def test_expiry(self):
        self.issue(["recall"], (datetime.now(UTC) + timedelta(seconds=1)).isoformat())
        self.assertEqual(self.http.get(BANKS, headers=self.agent).status_code, 200)
        time.sleep(1.1)
        self.assertEqual(self.http.get(BANKS, headers=self.agent).status_code, 401)

    def test_recreated_bank(self):
        self.issue(["retain"])
        self.remove()
        self.assertEqual(self.http.get(BANKS, headers=self.agent).status_code, 401)
        self.create()
        keys = self.http.get(KEYS, headers=self.admin).json()["keys"]
        self.assertIs(
            next(k for k in keys if k["id"] == self.key)["banks_valid"], False
        )
        self.assertEqual(self.http.get(BANKS, headers=self.agent).status_code, 401)

    def test_operations(self):
        self.issue(["recall", "retain"])
        path = ROOT + self.path

        def post(suffix, data):
            return self.http.post(path + suffix, headers=self.agent, json=data)

        note = {"content": "The workshop is blue."}
        self.assertEqual(post("/reflect", QUERY).status_code, 403)
        self.assertEqual(post("-other/memories/recall", QUERY).status_code, 403)
        self.assertEqual(
            post(
                "/memories", {"items": [{**note, "document_id": "existing"}]}
            ).status_code,
            422,
        )
        post("/memories", {"items": [note]}).raise_for_status()
        self.assertTrue(post("/memories/recall", QUERY).json()["results"])
        asyncio.run(self.mcp())
        self.issue(["reflect"])
        self.assertTrue(post("/reflect", QUERY).json()["text"])
        self.assertEqual(post("/memories", {"items": [note]}).status_code, 403)

    async def mcp(self):
        async with (
            httpx.AsyncClient(headers=self.agent, timeout=60) as http,
            streamable_http_client(HOST + ROOT + "/mcp", http_client=http) as (
                read,
                write,
                _,
            ),
            ClientSession(read, write) as client,
        ):
            await client.initialize()
            tools = (await client.list_tools()).tools
            self.assertEqual({t.name for t in tools}, {"recall", "retain"})
            for tool in tools:
                self.assertEqual(
                    tool.inputSchema["properties"]["bank_id"]["enum"],
                    [self.bank],
                )
            response = await client.call_tool("recall", {"bank_id": self.bank, **QUERY})
            self.assertTrue(response.structuredContent["results"])
            with self.assertRaises(McpError):
                await client.call_tool("recall", {"bank_id": "other", **QUERY})


if __name__ == "__main__":
    unittest.main(verbosity=2)
