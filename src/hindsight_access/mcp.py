"""Stateless, JSON-only Streamable HTTP for authenticated MCP clients."""

import json
from collections.abc import Callable

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError
from pydantic_core import from_json

_VERSIONS = ("2025-03-26", "2025-06-18", "2025-11-25")
_DESCRIPTIONS = {
    "recall": "Search memories in a bank.",
    "retain": "Store information in a bank.",
    "reflect": "Answer a question using memories in a bank.",
}


def _tools(grants: dict, schemas: dict[str, type[BaseModel]]) -> list[dict]:
    tools = []
    for name, model in schemas.items():
        banks = sorted(
            bank for bank, operations in grants.items() if name in operations
        )
        if not banks:
            continue
        schema = model.model_json_schema()
        schema["properties"]["bank_id"] = {"type": "string", "enum": banks}
        schema.setdefault("required", []).append("bank_id")
        tools.append(
            {"name": name, "description": _DESCRIPTIONS[name], "inputSchema": schema}
        )
    return tools


def _error(code: int, message: str, rpc_id=None, status: int = 200) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}},
        status_code=status,
    )


def _tool_error(message: str) -> dict:
    return {"isError": True, "content": [{"type": "text", "text": message}]}


async def handle(
    request: Request, key: dict, invoke: Callable, schemas: dict[str, type[BaseModel]]
) -> Response:
    # This endpoint accepts native MCP clients only, with no trusted browser origins.
    if "origin" in request.headers:
        return Response(status_code=403)
    content_type = request.headers.get("content-type", "").partition(";")[0]
    if content_type.strip().lower() != "application/json":
        return Response(status_code=415)
    if request.headers.get("mcp-protocol-version", _VERSIONS[0]) not in _VERSIONS:
        return _error(-32600, "Unsupported protocol version", status=400)

    try:
        message = from_json(await request.body(), allow_inf_nan=False)
    except ValueError:
        return _error(-32700, "Parse error", status=400)

    if (
        not isinstance(message, dict)
        or message.get("jsonrpc") != "2.0"
        or not isinstance(message.get("method"), str)
        or "result" in message
        or "error" in message
        or ("id" in message and type(message["id"]) not in (str, int))
    ):
        return _error(-32600, "Invalid request", status=400)
    if "id" not in message:
        return Response(status_code=202)

    rpc_id, method = message["id"], message["method"]
    params = message.get("params", {})
    if not isinstance(params, dict):
        return _error(-32602, "Invalid parameters", rpc_id)

    if method == "initialize":
        version = params.get("protocolVersion")
        if not isinstance(version, str):
            return _error(-32602, "Missing protocol version", rpc_id)
        result = {
            "protocolVersion": version if version in _VERSIONS else _VERSIONS[-1],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "hindsight-access", "version": "0.2.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": _tools(key["grants"], schemas)}
    elif method == "tools/call":
        name, args = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or not isinstance(args, dict):
            return _error(-32602, "Invalid tool parameters", rpc_id)
        bank = args.pop("bank_id", None)
        if (
            not isinstance(bank, str)
            or name not in schemas
            or name not in key["grants"].get(bank, ())
        ):
            return _error(-32602, "Tool or bank unavailable", rpc_id)
        try:
            output = await invoke(bank, name, args)
            result = {
                "content": [
                    {"type": "text", "text": json.dumps(output, ensure_ascii=False)}
                ],
                "structuredContent": output,
            }
        except ValidationError:
            result = _tool_error("Invalid arguments. Check the tool's input schema.")
        except HTTPException as exc:
            safe = 400 <= exc.status_code < 500 and isinstance(exc.detail, str)
            result = _tool_error(exc.detail if safe else "Tool failed")
        except Exception:  # noqa: BLE001 - engine details are private
            return _error(-32603, "Internal error", rpc_id)
    else:
        return _error(-32601, "Method not found", rpc_id)
    return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": result})
