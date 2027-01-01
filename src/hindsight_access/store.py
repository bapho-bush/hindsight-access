"""PostgreSQL storage for Hindsight access keys."""

import hashlib
import json
import re
import secrets
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from asyncpg import Pool, Record

Key = dict[str, Any]

_COLUMNS = """
    id, name, prefix, description, grants::text AS grants,
    created_at, expires_at, revoked_at, last_used_at
"""

# Bank IDs can be reused. Compare creation times independently of the session time zone.
_BANK_VERSIONS = """
    jsonb_object_agg(g.bank_id, (extract(epoch FROM b.created_at) * 1000000)::bigint)
"""

_BANKS_VALID = f"""
bank_versions IS NOT DISTINCT FROM (
    SELECT {_BANK_VERSIONS}
    FROM jsonb_object_keys(k.grants) AS g(bank_id)
    JOIN public.banks AS b USING (bank_id)
)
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
        """)


async def issue(
    pool: Pool,
    name: str,
    description: str,
    grants: dict[str, list[str]],
    expires_at: datetime | None,
) -> dict[str, Key | str]:
    token = "ha_" + secrets.token_urlsafe(32)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"""
            INSERT INTO hindsight_access.keys
                (id, digest, name, prefix, description, grants, expires_at, bank_versions)
            SELECT $1, $2, $3, $4, $5, $6::text::jsonb, $7, {_BANK_VERSIONS}
            FROM jsonb_object_keys($6::text::jsonb) AS g(bank_id)
            LEFT JOIN public.banks AS b USING (bank_id)
            HAVING count(*) > 0 AND count(*) = count(b.created_at)
            RETURNING {_COLUMNS}
            """,
            uuid4(),
            hashlib.sha256(token.encode()).digest(),
            name,
            token[:10],
            description,
            json.dumps(grants),
            expires_at,
        )
    if row is None:
        raise ValueError("All grants must refer to existing banks")
    return {"key": _key(row), "token": token}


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
            RETURNING {_COLUMNS}
            """,
            hashlib.sha256(token.encode()).digest(),
        )
    return _key(row) if row is not None else None
