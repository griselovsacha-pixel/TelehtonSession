"""Опциональная проверка нативного виджета. Только статистика, без сессий и кодов."""
import asyncio
import json
import logging
import time
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message, WidgetQuery

from app.config import Settings
from app.db import Database

log = logging.getLogger(__name__)
_locks: dict[tuple[int, int], asyncio.Lock] = {}


def snapshot(stats: dict) -> str:
    values = {key: int(stats[key]) for key in ("total", "ok", "dead", "sold")}
    if any(value < 0 for value in values.values()) or values['ok'] + values['dead'] > values['total'] or values['sold'] > values['total']:
        raise ValueError("Invalid account statistics")
    return json.dumps({"v": 1, "r": time.time_ns() // 1_000_000, **values}, separators=(',', ':'))


async def show_widget(message: Message, bot: Bot, db: Database, settings: Settings) -> None:
    if message.chat.type != "private" or message.from_user.id != settings.admin_id:
        return
    stats = await db.panel_stats()
    html = Path(__file__).with_name('assets').joinpath('accounts-widget.html').read_text()
    try:
        await bot.send_widget(chat_id=message.chat.id, html=html, chat_data=snapshot(stats), allow_queries=True)
    except TelegramBadRequest as exc:
        log.warning("Widget rejected by Telegram: %s", 'not_allowed' if 'INPUT_MEDIA_WIDGET_NOT_ALLOWED' in exc.message else 'bad_request')
        await message.answer("Telegram отклонил отправку HTML-виджета. Проверка виджета не пройдена. "
                             "Карточки аккаунтов доступны через /panel.")
    except TelegramNetworkError:
        await message.answer("Ответ на отправку виджета не получен. Возможно, он уже появился в чате. "
                             "Автоматически повторять отправку не будем.")


async def widget_callback(query: CallbackQuery, bot: Bot, db: Database, settings: Settings) -> None:
    if query.from_user.id != settings.admin_id or not isinstance(query.message, Message) or query.message.chat.type != "private":
        await query.answer("Только для администратора.", show_alert=True)
        return
    await query.answer()
    proxy = query.message.model_copy(update={"from_user": query.from_user})
    await show_widget(proxy, bot, db, settings)


async def refresh(query: WidgetQuery, bot: Bot, db: Database, settings: Settings) -> None:
    valid = (query.from_user.id == settings.admin_id and query.chat is not None
             and query.chat.type == "private" and query.chat.id == query.from_user.id
             and query.message_id is not None and query.inline_message_id is None
             and getattr(query.type, 'type', None) == 'data' and query.data == 'v1:overview')
    if not valid:
        await bot.answer_widget_query(widget_query_id=query.id, data='{"error":"forbidden"}')
        return
    key = (query.chat.id, query.message_id)
    async with _locks.setdefault(key, asyncio.Lock()):
        try:
            data = snapshot(await asyncio.wait_for(db.panel_stats(), timeout=5))
        except Exception:
            await bot.answer_widget_query(widget_query_id=query.id, data='{"error":"unavailable"}')
            return
        await bot.answer_widget_query(widget_query_id=query.id, data=data)
        try:
            await bot.edit_message_widget_data(chat_id=query.chat.id, message_id=query.message_id, chat_data=data)
        except TelegramBadRequest as exc:
            if "not modified" not in exc.message.lower():
                log.warning("Widget state could not be saved")


def register_widgets(router: Router) -> None:
    router.message.register(show_widget, Command("widget"))
    router.callback_query.register(widget_callback, F.data == "ui:widget")
    router.widget_query.register(refresh)
