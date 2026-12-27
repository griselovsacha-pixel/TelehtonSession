import asyncio
from html import escape
from aiogram import Router, Bot
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.types import (
    Message,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from app.config import Settings
from app.crypto import Cipher
from app.db import Database
from app.access import register_access_admin
from app.account_admin import archive_offer, register_account_admin
from app.telethon_mgr import LoginSession, listen_777000_once

router = Router()
register_access_admin(router)
register_account_admin(router)


class AddAccountFSM(StatesGroup):
    phone = State()
    country = State()
    code = State()
    twofa_password = State()
    twofa_hint = State()


def is_allowed(user_id: int | None, settings: Settings) -> bool:
    return user_id is not None and user_id in settings.allowed_user_ids


def is_private(message: Message) -> bool:
    return message.chat.type == "private"


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    bot: Bot,
    db: Database,
    cipher: Cipher,
    settings: Settings,
) -> None:
    user_id = message.from_user.id if message.from_user else None
    if not is_private(message) or not is_allowed(user_id, settings):
        await message.answer("Доступ запрещён.")
        return

    parts = (message.text or "").split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""

    if payload.startswith("sess_"):
        acc_id = int(payload.removeprefix("sess_"))
        acc = await db.get_account(acc_id)
        if not acc:
            await message.answer("Аккаунт не найден.")
            return
        session_str = cipher.decrypt(acc.encrypted_session)
        hint = cipher.decrypt(acc.twofa_hint_enc) if acc.twofa_hint_enc else "—"
        await message.answer(
            f"<b>📦 Сессия аккаунта №{acc.id}</b>\n"
            "━━━━━━━━━━━━━━━━━━━\n\n"
            f"number : <code>{escape(acc.phone)}</code>\n\n"
            f"id : <code>{acc.telegram_id}</code>\n\n"
            f"2fa (заметка) : <code>{escape(hint)}</code>\n\n"
            f"session string : <code>{escape(session_str)}</code>\n\n"
            "⚠️ Строка сессии даёт полный доступ к аккаунту — никому не пересылай.",
            parse_mode="HTML",
        )
        return

    if payload.startswith("watch_"):
        acc_id = int(payload.removeprefix("watch_"))
        acc = await db.get_account(acc_id)
        if not acc:
            await message.answer("Аккаунт не найден.")
            return
        session_str = cipher.decrypt(acc.encrypted_session)
        asyncio.create_task(
            listen_777000_once(
                bot=bot,
                api_id=settings.api_id,
                api_hash=settings.api_hash,
                session_string=session_str,
                phone=acc.phone,
                target_user_id=user_id,
                timeout_sec=300,
            )
        )
        await message.answer(f"Проверяю/слушаю 777000 для <code>{acc.phone}</code> (до 5 минут).", parse_mode="HTML")
        return

    await message.answer("Команды: /add — добавить аккаунт. Поиск: inline <code>@bot_username</code>.", parse_mode="HTML")


@router.message(Command("add"))
async def cmd_add(message: Message, state: FSMContext, settings: Settings) -> None:
    user_id = message.from_user.id if message.from_user else None
    if not is_private(message) or not is_allowed(user_id, settings):
        return
    await state.set_state(AddAccountFSM.phone)
    await message.answer("Введите номер телефона в международном формате (например, +380...):")


@router.message(AddAccountFSM.phone)
async def step_phone(message: Message, state: FSMContext, settings: Settings) -> None:
    phone = (message.text or "").strip()
    login = LoginSession(settings.api_id, settings.api_hash, phone)
    await login.start_code()
    await state.update_data(phone=phone, login=login)
    await state.set_state(AddAccountFSM.country)
    await message.answer("Код отправлен. Укажите страну (например, UA/DE):")


@router.message(AddAccountFSM.country)
async def step_country(message: Message, state: FSMContext) -> None:
    await state.update_data(country=(message.text or "unknown").strip())
    await state.set_state(AddAccountFSM.code)
    await message.answer("Введите код из Telegram:")


@router.message(AddAccountFSM.code)
async def step_code(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    login: LoginSession = data["login"]
    ok, res = await login.submit_code((message.text or "").strip())
    if not ok and res == "NEED_2FA":
        await state.set_state(AddAccountFSM.twofa_password)
        await message.answer("Нужен пароль 2FA. Введите его:")
        return

    tg_id_str, session_str = res.split(":", 1)
    await state.update_data(tg_id=int(tg_id_str), session_str=session_str)
    await state.set_state(AddAccountFSM.twofa_hint)
    await message.answer("Вход выполнен. Введите подсказку/заметку по 2FA (или '-'):")


@router.message(AddAccountFSM.twofa_password)
async def step_2fa(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    login: LoginSession = data["login"]
    tg_id, session_str = await login.submit_2fa((message.text or "").strip())
    await state.update_data(tg_id=tg_id, session_str=session_str)
    await state.set_state(AddAccountFSM.twofa_hint)
    await message.answer("2FA принят. Введите подсказку/заметку по 2FA (или '-'):")


@router.message(AddAccountFSM.twofa_hint)
async def step_hint(message: Message, state: FSMContext, db: Database, cipher: Cipher) -> None:
    raw_hint = (message.text or "").strip()
    hint = "" if raw_hint == "-" else raw_hint
    data = await state.get_data()
    acc_id = await db.upsert_account(
        telegram_id=data["tg_id"],
        phone=data["phone"],
        country=data["country"],
        twofa_hint_enc=cipher.encrypt(hint) if hint else "",
        encrypted_session=cipher.encrypt(data["session_str"]),
    )
    await state.clear()
    owner_id = await db.register_account_owner(acc_id, message.from_user.id)
    await message.answer(
        f"Аккаунт сохранён (ID в БД: <code>{acc_id}</code>).\n\n"
        "T-data аккаунта: можно загрузить готовый ZIP.",
        parse_mode="HTML",
        reply_markup=archive_offer(acc_id) if owner_id == message.from_user.id else None,
    )


@router.inline_query()
async def inline_search(query: InlineQuery, db: Database, cipher: Cipher, settings: Settings) -> None:
    if not is_allowed(query.from_user.id, settings):
        await query.answer([], cache_time=5, is_personal=True)
        return

    accounts = await db.search_accounts(query.query)
    results: list[InlineQueryResultArticle] = []
    for acc in accounts:
        hint = cipher.decrypt(acc.twofa_hint_enc) if acc.twofa_hint_enc else "—"
        text = (
            f"<b>📦 Сессия аккаунта №{acc.id}</b>\n"
            "━━━━━━━━━━━━━━━━━━━\n\n"
            f"number : <code>{escape(acc.phone)}</code>\n\n"
            f"id : <code>{acc.telegram_id}</code>\n\n"
            f"2fa (заметка) : <code>{escape(hint)}</code>\n\n"
            "session string : доступна в личном чате бота\n\n"
            "⚠️ Строка сессии даёт полный доступ к аккаунту — никому не пересылай."
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Сессия в ЛС",
                        url=f"https://t.me/{settings.bot_username}?start=sess_{acc.id}",
                    ),
                    InlineKeyboardButton(
                        text="Код 777000",
                        url=f"https://t.me/{settings.bot_username}?start=watch_{acc.id}",
                    ),
                ],
                [InlineKeyboardButton(
                    text="📦 Получить T-data",
                    url=f"https://t.me/{settings.bot_username}?start=archive_{acc.id}",
                )],
            ]
        )
        results.append(
            InlineQueryResultArticle(
                id=str(acc.id),
                title=f"📦 Аккаунт №{acc.id} · {acc.phone}",
                description=f"{acc.country} · ID: {acc.telegram_id}",
                input_message_content=InputTextMessageContent(message_text=text, parse_mode="HTML"),
                reply_markup=kb,
            )
        )
    await query.answer(results, cache_time=1, is_personal=True)
