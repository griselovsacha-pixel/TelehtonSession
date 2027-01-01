import asyncio
from html import escape
from datetime import datetime, timezone
from aiogram import Router, Bot, F
from aiogram.exceptions import TelegramBadRequest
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
    CallbackQuery,
)
from app import ui
from app.config import Settings
from app.crypto import Cipher
from app.db import Database
from app.access import register_access_admin
from app.account_admin import archive_offer, register_account_admin
from app.sales import register_sales
from app.panel import register_panel
from app.buyer import btn, claim_card, register_buyer, send_list, show_card
from app.telethon_mgr import LoginSession, listen_777000_once

from app.generate import register_generate
from app.ui_admin import register_ui_admin
from app.widgets import register_widgets
from app.miniapp import register_miniapp

router = Router()
register_miniapp(router)
register_ui_admin(router)
register_widgets(router)
register_generate(router)
register_sales(router)
register_buyer(router)
register_panel(router)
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
    parts = (message.text or "").split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""
    if not is_private(message):
        await message.answer("Доступ запрещён.")
        return
    if not is_allowed(user_id, settings):          # покупатель: только свои аккаунты
        if payload.startswith("acc_") and payload[4:].isdecimal() and len(payload) < 24 and await db.has_accounts(user_id):
            await show_card(message, db, cipher, int(payload[4:]), user_id)
        elif not payload and await db.has_accounts(user_id):
            await send_list(message, db, user_id)
        else:
            await message.answer("Доступ запрещён.")
        return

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
                db=db,
                api_id=settings.api_id,
                api_hash=settings.api_hash,
                session_string=session_str,
                phone=acc.phone,
                target_user_id=user_id,
                account_id=acc.id,
                timeout_sec=300,
            )
        )
        await message.answer(f"Проверяю/слушаю 777000 для <code>{acc.phone}</code> (до 5 минут).", parse_mode="HTML")
        return

    from app.access import admin_keyboard
    if user_id == settings.admin_id:
        await ui.send(message, ui.ScreenText("<b>Управление аккаунтами</b>", '<h2>' + ui.title("settings", "Управление аккаунтами") + '</h2>'), admin_keyboard())
    else:
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [ui.button("Добавить аккаунт", "staff:add", style="primary", role="add")],
            [ui.button("Создать tdata / строку", "gen:menu")],
            [InlineKeyboardButton(text="Найти аккаунт в чате", switch_inline_query="")]])
        await ui.send(message, "<b>Аккаунты</b>", keyboard)


@router.message(Command("id"))
async def cmd_id(message: Message) -> None:
    await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>", parse_mode="HTML")


@router.callback_query(F.data.in_({"pn:add", "staff:add"}))
async def panel_add(query: CallbackQuery, state: FSMContext, settings: Settings) -> None:
    if not is_allowed(query.from_user.id, settings) or not isinstance(query.message, Message) or query.message.chat.type != "private":
        await query.answer("Только для администратора.", show_alert=True)
        return
    await query.answer()
    await state.clear()
    await state.set_state(AddAccountFSM.phone)
    await query.message.answer("Введите номер телефона в международном формате (например, +380...):")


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
async def inline_search(query: InlineQuery, db: Database, settings: Settings, is_staff: bool) -> None:
    """Админ: заготовки-карточки СВОБОДНЫХ аккаунтов (кнопка «Забрать», без данных в чате).
    Покупатель: свои аккаунты со ссылкой в бота."""
    uid = query.from_user.id
    results: list[InlineQueryResultArticle] = []
    if is_staff:
        accounts = await db.search_accounts(query.query, 30)
        owners = await db.buyers_map([a.id for a in accounts])
        for acc in [a for a in accounts if a.id not in owners][:15]:
            text, kb = claim_card(acc)
            results.append(InlineQueryResultArticle(
                id=str(acc.id), title=f"📦 №{acc.id} · {acc.country}", description=f"{acc.phone} · свободен — отправить карточку покупателю",
                input_message_content=InputTextMessageContent(message_text=text, parse_mode="HTML"), reply_markup=kb))
    else:
        for r in (await db.buyer_list(uid))[:15]:
            if query.query and query.query.strip().lower() not in f"{r['phone']} {r['country']} {r['id']}".lower():
                continue
            results.append(InlineQueryResultArticle(
                id=str(r["id"]), title=f"{'🔒' if r['session_ended_at'] else '🟢'} №{r['id']} · {r['country']}", description="Открыть в боте",
                input_message_content=InputTextMessageContent(message_text=f"📦 Аккаунт №{r['id']}", parse_mode="HTML"),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[ui.button("Открыть в боте", url=f"https://t.me/{settings.bot_username}?start=acc_{r['id']}", premium=False)]])))
    await query.answer(results, cache_time=1, is_personal=True)
