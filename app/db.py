from dataclasses import dataclass
from datetime import datetime
import asyncpg


ACCESS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS bot_access_overrides (
    user_id BIGINT PRIMARY KEY,
    allowed BOOLEAN NOT NULL
);
"""


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS public.telegram_accounts (
    id BIGSERIAL PRIMARY KEY,
    telegram_id BIGINT NOT NULL UNIQUE,
    phone TEXT NOT NULL,
    country TEXT NOT NULL DEFAULT 'unknown',
    twofa_hint_enc TEXT NOT NULL DEFAULT '',
    encrypted_session TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_telegram_accounts_phone
    ON public.telegram_accounts (phone);
"""


@dataclass
class AccountRecord:
    id: int
    telegram_id: int
    phone: str
    country: str
    twofa_hint_enc: str
    encrypted_session: str
    created_at: datetime


class Database:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        self._pool = await asyncpg.create_pool(self._dsn, min_size=1, max_size=5, ssl="require")
        await self.init_schema()

    async def init_schema(self) -> None:
        assert self._pool
        async with self._pool.acquire() as conn:
            await conn.execute(SCHEMA_SQL)
            await conn.execute(ACCESS_SCHEMA_SQL)

    async def close(self) -> None:
        if self._pool:
            await self._pool.close()

    async def get_access_overrides(self) -> dict[int, bool]:
        assert self._pool
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("SELECT user_id, allowed FROM bot_access_overrides")
        return {row["user_id"]: row["allowed"] for row in rows}

    async def set_user_access(self, user_id: int, allowed: bool) -> None:
        assert self._pool
        async with self._pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO bot_access_overrides (user_id, allowed) VALUES ($1, $2) "
                "ON CONFLICT (user_id) DO UPDATE SET allowed = EXCLUDED.allowed",
                user_id,
                allowed,
            )

    async def upsert_account(
        self,
        telegram_id: int,
        phone: str,
        country: str,
        twofa_hint_enc: str,
        encrypted_session: str,
    ) -> int:
        assert self._pool
        row = await self._pool.fetchrow(
            """
            INSERT INTO public.telegram_accounts
                (telegram_id, phone, country, twofa_hint_enc, encrypted_session)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (telegram_id) DO UPDATE SET
                phone = EXCLUDED.phone,
                country = EXCLUDED.country,
                twofa_hint_enc = EXCLUDED.twofa_hint_enc,
                encrypted_session = EXCLUDED.encrypted_session
            RETURNING id
            """,
            telegram_id,
            phone,
            country,
            twofa_hint_enc,
            encrypted_session,
        )
        return int(row["id"])

    async def search_accounts(self, query: str, limit: int = 15) -> list[AccountRecord]:
        assert self._pool
        pattern = f"%{query.strip()}%"
        rows = await self._pool.fetch(
            """
            SELECT id, telegram_id, phone, country, twofa_hint_enc, encrypted_session, created_at
            FROM public.telegram_accounts
            WHERE phone ILIKE $1 OR country ILIKE $1 OR CAST(telegram_id AS TEXT) ILIKE $1
            ORDER BY created_at DESC
            LIMIT $2
            """,
            pattern,
            limit,
        )
        return [AccountRecord(**dict(r)) for r in rows]

    async def get_account(self, account_id: int) -> AccountRecord | None:
        assert self._pool
        row = await self._pool.fetchrow(
            """
            SELECT id, telegram_id, phone, country, twofa_hint_enc, encrypted_session, created_at
            FROM public.telegram_accounts
            WHERE id = $1
            """,
            account_id,
        )
        return AccountRecord(**dict(row)) if row else None
