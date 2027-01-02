"""PostgreSQL storage for Hindsight access keys."""

import hashlib
import json
import re
import secrets
from typing import Any
from uuid import UUID, uuid4

from asyncpg import Pool, Record

Key = dict[str, Any]

_COLUMNS = """
    id, name, prefix, description, grants::text AS grants, create_tools,
    created_at, expires_at, revoked_at, last_used_at
"""

# Bank IDs can be reused. Compare creation times independently of the session time zone.
_BANK_VERSIONS = """
    jsonb_object_agg(g.bank_id, (extract(epoch FROM b.created_at) * 1000000)::bigint)
"""

_BANKS_VALID = f"""
bank_versions IS NOT DISTINCT FROM COALESCE((
    SELECT {_BANK_VERSIONS}
    FROM jsonb_object_keys(k.grants) AS g(bank_id)
    JOIN public.banks AS b USING (bank_id)
), '{{}}'::jsonb)
"""


def _key(row: Record) -> Key:
    return {**row, "grants": json.loads(row["grants"])}


async def initialize(pool: Pool) -> None:
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("""
            SELECT pg_advisory_xact_lock(hashtext('hindsight_access.keys'));
            CREATE SCHEMA IF NOT EXISTS hindsight_access;
            CREATE TABLE IF NOT EXISTS hindsight_access.keys (
                id uuid PRIMARY KEY,
                digest bytea UNIQUE NOT NULL,
                name text NOT NULL,
                prefix varchar(10) NOT NULL,
                description text NOT NULL,
                grants jsonb NOT NULL,
                bank_versions jsonb NOT NULL,
                created_at timestamptz NOT NULL DEFAULT now(),
                expires_at timestamptz,
                revoked_at timestamptz,
                last_used_at timestamptz
            );
            ALTER TABLE hindsight_access.keys ADD COLUMN IF NOT EXISTS
                create_tools text[] NOT NULL DEFAULT '{}';
        """)


async def _versions(conn, grants, tools):
    rows = await conn.fetch(
        """
        SELECT bank_id, kind, (extract(epoch FROM created_at) * 1000000)::bigint AS v
        FROM public.banks WHERE bank_id = ANY($1::text[]) FOR SHARE
        """,
        list(grants),
    )
    if len(rows) != len(grants):
        raise ValueError("Select existing banks only")
    for row in rows:
        if not set(grants[row["bank_id"]]).issubset(tools[row["kind"]]):
            raise ValueError("Tool unavailable for this bank type")
    return json.dumps({r["bank_id"]: r["v"] for r in rows})


async def issue(pool: Pool, name, description, grants, expires_at, create_tools, tools):
    token = "ha_" + secrets.token_urlsafe(32)
    async with pool.acquire() as conn, conn.transaction():
        versions = await _versions(conn, grants, tools)
        row = await conn.fetchrow(
            f"""
            INSERT INTO hindsight_access.keys
                (id, digest, name, prefix, description, grants, expires_at,
                 bank_versions, create_tools)
            VALUES ($1, $2, $3, $4, $5, $6::text::jsonb, $7, $8::text::jsonb, $9)
            RETURNING {_COLUMNS}
            """,
            uuid4(),
            hashlib.sha256(token.encode()).digest(),
            name,
            token[:10],
            description,
            json.dumps(grants),
            expires_at,
            versions,
            create_tools,
        )
    return {"key": _key(row), "token": token}


async def edit(pool: Pool, key_id: UUID, grants, create_tools, tools):
    async with pool.acquire() as conn, conn.transaction():
        versions = await _versions(conn, grants, tools)
        row = await conn.fetchrow(
            f"""
            UPDATE hindsight_access.keys AS k
            SET grants=$2::text::jsonb, create_tools=$3, bank_versions=$4::text::jsonb
            WHERE id=$1 AND revoked_at IS NULL
              AND (expires_at IS NULL OR expires_at > clock_timestamp())
              AND {_BANKS_VALID}
            RETURNING {_COLUMNS}
            """,
            key_id,
            json.dumps(grants),
            create_tools,
            versions,
        )
    return _key(row) if row else None


async def list_keys(pool: Pool) -> list[Key]:
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            f"""SELECT {_COLUMNS}, {_BANKS_VALID} AS banks_valid
                FROM hindsight_access.keys AS k ORDER BY created_at DESC, id"""
        )
    return [_key(row) for row in rows]


async def revoke(pool: Pool, id: UUID) -> bool:
    async with pool.acquire() as conn:
        updated = await conn.fetchval(
            """
            UPDATE hindsight_access.keys SET revoked_at = clock_timestamp()
            WHERE id = $1 AND revoked_at IS NULL
            RETURNING true
            """,
            id,
        )
    return updated is True


async def bank_catalog(pool):
    async with pool.acquire() as conn:
        return await conn.fetch(
            "SELECT bank_id, kind FROM public.banks ORDER BY bank_id"
        )


async def exists(pool, bank):
    async with pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM public.banks WHERE bank_id=$1)", bank
        )


async def authenticate(pool: Pool, token: str) -> Key | None:
    if not re.fullmatch(r"ha_[A-Za-z0-9_-]{43}", token):
        return None
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"""
            UPDATE hindsight_access.keys AS k SET last_used_at = clock_timestamp()
            WHERE digest = $1 AND revoked_at IS NULL
              AND (expires_at IS NULL OR expires_at > clock_timestamp())
              AND {_BANKS_VALID}
            RETURNING {_COLUMNS}, (
                SELECT jsonb_object_agg(b.bank_id, b.config->'mcp_enabled_tools')
                FROM public.banks b
                WHERE k.grants ? b.bank_id
                AND jsonb_typeof(b.config->'mcp_enabled_tools')='array'
            )::text AS tool_limits
            """,
            hashlib.sha256(token.encode()).digest(),
        )
    if row is None:
        return None
    return {**_key(row), "tool_limits": json.loads(row["tool_limits"] or "{}")}
