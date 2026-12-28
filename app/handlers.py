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
from app.config import Settings
from app.crypto import Cipher
from app.db import Database
from app.access import register_access_admin
from app.account_admin import archive_offer, register_account_admin
from app.sales import register_sales
from app.panel import register_panel
from app.monitor import record
from app.telethon_mgr import LoginSession, SessionDead, is_waiting, listen_777000_once, wait_for_login_code

router = Router()
register_sales(router)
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
    if not is_allowed(user_id, settings):          # покупатель: только свои аккаунты, без сессий и T-data
        if payload or not await db.has_accounts(user_id):
            await message.answer("Доступ запрещён.")
        else:
            await _send_my(message, db, user_id)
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

    await message.answer("Команды: /add — добавить аккаунт. Поиск: inline <code>@bot_username</code>.", parse_mode="HTML")


@router.message(Command("id"))
async def cmd_id(message: Message) -> None:
    await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>", parse_mode="HTML")


async def _send_my(message: Message, db: Database, user_id: int) -> None:
    accs = await db.buyer_accounts(user_id, "", 50)
    if not accs:
        await message.answer("У вас пока нет выданных аккаунтов.")
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🔑 №{a.id} · {a.phone}", callback_data=f"code:{a.id}")] for a in accs])
    await message.answer("<b>Ваши аккаунты</b>\nНажмите на аккаунт, чтобы получить код входа.", parse_mode="HTML", reply_markup=kb)


@router.message(Command("my"))
async def cmd_my(message: Message, db: Database) -> None:
    await _send_my(message, db, message.from_user.id)


@router.callback_query(F.data == "pn:add")
async def panel_add(query: CallbackQuery, state: FSMContext, settings: Settings) -> None:
    if query.from_user.id != settings.admin_id or not isinstance(query.message, Message):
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
async def inline_search(query: InlineQuery, db: Database, cipher: Cipher, settings: Settings, is_staff: bool) -> None:
    uid = query.from_user.id
    accounts = await db.search_accounts(query.query) if is_staff else await db.buyer_accounts(uid, query.query)
    owners = await db.buyers_map([a.id for a in accounts]) if is_staff else {}
    results: list[InlineQueryResultArticle] = []
    for acc in accounts:
        hint = cipher.decrypt(acc.twofa_hint_enc) if acc.twofa_hint_enc else "—"
        sold = f" · выдан {owners[acc.id]}" if acc.id in owners else (" · свободен" if is_staff else "")
        results.append(
            InlineQueryResultArticle(
                id=str(acc.id),
                title=f"📦 Аккаунт №{acc.id} · {acc.phone}",
                description=f"{acc.country} · ID: {acc.telegram_id}{sold}",
                input_message_content=InputTextMessageContent(
                message_text="Открой бота, чтобы получить свой акаунт."
                                               ),
reply_markup=_open_bot_kb(settings.bot_username),
            )
        )
    await query.answer(results, cache_time=1, is_personal=True)


def _inline_card(acc, hint: str, staff: bool = True) -> str:
    head = (
        f"<b>📦 Аккаунт №{acc.id}</b>\n"
        "━━━━━━━━━━━━━━━━━━━\n\n"
        f"number : <code>{escape(acc.phone)}</code>\n\n"
    )
    if not staff:
        return head + f"2fa : <code>{escape(hint)}</code>\n\nНажмите «Код», затем запросите вход в приложении Telegram."
    return head + (
        f"id : <code>{acc.telegram_id}</code>\n\n"
        f"2fa (заметка) : <code>{escape(hint)}</code>\n\n"
        "session string : доступна в личном чате бота\n\n"
        "⚠️ Строка сессии даёт полный доступ к аккаунту — никому не пересылай."
    )


def _inline_kb(acc_id: int, bot_username: str, again: bool = False, staff: bool = True) -> InlineKeyboardMarkup:
    code_btn = InlineKeyboardButton(text="🔄 Новый код" if again else "🔑 Код 777000", callback_data=f"code:{acc_id}")
    if not staff:
        return InlineKeyboardMarkup(inline_keyboard=[[code_btn]])
    return InlineKeyboardMarkup(inline_keyboard=[
        [code_btn, InlineKeyboardButton(text="Сессия в ЛС", url=f"https://t.me/{bot_username}?start=sess_{acc_id}")],
        [InlineKeyboardButton(text="📦 Получить T-data", url=f"https://t.me/{bot_username}?start=archive_{acc_id}")],
    ])
def _open_bot_kb(bot_username: str) -> InlineKeyboardMarkup:
    button = InlineKeyboardButton(
        text="Получить акаунт",
        url=f"https://t.me/{bot_username.lstrip('@')}",
    )
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


async def _edit_card(query: CallbackQuery, bot: Bot, text: str, kb: InlineKeyboardMarkup) -> None:
    try:
        if query.inline_message_id:
            await bot.edit_message_text(text, inline_message_id=query.inline_message_id, parse_mode="HTML", reply_markup=kb)
        elif query.message:
            await query.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except TelegramBadRequest as e:
        if "not modified" not in str(e):
            raise


CODE_LIMIT_PER_HOUR = 8     # для покупателей; staff без лимита


@router.callback_query(F.data.regexp(r"^code:[1-9][0-9]{0,17}$"))
async def code_in_place(query: CallbackQuery, bot: Bot, db: Database, cipher: Cipher, settings: Settings, is_staff: bool) -> None:
    """Код выдаётся прямо в сообщении (inline или в личке): карточка редактируется на месте."""
    uid = query.from_user.id
    acc = await db.get_account(int(query.data.removeprefix("code:")))
    # Чужой аккаунт покупателю не отдаём, и существование аккаунта не раскрываем.
    if not acc or not (is_staff or await db.is_buyer(uid, acc.id)):
        await query.answer("Нет доступа к этому аккаунту", show_alert=True)
        return
    if is_waiting(acc.id):
        await query.answer("Аккаунт сейчас занят (идёт ожидание кода или проверка). Повторите через минуту.", show_alert=True)
        return
    if not is_staff and await db.recent_code_requests(acc.id, uid, 60) >= CODE_LIMIT_PER_HOUR:
        await query.answer("Слишком много запросов за час. Попробуйте позже.", show_alert=True)
        return
    await query.answer("Ищу код…")
    hint = cipher.decrypt(acc.twofa_hint_enc) if acc.twofa_hint_enc else "—"
    card = _inline_card(acc, hint, is_staff)
    await _edit_card(query, bot, card + "\n\n⏳ <b>Жду код от 777000</b> (до 5 минут). Запросите вход в приложении.",
                     _inline_kb(acc.id, settings.bot_username, staff=is_staff))
    ok = False
    try:
        res = await wait_for_login_code(settings.api_id, settings.api_hash, cipher.decrypt(acc.encrypted_session),
                                        acc.id, await db.get_last_code_msg(acc.id), 300)
    except SessionDead:
        await record(bot, db, settings, acc, "dead", "not authorized")     # админ получит оповещение
        result = "❌ Сессия аккаунта слетела, код получить нельзя. Напишите продавцу."
    except Exception as e:  # noqa: BLE001
        result = f"❌ Ошибка: {escape(type(e).__name__)}"
    else:
        if res:
            ok = True
            await db.set_last_code_msg(acc.id, res[1])
            result = f"🔑 Код: <code>{res[0]}</code>\n<i>{datetime.now(timezone.utc).strftime('%H:%M:%S')} UTC</i>"
        else:
            result = "⌛ Новый код не пришёл за 5 минут."
    await db.log_code_request(acc.id, uid, ok)
    await _edit_card(query, bot, card + "\n\n" + result, _inline_kb(acc.id, settings.bot_username, again=True, staff=is_staff))
