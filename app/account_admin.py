"""Private metadata editor and encrypted, owner-bound archive uploads."""

from __future__ import annotations

import base64
import io
import re
import zipfile
from html import escape
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.access import admin_keyboard, is_admin
from app.config import Settings
from app.db import Database

if TYPE_CHECKING:
    from app.crypto import Cipher


MAX_ARCHIVE_BYTES = 10 * 1024 * 1024
PAGE_SIZE = 8
FIELD_NAMES = {"phone": "номер телефона", "country": "страну", "note": "заметку 2FA"}


class AccountEditFSM(StatesGroup):
    value = State()


class ArchiveUploadFSM(StatesGroup):
    document = State()


class LimitedBuffer(io.BytesIO):
    def write(self, data: bytes) -> int:
        if self.tell() + len(data) > MAX_ARCHIVE_BYTES:
            raise ValueError("Archive exceeds size limit")
        return super().write(data)


def archive_offer(account_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📎 Загрузить ZIP", callback_data=f"archive:upload:{account_id}")],
        [InlineKeyboardButton(text="Пропустить", callback_data="archive:skip")],
    ])


def account_keyboard(account_id: int, can_upload: bool, can_download: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Номер телефона", callback_data=f"account:edit:phone:{account_id}")],
        [InlineKeyboardButton(text="Страна", callback_data=f"account:edit:country:{account_id}"),
         InlineKeyboardButton(text="Заметка 2FA", callback_data=f"account:edit:note:{account_id}")],
    ]
    if can_upload:
        rows.append([InlineKeyboardButton(text="📎 Загрузить ZIP", callback_data=f"archive:upload:{account_id}")])
    if can_download:
        rows.append([InlineKeyboardButton(text="📦 Получить T-data", callback_data=f"archive:get:{account_id}")])
    rows.append([InlineKeyboardButton(text="← Аккаунты", callback_data="account:list:0")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def show_account(message: Message, account_id: int, db: Database, cipher: Cipher,
                       settings: Settings) -> None:
    account = await db.get_account_metadata(account_id, settings.admin_id)
    if account is None:
        await message.answer("Аккаунт не найден.")
        return
    note = cipher.decrypt(account["twofa_hint_enc"]) if account["twofa_hint_enc"] else "—"
    owner = account["owner_user_id"]
    archive_status = "сохранён" if account["has_private_archive"] else "не загружен"
    await message.answer(
        f"<b>Аккаунт №{account_id}</b>\n━━━━━━━━━━━━━━━━━━━\n\n"
        f"Номер: <code>{escape(account['phone'])}</code>\n"
        f"Telegram ID: <code>{account['telegram_id']}</code>\n"
        f"Страна: {escape(account['country'])}\n"
        f"Заметка 2FA: {escape(note)}\n\n"
        f"Твой личный архив: {archive_status}",
        parse_mode="HTML",
        reply_markup=account_keyboard(account_id, owner in {None, settings.admin_id}, account["has_private_archive"]),
    )


async def account_action(query: CallbackQuery, state: FSMContext, db: Database,
                         cipher: Cipher, settings: Settings) -> None:
    if (query.from_user.id != settings.admin_id or not isinstance(query.message, Message)
            or query.message.chat.type != "private"):
        await query.answer("Только для администратора.", show_alert=True)
        return
    parts = (query.data or "").split(":")
    valid_list = len(parts) == 3 and parts[1] == "list"
    valid_view = len(parts) == 3 and parts[1] == "view"
    valid_edit = len(parts) == 4 and parts[1] == "edit" and parts[2] in FIELD_NAMES
    raw_id = parts[-1]
    if not (valid_list or valid_view or valid_edit) or not raw_id.isascii() or not raw_id.isdecimal() or len(raw_id) > 18:
        await query.answer("Некорректная кнопка.", show_alert=True)
        return
    number = int(raw_id)
    await query.answer()
    await state.clear()
    if valid_list:
        rows = await db.list_account_metadata(number, PAGE_SIZE + 1)
        if not rows:
            await query.message.answer("Здесь пока нет аккаунтов.", reply_markup=admin_keyboard())
            return
        buttons = [[InlineKeyboardButton(
            text=f"№{row['id']} · {row['phone']} · {row['country']}"[:64],
            callback_data=f"account:view:{row['id']}",
        )] for row in rows[:PAGE_SIZE]]
        navigation = []
        if number > 0:
            navigation.append(InlineKeyboardButton(text="← Назад", callback_data=f"account:list:{max(0, number - PAGE_SIZE)}"))
        if len(rows) > PAGE_SIZE:
            navigation.append(InlineKeyboardButton(text="Далее →", callback_data=f"account:list:{number + PAGE_SIZE}"))
        if navigation:
            buttons.append(navigation)
        await query.message.answer("Выбери аккаунт для редактирования.\nВ главное меню: /admin",
                                   reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    elif valid_view:
        await show_account(query.message, number, db, cipher, settings)
    else:
        account = await db.get_account_metadata(number, settings.admin_id)
        if account is None:
            await query.message.answer("Аккаунт не найден.")
            return
        field = parts[2]
        await state.set_state(AccountEditFSM.value)
        await state.update_data(edit_account_id=number, edit_field=field)
        clear_note = " Для очистки заметки отправь -." if field == "note" else ""
        await query.message.answer(f"Пришли новое значение: {FIELD_NAMES[field]}.{clear_note}\nДля отмены: /admin")


async def edit_value(message: Message, state: FSMContext, db: Database, cipher: Cipher,
                     settings: Settings) -> None:
    if not is_admin(message, settings):
        return
    data = await state.get_data()
    field, account_id = data.get("edit_field"), data.get("edit_account_id")
    if field not in FIELD_NAMES or not isinstance(account_id, int):
        await state.clear()
        return
    value = (message.text or "").strip()
    if field == "phone" and not re.fullmatch(r"\+[1-9][0-9]{6,14}", value):
        await message.answer("Нужен номер в международном формате: +12362489605. Для отмены: /admin")
        return
    limit = 80 if field == "country" else 400
    if not value or len(value) > limit:
        await message.answer(f"Пришли текст от 1 до {limit} символов. Для отмены: /admin")
        return
    if field == "note":
        value = "" if value == "-" else cipher.encrypt(value)
    if not await db.update_account_metadata(account_id, field, value):
        await state.clear()
        await message.answer("Аккаунт не найден.")
        return
    await state.clear()
    await message.answer("Изменения сохранены.")
    await show_account(message, account_id, db, cipher, settings)


async def upload_action(query: CallbackQuery, state: FSMContext, db: Database,
                        settings: Settings) -> None:
    if not isinstance(query.message, Message) or query.message.chat.type != "private":
        await query.answer("Загружать архив можно только в личном чате.", show_alert=True)
        return
    raw_id = (query.data or "").removeprefix("archive:upload:")
    if not raw_id.isascii() or not raw_id.isdecimal() or len(raw_id) > 18 or int(raw_id) < 1:
        await query.answer("Некорректная кнопка.", show_alert=True)
        return
    account_id = int(raw_id)
    user_id = query.from_user.id
    account = await db.get_account_metadata(account_id, user_id)
    if account is None:
        await query.answer("Аккаунт не найден.", show_alert=True)
        return
    owner_id = account["owner_user_id"]
    # Only the administrator may take custody of legacy records with no owner.
    if owner_id is None and user_id == settings.admin_id:
        owner_id = await db.register_account_owner(account_id, user_id)
    if owner_id != user_id:
        await query.answer("Архив доступен только владельцу аккаунта.", show_alert=True)
        return
    await query.answer()
    await state.clear()
    await state.set_state(ArchiveUploadFSM.document)
    await state.update_data(archive_account_id=account_id)
    await query.message.answer(
        f"T-data аккаунта №{account_id}:\nПришли готовый ZIP-файл до 10 МБ как документ.\n"
        "Он будет зашифрован и сохранён в БД с привязкой к тебе. "
        "Повторная загрузка заменит твой предыдущий архив.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Отмена загрузки", callback_data="archive:skip")
        ]]),
    )


async def upload_document(message: Message, state: FSMContext, db: Database,
                          cipher: Cipher, settings: Settings) -> None:
    if message.chat.type != "private" or message.from_user is None:
        return
    account_id = (await state.get_data()).get("archive_account_id")
    if not isinstance(account_id, int):
        await state.clear()
        return
    account = await db.get_account_metadata(account_id, message.from_user.id)
    if account is None or account["owner_user_id"] != message.from_user.id:
        await state.clear()
        await message.answer("Нет доступа к загрузке архива этого аккаунта.")
        return
    document = message.document
    if document is None or not (document.file_name or "").lower().endswith(".zip"):
        await message.answer("Пришли ZIP-файл как документ. Для отмены нажми кнопку выше.")
        return
    if document.file_size is not None and document.file_size > MAX_ARCHIVE_BYTES:
        await message.answer("Файл слишком большой. Максимум — 10 МБ.")
        return
    with LimitedBuffer() as buffer:
        try:
            await message.bot.download(document, destination=buffer, timeout=60)
        except ValueError:
            await message.answer("Файл слишком большой. Максимум — 10 МБ.")
            return
        except Exception:
            await message.answer("Не удалось скачать файл. Попробуй загрузить его ещё раз.")
            return
        if not zipfile.is_zipfile(buffer):
            await message.answer("Файл не является ZIP-архивом. Пришли готовый ZIP.")
            return
        raw = buffer.getvalue()
    if (await state.get_state() != ArchiveUploadFSM.document.state
            or (await state.get_data()).get("archive_account_id") != account_id):
        return
    encrypted = cipher.encrypt(base64.b64encode(raw).decode("ascii"))
    file_name = PurePosixPath(document.file_name.replace("\\", "/")).name[:120]
    stored = await db.save_private_archive(account_id, message.from_user.id, file_name, encrypted, len(raw))
    await state.clear()
    if stored:
        await message.answer(
            f"ZIP аккаунта №{account_id} зашифрован и сохранён в БД.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="📦 Получить T-data", callback_data=f"archive:get:{account_id}")
            ]]),
        )
    else:
        await message.answer("Архив не сохранён: владелец аккаунта изменился.")


async def skip_archive(query: CallbackQuery, state: FSMContext) -> None:
    await query.answer()
    if await state.get_state() == ArchiveUploadFSM.document.state:
        await state.clear()
    if isinstance(query.message, Message):
        await query.message.answer("Загрузка архива пропущена.")


async def send_private_archive(message: Message, user_id: int, account_id: int,
                               db: Database, cipher: Cipher) -> None:
    if message.chat.type != "private" or message.chat.id != user_id:
        return
    archive = await db.get_private_archive(account_id, user_id)
    if archive is None:
        await message.answer("Архив не загружен или недоступен. Получить его может только владелец.")
        return
    try:
        raw = base64.b64decode(cipher.decrypt(archive["encrypted_archive"]), validate=True)
        if not 0 < len(raw) <= MAX_ARCHIVE_BYTES:
            raise ValueError("Invalid archive size")
    except Exception:
        await message.answer("Не удалось прочитать сохранённый архив. Загрузи файл заново.")
        return
    file_name = PurePosixPath(archive["file_name"].replace("\\", "/")).name[:120] or "archive.zip"
    await message.answer_document(
        BufferedInputFile(raw, filename=file_name),
        caption=f"Твой сохранённый архив аккаунта №{account_id}.",
        protect_content=True,
    )


async def download_callback(query: CallbackQuery, db: Database, cipher: Cipher) -> None:
    if not isinstance(query.message, Message) or query.message.chat.type != "private":
        await query.answer("Получить архив можно только в личном чате.", show_alert=True)
        return
    raw_id = (query.data or "").removeprefix("archive:get:")
    if not raw_id.isascii() or not raw_id.isdecimal() or len(raw_id) > 18 or int(raw_id) < 1:
        await query.answer("Некорректная кнопка.", show_alert=True)
        return
    await query.answer()
    await send_private_archive(query.message, query.from_user.id, int(raw_id), db, cipher)


async def download_deep_link(message: Message, command: CommandObject,
                             db: Database, cipher: Cipher) -> None:
    if message.from_user is None:
        return
    account_id = int(command.args.removeprefix("archive_"))
    await send_private_archive(message, message.from_user.id, account_id, db, cipher)


def register_account_admin(router: Router) -> None:
    router.callback_query.register(account_action, F.data.startswith("account:"))
    router.callback_query.register(upload_action, F.data.startswith("archive:upload:"))
    router.callback_query.register(skip_archive, F.data == "archive:skip")
    router.callback_query.register(download_callback, F.data.startswith("archive:get:"))
    router.message.register(
        download_deep_link, CommandStart(deep_link=True),
        F.text.regexp(r"^/start(?:@[A-Za-z0-9_]+)?\s+archive_[1-9][0-9]{0,17}$"),
    )
    router.message.register(edit_value, AccountEditFSM.value)
    router.message.register(upload_document, ArchiveUploadFSM.document)
