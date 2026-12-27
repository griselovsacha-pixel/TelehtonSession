"""Выдача аккаунтов покупателям (навсегда): /give, /revoke, /buyers. Только для ADMIN_ID."""
from html import escape

from aiogram import Bot, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from app.config import Settings
from app.db import Database


def _is_admin(message: Message, settings: Settings) -> bool:
    return message.chat.type == "private" and message.from_user is not None and message.from_user.id == settings.admin_id


def _ints(args: str | None, n: int) -> list[int] | None:
    parts = (args or "").split()
    if len(parts) != n or not all(p.isascii() and p.isdecimal() and 0 < int(p) < 2**52 for p in parts):
        return None
    return [int(p) for p in parts]


async def cmd_give(message: Message, command: CommandObject, bot: Bot, db: Database, settings: Settings) -> None:
    if not _is_admin(message, settings):
        return
    ids = _ints(command.args, 2)
    if not ids:
        await message.answer("Формат: <code>/give НОМЕР_АККАУНТА TELEGRAM_ID</code>\nНапример: <code>/give 12 123456789</code>\n"
                             "ID покупателя виден, если он напишет боту /id.", parse_mode="HTML")
        return
    acc_id, user_id = ids
    acc = await db.get_account(acc_id)
    if not acc:
        await message.answer("Аккаунт не найден.")
        return
    await message.answer(await give_account(bot, db, acc, user_id), parse_mode="HTML")


async def give_account(bot: Bot, db: Database, acc, user_id: int) -> str:
    """Выдаёт аккаунт навсегда, уведомляет покупателя. Возвращает HTML-текст для админа."""
    owner = await db.grant_account(acc.id, user_id)
    if owner is not None:
        return (f"Аккаунт №{acc.id} уже выдан пользователю <code>{owner}</code>. "
                f"Чтобы передать другому: сначала заберите (/revoke {acc.id}).")
    text = f"✅ Аккаунт №{acc.id} (<code>{escape(acc.phone)}</code>) выдан пользователю <code>{user_id}</code> навсегда."
    try:
        await bot.send_message(user_id, f"Вам выдан аккаунт №{acc.id} (<code>{escape(acc.phone)}</code>).\n"
                                        "Список: /my — там же кнопка «Код». Или в любом чате: <code>@бот</code> и номер.",
                               parse_mode="HTML")
    except Exception:  # noqa: BLE001
        text += "\n⚠️ Уведомить не удалось: пользователь ещё не запускал бота. Пусть нажмёт /start."
    return text


async def cmd_revoke(message: Message, command: CommandObject, db: Database, settings: Settings) -> None:
    if not _is_admin(message, settings):
        return
    ids = _ints(command.args, 1)
    if not ids:
        await message.answer("Формат: <code>/revoke НОМЕР_АККАУНТА</code>", parse_mode="HTML")
        return
    owner = await db.revoke_account(ids[0])
    await message.answer(f"Доступ к №{ids[0]} отозван у <code>{owner}</code>." if owner else "Этот аккаунт никому не выдан.", parse_mode="HTML")


async def cmd_buyers(message: Message, db: Database, settings: Settings) -> None:
    if not _is_admin(message, settings):
        return
    rows = await db.list_buyers()
    if not rows:
        await message.answer("Выданных аккаунтов нет.")
        return
    lines = [f"№{r['id']} · {r['phone']} · {r['country']} → <code>{r['user_id']}</code> · {r['granted_at']:%d.%m.%Y}" for r in rows]
    for i in range(0, len(lines), 40):
        await message.answer("Выдано аккаунтов: %d\n\n%s" % (len(rows), "\n".join(lines[i:i + 40])), parse_mode="HTML")


def register_sales(router: Router) -> None:
    router.message.register(cmd_give, Command("give"))
    router.message.register(cmd_revoke, Command("revoke"))
    router.message.register(cmd_buyers, Command("buyers"))
