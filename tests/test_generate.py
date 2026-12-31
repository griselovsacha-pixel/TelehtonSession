import asyncio
import io
import os
import zipfile
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from app import generate
from telethon.crypto import AuthKey
from telethon.sessions import StringSession


class State:
    def __init__(self, name="GenerateFSM:code"):
        self.name = name
        self.cleared = False

    async def get_state(self):
        return self.name

    async def set_state(self, name):
        self.name = name.state

    async def clear(self):
        self.cleared = True


def message(uid=123):
    return NS(from_user=NS(id=uid), text="12345", delete=AsyncMock(),
              answer=AsyncMock(), answer_document=AsyncMock())


def client(tg_id=42):
    return NS(sign_in=AsyncMock(), get_me=AsyncMock(return_value=NS(id=tg_id)),
              session=NS(save=lambda: "test-session"), disconnect=AsyncMock(), log_out=AsyncMock())


def test_string_export_disconnected_without_revocation():
    async def run():
        c, m, s = client(), message(), State()
        generate._pending[123] = generate.Pending(c, "+12345678901", "hash", "string", 42)
        await generate.credential(m, s)
        assert 123 not in generate._pending and s.cleared
        assert m.answer_document.await_args.args[0].data == b"test-session"
        c.disconnect.assert_awaited_once()
        c.log_out.assert_not_awaited()
        m.delete.assert_awaited_once()
    asyncio.run(run())


def test_identity_mismatch_revokes_and_never_sends_secret():
    async def run():
        c, m, s = client(99), message(), State()
        generate._pending[123] = generate.Pending(c, "+12345678901", "hash", "string", 42)
        await generate.credential(m, s)
        m.answer_document.assert_not_awaited()
        c.log_out.assert_awaited_once()
        assert s.cleared and 123 not in generate._pending
    asyncio.run(run())


def test_2fa_password_step_and_cancel():
    from telethon.errors import SessionPasswordNeededError
    async def run():
        c, m, s = client(), message(), State()
        c.sign_in.side_effect = SessionPasswordNeededError(None)
        generate._pending[123] = generate.Pending(c, "+12345678901", "hash", "string", 42)
        await generate.credential(m, s)
        assert s.name == "GenerateFSM:password" and 123 in generate._pending
        c.log_out.assert_not_awaited()
        await generate.cancel(m, s)
        c.log_out.assert_awaited_once()
        assert 123 not in generate._pending and s.cleared
    asyncio.run(run())


def test_buyer_cannot_start_login_for_unassigned_number():
    async def run():
        m, s = message(), State("GenerateFSM:phone")
        m.text = "+12345678901"
        s.get_data = AsyncMock(return_value={"kind": "string"})
        db = NS(buyer_list=AsyncMock(return_value=[]))
        with patch.object(generate, "TelegramClient") as factory:
            await generate.phone(m, s, NS(api_id=1, api_hash="hash"), db, False)
            factory.assert_not_called()
        assert "закреплённый" in m.answer.await_args.args[0]
    asyncio.run(run())


def test_tdata_roundtrip_offline_with_synthetic_key():
    from opentele.api import API
    from opentele.tl import TelegramClient
    from opentele.td import TDesktop
    import tempfile
    from pathlib import Path

    async def run():
        session = StringSession()
        session.set_dc(2, "149.154.167.51", 443)
        key = os.urandom(256)
        session.auth_key = AuthKey(key)
        c = TelegramClient(session, api=API.TelegramDesktop)
        c._user_id = 123456
        packed = await generate.pack_tdata(c)
        with tempfile.TemporaryDirectory() as temp:
            with zipfile.ZipFile(io.BytesIO(packed)) as archive:
                assert "tdata/key_datas" in archive.namelist()
                archive.extractall(temp)
            restored = TDesktop(str(Path(temp) / "tdata"))
            assert restored.isLoaded() and restored.accountsCount == 1
            assert restored.mainAccount.UserId == 123456
            assert restored.mainAccount.authKey.key == key
        await c.disconnect()
    asyncio.run(run())
