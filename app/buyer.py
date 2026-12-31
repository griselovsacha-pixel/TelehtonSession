"""Кабинет покупателя. Админ отправляет в чат заготовку-карточку (inline) с кнопкой «Забрать»;
покупатель нажимает — аккаунт закрепляется за ним, а карточка с данными открывается ТОЛЬКО в личке с ботом."""
from __future__ import annotations

import base64
import os
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app import ui
from app.config import Settings
from app.crypto import Cipher
from app.db import Database
from app.monitor import record
from app.handoff import handoff_text
from app.telethon_mgr import SessionDead, is_waiting, logout_session, wait_for_login_code

CODE_LIMIT_PER_HOUR = 8
GUARANTEE = timedelta(hours=float(os.environ.get("GUARANTEE_HOURS", "3")))


class BuyerFSM(StatesGroup):
    problem = State()


class AdminReplyFSM(StatesGroup):
    text = State()


def btn(text: str, data: str | None = None, url: str | None = None, style: str | None = None) -> InlineKeyboardButton:
    return ui.button(text, data, url=url, style=style)


def flag(country: str) -> str:
    c = (country or "").strip().upper()
    return "".join(chr(0x1F1E6 + ord(ch) - 65) for ch in c) if len(c) == 2 and c.isascii() and c.isalpha() else ""


def guarantee_left(granted_at: datetime, now: datetime | None = None) -> timedelta:
    return max(timedelta(0), granted_at + GUARANTEE - (now or datetime.now(timezone.utc)))


def fmt_left(td: timedelta) -> str:
    m = int(td.total_seconds() // 60)
    return f"{m // 60} ч {m % 60} мин" if m >= 60 else f"{m} мин"


def card_text(acc, hint: str, granted_at: datetime, ended: bool, now: datetime | None = None, extra: str = "") -> str:
    left = guarantee_left(granted_at, now)
    guarantee = "завершена вместе с сессией" if ended else (f"осталось {fmt_left(left)}" if left else "время вышло")
    twofa = f"<tg-spoiler>{escape(hint)}</tg-spoiler>" if hint else "не указана"
    status = "Сессия завершена — новый код получить нельзя" if ended else "Доступ бота сохранён"
    plain = (f"<b>{ui.title('account', f'Аккаунт №{acc.id}')}</b>\n"
             f"Номер: <code>{escape(acc.phone)}</code>\nСтрана: {escape(acc.country)} {flag(acc.country)}\n"
             f"ID: <code>{acc.telegram_id}</code>\n2FA · заметка: {twofa}\n"
             f"Гарантия: {guarantee}\n{status}")
    guide = ("<ol><li>Введите номер в Telegram на своём устройстве.</li>"
             "<li>Запросите код входа и получите его кнопкой в карточке.</li>"
             "<li>Если включена двухэтапная проверка, введите свой пароль. Заметка в карточке может помочь его вспомнить.</li>"
             "<li>Проверьте вход на своём устройстве, затем завершите сессию бота.</li></ol>"
             "<p>После завершения сессии бот не сможет получать коды. Гарантия заканчивается.</p>")
    body = (f'<h2>{ui.title("account", f"Аккаунт №{acc.id}")}</h2>'
            + ui.table([("Номер", f"<code>{escape(acc.phone)}</code>"),
                        ("Страна", escape(acc.country) + " " + flag(acc.country)),
                        ("Telegram ID", f"<code>{acc.telegram_id}</code>"),
                        ("2FA · заметка", twofa), ("Гарантия", escape(guarantee))])
            + f'<p>{ui.title("lock" if ended else "success", status)}</p>')
    if not ended:
        body += '<details><summary>Как войти в аккаунт</summary>' + guide + '</details>'
        plain += ("\n\n<blockquote expandable><b>Как войти</b>\nВведите номер в Telegram, запросите код и получите его кнопкой ниже. "
                  "При запросе 2FA введите свой пароль. Убедитесь, что вошли на своём устройстве, и только затем завершите сессию бота. "
                  "После этого получение кодов и гарантия заканчиваются.</blockquote>")
    if extra:
        plain += "\n\n" + extra
        body += '<hr/>' + ui.paragraphs(extra)
    return ui.ScreenText(plain, body)


def card_kb(acc_id: int, ended: bool, in_guarantee: bool, has_tdata: bool) -> InlineKeyboardMarkup:
    rows = []
    if not ended:
        rows.append([btn("🔑 Получить код входа", f"my:code:{acc_id}", style="primary")])
    second = ([btn("📦 Получить tdata", f"my:td:{acc_id}")] if has_tdata else []) + [btn("🔄 Обновить", f"my:v:{acc_id}")]
    rows.append(second)
    third = []
    if not ended:
        third.append(btn("Завершить сессию бота", f"my:end:{acc_id}"))
    third.append(btn("⚠️ Проблема", f"my:pr:{acc_id}"))
    rows.append(third)
    rows.append([btn("✨ Создать tdata / строку", "gen:menu")])
    rows.append([btn("← Мои аккаунты", "my:l")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def build_card(db: Database, cipher: Cipher, acc_id: int, uid: int, extra: str = "") -> tuple[str, InlineKeyboardMarkup] | None:
    row = await db.buyer_row(acc_id)
    acc = await db.get_account(acc_id)
    if not row or row["user_id"] != uid or not acc:
        return None
    ended = row["session_ended_at"] is not None
    hint = cipher.decrypt(acc.twofa_hint_enc) if acc.twofa_hint_enc else ""
    return (card_text(acc, hint, row["granted_at"], ended, extra=extra),
            card_kb(acc_id, ended, bool(guarantee_left(row["granted_at"])), await db.has_archive(acc_id)))


async def _edit(query: CallbackQuery, text: str, kb: InlineKeyboardMarkup) -> None:
    await ui.edit(query.message, text, kb)


async def send_list(target: Message | CallbackQuery, db: Database, uid: int) -> None:
    rows = await db.buyer_list(uid)
    active = sum(r["session_ended_at"] is None for r in rows)
    plain = f"<b>Мои аккаунты</b>\nДоступ бота сохранён: {active} · Завершён: {len(rows) - active}"
    body = '<h2>' + ui.title("list", "Мои аккаунты") + '</h2>'
    if rows:
        body += ui.table([("В списке", str(len(rows))), ("Доступ бота сохранён", str(active)),
                          ("Сессия бота завершена", str(len(rows) - active))])
        if len(rows) == 50:
            body += '<footer>Показаны последние 50 аккаунтов.</footer>'
    else:
        plain = "<b>Мои аккаунты</b>\nУ вас пока нет аккаунтов."
        body += '<p>У вас пока нет аккаунтов.</p>'
    buttons = [[btn(f"№{r['id']} · {r['country']} · {'сессия завершена' if r['session_ended_at'] else r['phone']}", f"my:v:{r['id']}")] for r in rows]
    if rows:
        buttons.append([btn("Создать tdata / строку", "gen:menu")])
    kb = InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None
    screen = ui.ScreenText(plain, body)
    if isinstance(target, CallbackQuery):
        await ui.edit(target.message, screen, kb)
    else:
        await ui.send(target, screen, kb)


async def show_card(message: Message, db: Database, cipher: Cipher, acc_id: int, uid: int) -> None:
    c = await build_card(db, cipher, acc_id, uid)
    if not c:
        await message.answer("Аккаунт не найден или принадлежит другому пользователю.")
        return
    await ui.send(message, c[0], c[1], protect_content=True)


# ---------------- «Забрать» из inline ----------------
async def claim_cb(query: CallbackQuery, bot: Bot, db: Database, settings: Settings, is_staff: bool) -> None:
    acc_id = int(query.data.removeprefix("claim:"))
    uid = query.from_user.id
    acc = await db.get_account(acc_id)
    if is_staff:
        await query.answer("Это кнопка для покупателя. Админ не может забирать аккаунты.", show_alert=True)
        return
    if not acc:
        await query.answer("Аккаунт не найден.", show_alert=True)
        return
    owner = await db.grant_account(acc_id, uid)
    if owner is not None and owner != uid:
        await query.answer("Этот аккаунт уже забрал другой покупатель.", show_alert=True)
        return
    if owner is None:
        who = f"@{query.from_user.username}" if query.from_user.username else escape(query.from_user.full_name)
        try:
            await bot.send_message(settings.admin_id, f"🔓 Покупатель {who} (<code>{uid}</code>) забрал аккаунт №{acc_id} (<code>{escape(acc.phone)}</code>).", parse_mode="HTML",
                                   reply_markup=InlineKeyboardMarkup(inline_keyboard=[[btn("Открыть карточку", f"pn:v:{acc_id}")]]))
        except Exception:  # noqa: BLE001
            pass
    await query.answer("Аккаунт закреплён за вами. Откройте бота.", show_alert=False)
    done = f"✅ <b>Аккаунт №{acc_id}</b> выдан и закреплён за покупателем.\nУправление — в боте."
    kb = InlineKeyboardMarkup(inline_keyboard=[[ui.button("Открыть в боте", url=f"https://t.me/{settings.bot_username}?start=acc_{acc_id}", style="success", premium=False)]])
    try:
        if query.inline_message_id:
            await bot.edit_message_text(done, inline_message_id=query.inline_message_id, parse_mode="HTML", reply_markup=kb)
        elif query.message:
            await query.message.edit_text(done, parse_mode="HTML", reply_markup=kb)
    except TelegramBadRequest:
        pass


def claim_card(acc) -> tuple[str, InlineKeyboardMarkup]:
    text = (f"<b>📦 Аккаунт №{acc.id}</b>\nСтрана: {escape(acc.country)} {flag(acc.country)}\n\n"
            "Нажмите кнопку — аккаунт закрепится за вами, и им можно будет управлять в боте.")
    return text, InlineKeyboardMarkup(inline_keyboard=[[ui.button("Забрать аккаунт", f"claim:{acc.id}", style="success", premium=False)]])


# ---------------- действия покупателя ----------------
async def my_cb(query: CallbackQuery, state: FSMContext, bot: Bot, db: Database, cipher: Cipher, settings: Settings, is_staff: bool) -> None:
    if not isinstance(query.message, Message) or query.message.chat.type != "private":
        await query.answer("Откройте бота в личных сообщениях.", show_alert=True)
        return
    uid, parts = query.from_user.id, query.data.split(":")
    act = parts[1]
    if act == "l":
        await query.answer()
        await send_list(query, db, uid)
        return
    acc_id = int(parts[2])
    row = await db.buyer_row(acc_id)
    acc = await db.get_account(acc_id)
    if not row or row["user_id"] != uid or not acc:          # чужие аккаунты не раскрываем
        await query.answer("Нет доступа к этому аккаунту.", show_alert=True)
        return
    ended = row["session_ended_at"] is not None
    in_guar = bool(guarantee_left(row["granted_at"]))
    await state.clear()

    if act == "v":
        await query.answer()
        c = await build_card(db, cipher, acc_id, uid)
        await _edit(query, *c)
    elif act == "code":
        if ended:
            await query.answer("Сессия завершена, код получить нельзя.", show_alert=True)
            return
        if is_waiting(acc_id):
            await query.answer("Идёт ожидание кода. Подождите минуту.", show_alert=True)
            return
        if await db.recent_code_requests(acc_id, uid, 60) >= CODE_LIMIT_PER_HOUR:
            await query.answer("Слишком много запросов за час. Попробуйте позже.", show_alert=True)
            return
        await query.answer("Ищу код…")
        c = await build_card(db, cipher, acc_id, uid, "⏳ <b>Жду код от Telegram</b> (до 5 минут). Запросите вход в приложении.")
        await _edit(query, *c)
        ok = False
        try:
            res = await wait_for_login_code(settings.api_id, settings.api_hash, cipher.decrypt(acc.encrypted_session), acc_id, await db.get_last_code_msg(acc_id), 300)
        except SessionDead:
            await record(bot, db, settings, acc, "dead", "not authorized")
            result = "❌ Сессия аккаунта недоступна. Нажмите «Проблема», мы разберёмся."
        except Exception as e:  # noqa: BLE001
            result = f"Не удалось получить код. Попробуйте позже или напишите о проблеме."
        else:
            if res:
                ok = True
                await db.set_last_code_msg(acc_id, res[1])
                result = f"🔑 Код: <code>{res[0]}</code>  <i>{datetime.now(timezone.utc):%H:%M:%S} UTC</i>"
            else:
                result = "⌛ Новый код не пришёл за 5 минут. Запросите вход ещё раз."
        await db.log_code_request(acc_id, uid, ok)
        c = await build_card(db, cipher, acc_id, uid, result)
        await _edit(query, *c)
    elif act == "td":
        arch = await db.get_private_archive(acc_id, settings.admin_id)
        if not arch:
            await query.answer("T-data для этого аккаунта нет.", show_alert=True)
            return
        await query.answer()
        raw = base64.b64decode(cipher.decrypt(arch["encrypted_archive"]))
        await query.message.answer_document(BufferedInputFile(raw, filename=f"tdata_{acc_id}.zip"), caption=f"T-data аккаунта №{acc_id}", protect_content=True)
    elif act == "end":
        if ended:
            await query.answer("Сессия уже завершена.", show_alert=True)
            return
        await query.answer()
        await _edit(query, f"🏁 <b>Завершить сессию аккаунта №{acc_id}?</b>\n\nУбедитесь, что вы вошли в аккаунт на своём устройстве и сменили пароль. "
                           "После этого мы отключаемся от аккаунта: новый код получить нельзя, гарантия заканчивается. <b>Это необратимо.</b>",
                    InlineKeyboardMarkup(inline_keyboard=[[btn("Да, завершить", f"my:endc:{acc_id}", style="danger"), btn("Отмена", f"my:v:{acc_id}")]]))
    elif act == "endc":
        if ended:
            await query.answer("Сессия уже завершена.", show_alert=True)
            return
        await query.answer("Завершаю…")
        res = await logout_session(settings.api_id, settings.api_hash, cipher.decrypt(acc.encrypted_session), acc_id)
        if res in ("busy", "error"):
            await query.message.answer("Не удалось завершить сессию. Попробуйте через минуту.")
            c = await build_card(db, cipher, acc_id, uid)
            await _edit(query, *c)
            return
        await db.mark_session_ended(acc_id)
        try:
            await bot.send_message(uid, handoff_text(acc_id, explicit=res == "ended"), parse_mode="HTML")
            await db.mark_handoff_notified(acc_id)
        except Exception:
            pass  # Повторная доставка сохранена в БД; монитор попробует снова.
        try:
            await bot.send_message(settings.admin_id, f"🔒 Покупатель <code>{uid}</code> завершил сессию аккаунта №{acc_id}.", parse_mode="HTML")
        except Exception:  # noqa: BLE001
            pass
        c = await build_card(db, cipher, acc_id, uid, handoff_text(acc_id, explicit=res == "ended"))
        await _edit(query, *c)
    elif act in ("ret", "retc"):
        await query.answer("Возврат аккаунтов отключён.", show_alert=True)
    elif act == "pr":
        await query.answer()
        await state.set_state(BuyerFSM.problem)
        await state.update_data(acc_id=acc_id)
        await query.message.answer(f"Опишите проблему с аккаунтом №{acc_id} одним сообщением. Отмена: /my")


async def problem_msg(message: Message, state: FSMContext, bot: Bot, db: Database, settings: Settings) -> None:
    acc_id = (await state.get_data()).get("acc_id")
    uid = message.from_user.id
    await state.clear()
    row = await db.buyer_row(acc_id) if isinstance(acc_id, int) else None
    text = (message.text or "").strip()[:1500]
    if not row or row["user_id"] != uid or not text:
        await message.answer("Не получилось отправить. Откройте аккаунт: /my")
        return
    await bot.send_message(settings.admin_id, f"⚠️ Проблема с аккаунтом №{acc_id} от <code>{uid}</code>:\n\n{escape(text)}", parse_mode="HTML",
                           reply_markup=InlineKeyboardMarkup(inline_keyboard=[[btn("Ответить", f"rp:{uid}"), btn("Открыть карточку", f"pn:v:{acc_id}")]]))
    await message.answer("Отправлено продавцу. Ответ придёт сюда.")


# ---------------- админ: заявки и ответы ----------------
async def request_cb(query: CallbackQuery, bot: Bot, db: Database, settings: Settings) -> None:
    if query.from_user.id != settings.admin_id:
        await query.answer("Только для администратора.", show_alert=True)
        return
    await query.answer("Возврат аккаунтов отключён.", show_alert=True)


async def reply_cb(query: CallbackQuery, state: FSMContext, settings: Settings) -> None:
    if query.from_user.id != settings.admin_id:
        await query.answer("Только для администратора.", show_alert=True)
        return
    await query.answer()
    await state.set_state(AdminReplyFSM.text)
    await state.update_data(to=int(query.data.removeprefix("rp:")))
    await query.message.answer("Напишите ответ покупателю одним сообщением. Отмена: /panel")


async def reply_msg(message: Message, state: FSMContext, bot: Bot, settings: Settings) -> None:
    if message.from_user.id != settings.admin_id:
        return
    to = (await state.get_data()).get("to")
    await state.clear()
    try:
        await bot.send_message(to, f"💬 Ответ продавца:\n\n{escape((message.text or '')[:1500])}", parse_mode="HTML")
        await message.answer("Отправлено.")
    except Exception:  # noqa: BLE001
        await message.answer("Не удалось отправить: покупатель не запускал бота.")


async def cmd_my(message: Message, state: FSMContext, db: Database) -> None:
    await state.clear()
    await send_list(message, db, message.from_user.id)


def register_buyer(router: Router) -> None:
    router.callback_query.register(claim_cb, F.data.regexp(r"^claim:[1-9][0-9]{0,17}$"))
    router.callback_query.register(my_cb, F.data.regexp(r"^my:(l|(v|code|td|end|endc|ret|retc|pr):[1-9][0-9]{0,17})$"))
    router.callback_query.register(request_cb, F.data.regexp(r"^rq:(ok|no):[1-9][0-9]{0,17}$"))
    router.callback_query.register(reply_cb, F.data.regexp(r"^rp:[1-9][0-9]{0,17}$"))
    router.message.register(problem_msg, BuyerFSM.problem)
    router.message.register(reply_msg, AdminReplyFSM.text)
    router.message.register(cmd_my, Command("my"))
