"""Панель управления аккаунтами в боте. Только ADMIN_ID. Вход: /panel или кнопка в /admin."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message

from app import ui
from app.config import Settings
from app.crypto import Cipher
from app.db import Database
from app.monitor import check_account, record, run_cycle
from app.sales import give_account
from app.telethon_mgr import SessionDead, is_waiting, wait_for_login_code

PAGE = 8
FILTERS = [("all", "Все"), ("ok", "🟢 Живые"), ("dead", "🔴 Слетели"), ("free", "Свободные"), ("sold", "Проданные")]
ICON = {"ok": "🟢", "dead": "🔴", "unknown": "⚪"}


class PanelFSM(StatesGroup):
    give = State()
    search = State()


def ago(dt: datetime | None) -> str:
    if not dt:
        return "никогда"
    sec = int((datetime.now(timezone.utc) - dt).total_seconds())
    if sec < 90:
        return "только что"
    if sec < 3600:
        return f"{sec // 60} мин. назад"
    if sec < 86400:
        return f"{sec // 3600} ч. назад"
    return f"{sec // 86400} дн. назад"


def row_label(r: dict) -> str:
    return f"{ICON.get(r['health'], '⚪')} №{r['id']} · {r['phone']} · {r['country']}{' · 👤' if r['buyer'] else ''}"[:64]


def list_kb(rows: list[dict], flt: str, offset: int) -> Kb:
    kb = [[Btn(text=("• " if k == flt else "") + t, callback_data=f"pn:l:{k}:0") for k, t in FILTERS[:3]],
          [Btn(text=("• " if k == flt else "") + t, callback_data=f"pn:l:{k}:0") for k, t in FILTERS[3:]]]
    kb += [[Btn(text=row_label(r), callback_data=f"pn:v:{r['id']}")] for r in rows[:PAGE]]
    nav = []
    if offset > 0:
        nav.append(Btn(text="← Назад", callback_data=f"pn:l:{flt}:{max(0, offset - PAGE)}"))
    if len(rows) > PAGE:
        nav.append(Btn(text="Далее →", callback_data=f"pn:l:{flt}:{offset + PAGE}"))
    if nav:
        kb.append(nav)
    kb.append([Btn(text="🔍 Поиск", callback_data="pn:s"), Btn(text="➕ Добавить", callback_data="pn:add"), Btn(text="🔄 Проверить все", callback_data="pn:all")])
    return Kb(inline_keyboard=kb)


def card_kb(acc_id: int, health: str, buyer: int | None, has_archive: bool) -> Kb:
    return Kb(inline_keyboard=[
        [Btn(text="🔑 Код", callback_data=f"pn:code:{acc_id}"), Btn(text="🔐 2FA", callback_data=f"pn:2fa:{acc_id}")],
        [Btn(text="📦 T-data" if has_archive else "📎 Загрузить T-data", callback_data=f"archive:get:{acc_id}" if has_archive else f"archive:upload:{acc_id}"),
         Btn(text="🧾 Сессия", callback_data=f"pn:ses:{acc_id}")],
        [Btn(text="🔄 Проверить", callback_data=f"pn:chk:{acc_id}"),
         Btn(text="↩️ Забрать у покупателя", callback_data=f"pn:rev:{acc_id}") if buyer else Btn(text="👤 Выдать", callback_data=f"pn:give:{acc_id}")],
        [Btn(text="✏️ Изменить", callback_data=f"account:view:{acc_id}"), Btn(text="🗑 Удалить", callback_data=f"pn:del:{acc_id}")],
        [Btn(text="← К списку", callback_data="pn:l:all:0")],
    ])


async def card(db: Database, cipher: Cipher, settings: Settings, acc_id: int) -> tuple[str, Kb] | None:
    acc = await db.get_account(acc_id)
    if not acc:
        return None
    h = await db.get_health(acc_id) or {}
    buyer = await db.get_buyer(acc_id)
    meta = await db.get_account_metadata(acc_id, settings.admin_id) or {}
    st = h.get("status", "unknown")
    label = {"ok": "доступна", "dead": "недоступна", "unknown": "не проверялась"}.get(st, "неизвестно")
    lines = [f"<b>{ICON[st]} Аккаунт №{acc.id}</b>", "━━━━━━━━━━━━━━━━━━━",
             f"number : <code>{escape(acc.phone)}</code>", f"id : <code>{acc.telegram_id}</code>", f"страна : {escape(acc.country)}",
             f"статус : <b>{label}</b>, проверен {ago(h.get('checked_at'))}"]
    if st == "dead" and h.get("detail"):
        lines.append(f"причина : <code>{escape(h['detail'])}</code>")
    if h.get("fails"):
        lines.append(f"⚠️ проверок без связи подряд: {h['fails']} ({escape(h.get('detail') or '')})")
    brow = await db.buyer_row(acc_id)
    lines.append((f"покупатель : <code>{buyer}</code>" + (" · 🔒 сессия завершена" if brow and brow["session_ended_at"] else "")) if buyer else "покупатель : — (свободен)")
    lines.append(f"добавлен : {acc.created_at:%d.%m.%Y}")
    lines.append(f"T-data : {'загружена' if meta.get('has_private_archive') else 'нет'}")
    plain = "\n".join(lines)
    body = ('<h2>' + ui.title("account", f"Аккаунт №{acc.id}") + '</h2>'
            + ui.table([("Номер", f"<code>{escape(acc.phone)}</code>"),
                        ("Telegram ID", f"<code>{acc.telegram_id}</code>"),
                        ("Страна", escape(acc.country)), ("Статус сессии", escape(label)),
                        ("Проверен", escape(ago(h.get("checked_at")))),
                        ("Покупатель", f"<code>{buyer}</code>" if buyer else "не назначен"),
                        ("tdata", "загружена" if meta.get("has_private_archive") else "нет")]))
    if brow and brow["session_ended_at"]:
        body += '<p>Сессия бота завершена. Мониторинг отключён.</p>'
    if h.get("detail"):
        body += '<details><summary>Результат проверки</summary><p><code>' + escape(h["detail"]) + '</code></p></details>'
    return ui.ScreenText(plain, body), card_kb(acc_id, st, buyer, bool(meta.get("has_private_archive")))


async def edit(query: CallbackQuery, text: str, kb: Kb) -> None:
    await ui.edit(query.message, text, kb)


async def show_list(target: Message | CallbackQuery, db: Database, flt: str, offset: int = 0) -> None:
    st = await db.panel_stats()
    rows = await db.panel_list(flt, "", offset, PAGE + 1)
    title = dict(FILTERS)[flt]
    text = (f"<b>🗂 Аккаунты</b>  ·  {title}\n🟢 {st['ok']}   🔴 {st['dead']}   ⚪ {st['total'] - st['ok'] - st['dead']}   |   👤 продано {st['sold']} из {st['total']}"
            + ("" if rows else "\n\nПусто."))
    body = ('<h2>' + ui.title("list", "Аккаунты") + '</h2><p>' + escape(title) + '</p>'
            + ui.table([("Всего", str(st["total"])), ("Сессия доступна", str(st["ok"])),
                        ("Сессия недоступна", str(st["dead"])), ("Выдано", str(st["sold"]))]))
    if not rows:
        body += '<p>По этому фильтру аккаунтов нет.</p>'
    text = ui.ScreenText(text, body)
    kb = list_kb(rows, flt, offset)
    if isinstance(target, CallbackQuery):
        await edit(target, text, kb)
    else:
        await ui.send(target, text, kb)


def _admin_ok(user_id: int, settings: Settings) -> bool:
    return user_id == settings.admin_id


async def cmd_panel(message: Message, state: FSMContext, db: Database, settings: Settings) -> None:
    if message.chat.type != "private" or not _admin_ok(message.from_user.id, settings):
        return
    await state.clear()
    await show_list(message, db, "all")


async def panel_cb(query: CallbackQuery, state: FSMContext, bot: Bot, db: Database, cipher: Cipher, settings: Settings) -> None:
    if not _admin_ok(query.from_user.id, settings) or not isinstance(query.message, Message) or query.message.chat.type != "private":
        await query.answer("Только для администратора.", show_alert=True)
        return
    parts = query.data.split(":")
    act = parts[1]
    await state.clear()

    if act == "l":
        await query.answer()
        flt = parts[2] if parts[2] in dict(FILTERS) else "all"
        await show_list(query, db, flt, max(0, int(parts[3])))
        return
    if act == "s":
        await query.answer()
        await state.set_state(PanelFSM.search)
        await query.message.answer("Что искать? Номер, страна, Telegram ID или №аккаунта. Отмена: /panel")
        return
    if act == "all":
        asyncio.create_task(_check_all(bot, db, cipher, settings, query.message))
        await query.answer("Проверка запущена")
        return

    acc_id = int(parts[2])
    acc = await db.get_account(acc_id)
    if not acc:
        await query.answer("Аккаунт не найден (возможно, удалён).", show_alert=True)
        return

    if act == "v":
        await query.answer()
        c = await card(db, cipher, settings, acc_id)
        await edit(query, *c)
    elif act == "chk":
        await query.answer("Проверяю…")
        status, detail = await check_account(bot, db, cipher, settings, acc, notify=False)
        if status == "busy":
            await query.message.answer("Сейчас бот ожидает код. Проверьте сессию позже.")
        elif status == "ended":
            await query.message.answer("Сессия бота завершена. Проверка отключена.")
        c = await card(db, cipher, settings, acc_id)
        await edit(query, *c)
    elif act == "2fa":
        hint = cipher.decrypt(acc.twofa_hint_enc) if acc.twofa_hint_enc else ""
        await query.answer()
        await query.message.answer(f"🔐 2FA аккаунта №{acc.id} (<code>{escape(acc.phone)}</code>):\n<code>{escape(hint)}</code>" if hint
                                   else f"У аккаунта №{acc.id} заметка 2FA не заполнена (✏️ Изменить → Заметка 2FA).", parse_mode="HTML", protect_content=True)
    elif act == "ses":
        await query.answer()
        await query.message.answer(f"🧾 Session string №{acc.id}:\n<code>{escape(cipher.decrypt(acc.encrypted_session))}</code>\n\n"
                                   "⚠️ Полный доступ к аккаунту. Никому не пересылайте.", parse_mode="HTML", protect_content=True)
    elif act == "code":
        if is_waiting(acc.id):
            await query.answer("Аккаунт сейчас занят (ожидание кода или проверка).", show_alert=True)
            return
        await query.answer("Ищу код…")
        msg = await query.message.answer(f"⏳ Жду код для №{acc.id} (до 5 минут). Запросите вход в приложении.")
        try:
            res = await wait_for_login_code(settings.api_id, settings.api_hash, cipher.decrypt(acc.encrypted_session),
                                            acc.id, await db.get_last_code_msg(acc.id), 300)
        except SessionDead:
            await record(bot, db, settings, acc, "dead", "not authorized")
            await msg.edit_text(f"❌ №{acc.id}: сессия слетела.")
            return
        except Exception as e:  # noqa: BLE001
            await msg.edit_text(f"❌ №{acc.id}: ошибка {escape(type(e).__name__)}")
            return
        await db.log_code_request(acc.id, query.from_user.id, bool(res))
        if res:
            await db.set_last_code_msg(acc.id, res[1])
            await msg.edit_text(f"🔑 Код для №{acc.id}: <code>{res[0]}</code>", parse_mode="HTML")
        else:
            await msg.edit_text(f"⌛ №{acc.id}: новый код не пришёл за 5 минут.")
    elif act == "give":
        await query.answer()
        await state.set_state(PanelFSM.give)
        await state.update_data(acc_id=acc_id)
        await query.message.answer(f"Пришли Telegram ID покупателя для аккаунта №{acc_id}. Он может узнать его командой /id у бота. Отмена: /panel")
    elif act == "rev":
        owner = await db.revoke_account(acc_id)
        await query.answer(f"Забрано у {owner}" if owner else "Аккаунт и так свободен", show_alert=True)
        await edit(query, *(await card(db, cipher, settings, acc_id)))
    elif act == "del":
        await query.answer()
        await edit(query, f"🗑 Удалить аккаунт №{acc.id} (<code>{escape(acc.phone)}</code>) вместе с сессией и данными?\n<b>Это необратимо.</b>",
                   Kb(inline_keyboard=[[ui.button("Удалить аккаунт", f"pn:delc:{acc_id}", style="danger"), Btn(text="Отмена", callback_data=f"pn:v:{acc_id}")]]))
    elif act == "delc":
        ok = await db.delete_account(acc_id)
        await query.answer("Удалён" if ok else "Не найден", show_alert=True)
        await show_list(query, db, "all")


async def _check_all(bot: Bot, db: Database, cipher: Cipher, settings: Settings, where: Message) -> None:
    stats = await run_cycle(bot, db, cipher, settings)
    if stats is None:
        await where.answer("Проверка уже идёт, дождитесь окончания.")
        return
    await where.answer(f"Проверка завершена: 🟢 {stats['ok']}  🔴 {stats['dead']}  ⚠️ без связи {stats['error']}  ⏭ занято {stats['busy']}",
                       reply_markup=Kb(inline_keyboard=[[Btn(text="🗂 К списку", callback_data="pn:l:all:0")]]))


async def give_input(message: Message, state: FSMContext, bot: Bot, db: Database, settings: Settings) -> None:
    if not _admin_ok(message.from_user.id, settings):
        return
    raw = (message.text or "").strip()
    if not raw.isascii() or not raw.isdecimal() or not 0 < int(raw) < 2**52:
        await message.answer("Нужен числовой Telegram ID. Отмена: /panel")
        return
    acc_id = (await state.get_data()).get("acc_id")
    await state.clear()
    acc = await db.get_account(acc_id) if isinstance(acc_id, int) else None
    if not acc:
        await message.answer("Аккаунт не найден.")
        return
    await message.answer(await give_account(bot, db, acc, int(raw)), parse_mode="HTML",
                         reply_markup=Kb(inline_keyboard=[[Btn(text="Открыть карточку", callback_data=f"pn:v:{acc.id}")]]))


async def search_input(message: Message, state: FSMContext, db: Database, settings: Settings) -> None:
    if not _admin_ok(message.from_user.id, settings):
        return
    q = (message.text or "").strip()[:40]
    await state.clear()
    rows = await db.panel_list("all", q, 0, PAGE)
    kb = [[Btn(text=row_label(r), callback_data=f"pn:v:{r['id']}")] for r in rows] + [[Btn(text="← К списку", callback_data="pn:l:all:0")]]
    await message.answer(f"Найдено: {len(rows)}" if rows else "Ничего не найдено.", reply_markup=Kb(inline_keyboard=kb))


def register_panel(router: Router) -> None:
    router.message.register(cmd_panel, Command("panel"))
    router.callback_query.register(panel_cb, F.data.regexp(r"^pn:(?!add$)[a-z0-9]+(:[a-z]+)?(:[0-9]+)?$"))
    router.message.register(give_input, PanelFSM.give)
    router.message.register(search_input, PanelFSM.search)
