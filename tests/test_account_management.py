import base64
import io
import unittest
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram import Bot, Dispatcher, Router
from aiogram.client.session.base import BaseSession
from aiogram.methods import GetFile, SendDocument, SendMessage, SendRichMessage
from aiogram.types import CallbackQuery, Chat, Document, File, Message, Update, User
from cryptography.fernet import Fernet

from app.access import register_access_admin
from app.account_admin import AccountEditFSM, register_account_admin
from app.db import Database


@dataclass(frozen=True)
class Settings:
    admin_id: int
    allowed_user_ids: set[int]


class Cipher:
    def __init__(self):
        self.fernet = Fernet(Fernet.generate_key())

    def encrypt(self, text):
        return self.fernet.encrypt(text.encode()).decode()

    def decrypt(self, encrypted):
        return self.fernet.decrypt(encrypted.encode()).decode()


class FakeDatabase:
    def __init__(self):
        self.accounts = {
            i: {"id": i, "telegram_id": 100 + i, "phone": "+12345678901",
                "country": "Test", "twofa_hint_enc": "", "owner_user_id": owner}
            for i, owner in [(1, 1), (2, 2), (3, None)]
        }
        self.archives = {}
        self.access = {}

    async def has_accounts(self, user_id):
        return False

    async def get_access_overrides(self):
        return dict(self.access)

    async def list_account_metadata(self, offset, limit):
        return list(reversed(list(self.accounts.values())))[offset:offset + limit]

    async def get_account_metadata(self, account_id, viewer_id):
        if account_id not in self.accounts:
            return None
        row = dict(self.accounts[account_id])
        row["has_private_archive"] = (
            account_id in self.archives and self.archives[account_id]["owner_user_id"] == viewer_id
        )
        return row

    async def register_account_owner(self, account_id, user_id):
        row = self.accounts[account_id]
        if row["owner_user_id"] is None:
            row["owner_user_id"] = user_id
        return row["owner_user_id"]

    async def update_account_metadata(self, account_id, field, value):
        if account_id not in self.accounts:
            return False
        self.accounts[account_id]["twofa_hint_enc" if field == "note" else field] = value
        return True

    async def save_private_archive(self, account_id, owner_id, name, encrypted, size):
        if self.accounts[account_id]["owner_user_id"] != owner_id:
            return False
        self.archives[account_id] = {"owner_user_id": owner_id, "file_name": name,
                                     "encrypted_archive": encrypted, "size_bytes": size}
        return True

    async def get_private_archive(self, account_id, owner_id):
        row = self.archives.get(account_id)
        if row and row["owner_user_id"] == owner_id and self.accounts[account_id]["owner_user_id"] == owner_id:
            return row
        return None


class RecordingSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.payload = b""
        self.downloads = 0

    async def close(self):
        pass

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if isinstance(method, GetFile):
            return File(file_id=method.file_id, file_unique_id="test", file_path="test/archive.zip",
                        file_size=len(self.payload))
        if isinstance(method, (SendMessage, SendDocument, SendRichMessage)):
            return Message(message_id=900, date=datetime.now(timezone.utc),
                           chat=Chat(id=int(method.chat_id), type="private"))
        return True

    async def stream_content(self, *args, **kwargs):
        self.downloads += 1
        yield self.payload


class ManagementTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.session = RecordingSession()
        self.bot = Bot("123456:LOCAL_TESTS_ONLY", session=self.session)
        self.db = FakeDatabase()
        self.cipher = Cipher()
        self.settings = Settings(admin_id=1, allowed_user_ids={1, 2, 3})
        self.counter = 0
        self.dp = self.dispatcher()
        with io.BytesIO() as buffer:
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("test.txt", "Harmless test archive")
            self.session.payload = buffer.getvalue()

    def dispatcher(self):
        router = Router()
        register_access_admin(router)
        register_account_admin(router)
        dp = Dispatcher()
        dp.include_router(router)
        return dp

    async def send(self, uid, text=None, action=None, document=None, group=False):
        self.counter += 1
        user = User(id=uid, is_bot=False, first_name="Test")
        message = Message(message_id=self.counter, date=datetime.now(timezone.utc),
                          chat=Chat(id=-10 if group else uid, type="group" if group else "private"),
                          from_user=user, text=text, document=document)
        kwargs = {"message": message}
        if action:
            kwargs = {"callback_query": CallbackQuery(id=str(self.counter), from_user=user,
                      chat_instance="test", data=action, message=message)}
        await self.dp.feed_update(self.bot, Update(update_id=self.counter, **kwargs),
                                  db=self.db, cipher=self.cipher, settings=self.settings)

    def document(self, name="archive.zip", size=None):
        return Document(file_id="test-file", file_unique_id="unique-test", file_name=name,
                        file_size=len(self.session.payload) if size is None else size)

    def messages(self):
        return [call for call in self.session.calls if isinstance(call, SendMessage)]

    def files(self):
        return [call for call in self.session.calls if isinstance(call, SendDocument)]

    async def upload(self, uid=2, account_id=2):
        await self.send(uid, action=f"archive:upload:{account_id}")
        await self.send(uid, document=self.document())

    async def test_admin_edits_phone_country_and_encrypted_note(self):
        await self.send(1, "/admin")
        self.assertIn("Аккаунты", [call for call in self.session.calls if isinstance(call, SendRichMessage)][-1].rich_message.html)
        await self.send(1, action="account:list:0")
        await self.send(1, action="account:view:2")
        for field, value in [("phone", "+12362489605"), ("country", "<New & place>"), ("note", "<private note>")]:
            await self.send(1, action=f"account:edit:{field}:2")
            await self.send(1, value)
        self.assertEqual(self.db.accounts[2]["phone"], "+12362489605")
        self.assertEqual(self.db.accounts[2]["country"], "<New & place>")
        encrypted = self.db.accounts[2]["twofa_hint_enc"]
        self.assertNotEqual(encrypted, "<private note>")
        self.assertEqual(self.cipher.decrypt(encrypted), "<private note>")
        self.assertIn("&lt;private note&gt;", self.messages()[-1].text)
        self.assertIn("&lt;New &amp; place&gt;", self.messages()[-1].text)

    async def test_non_admin_cannot_edit_even_with_forged_state(self):
        await self.send(2, action="account:edit:phone:1")
        context = self.dp.fsm.get_context(bot=self.bot, chat_id=2, user_id=2)
        await context.set_state(AccountEditFSM.value)
        await context.update_data(edit_account_id=1, edit_field="phone")
        await self.send(2, "+19876543210")
        self.assertEqual(self.db.accounts[1]["phone"], "+12345678901")

    async def test_invalid_phone_and_clearing_note(self):
        await self.send(1, action="account:edit:phone:1")
        await self.send(1, "not a phone")
        self.assertEqual(self.db.accounts[1]["phone"], "+12345678901")
        await self.send(1, action="account:edit:note:1")
        await self.send(1, "-")
        self.assertEqual(self.db.accounts[1]["twofa_hint_enc"], "")

    async def test_archive_is_encrypted_and_available_after_dispatcher_restart(self):
        await self.upload()
        row = self.db.archives[2]
        self.assertNotIn("Harmless test archive", row["encrypted_archive"])
        self.assertEqual(base64.b64decode(self.cipher.decrypt(row["encrypted_archive"])), self.session.payload)
        self.dp = self.dispatcher()
        await self.send(2, "/start archive_2")
        self.assertEqual(len(self.files()), 1)
        self.assertEqual(self.files()[0].document.data, self.session.payload)
        self.assertEqual(self.files()[0].chat_id, 2)
        self.assertTrue(self.files()[0].protect_content)

    async def test_archive_download_callback_is_owner_only_even_for_admin(self):
        await self.upload()
        await self.send(3, action="archive:get:2")
        await self.send(1, "/start archive_2")
        self.assertEqual(self.files(), [])
        await self.send(2, action="archive:get:2")
        self.assertEqual(len(self.files()), 1)

    async def test_foreign_upload_and_unowned_claim_are_rejected(self):
        await self.send(3, action="archive:upload:2")
        await self.send(3, action="archive:upload:3")
        await self.send(3, document=self.document())
        self.assertEqual(self.db.archives, {})
        self.assertIsNone(self.db.accounts[3]["owner_user_id"])
        await self.send(1, action="archive:upload:3")
        self.assertEqual(self.db.accounts[3]["owner_user_id"], 1)

    async def test_bad_file_and_oversized_file_are_not_saved(self):
        await self.send(2, action="archive:upload:2")
        await self.send(2, document=self.document("file.txt"))
        await self.send(2, document=self.document(size=10 * 1024 * 1024 + 1))
        self.assertEqual(self.session.downloads, 0)
        self.session.payload = b"not a zip"
        await self.send(2, document=self.document())
        self.assertEqual(self.db.archives, {})

    async def test_stream_limit_is_enforced_when_declared_size_is_wrong(self):
        await self.send(2, action="archive:upload:2")
        with patch("app.account_admin.MAX_ARCHIVE_BYTES", 16):
            await self.send(2, document=self.document(size=1))
        self.assertEqual(self.db.archives, {})

    async def test_replaced_archive_remains_private_and_owner_does_not_change(self):
        await self.upload()
        await self.upload(uid=1, account_id=2)
        self.assertEqual(self.db.archives[2]["owner_user_id"], 2)
        self.assertEqual(await self.db.register_account_owner(2, 1), 2)

    async def test_revoked_user_and_group_chat_cannot_download(self):
        await self.upload()
        self.db.access[2] = False
        await self.send(2, "/start archive_2")
        self.db.access.clear()
        await self.send(2, "/start archive_2", group=True)
        self.assertEqual(self.files(), [])

    async def test_cancellation_preserves_database(self):
        await self.send(2, action="archive:upload:2")
        await self.send(2, action="archive:skip")
        await self.send(2, document=self.document())
        self.assertEqual(self.db.archives, {})


class DatabaseBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_sensitive_columns_cannot_be_edited_as_metadata(self):
        db = Database("unused")
        db._pool = MagicMock()
        with self.assertRaises(ValueError):
            await db.update_account_metadata(1, "encrypted_session", "not permitted")
        db._pool.fetchval.assert_not_called()

    async def test_archive_lookup_is_bound_to_owner_and_account(self):
        db = Database("unused")
        db._pool = MagicMock()
        db._pool.fetchrow = AsyncMock(return_value=None)
        self.assertIsNone(await db.get_private_archive(2, 3))
        query, account, owner = db._pool.fetchrow.call_args.args
        self.assertEqual((account, owner), (2, 3))
        self.assertIn("owner_user_id = $2", query)
        self.assertIn("JOIN public.account_owners", query)


if __name__ == "__main__":
    unittest.main()
