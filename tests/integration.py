"""Run inside the disposable Compose API container, with the mock provider."""

import asyncio
import json
import os
import time
import unittest
from contextlib import asynccontextmanager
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


MCP_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


@asynccontextmanager
async def mcp_client(credentials, path="/mcp"):
    async with (
        httpx.AsyncClient(headers=credentials, timeout=60) as http,
        streamable_http_client(HOST + path, http_client=http) as (read, write, _),
        ClientSession(read, write) as client,
    ):
        await client.initialize()
        yield client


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

    def test_catalog_and_permissions(self):
        kb = "/v1/default/knowledge-banks"
        docs = self.bank + "-docs"
        self.issue(["recall"])
        edit = KEYS + "/" + self.key + "/permissions"
        self.http.post(
            kb, headers=self.native, json={"bank_id": docs}
        ).raise_for_status()
        self.addCleanup(self.http.delete, kb + "/" + docs, headers=self.native)
        catalog = self.http.get(ROOT + "/api/banks", headers=self.admin).json()
        self.assertEqual(catalog["kinds"][docs], "knowledge")
        tools = catalog["tools"]
        for bad in (
            {docs: ["recall"]},
            {self.bank: ["get_knowledge_bank"]},
            {docs: ["create_bank"]},
            {docs: ["*"]},
        ):
            self.assertEqual(
                self.http.put(
                    edit, headers=self.admin, json={"grants": bad}
                ).status_code,
                422,
            )
        self.assertEqual(
            self.http.put(
                edit, headers=self.agent, json={"grants": {self.bank: ["get_bank"]}}
            ).status_code,
            401,
        )

        def change(grants, create=None):
            r = self.http.put(
                edit,
                headers=self.admin,
                json={"grants": grants, "create_tools": create or []},
            )
            self.assertEqual(r.status_code, 200, r.text)
            self.assertNotIn("token", r.json())

        async def run():
            async with (
                mcp_client(self.native) as admin,
                mcp_client(self.agent) as client,
            ):
                change(
                    {self.bank: tools["memory"], docs: tools["knowledge"]},
                    tools["create"],
                )
                full = {t.name for t in (await admin.list_tools()).tools}
                self.assertEqual(full, set(sum(tools.values(), [])))
                visible = (await client.list_tools()).tools
                self.assertEqual(full, {t.name for t in visible})
                for tool in visible:
                    if tool.name in (
                        "list_banks",
                        "list_knowledge_banks",
                        *tools["create"],
                    ):
                        continue
                    expected = docs if tool.name in tools["knowledge"] else self.bank
                    self.assertEqual(
                        tool.inputSchema["properties"]["bank_id"]["enum"], [expected]
                    )
                for op, target in [
                    ("list_banks", self.bank),
                    ("list_knowledge_banks", docs),
                ]:
                    result = await self.call(client, op, {})
                    self.assertEqual(result["total"], 1)
                    self.assertEqual([r["bank_id"] for r in result["banks"]], [target])
                await self.call(client, "get_bank_stats", {"bank_id": self.bank})
                await self.call(
                    client,
                    "sync_retain",
                    {"bank_id": self.bank, "content": "Blue room."},
                )
                await self.call(
                    client,
                    "ingest_knowledge_text",
                    {
                        "bank_id": docs,
                        "text": "Blue workshop and desk.",
                        "document_id": "guide",
                    },
                )
                change({docs: ["get_knowledge_document", "search_knowledge_bank"]})
                result = await self.call(
                    client,
                    "get_knowledge_document",
                    {"bank_id": docs, "document_id": "guide"},
                )
                self.assertEqual(
                    result["passages"][0]["text"], "Blue workshop and desk."
                )
                self.assertTrue(
                    (
                        await self.call(
                            client,
                            "search_knowledge_bank",
                            {"bank_id": docs, "query": "blue workshop"},
                        )
                    )["results"]
                )
                await self.denied(client, "recall", {"bank_id": self.bank, **QUERY})
                await self.denied(
                    client,
                    "get_knowledge_document",
                    {"bank_id": docs + "-other", "document_id": "guide"},
                )
                await self.denied(
                    client,
                    "delete_knowledge_document",
                    {"bank_id": docs, "document_id": "guide"},
                )
                await self.denied(client, "list_knowledge_banks", {})
                async with mcp_client(self.agent, "/mcp/kb/" + docs + "/") as scoped:
                    self.assertEqual(
                        {t.name for t in (await scoped.list_tools()).tools},
                        {"get_knowledge_document", "search_knowledge_bank"},
                    )
                    await self.call(
                        scoped, "get_knowledge_document", {"document_id": "guide"}
                    )
                    await self.denied(
                        scoped,
                        "get_knowledge_document",
                        {"document_id": "guide", "bank_id": docs},
                    )
                change({}, tools["create"])
                self.assertEqual(
                    {t.name for t in (await client.list_tools()).tools},
                    set(tools["create"]),
                )
                await self.denied(
                    client, "create_bank", {"bank_id": self.bank, "name": "changed"}
                )
                for op, root in [
                    ("create_bank", NATIVE),
                    ("create_knowledge_bank", kb),
                ]:
                    new = self.bank + "-new-" + op
                    self.addCleanup(
                        self.http.delete, root + "/" + new, headers=self.native
                    )
                    self.assertEqual(
                        (await self.call(client, op, {"bank_id": new}))["bank_id"], new
                    )
                    self.assertIn(
                        new,
                        self.http.get(ROOT + "/api/banks", headers=self.admin).json()[
                            "banks"
                        ],
                    )
                    await self.denied(client, op, {"bank_id": new})
                    await self.denied(client, "get_bank", {"bank_id": new})
                change({self.bank: ["list_banks"]})
                await self.denied(
                    client, "create_bank", {"bank_id": self.bank + "-blocked"}
                )

        asyncio.run(run())
        self.http.delete(KEYS + "/" + self.key, headers=self.admin).raise_for_status()
        self.assertEqual(
            self.http.put(
                edit, headers=self.admin, json={"grants": {self.bank: ["recall"]}}
            ).status_code,
            409,
        )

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
        for path in ("/mcp", "/mcp/" + self.bank + "/"):
            self.assertEqual(self.http.get(path).status_code, 200)
            for credentials in ({}, self.admin, headers(self.cp_key)):
                self.assertEqual(
                    self.http.post(
                        path, json=MCP_INIT, headers=credentials
                    ).status_code,
                    401,
                )
            for credentials in (self.native, self.agent):
                result = self.http.post(path, json=MCP_INIT, headers=credentials)
                self.assertEqual(result.status_code, 200)
                self.assertIn("serverInfo", result.text)
        self.assertEqual(
            self.http.post(
                ROOT + "/mcp", json=MCP_INIT, headers=self.agent
            ).status_code,
            404,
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
            self.http.post(
                self.path + "/memories/recall", headers=self.agent, json=QUERY
            ).status_code,
            (401, 403),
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
        self.assert_mcp_unauthorized()

    def assert_mcp_unauthorized(self):
        self.assertEqual(
            self.http.post("/mcp", headers=self.agent, json=MCP_INIT).status_code, 401
        )

    def test_expiry(self):
        self.issue(["recall"], (datetime.now(UTC) + timedelta(seconds=1)).isoformat())
        self.assertEqual(self.http.get(BANKS, headers=self.agent).status_code, 200)
        time.sleep(1.1)
        self.assertEqual(self.http.get(BANKS, headers=self.agent).status_code, 401)
        self.assert_mcp_unauthorized()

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
        self.assert_mcp_unauthorized()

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
        self.issue(["reflect"])
        self.assertTrue(post("/reflect", QUERY).json()["text"])
        self.assertEqual(post("/memories", {"items": [note]}).status_code, 403)

    async def call(self, client, tool, args):
        result = await client.call_tool(tool, args)
        self.assertFalse(result.isError, tool)
        data = result.structuredContent or json.loads(result.content[0].text)
        self.assertIsNone(data.get("error"), data.get("error"))
        return data

    async def denied(self, client, tool, args):
        try:
            result = await client.call_tool(tool, args)
        except McpError:
            return
        self.assertTrue(result.isError, tool)

    def test_concurrent_agents(self):
        self.issue(["retain"])
        writer = self.agent
        self.issue(["recall", "reflect"])
        reader = self.agent

        async def check(credentials, permitted):
            async with mcp_client(credentials) as client:
                for _ in range(3):
                    tools = (await client.list_tools()).tools
                    self.assertEqual({t.name for t in tools}, permitted)

        async def run():
            await asyncio.gather(
                check(writer, {"retain"}), check(reader, {"recall", "reflect"})
            )

        asyncio.run(run())

    def test_shared_mcp(self):
        self.issue(["recall", "retain"])
        other = self.bank + "-other"
        other_path = NATIVE + "/" + other
        self.http.put(other_path, headers=self.native, json={}).raise_for_status()
        try:
            asyncio.run(self.check_mcp(other))
        finally:
            self.http.delete(other_path, headers=self.native).raise_for_status()

    async def check_mcp(self, other):
        query = {"bank_id": self.bank, **QUERY}
        async with mcp_client(self.agent) as client:
            tools = (await client.list_tools()).tools
            self.assertEqual({t.name for t in tools}, {"recall", "retain"})
            for tool in tools:
                self.assertEqual(
                    tool.inputSchema["properties"]["bank_id"]["enum"],
                    [self.bank],
                )
            await self.denied(client, "list_banks", {})
            await self.denied(client, "create_bank", {"bank_id": other})
            await self.denied(client, "recall", QUERY)
            await self.denied(
                client,
                "retain",
                {"bank_id": self.bank, "content": "sample", "document_id": "existing"},
            )
            await self.denied(client, "reflect", query)
            await self.denied(client, "recall", {"bank_id": other, **QUERY})
            write = await self.call(
                client,
                "retain",
                {"content": "The workshop is blue.", "bank_id": self.bank},
            )
            self.assertEqual(write["status"], "accepted")
            # Native retain schedules extraction on Hindsight's worker.
            operation = self.path + "/operations/" + write["operation_id"]
            deadline = time.monotonic() + 60
            while True:
                status = (
                    self.http.get(operation, headers=self.native)
                    .raise_for_status()
                    .json()["status"]
                )
                if status not in ("pending", "processing"):
                    break
                self.assertLess(time.monotonic(), deadline)
                await asyncio.sleep(0.3)
            self.assertEqual(status, "completed")
            self.assertTrue((await self.call(client, "recall", query))["results"])

        async with mcp_client(self.agent, f"/mcp/{self.bank}/") as client:
            self.assertTrue((await self.call(client, "recall", QUERY))["results"])
            await self.denied(client, "recall", {"bank_id": other, **QUERY})
            await self.denied(client, "reflect", QUERY)

        for path in (f"/mcp/{other}/", f"/mcp/kb/{self.bank}/"):
            result = self.http.post(path, json=MCP_INIT, headers=self.agent)
            if result.status_code == 200:
                # FastMCP returns a JSON-RPC error over an HTTP 200 stream.
                self.assertIn('"error":', result.text)
                self.assertNotIn('"result":', result.text)
                self.assertNotIn('"instructions":', result.text)
            else:
                self.assertIn(result.status_code, (401, 403))

        async with mcp_client({**self.agent, "X-Bank-Id": other}) as client:
            await self.denied(client, "recall", QUERY)

        self.issue(["reflect"])
        async with mcp_client(self.agent) as client:
            self.assertEqual(
                [t.name for t in (await client.list_tools()).tools], ["reflect"]
            )
            self.assertTrue((await self.call(client, "reflect", query))["text"])
            await self.denied(client, "recall", query)

        async with mcp_client(self.native) as client:
            self.assertIn(
                "list_banks", {t.name for t in (await client.list_tools()).tools}
            )
            self.assertTrue((await self.call(client, "list_banks", {}))["banks"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
