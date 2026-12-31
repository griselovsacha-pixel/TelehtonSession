"""Диагностика оформления и коллектор ID. Только владелец, только личный чат."""
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app import ui
from app.config import Settings


def owner(message: Message, settings: Settings) -> bool:
    return message.chat.type == "private" and message.from_user.id == settings.admin_id


async def appearance(message: Message, bot: Bot, settings: Settings) -> None:
    if not owner(message, settings):
        return
    try:
        await ui.icons.validate(bot)
    except Exception as exc:
        ui.icons.verified.clear()
        ui.icons.error = type(exc).__name__
        await message.answer("Не удалось проверить иконки через Telegram. Оформление не подтверждено. "
                             "Повторите /appearance позже.")
        return
    verified = len(ui.icons.verified)
    mode = "включены" if ui.premium_requested() else "выключены настройкой PREMIUM_EMOJI_ENABLED"
    plain = (f"<b>Оформление</b>\nИконки: {mode}\nID подтверждены Telegram: {verified}\n"
             f"Карточки: {'Rich Messages' if ui.rich_enabled() else 'обычные сообщения'}\n\n"
             "Для премиум-эмодзи нужен Premium у владельца или соответствующее право через Fragment. "
             "Проверка ID не подтверждает право отправки и отображение в клиенте.")
    html = ('<h2>' + ui.title("settings", "Оформление") + '</h2>'
            + ui.table([("Премиум-иконки", escape(mode)), ("ID подтверждены Telegram", str(verified)),
                        ("Карточки", "Rich Messages" if ui.rich_enabled() else "Обычные сообщения")])
            + '<p>' + ' '.join(ui.icon(role) for role in ("account", "list", "archive", "message", "help")) + '</p>'
            + '<details><summary>Условия премиум-эмодзи</summary><p>Нужен Premium у владельца бота '
              'или соответствующее право через Fragment. Проверка ID не подтверждает право отправки.</p></details>')
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [ui.button("Проверить HTML-виджет", "ui:widget", role="settings")],
        [ui.button("К аккаунтам", "pn:l:all:0")]])
    try:
        await ui.send(message, ui.ScreenText(plain, html), kb)
    except TelegramAPIError:
        await message.answer("Telegram отклонил карточку оформления. Проверка Rich Messages не пройдена. "
                             "Проверьте Premium владельца и доступность метода на сервере. "
                             "Для обычных карточек предусмотрена настройка UI_LAYOUT=classic.")


async def appearance_callback(query: CallbackQuery, bot: Bot, settings: Settings) -> None:
    if not isinstance(query.message, Message) or query.from_user.id != settings.admin_id or query.message.chat.type != "private":
        await query.answer("Только для администратора.", show_alert=True)
        return
    await query.answer()
    # Автор сообщения — бот; право проверено по callback, не по message.from_user.
    proxy = query.message.model_copy(update={"from_user": query.from_user})
    await appearance(proxy, bot, settings)


def collect_ids(message: Message) -> list[str]:
    found = []
    for entity in [*(message.entities or []), *(message.caption_entities or [])]:
        if entity.type == "custom_emoji" and entity.custom_emoji_id:
            found.append(entity.custom_emoji_id)
    if message.sticker and message.sticker.custom_emoji_id:
        found.append(message.sticker.custom_emoji_id)
    if message.reply_markup:
        found += [b.icon_custom_emoji_id for row in message.reply_markup.inline_keyboard for b in row if b.icon_custom_emoji_id]
    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "custom_emoji" and node.get("custom_emoji_id"):
                found.append(node["custom_emoji_id"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    if message.rich_message:
        walk(message.rich_message.model_dump(exclude_none=True))
    return list(dict.fromkeys(found))


async def ids_command(message: Message, bot: Bot, settings: Settings) -> None:
    if not owner(message, settings):
        return
    if not message.reply_to_message:
        await message.answer("Ответьте командой /ids на сообщение с премиум-эмодзи.")
        return
    ids = collect_ids(message.reply_to_message)
    if not ids:
        await message.answer("В сообщении нет custom_emoji_id. У обычного символа и скриншота такого ID нет.")
        return
    found = {}
    for start in range(0, len(ids), 200):
        for st in await bot.get_custom_emoji_stickers(custom_emoji_ids=ids[start:start+200]):
            found[st.custom_emoji_id] = st
    lines = []
    for eid in ids:
        st = found.get(eid)
        kind = "TGS" if st and st.is_animated else ("WebM" if st and st.is_video else "статичный")
        lines.append(f"<code>{eid}</code> · {escape(st.emoji or '')} · {escape(st.set_name or '')} · {kind}" if st else f"<code>{eid}</code> · не найден")
    for start in range(0, len(lines), 15):
        await message.answer('\n'.join(lines[start:start+15]), parse_mode="HTML")


def register_ui_admin(router: Router) -> None:
    router.message.register(appearance, Command("appearance"))
    router.message.register(ids_command, Command("ids"))
    router.callback_query.register(appearance_callback, F.data == "ui:appearance")
