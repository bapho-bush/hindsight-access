import json
import unittest
from unittest.mock import AsyncMock

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

from hindsight_access.mcp import handle


class Query(BaseModel):
    query: str = Field(min_length=1)
    limit: int = 5


class MCPTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        self.key = {"grants": {"b": ["recall"], "a": ["recall", "retain"]}}
        self.invoke = AsyncMock(return_value={"results": ["пример"]})
        schemas = {"recall": Query, "retain": Query, "reflect": Query}

        @app.post("/mcp")
        async def mcp(request: Request):
            return await handle(request, self.key, self.invoke, schemas)

        self.client = TestClient(
            app, headers={"Accept": "application/json, text/event-stream"}
        )
        self.addCleanup(self.client.close)

    def rpc(self, method, **params):
        body = {"jsonrpc": "2.0", "id": 0, "method": method, "params": params}
        response = self.client.post("/mcp", json=body)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual((data["jsonrpc"], data["id"]), ("2.0", 0))
        return data

    def test_initialization_and_ping(self):
        for version, expected in [
            ("2025-06-18", "2025-06-18"),
            ("unknown", "2025-11-25"),
        ]:
            info = self.rpc(
                "initialize",
                protocolVersion=version,
                capabilities={},
                clientInfo={"name": "test", "version": "1"},
            )["result"]
            self.assertEqual(info["protocolVersion"], expected)
            self.assertEqual(info["capabilities"], {"tools": {}})
        self.assertEqual(self.rpc("ping")["result"], {})
        self.assertEqual(self.rpc("unsupported")["error"]["code"], -32601)

    def test_notifications_never_invoke_tools(self):
        for method in (
            "notifications/initialized",
            "notifications/cancelled",
            "tools/call",
        ):
            params = {"name": "retain", "arguments": {"bank_id": "a", "query": "hello"}}
            response = self.client.post(
                "/mcp", json={"jsonrpc": "2.0", "method": method, "params": params}
            )
            self.assertEqual((response.status_code, response.content), (202, b""))
        self.invoke.assert_not_awaited()

    def test_schema_is_scoped_per_tool_and_per_request(self):
        tools = {
            t["name"]: t["inputSchema"]
            for t in self.rpc("tools/list")["result"]["tools"]
        }
        self.assertEqual(set(tools), {"recall", "retain"})
        self.assertEqual(tools["recall"]["properties"]["bank_id"]["enum"], ["a", "b"])
        self.assertEqual(tools["retain"]["properties"]["bank_id"]["enum"], ["a"])
        self.assertEqual(set(tools["recall"]["required"]), {"bank_id", "query"})
        self.assertEqual(tools["recall"]["properties"]["query"]["minLength"], 1)
        self.key["grants"] = {}
        self.assertEqual(self.rpc("tools/list")["result"]["tools"], [])

    def test_call_passes_only_operation_inputs(self):
        params = {"name": "recall", "arguments": {"bank_id": "b", "query": "search"}}
        result = self.rpc("tools/call", **params)["result"]
        self.invoke.assert_awaited_once_with("b", "recall", {"query": "search"})
        self.assertEqual(result["structuredContent"], self.invoke.return_value)
        self.assertEqual(
            json.loads(result["content"][0]["text"]), self.invoke.return_value
        )

    def test_denied_and_malformed_calls_do_not_dispatch(self):
        for name, bank in [
            ("retain", "b"),
            ("reflect", "a"),
            ("unknown", "a"),
            ("recall", []),
            ([], "a"),
        ]:
            reply = self.rpc(
                "tools/call", name=name, arguments={"bank_id": bank, "query": "private"}
            )
            self.assertEqual(reply["error"]["code"], -32602)
            self.assertNotIn("private", str(reply))
        self.invoke.assert_not_awaited()

    def test_execution_errors(self):
        params = {"name": "recall", "arguments": {"bank_id": "b", "query": ["private"]}}
        self.invoke.side_effect = lambda bank, name, args: Query.model_validate(args)
        error = self.rpc("tools/call", **params)["result"]
        self.assertTrue(error["isError"])
        self.assertNotIn("private", str(error))
        self.invoke.side_effect = HTTPException(403, "Denied")
        self.assertTrue(self.rpc("tools/call", **params)["result"]["isError"])
        self.invoke.side_effect = HTTPException(500, "private")
        self.assertNotIn("private", str(self.rpc("tools/call", **params)))
        self.invoke.side_effect = RuntimeError("private")
        reply = self.rpc("tools/call", **params)
        self.assertEqual(reply["error"]["code"], -32603)
        self.assertNotIn("private", str(reply))

    def test_transport_validation(self):
        body = {"jsonrpc": "2.0", "method": "ping", "id": "test"}
        for headers, status in [
            ({"Origin": "https://example.org"}, 403),
            ({"Content-Type": "text/plain"}, 415),
            ({"MCP-Protocol-Version": "unknown"}, 400),
        ]:
            self.assertEqual(
                self.client.post("/mcp", json=body, headers=headers).status_code, status
            )
        self.assertEqual(self.client.get("/mcp").status_code, 405)
        for raw, code in [
            (b"{private", -32700),
            (b"[]", -32600),
            (b'{"jsonrpc":"2.0","method":"ping","id":null}', -32600),
            (b'{"jsonrpc":"2.0","method":"ping","id":true}', -32600),
        ]:
            response = self.client.post(
                "/mcp", content=raw, headers={"Content-Type": "application/json"}
            )
            self.assertEqual(
                (response.status_code, response.json()["error"]["code"]), (400, code)
            )
            self.assertNotIn("private", response.text)


if __name__ == "__main__":
    unittest.main()
