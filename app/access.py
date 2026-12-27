"""Persistent access control and the administrator's /admin menu."""

from dataclasses import replace

from aiogram import BaseMiddleware, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, InlineQuery, Message

from app.config import Settings
from app.db import Database


class AccessAdminFSM(StatesGroup):
    user_id = State()


def effective_access(settings: Settings, overrides: dict[int, bool]) -> set[int]:
    allowed = set(settings.allowed_user_ids)
    for user_id, enabled in overrides.items():
        if enabled:
            allowed.add(user_id)
        else:
            allowed.discard(user_id)
    allowed.add(settings.admin_id)
    return allowed


def _command(message: Message) -> str:
    text = (message.text or "").strip()
    return text.split()[0].split("@")[0].lower() if text.startswith("/") else ""


class AccessMiddleware(BaseMiddleware):
    """Два уровня доступа:
    • staff (ADMIN_ID, ALLOWED_USER_IDS, выданные через /admin) — как раньше, видят все аккаунты;
    • покупатель (есть строка в account_buyers) — только /start, /my, /id, inline-поиск и кнопка «Код»
      по СВОИМ аккаунтам. Права на конкретный аккаунт проверяются в самих обработчиках."""

    async def __call__(self, handler, event, data):
        settings: Settings = data["settings"]
        db: Database = data["db"]
        allowed = effective_access(settings, await db.get_access_overrides())
        user = getattr(event, "from_user", None)
        uid = user.id if user else None
        staff = uid is not None and uid in allowed
        data["is_staff"] = staff
        data["settings"] = replace(settings, allowed_user_ids=allowed)

        permitted = False
        if uid is not None:
            if isinstance(event, Message):
                if event.chat.type == "private":
                    cmd = _command(event)
                    permitted = staff or cmd == "/id" or (cmd in ("/start", "/my") and await db.has_accounts(uid))
            elif isinstance(event, CallbackQuery):
                data_cb = event.data or ""
                in_private = isinstance(event.message, Message) and event.message.chat.type == "private"
                inline_code = bool(event.inline_message_id) and data_cb.startswith("code:")   # у inline-сообщений нет .message
                if staff:
                    permitted = in_private or inline_code
                else:
                    permitted = data_cb.startswith("code:") and (in_private or inline_code)    # владение проверит обработчик
            elif isinstance(event, InlineQuery):
                permitted = staff or await db.has_accounts(uid)
        if not permitted:
            if isinstance(event, CallbackQuery):
                await event.answer("Доступ запрещён.", show_alert=True)
            elif isinstance(event, InlineQuery):
                await event.answer([], cache_time=0, is_personal=True)
            elif isinstance(event, Message):
                await event.answer(f"Доступ запрещён. Ваш ID: <code>{uid}</code>", parse_mode="HTML")
            return None
        return await handler(event, data)


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗂 Панель аккаунтов", callback_data="pn:l:all:0")],
        [InlineKeyboardButton(text="Аккаунты (редактор)", callback_data="account:list:0")],
        [InlineKeyboardButton(text="Добавить пользователя", callback_data="access:add")],
        [InlineKeyboardButton(text="Удалить пользователя", callback_data="access:remove")],
        [InlineKeyboardButton(text="Список пользователей", callback_data="access:list")],
        [InlineKeyboardButton(text="Закрыть", callback_data="access:close")],
    ])


def is_admin(message: Message, settings: Settings) -> bool:
    return (
        message.chat.type == "private"
        and message.from_user is not None
        and message.from_user.id == settings.admin_id
    )


async def admin_menu(message: Message, state: FSMContext, settings: Settings) -> None:
    if not is_admin(message, settings):
        await message.answer("Только администратор может управлять доступом.")
        return
    await state.clear()
    await message.answer("Админка: аккаунты и доступ", reply_markup=admin_keyboard())


async def admin_action(query: CallbackQuery, state: FSMContext, settings: Settings) -> None:
    if (
        query.from_user.id != settings.admin_id
        or not isinstance(query.message, Message)
        or query.message.chat.type != "private"
    ):
        await query.answer("Только для администратора.", show_alert=True)
        return
    await query.answer()
    action = query.data.split(":", 1)[1]
    await state.clear()
    if action == "close":
        await query.message.answer("Админка закрыта. Открыть снова: /admin")
    elif action == "list":
        ids = sorted(settings.allowed_user_ids)
        # Keep each message below Telegram's text length limit.
        for offset in range(0, len(ids), 100):
            lines = [f"{uid} — администратор" if uid == settings.admin_id else str(uid)
                     for uid in ids[offset:offset + 100]]
            await query.message.answer("Разрешён доступ:\n" + "\n".join(lines))
        await query.message.answer("Управление доступом:", reply_markup=admin_keyboard())
    else:
        await state.set_state(AccessAdminFSM.user_id)
        await state.update_data(access_action=action)
        verb = "добавить" if action == "add" else "удалить"
        await query.message.answer(
            f"Пришли числовой Telegram ID пользователя, которого нужно {verb}.\n"
            "Для отмены: /admin"
        )


async def admin_user_id(
    message: Message, state: FSMContext, db: Database, settings: Settings
) -> None:
    if not is_admin(message, settings):
        return
    raw = (message.text or "").strip()
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 16 or not 0 < int(raw) < 2**52:
        await message.answer("Нужен положительный числовой Telegram ID. Для отмены: /admin")
        return
    user_id = int(raw)
    action = (await state.get_data()).get("access_action")
    if action not in {"add", "remove"}:
        await state.clear()
        await message.answer("Открой управление доступом: /admin")
        return
    if user_id == settings.admin_id:
        await message.answer("У администратора всегда есть доступ. Выбери другой ID или /admin.")
        return
    enabled = action == "add"
    await db.set_user_access(user_id, enabled)
    await state.clear()
    result = "Доступ разрешён" if enabled else "Доступ отозван"
    await message.answer(f"{result}: {user_id}", reply_markup=admin_keyboard())


def register_access_admin(router: Router) -> None:
    middleware = AccessMiddleware()
    router.message.outer_middleware(middleware)
    router.callback_query.outer_middleware(middleware)
    router.inline_query.outer_middleware(middleware)
    router.message.register(admin_menu, Command("admin"))
    router.callback_query.register(
        admin_action, F.data.in_({"access:add", "access:remove", "access:list", "access:close"})
    )
    router.message.register(admin_user_id, AccessAdminFSM.user_id)
