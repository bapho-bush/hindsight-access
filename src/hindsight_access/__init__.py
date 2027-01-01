"""Hindsight OSS HTTP extension. Agent tokens never authenticate native routes."""

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from hindsight_api.config import get_config
from hindsight_api.engine.response_models import Budget
from hindsight_api.extensions.builtin.tenant import ApiKeyTenantExtension
from hindsight_api.extensions.http import HttpExtension
from hindsight_api.models import RequestContext
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from . import mcp, store
from .session import require_admin

Operation = Literal["recall", "retain", "reflect"]
Text = Annotated[str, StringConstraints(pattern=r"^[^\x00]*$")]
Label = Annotated[
    Text, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
]
Tags = Annotated[list[Label], Field(max_length=32)]
ASSETS = Path(__file__).parent
NO_CACHE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Issue(Input):
    name: Label
    description: Text = Field(default="", max_length=300)
    grants: dict[
        Text, Annotated[list[Operation], Field(min_length=1, max_length=3)]
    ] = Field(min_length=1, max_length=1000)
    expires_at: AwareDatetime | None = None


class Search(Input):
    query: str = Field(
        min_length=1, max_length=8192, pattern=r"^[^\x00]*[^\s\x00][^\x00]*$"
    )
    budget: Literal["low", "mid", "high"] = "low"
    max_tokens: int = Field(default=2048, ge=1, le=8192, strict=True)
    tags: Tags | None = None


class Note(Input):
    content: str = Field(
        min_length=1, max_length=65536, pattern=r"^[^\x00]*[^\s\x00][^\x00]*$"
    )
    context: Text = Field(default="", max_length=1024)
    tags: Tags | None = None


class Batch(Input):
    items: list[Note] = Field(min_length=1, max_length=16)


def bearer(request: Request) -> str:
    values = request.headers.getlist("authorization")
    if len(values) == 1:
        scheme, _, token = values[0].partition(" ")
        if scheme.lower() == "bearer" and token and token.isascii():
            return token
    raise HTTPException(401, "Expected one Bearer token")


class Access(HttpExtension):
    async def on_startup(self):
        tenant = self.memory.tenant_extension
        if (
            type(tenant) is not ApiKeyTenantExtension
            or tenant.mcp_auth_disabled
            or get_config().database_schema != "public"
        ):
            raise RuntimeError(
                "Requires ApiKeyTenantExtension, authenticated MCP and public schema"
            )
        self.tenant = tenant.expected_api_key
        cp_key = os.environ.get("HINDSIGHT_CP_ACCESS_KEY", "")
        if len(cp_key) < 32 or cp_key in (self.tenant, get_config().mcp_auth_token):
            raise RuntimeError(
                "Set a separate HINDSIGHT_CP_ACCESS_KEY (32+ characters) on the Control Plane and API"
            )
        self.cp_key = cp_key.encode()
        self.origin = self.config.get("origin", "")
        parts = urlsplit(self.origin)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or self.origin != f"{parts.scheme}://{parts.netloc}"
        ):
            raise RuntimeError(
                "Set HINDSIGHT_API_HTTP_ORIGIN to the public Control Plane origin without a trailing slash"
            )
        self.pool = await self.memory._get_pool()
        await store.initialize(self.pool)

    async def execute(self, key, bank_id, operation, body):
        if operation not in key["grants"].get(bank_id, ()):
            raise HTTPException(403, "Bank or operation not granted")
        # Only these three engine calls receive the native credential. Never forward headers.
        ctx = RequestContext(api_key=self.tenant, api_key_id=str(key["id"]))
        if operation == "retain":
            notes = body.items if isinstance(body, Batch) else [body]
            contents = [
                {**item.model_dump(exclude_none=True), "document_id": str(uuid4())}
                for item in notes
            ]
            await self.memory.retain_batch_async(bank_id, contents, request_context=ctx)
            return {
                "success": True,
                "bank_id": bank_id,
                "items_count": len(contents),
                "async": False,
            }
        args = {
            "bank_id": bank_id,
            "query": body.query,
            "budget": Budget(body.budget),
            "max_tokens": body.max_tokens,
            "tags": body.tags,
            "request_context": ctx,
        }
        if operation == "recall":
            result = await self.memory.recall_async(**args, prefer_observations=None)
            return {
                "results": [
                    {"id": str(x.id), "text": x.text, "type": x.fact_type}
                    for x in result.results
                ]
            }
        if operation == "reflect":
            return {"text": (await self.memory.reflect_async(**args)).text}
        raise HTTPException(403, "Unknown operation")

    def get_router(self, memory):
        self.memory = memory
        router = APIRouter(prefix="/access")

        async def admin(request: Request):
            require_admin(request, self.cp_key, self.origin)

        async def agent(request: Request, response: Response):
            response.headers.update(NO_CACHE)
            key = await store.authenticate(self.pool, bearer(request))
            if key is None:
                raise HTTPException(401, "Invalid or expired agent key")
            return key

        Agent = Annotated[store.Key, Depends(agent)]

        @router.get("", include_in_schema=False)
        async def redirect():
            return Response(status_code=307, headers={"Location": "access/"})

        @router.get("/", include_in_schema=False)
        async def page():
            return FileResponse(
                ASSETS / "index.html",
                headers={
                    **NO_CACHE,
                    "X-Frame-Options": "DENY",
                    "Content-Security-Policy": "default-src 'none'; style-src 'self'; script-src 'self'; "
                    "img-src 'self'; connect-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'",
                },
            )

        @router.get("/app.js", include_in_schema=False)
        async def script():
            return FileResponse(ASSETS / "app.js", headers=NO_CACHE)

        @router.get("/style.css", include_in_schema=False)
        async def styles():
            return FileResponse(ASSETS / "style.css", headers=NO_CACHE)

        management = APIRouter(prefix="/api", dependencies=[Depends(admin)])

        @management.get("/banks")
        async def banks():
            async with self.pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT bank_id FROM public.banks ORDER BY bank_id"
                )
            return JSONResponse(
                {"banks": [r["bank_id"] for r in rows]}, headers=NO_CACHE
            )

        @management.get("/keys")
        async def keys(response: Response):
            response.headers.update(NO_CACHE)
            return {"keys": await store.list_keys(self.pool)}

        @management.post("/keys", status_code=201)
        async def issue(data: Issue, response: Response):
            response.headers.update(NO_CACHE)
            if data.expires_at is not None and data.expires_at <= datetime.now(UTC):
                raise HTTPException(422, "Expiry must be in the future")
            if any(len(set(v)) != len(v) for v in data.grants.values()):
                raise HTTPException(422, "Duplicate grant")
            try:
                return await store.issue(self.pool, **data.model_dump())
            except ValueError:
                raise HTTPException(422, "Select existing banks only") from None

        @management.delete("/keys/{key_id}", status_code=204)
        async def revoke(key_id: UUID):
            if not await store.revoke(self.pool, key_id):
                raise HTTPException(404, "Key not found or already revoked")

        router.include_router(management)
        rest = APIRouter(prefix="/v1/default/banks")

        @rest.get("")
        async def list_banks(key: Agent):
            ids = sorted(key["grants"])
            return {
                "banks": [{"bank_id": b, "name": b} for b in ids],
                "total": len(ids),
            }

        @rest.post("/{bank_id}/memories")
        async def retain(bank_id: str, data: Batch, key: Agent):
            return await self.execute(key, bank_id, "retain", data)

        @rest.post("/{bank_id}/memories/recall")
        async def recall(bank_id: str, data: Search, key: Agent):
            return await self.execute(key, bank_id, "recall", data)

        @rest.post("/{bank_id}/reflect")
        async def reflect(bank_id: str, data: Search, key: Agent):
            return await self.execute(key, bank_id, "reflect", data)

        router.include_router(rest)

        @router.post("/mcp")
        async def tools(request: Request, key: Agent):
            schemas = {"recall": Search, "retain": Note, "reflect": Search}

            async def invoke(bank_id, operation, payload):
                data = schemas[operation].model_validate(payload)
                return await self.execute(key, bank_id, operation, data)

            response = await mcp.handle(request, key, invoke, schemas)
            response.headers.update(NO_CACHE)
            return response

        return router
