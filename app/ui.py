"""Единое оформление личных экранов; публичный inline остаётся без приватных данных."""
from __future__ import annotations

import json
import logging
import os
from html import escape
from pathlib import Path

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputRichMessage, Message

log = logging.getLogger(__name__)
CATALOG = json.loads(Path(__file__).with_name("emoji_map.json").read_text())


def rich_enabled() -> bool:
    return os.getenv("UI_LAYOUT", "rich").lower() == "rich"


def premium_requested() -> bool:
    return os.getenv("PREMIUM_EMOJI_ENABLED", "1").lower() in {"1", "true", "yes"}


class EmojiRegistry:
    def __init__(self):
        self.verified: dict[str, object] = {}
        self.error: str | None = None

    async def validate(self, bot) -> None:
        ids = list(dict.fromkeys(item["id"] for item in CATALOG["roles"].values()))
        stickers = await bot.get_custom_emoji_stickers(custom_emoji_ids=ids)
        found = {st.custom_emoji_id: st for st in stickers if st.custom_emoji_id and st.emoji}
        missing = set(ids) - found.keys()
        if missing:
            raise ValueError("Некоторые иконки не найдены Telegram: " + ", ".join(sorted(missing)))
        self.verified = found
        self.error = None

    def get(self, role: str):
        item = CATALOG["roles"].get(role)
        return self.verified.get(item["id"]) if item and premium_requested() else None


icons = EmojiRegistry()


def icon(role: str) -> str:
    st = icons.get(role)
    if st:
        return f'<tg-emoji emoji-id="{st.custom_emoji_id}">{escape(st.emoji)}</tg-emoji>'
    return ""


def title(role: str, text: str) -> str:
    badge = icon(role)
    return f"{badge} {escape(text)}" if badge else escape(text)


def strip_icon(text: str) -> str:
    first, sep, rest = text.partition(" ")
    return rest if sep and first and not any(c.isalnum() for c in first) else text


def role_for(data: str | None) -> str | None:
    if not data:
        return None
    if data.startswith(("my:code:", "pn:code:")):
        return "message"
    if data.startswith(("my:end", "access:remove")):
        return "logout"
    if data.startswith(("my:pr:", "rp:")):
        return "help"
    if data.startswith(("archive:", "my:td:", "gen:tdata")):
        return "archive"
    if data.startswith(("pn:ses:", "gen:string")):
        return "document"
    if data.startswith(("pn:chk:", "pn:all")):
        return "refresh"
    if data.startswith(("account:edit:", "account:view:")):
        return "edit"
    if data.startswith("pn:del"):
        return "delete"
    if data.startswith(("my:l", "pn:l:", "account:list:")):
        return "list"
    if data.startswith("gen:menu"):
        return "login"
    if data.startswith("pn:s"):
        return "search"
    if data.startswith(("pn:add", "access:add")):
        return "add"
    if data.startswith(("my:v:", "pn:v:", "pn:give:")):
        return "account"
    return None


def button(text: str, callback_data: str | None = None, *, url: str | None = None,
           style: str | None = None, role: str | None = None, premium: bool = True,
           **kwargs) -> InlineKeyboardButton:
    if callback_data is not None and not 1 <= len(callback_data.encode()) <= 64:
        raise ValueError("callback_data должна занимать 1–64 байта")
    values = dict(text=strip_icon(text), **kwargs)
    if callback_data is not None:
        values["callback_data"] = callback_data
    if url is not None:
        values["url"] = url
    if style:
        values["style"] = style
    st = icons.get(role or role_for(callback_data) or "") if premium else None
    if st:
        values["icon_custom_emoji_id"] = st.custom_emoji_id
    return InlineKeyboardButton(**values)


def decorate(kb: InlineKeyboardMarkup | None) -> InlineKeyboardMarkup | None:
    if kb is None:
        return None
    rows = []
    for row in kb.inline_keyboard:
        decorated = []
        for item in row:
            st = icons.get(role_for(item.callback_data) or "")
            values = {"text": strip_icon(item.text)}
            if st:
                values["icon_custom_emoji_id"] = st.custom_emoji_id
            decorated.append(item.model_copy(update=values))
        rows.append(decorated)
    return kb.model_copy(update={"inline_keyboard": rows})


class ScreenText(str):
    def __new__(cls, text: str, html: str):
        obj = super().__new__(cls, text)
        obj.rich_html = html
        return obj


def table(rows: list[tuple[str, str]]) -> str:
    return '<table bordered striped compact>' + ''.join(
        f'<tr><td>{escape(label)}</td><td>{value}</td></tr>' for label, value in rows) + '</table>'


def paragraphs(text: str) -> str:
    return '<p>' + text.replace('\n\n', '</p><p>').replace('\n', '<br>') + '</p>'


def rich_keyboard(kb: InlineKeyboardMarkup | None) -> str:
    rows = []
    for row in (decorate(kb).inline_keyboard if kb else []):
        buttons = []
        for item in row:
            attrs = []
            if item.callback_data is not None:
                attrs = ['type="callback_data"', f'data="{escape(item.callback_data, quote=True)}"']
            elif item.url:
                attrs = ['type="url"', f'url="{escape(item.url, quote=True)}"']
            elif item.switch_inline_query is not None:
                attrs = ['type="switch_inline_query"', f'query="{escape(item.switch_inline_query, quote=True)}"']
            elif item.disabled is not None:
                attrs = ['type="disabled"']
            elif item.copy_text is not None:
                attrs = ['type="copy_text"', f'text="{escape(item.copy_text.text, quote=True)}"']
            else:
                raise ValueError("Этот тип кнопки нужно оставить в обычной клавиатуре")
            if item.style:
                attrs.append(f'style="{escape(item.style, quote=True)}"')
            prefix = ''
            if item.icon_custom_emoji_id:
                st = icons.verified.get(item.icon_custom_emoji_id)
                if st:
                    prefix = f'<tg-emoji emoji-id="{st.custom_emoji_id}">{escape(st.emoji)}</tg-emoji> '
            buttons.append('<tg-button ' + ' '.join(attrs) + '>' + prefix + escape(item.text) + '</tg-button>')
        rows.append('<tg-button-row align="center">' + ''.join(buttons) + '</tg-button-row>')
    return ''.join(rows)


def payload(text: str, kb: InlineKeyboardMarkup | None = None) -> InputRichMessage:
    body = text.rich_html if isinstance(text, ScreenText) else paragraphs(str(text))
    html = body + rich_keyboard(kb)
    if len(html) > 32768:
        raise ValueError("Карточка слишком длинная")
    return InputRichMessage(html=html, skip_entity_detection=True)


async def send(message: Message, text: str, kb: InlineKeyboardMarkup | None = None, *, protect_content=False):
    if rich_enabled():
        return await message.bot.send_rich_message(
            chat_id=message.chat.id, rich_message=payload(text, kb),
            message_thread_id=message.message_thread_id, protect_content=protect_content)
    return await message.answer(str(text), parse_mode="HTML", reply_markup=decorate(kb), protect_content=protect_content)


async def edit(message: Message, text: str, kb: InlineKeyboardMarkup | None = None):
    try:
        if rich_enabled():
            return await message.bot.edit_message_text(chat_id=message.chat.id, message_id=message.message_id,
                                                      rich_message=payload(text, kb))
        return await message.edit_text(str(text), parse_mode="HTML", reply_markup=decorate(kb))
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message.lower():
            raise


async def initialize(bot, admin_id: int) -> None:
    if not premium_requested():
        return
    try:
        await icons.validate(bot)
    except Exception as exc:
        icons.error = type(exc).__name__
        icons.verified.clear()
        log.warning("Premium emoji validation failed: %s", type(exc).__name__)
        try:
            await bot.send_message(admin_id, "Не удалось проверить премиум-эмодзи. Иконки временно выключены. "
                                            "Откройте /appearance для повторной проверки.")
        except Exception:
            pass
