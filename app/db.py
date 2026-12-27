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


SALES_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS public.account_buyers (
    account_id BIGINT PRIMARY KEY REFERENCES public.telegram_accounts(id) ON DELETE CASCADE,
    user_id BIGINT NOT NULL,
    granted_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_account_buyers_user ON public.account_buyers (user_id);
CREATE TABLE IF NOT EXISTS public.code_log (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    ok BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_code_log_acc ON public.code_log (account_id, created_at);
CREATE TABLE IF NOT EXISTS public.account_health (
    account_id BIGINT PRIMARY KEY REFERENCES public.telegram_accounts(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'unknown',
    detail TEXT,
    fails INTEGER NOT NULL DEFAULT 0,
    checked_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_ok_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS public.code_state (
    account_id BIGINT PRIMARY KEY,
    last_msg_id BIGINT NOT NULL DEFAULT 0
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
            await conn.execute(SALES_SCHEMA_SQL)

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

    # ---------- продажи: один аккаунт = один покупатель, навсегда ----------
    _ACC_COLS = "a.id, a.telegram_id, a.phone, a.country, a.twofa_hint_enc, a.encrypted_session, a.created_at"

    async def grant_account(self, account_id: int, user_id: int) -> int | None:
        """Выдать аккаунт. Возвращает None, если выдан успешно; иначе user_id текущего владельца."""
        assert self._pool
        got = await self._pool.fetchval(
            "INSERT INTO public.account_buyers (account_id, user_id) VALUES ($1, $2) "
            "ON CONFLICT (account_id) DO NOTHING RETURNING user_id", account_id, user_id)
        if got is not None:
            return None
        return await self.get_buyer(account_id)

    async def get_buyer(self, account_id: int) -> int | None:
        assert self._pool
        return await self._pool.fetchval("SELECT user_id FROM public.account_buyers WHERE account_id = $1", account_id)

    async def revoke_account(self, account_id: int) -> int | None:
        assert self._pool
        return await self._pool.fetchval(
            "DELETE FROM public.account_buyers WHERE account_id = $1 RETURNING user_id", account_id)

    async def is_buyer(self, user_id: int, account_id: int) -> bool:
        assert self._pool
        return bool(await self._pool.fetchval(
            "SELECT 1 FROM public.account_buyers WHERE account_id = $1 AND user_id = $2", account_id, user_id))

    async def has_accounts(self, user_id: int) -> bool:
        assert self._pool
        return bool(await self._pool.fetchval(
            "SELECT 1 FROM public.account_buyers WHERE user_id = $1 LIMIT 1", user_id))

    async def buyer_accounts(self, user_id: int, query: str = "", limit: int = 15) -> list[AccountRecord]:
        assert self._pool
        rows = await self._pool.fetch(
            f"SELECT {self._ACC_COLS} FROM public.telegram_accounts a "
            "JOIN public.account_buyers b ON b.account_id = a.id WHERE b.user_id = $1 "
            "AND ($2 = '' OR a.phone ILIKE $3 OR a.country ILIKE $3) ORDER BY b.granted_at DESC LIMIT $4",
            user_id, query.strip(), f"%{query.strip()}%", limit)
        return [AccountRecord(**dict(r)) for r in rows]

    async def list_buyers(self, limit: int = 200) -> list[dict]:
        assert self._pool
        rows = await self._pool.fetch(
            "SELECT a.id, a.phone, a.country, b.user_id, b.granted_at FROM public.account_buyers b "
            "JOIN public.telegram_accounts a ON a.id = b.account_id ORDER BY b.granted_at DESC LIMIT $1", limit)
        return [dict(r) for r in rows]

    async def buyers_map(self, account_ids: list[int]) -> dict[int, int]:
        assert self._pool
        if not account_ids:
            return {}
        rows = await self._pool.fetch(
            "SELECT account_id, user_id FROM public.account_buyers WHERE account_id = ANY($1::bigint[])", account_ids)
        return {r["account_id"]: r["user_id"] for r in rows}

    async def get_last_code_msg(self, account_id: int) -> int:
        assert self._pool
        return int(await self._pool.fetchval("SELECT last_msg_id FROM public.code_state WHERE account_id = $1", account_id) or 0)

    async def set_last_code_msg(self, account_id: int, msg_id: int) -> None:
        assert self._pool
        await self._pool.execute(
            "INSERT INTO public.code_state (account_id, last_msg_id) VALUES ($1, $2) "
            "ON CONFLICT (account_id) DO UPDATE SET last_msg_id = GREATEST(public.code_state.last_msg_id, EXCLUDED.last_msg_id)",
            account_id, msg_id)

    async def log_code_request(self, account_id: int, user_id: int, ok: bool) -> None:
        assert self._pool
        await self._pool.execute("INSERT INTO public.code_log (account_id, user_id, ok) VALUES ($1, $2, $3)", account_id, user_id, ok)

    async def recent_code_requests(self, account_id: int, user_id: int, minutes: int = 60) -> int:
        assert self._pool
        return int(await self._pool.fetchval(
            "SELECT COUNT(*) FROM public.code_log WHERE account_id = $1 AND user_id = $2 "
            "AND created_at > NOW() - make_interval(mins => $3)", account_id, user_id, minutes))

    # ---------- мониторинг и панель ----------
    async def all_accounts(self) -> list[AccountRecord]:
        assert self._pool
        rows = await self._pool.fetch(
            "SELECT id, telegram_id, phone, country, twofa_hint_enc, encrypted_session, created_at "
            "FROM public.telegram_accounts ORDER BY id")
        return [AccountRecord(**dict(r)) for r in rows]

    async def get_health(self, account_id: int) -> dict | None:
        assert self._pool
        row = await self._pool.fetchrow("SELECT status, detail, fails, checked_at, last_ok_at FROM public.account_health WHERE account_id = $1", account_id)
        return dict(row) if row else None

    async def set_health(self, account_id: int, status: str, detail: str | None, fails: int) -> None:
        assert self._pool
        await self._pool.execute(
            "INSERT INTO public.account_health (account_id, status, detail, fails, checked_at, last_ok_at) "
            "VALUES ($1, $2, $3, $4, NOW(), CASE WHEN $2::text = 'ok' THEN NOW() END) "
            "ON CONFLICT (account_id) DO UPDATE SET status = EXCLUDED.status, detail = EXCLUDED.detail, fails = EXCLUDED.fails, "
            "checked_at = NOW(), last_ok_at = CASE WHEN EXCLUDED.status = 'ok' THEN NOW() ELSE public.account_health.last_ok_at END",
            account_id, status, detail, fails)

    _PANEL_WHERE = (
        "($1 = 'all' OR ($1 = 'ok' AND h.status = 'ok') OR ($1 = 'dead' AND h.status = 'dead') "
        "OR ($1 = 'free' AND b.user_id IS NULL) OR ($1 = 'sold' AND b.user_id IS NOT NULL)) "
        "AND ($2 = '' OR a.phone ILIKE $3 OR a.country ILIKE $3 OR a.telegram_id::text ILIKE $3 OR a.id::text = $2)")

    async def panel_list(self, flt: str, query: str, offset: int, limit: int) -> list[dict]:
        assert self._pool
        q = query.strip()
        rows = await self._pool.fetch(
            "SELECT a.id, a.phone, a.country, COALESCE(h.status, 'unknown') AS health, b.user_id AS buyer "
            "FROM public.telegram_accounts a LEFT JOIN public.account_health h ON h.account_id = a.id "
            "LEFT JOIN public.account_buyers b ON b.account_id = a.id WHERE " + self._PANEL_WHERE +
            " ORDER BY a.id DESC LIMIT $4 OFFSET $5", flt, q, f"%{q}%", limit, offset)
        return [dict(r) for r in rows]

    async def panel_stats(self) -> dict:
        assert self._pool
        row = await self._pool.fetchrow(
            "SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE h.status = 'ok') AS ok, COUNT(*) FILTER (WHERE h.status = 'dead') AS dead, "
            "COUNT(*) FILTER (WHERE b.user_id IS NOT NULL) AS sold FROM public.telegram_accounts a "
            "LEFT JOIN public.account_health h ON h.account_id = a.id LEFT JOIN public.account_buyers b ON b.account_id = a.id")
        return dict(row)

    async def delete_account(self, account_id: int) -> bool:
        assert self._pool
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("DELETE FROM public.code_log WHERE account_id = $1", account_id)
                await conn.execute("DELETE FROM public.code_state WHERE account_id = $1", account_id)
                return bool(await conn.fetchval("DELETE FROM public.telegram_accounts WHERE id = $1 RETURNING id", account_id))
