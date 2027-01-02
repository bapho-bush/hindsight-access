"""Authentication and per-call authorization for the Hindsight MCP server."""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from uuid import uuid4

from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware
from fastmcp.tools.tool import ToolResult
from hindsight_api import mcp_tools
from hindsight_api.api import mcp as native
from hindsight_api.config import get_config
from hindsight_api.extensions.builtin.tenant import ApiKeyTenantExtension
from hindsight_api.extensions.mcp import MCPExtension
from hindsight_api.extensions.operation_validator import (
    BankListScope,
    OperationValidatorExtension,
    ValidationResult,
)
from hindsight_api.extensions.tenant import AuthenticationError, TenantContext
from pydantic import ValidationError

from . import store

# Hindsight creates a new stateless transport for each POST. The engine gets
# access only inside an authorized call, never just from a token on a REST route.
_agent = ContextVar("access_agent", default=None)
_call = ContextVar("access_call", default=None)


@contextmanager
def authorized_call(key_id, bank, operation, grants=None):
    token = _call.set((key_id, bank, operation, grants or {}))
    try:
        yield
    finally:
        _call.reset(token)


class AccessTenant(ApiKeyTenantExtension):
    pool = None
    mcp_guarded = False
    access_tools = frozenset()

    async def authenticate_mcp(self, context):
        _agent.set(None)
        if context.api_key == self.expected_api_key:
            return await super().authenticate(context)
        if self.pool is None or not context.api_key:
            raise AuthenticationError("Missing or invalid MCP key")
        key = await store.authenticate(self.pool, context.api_key)
        if key is None:
            raise AuthenticationError("Invalid or expired agent key")
        # The upstream multi-bank filter sees the session bank. Apply each
        # target's configured tool ceiling before discovery and invocation.
        for bank, enabled in key.pop("tool_limits").items():
            allowed = mcp_tools.canonical_tool_names(enabled)
            key["grants"][bank] = [t for t in key["grants"][bank] if t in allowed]
        context.api_key_id = str(key["id"])
        _agent.set(key)
        return TenantContext(schema_name="public")

    async def authenticate(self, context):
        call = _call.get()
        if call and context.api_key_id and context.api_key_id == call[0]:
            return TenantContext(schema_name="public")
        return await super().authenticate(context)


class AccessValidator(OperationValidatorExtension):
    """Check the resolved target at the engine, including internal reads by reflect."""

    @staticmethod
    def _check(ctx, operation):
        call = _call.get()
        if call is None:
            return ValidationResult.accept()
        _, bank, allowed, _ = call
        if bank == ctx.bank_id and (
            operation == allowed
            or (operation == "recall" and allowed == "reflect")
            or (operation == "retain" and allowed == "sync_retain")
        ):
            return ValidationResult.accept()
        return ValidationResult.reject("Bank or operation not granted")

    async def validate_retain(self, ctx):
        return self._check(ctx, "retain")

    async def validate_recall(self, ctx):
        return self._check(ctx, "recall")

    async def validate_reflect(self, ctx):
        return self._check(ctx, "reflect")

    async def bank_list_scope(self, request_context):
        return self._scope("list_banks")

    async def knowledge_bank_list_scope(self, request_context):
        return self._scope("list_knowledge_banks")

    @staticmethod
    def _scope(tool):
        call = _call.get()
        if call is None:
            return BankListScope()
        return BankListScope(
            bank_ids=[
                b for b, ops in call[3].items() if call[2] == tool and tool in ops
            ]
        )

    async def validate_bank_read(self, ctx):
        call = _call.get()
        if call is None or ctx.bank_id == call[1]:
            return ValidationResult.accept()
        return ValidationResult.reject("Bank not granted")

    async def validate_bank_write(self, ctx):
        return await self.validate_bank_read(ctx)

    async def validate_knowledge_bank_read(self, ctx):
        call = _call.get()
        if call is None:
            return ValidationResult.accept()
        _, bank, op, grants = call
        action = getattr(ctx, "operation", None)
        if op == "reflect":
            searchable = "search_knowledge_bank" in grants.get(ctx.bank_id, ())
            if action == "search_knowledge_bank" and searchable:
                return ValidationResult.accept()
        elif bank == ctx.bank_id:
            expected = {
                "get_knowledge_bank": "get_knowledge_bank",
                "create_knowledge_bank": "get_knowledge_bank",
                "get_knowledge_document": "get_knowledge_bank_document",
                "list_knowledge_documents": "list_knowledge_bank_documents",
                "list_knowledge_tags": "list_knowledge_bank_tags",
                "search_knowledge_bank": "search_knowledge_bank",
            }
            if action and expected.get(op) == action:
                return ValidationResult.accept()
        return ValidationResult.reject("Knowledge bank not granted")

    async def validate_knowledge_bank_write(self, ctx):
        return self._check(
            ctx,
            {
                "ingest_knowledge_bank": "ingest_knowledge_text",
                "delete_knowledge_bank_document": "delete_knowledge_document",
                "delete_knowledge_bank": "delete_knowledge_bank",
            }.get(ctx.operation),
        )

    async def validate_create_knowledge_bank(self, ctx):
        return self._check(ctx, "create_knowledge_bank")

    async def validate_create_bank(self, ctx):
        return self._check(ctx, "create_bank")


CREATE = {"create_bank", "create_knowledge_bank"}
LIST = {"list_banks", "list_knowledge_banks"}


def catalog(tenant):
    enabled = tenant.access_tools
    if not get_config().enable_sessions:
        enabled = enabled - mcp_tools._SESSION_TOOLS
    if not get_config().enable_kb:
        enabled = enabled - mcp_tools._KNOWLEDGE_TOOLS
    return {
        "memory": sorted(enabled - mcp_tools._KNOWLEDGE_TOOLS - CREATE),
        "knowledge": sorted((enabled & mcp_tools._KNOWLEDGE_TOOLS) - CREATE),
        "create": sorted(enabled & CREATE),
    }


class AccessMCP(MCPExtension):
    def register_tools(self, mcp, memory):
        tools = native._get_mcp_tools(mcp)
        names = set(tools) & mcp_tools._ALL_TOOLS
        multi = bool(names & LIST) or any(
            "bank_id" in tools[op].parameters["properties"] for op in names
        )
        if multi:
            memory.tenant_extension.access_tools = names
        # Run before Hindsight adds per-bank instructions to initialize.
        mcp.middleware.insert(0, GrantMiddleware(memory, names, multi))
        memory.tenant_extension.mcp_guarded = True


class GrantMiddleware(Middleware):
    def __init__(self, memory, names, multi):
        from . import Note, Search

        self.memory = memory
        self.names = names
        self.multi = multi
        # Preserve the existing, bounded schemas and append-only note semantics.
        self.models = {
            "retain": Note,
            "sync_retain": Note,
            "recall": Search,
            "reflect": Search,
        }

    def _schema(self, tool, banks, bank):
        op = tool.name
        if op in CREATE:
            # Native create_bank with name/mission also updates existing banks.
            return {
                "type": "object",
                "properties": {"bank_id": {"type": "string"}},
                "required": ["bank_id"],
                "additionalProperties": False,
            }
        schema = (
            self.models[op].model_json_schema()
            if op in self.models
            else deepcopy(tool.parameters)
        )
        if self.multi and op not in LIST:
            schema["properties"]["bank_id"] = {"type": "string", "enum": banks}
            if bank not in banks and "bank_id" not in schema.get("required", []):
                schema.setdefault("required", []).append("bank_id")
        return schema

    async def on_request(self, context, call_next):
        tenant = self.memory.tenant_extension
        if native.get_current_api_key() == tenant.expected_api_key:
            return await call_next(context)
        key = _agent.get()
        if not key or str(key["id"]) != native.get_current_api_key_id():
            raise ToolError("Missing agent credentials")
        grants = key["grants"]
        bank = native.get_current_bank_id()
        if not self.multi and not self.names.intersection(grants.get(bank, ())):
            raise ToolError("Bank unavailable")
        if context.method == "tools/list":
            visible = []
            for tool in await call_next(context):
                op = tool.name
                if op not in self.names:
                    continue
                banks = sorted(
                    b for b in grants if op in grants[b] and (self.multi or bank == b)
                )
                if not banks and op not in key["create_tools"]:
                    continue
                updates = {"parameters": self._schema(tool, banks, bank)}
                if op in CREATE:
                    updates["description"] = (
                        "Create a new bank by ID only. Existing IDs are refused."
                    )
                visible.append(tool.model_copy(update=updates))
            return visible
        if context.method == "tools/call":
            op = context.message.name
            args = dict(context.message.arguments or {})
            if op not in self.names or (not self.multi and "bank_id" in args):
                raise ToolError("Tool unavailable")
            if op in LIST:
                if "bank_id" in args or not any(op in ops for ops in grants.values()):
                    raise ToolError("Bank list not granted")
                bank = None
            elif op in CREATE:
                bank = args.get("bank_id")
                if (
                    op not in key["create_tools"]
                    or set(args) != {"bank_id"}
                    or not isinstance(bank, str)
                    or not bank.strip()
                    or await store.exists(tenant.pool, bank)
                ):
                    raise ToolError("Bank creation unavailable")
            else:
                if self.multi:
                    bank = args.pop("bank_id", bank)
                if not isinstance(bank, str) or op not in grants.get(bank, ()):
                    raise ToolError("Bank or operation not granted")
                if op in self.models:
                    try:
                        args = (
                            self.models[op]
                            .model_validate(args)
                            .model_dump(exclude_none=True)
                        )
                    except ValidationError:
                        raise ToolError("Invalid tool arguments") from None
                if op in ("retain", "sync_retain"):
                    args["document_id"] = str(uuid4())
                if self.multi:
                    args["bank_id"] = bank
            message = context.message.model_copy(update={"arguments": args})
            with authorized_call(str(key["id"]), bank, op, grants):
                result = await call_next(context.copy(message=message))
            if op in CREATE:
                # A concurrent creator may win. Never return an existing profile.
                data = json.loads(result.content[0].text)
                if "error" in data:
                    raise ToolError("Bank creation failed")
                return ToolResult(content=json.dumps({"bank_id": bank}))
            return result
        if context.method not in ("initialize", "ping"):
            raise ToolError("Method unavailable")
        return await call_next(context)
