from dataclasses import dataclass
from datetime import datetime
import asyncpg


ACCOUNT_MANAGEMENT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS public.account_owners (
    account_id BIGINT PRIMARY KEY REFERENCES public.telegram_accounts(id) ON DELETE CASCADE,
    owner_user_id BIGINT NOT NULL,
    UNIQUE (account_id, owner_user_id)
);
CREATE TABLE IF NOT EXISTS public.account_private_archives (
    account_id BIGINT PRIMARY KEY,
    owner_user_id BIGINT NOT NULL,
    file_name TEXT NOT NULL,
    encrypted_archive TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes BETWEEN 1 AND 10485760),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (account_id, owner_user_id)
        REFERENCES public.account_owners(account_id, owner_user_id) ON DELETE CASCADE
);
"""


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
            await conn.execute(ACCOUNT_MANAGEMENT_SCHEMA_SQL)

    async def close(self) -> None:
        if self._pool:
            await self._pool.close()

    async def list_account_metadata(self, offset: int, limit: int) -> list[dict]:
        assert self._pool
        rows = await self._pool.fetch(
            "SELECT id, phone, country FROM public.telegram_accounts "
            "ORDER BY id DESC LIMIT $1 OFFSET $2", limit, offset,
        )
        return [dict(row) for row in rows]

    async def get_account_metadata(self, account_id: int, viewer_id: int) -> dict | None:
        assert self._pool
        row = await self._pool.fetchrow(
            "SELECT a.id, a.telegram_id, a.phone, a.country, a.twofa_hint_enc, "
            "o.owner_user_id, EXISTS (SELECT 1 FROM public.account_private_archives f "
            "WHERE f.account_id = a.id AND f.owner_user_id = $2) AS has_private_archive "
            "FROM public.telegram_accounts a LEFT JOIN public.account_owners o "
            "ON o.account_id = a.id WHERE a.id = $1", account_id, viewer_id,
        )
        return dict(row) if row else None

    async def update_account_metadata(self, account_id: int, field: str, value: str) -> bool:
        assert self._pool
        columns = {"phone": "phone", "country": "country", "note": "twofa_hint_enc"}
        if field not in columns:
            raise ValueError("Unsupported metadata field")
        updated_id = await self._pool.fetchval(
            f"UPDATE public.telegram_accounts SET {columns[field]} = $2 "
            "WHERE id = $1 RETURNING id", account_id, value,
        )
        return updated_id is not None

    async def register_account_owner(self, account_id: int, user_id: int) -> int:
        assert self._pool
        return await self._pool.fetchval(
            "INSERT INTO public.account_owners (account_id, owner_user_id) VALUES ($1, $2) "
            "ON CONFLICT (account_id) DO UPDATE "
            "SET owner_user_id = account_owners.owner_user_id RETURNING owner_user_id",
            account_id, user_id,
        )

    async def save_private_archive(
        self, account_id: int, owner_user_id: int, file_name: str,
        encrypted_archive: str, size_bytes: int,
    ) -> bool:
        assert self._pool
        stored_id = await self._pool.fetchval(
            "INSERT INTO public.account_private_archives "
            "(account_id, owner_user_id, file_name, encrypted_archive, size_bytes) "
            "SELECT $1, $2, $3, $4, $5 FROM public.account_owners "
            "WHERE account_id = $1 AND owner_user_id = $2 "
            "ON CONFLICT (account_id) DO UPDATE SET file_name = EXCLUDED.file_name, "
            "encrypted_archive = EXCLUDED.encrypted_archive, size_bytes = EXCLUDED.size_bytes, "
            "updated_at = NOW() WHERE account_private_archives.owner_user_id = EXCLUDED.owner_user_id "
            "RETURNING account_id",
            account_id, owner_user_id, file_name, encrypted_archive, size_bytes,
        )
        return stored_id is not None

    async def get_private_archive(self, account_id: int, owner_user_id: int) -> dict | None:
        assert self._pool
        row = await self._pool.fetchrow(
            "SELECT f.file_name, f.encrypted_archive FROM public.account_private_archives f "
            "JOIN public.account_owners o ON o.account_id = f.account_id "
            "AND o.owner_user_id = f.owner_user_id "
            "WHERE f.account_id = $1 AND f.owner_user_id = $2", account_id, owner_user_id,
        )
        return dict(row) if row else None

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
