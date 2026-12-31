"""Отдельный вход с экспортом; ключ не сохраняется в базе бота."""
from __future__ import annotations

import asyncio
import io
import re
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from telethon import TelegramClient
from telethon.errors import RPCError, SessionPasswordNeededError
from telethon.sessions import StringSession

from app import ui
from app.config import Settings
from app.db import Database


class GenerateFSM(StatesGroup):
    phone = State()
    code = State()
    password = State()


@dataclass
class Pending:
    client: object
    phone: str
    code_hash: str
    kind: str
    expected_id: int | None
    expiry: asyncio.Task | None = None


_pending: dict[int, Pending] = {}
_locks: dict[int, asyncio.Lock] = {}


def menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui.button("Создать tdata", "gen:tdata", style="primary")],
        [ui.button("Создать строку сессии", "gen:string")],
    ])


async def discard(uid: int, revoke: bool = False) -> None:
    item = _pending.pop(uid, None)
    if item is None:
        return
    if item.expiry and item.expiry is not asyncio.current_task():
        item.expiry.cancel()
    try:
        if revoke:
            await asyncio.wait_for(item.client.log_out(), 15)
    except Exception:
        pass
    finally:
        await item.client.disconnect()


async def expire(uid: int, item: Pending, state: FSMContext) -> None:
    await asyncio.sleep(600)
    async with _locks.setdefault(uid, asyncio.Lock()):
        if _pending.get(uid) is item:
            await discard(uid, revoke=True)
            await state.clear()


async def cmd_generate(message: Message, state: FSMContext) -> None:
    async with _locks.setdefault(message.from_user.id, asyncio.Lock()):
        await discard(message.from_user.id, revoke=True)
        await state.clear()
    await ui.send(message, "<b>Создать файл входа</b>\n\nВыберите формат. Бот создаст отдельную сессию. Отмена: /cancel.", menu())


async def cancel(message: Message, state: FSMContext) -> None:
    async with _locks.setdefault(message.from_user.id, asyncio.Lock()):
        await discard(message.from_user.id, revoke=True)
        await state.clear()
    await message.answer("Вход отменён.")


async def choose(query: CallbackQuery, state: FSMContext) -> None:
    if not isinstance(query.message, Message) or query.message.chat.type != "private":
        await query.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    await query.answer()
    async with _locks.setdefault(query.from_user.id, asyncio.Lock()):
        await discard(query.from_user.id, revoke=True)
        await state.clear()
        kind = query.data.split(":")[1]
        if kind == "menu":
            await ui.send(query.message, "<b>Создать файл входа</b>", menu())
            return
        await state.set_state(GenerateFSM.phone)
        await state.update_data(kind=kind)
    await query.message.answer("Введите номер своего аккаунта в международном формате (+380…). Отмена: /cancel.")


def normalize_phone(value: str) -> str:
    return re.sub(r"[\s()\-]", "", value)


async def phone(message: Message, state: FSMContext, settings: Settings, db: Database, is_staff: bool) -> None:
    uid = message.from_user.id
    number = normalize_phone(message.text or "")
    if not re.fullmatch(r"\+[1-9][0-9]{6,14}", number):
        await message.answer("Введите номер с + и кодом страны.")
        return
    async with _locks.setdefault(uid, asyncio.Lock()):
        data = await state.get_data()
        if data.get("kind") not in {"string", "tdata"}:
            await state.clear()
            await message.answer("Начните заново: /generate")
            return
        expected_id = None
        if not is_staff:
            matches = [r for r in await db.buyer_list(uid) if normalize_phone(r["phone"]) == number]
            if not matches:
                await message.answer("Можно войти только в аккаунт, закреплённый за вами.")
                return
            account = await db.get_account(matches[0]["id"])
            if account is None:
                await message.answer("Аккаунт не найден.")
                return
            expected_id = account.telegram_id
        await discard(uid, revoke=True)
        kind = data["kind"]
        if kind == "tdata":
            from opentele.tl import TelegramClient as DesktopClient
            from opentele.api import API
            client = DesktopClient(StringSession(), api=API.TelegramDesktop)
        else:
            client = TelegramClient(StringSession(), settings.api_id, settings.api_hash)
        try:
            await asyncio.wait_for(client.connect(), 30)
            sent = await asyncio.wait_for(client.send_code_request(number), 45)
        except Exception as exc:
            await client.disconnect()
            await message.answer(f"Не удалось начать вход ({type(exc).__name__}). Попробуйте позже: /generate")
            return
        item = Pending(client, number, sent.phone_code_hash, kind, expected_id)
        _pending[uid] = item
        await state.set_state(GenerateFSM.code)
        item.expiry = asyncio.create_task(expire(uid, item, state))
    await message.answer("Введите код подтверждения Telegram. Вход действует 10 минут. Отмена: /cancel.")


async def pack_tdata(client) -> bytes:
    from opentele.api import UseCurrentSession
    desktop = await client.ToTDesktop(flag=UseCurrentSession)
    with tempfile.TemporaryDirectory(prefix="export_tdata_") as temp:
        root = Path(temp) / "tdata"
        await asyncio.to_thread(desktop.SaveTData, str(root))
        if not (root / "key_datas").is_file():
            raise RuntimeError("TdataNotCreated")
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in root.rglob("*"):
                if path.is_file():
                    archive.write(path, path.relative_to(root.parent).as_posix())
        return output.getvalue()


async def credential(message: Message, state: FSMContext) -> None:
    uid = message.from_user.id
    async with _locks.setdefault(uid, asyncio.Lock()):
        item = _pending.get(uid)
        if not item:
            await state.clear()
            await message.answer("Вход истёк. Начните заново: /generate")
            return
        value = message.text or ""
        current = await state.get_state()
        try:
            await message.delete()
        except Exception:
            pass
        try:
            if current == GenerateFSM.password.state:
                await asyncio.wait_for(item.client.sign_in(password=value), 45)
            else:
                code = re.sub(r"\s", "", value)
                if not re.fullmatch(r"[0-9]{5,6}", code):
                    await message.answer("Введите код из цифр. Отмена: /cancel.")
                    return
                await asyncio.wait_for(item.client.sign_in(phone=item.phone, code=code, phone_code_hash=item.code_hash), 45)
        except SessionPasswordNeededError:
            await state.set_state(GenerateFSM.password)
            await message.answer("Введите пароль двухэтапной проверки. Сообщение будет удалено после обработки.")
            return
        except RPCError as exc:
            name = type(exc).__name__
            if name in {"PhoneCodeInvalidError", "PasswordHashInvalidError"}:
                await message.answer("Неверный код или пароль. Попробуйте ещё раз. Отмена: /cancel.")
                return
            await discard(uid, revoke=True)
            await state.clear()
            await message.answer(f"Вход остановлен ({name}). Начните заново: /generate")
            return
        except Exception as exc:
            await discard(uid, revoke=True)
            await state.clear()
            await message.answer(f"Вход прерван ({type(exc).__name__}). Начните заново: /generate")
            return
        delivered = False
        try:
            me = await asyncio.wait_for(item.client.get_me(), 30)
            if not me or (item.expected_id is not None and me.id != item.expected_id):
                raise RuntimeError("AccountMismatch")
            if item.kind == "tdata":
                raw = await asyncio.wait_for(pack_tdata(item.client), 60)
                filename = "tdata.zip"
            else:
                raw = item.client.session.save().encode("utf-8")
                filename = "session.txt"
            await message.answer_document(
                BufferedInputFile(raw, filename=filename), protect_content=True,
                caption="✅ Готово. Сохраните файл в надёжном месте: он даёт доступ к аккаунту. "
                        "Это отдельная сессия; завершение сессии бота её не отключает. "
                        "Ключ не сохранён в базе бота.",
            )
            delivered = True
        except Exception as exc:
            await message.answer(f"Экспорт не завершён ({type(exc).__name__}). Начните заново: /generate")
        finally:
            await discard(uid, revoke=not delivered)
            await state.clear()


async def close_pending() -> None:
    for uid in list(_pending):
        await discard(uid, revoke=True)


def register_generate(router: Router) -> None:
    router.message.register(cmd_generate, Command("generate"))
    router.message.register(cancel, Command("cancel"))
    router.callback_query.register(choose, F.data.in_({"gen:menu", "gen:tdata", "gen:string"}))
    router.message.register(phone, GenerateFSM.phone, F.text, ~F.text.startswith("/"))
    router.message.register(credential, GenerateFSM.code, F.text, ~F.text.startswith("/"))
    router.message.register(credential, GenerateFSM.password, F.text, ~F.text.startswith("/"))
