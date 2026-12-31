"""Фоновое наблюдение за сессиями аккаунтов + оповещение админа, когда сессия слетела."""
from __future__ import annotations

import asyncio
import logging
import os
from html import escape

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.config import Settings
from app.db import AccountRecord, Database
from app.telethon_mgr import check_session
from app.handoff import handoff_text

log = logging.getLogger("monitor")
NET_FAILS_ALERT = 4          # столько проверок подряд без связи → одно предупреждение (не «слетел»)
_cycle_lock = asyncio.Lock()


def _open_kb(account_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Открыть карточку", callback_data=f"pn:v:{account_id}")]])


async def _alert(bot: Bot, db: Database, settings: Settings, acc: AccountRecord, text: str) -> None:
    buyer = await db.get_buyer(acc.id)
    tail = f"\nПокупатель: <code>{buyer}</code>" if buyer else "\nПокупателя нет (аккаунт свободен)."
    try:
        await bot.send_message(settings.admin_id, f"{text}\n№{acc.id} · <code>{escape(acc.phone)}</code> · {escape(acc.country)}{tail}",
                               parse_mode="HTML", reply_markup=_open_kb(acc.id))
    except Exception:  # noqa: BLE001
        log.exception("не удалось отправить оповещение")


async def record(bot: Bot, db: Database, settings: Settings, acc: AccountRecord, status: str, detail: str | None, notify: bool = True) -> None:
    """Сохраняет результат проверки и шлёт оповещение только при ПЕРЕХОДЕ состояния."""
    prev = await db.get_health(acc.id)
    prev_status = prev["status"] if prev else None
    if status == "ok":
        await db.set_health(acc.id, "ok", None, 0)
        if notify and prev_status == "dead":
            await _alert(bot, db, settings, acc, "🟢 <b>Аккаунт снова жив</b>")
    elif status == "dead":
        await db.set_health(acc.id, "dead", detail, 0)
        # Бан аккаунта, дублирование ключа и сеть не подтверждают передачу.
        if detail in {"not authorized", "SessionRevokedError", "AuthKeyUnregisteredError", "SessionExpiredError"}:
            buyer = await db.get_buyer(acc.id)
            if buyer and await db.mark_session_ended(acc.id):
                try:
                    await bot.send_message(buyer, handoff_text(acc.id), parse_mode="HTML")
                    await db.mark_handoff_notified(acc.id)
                except Exception:
                    log.exception("не удалось уведомить владельца аккаунта %s", acc.id)
        if notify and prev_status != "dead":
            await _alert(bot, db, settings, acc, f"🔴 <b>Сессия слетела</b>: <code>{escape(detail or '')}</code>")
    else:   # временная ошибка: статус не меняем, пока нет подтверждения
        fails = (prev["fails"] if prev else 0) + 1
        await db.set_health(acc.id, prev_status or "unknown", detail, fails)
        if notify and fails == NET_FAILS_ALERT:
            await _alert(bot, db, settings, acc, f"⚠️ <b>Не удаётся проверить аккаунт</b> {fails} раза подряд: <code>{escape(detail or '')}</code>")


async def check_account(bot: Bot, db: Database, cipher, settings: Settings, acc: AccountRecord, notify: bool = True) -> tuple[str, str | None]:
    if acc.id in await db.ended_account_ids():
        return "ended", None
    status, detail = await check_session(settings.api_id, settings.api_hash, cipher.decrypt(acc.encrypted_session), acc.id)
    if status != "busy":
        await record(bot, db, settings, acc, status, detail, notify)
    return status, detail


async def run_cycle(bot: Bot, db: Database, cipher, settings: Settings) -> dict[str, int] | None:
    """Проверяет все аккаунты по одному. None — цикл уже идёт."""
    if _cycle_lock.locked():
        return None
    async with _cycle_lock:
        for notification in await db.pending_handoff_notifications():
            try:
                await bot.send_message(notification["user_id"], handoff_text(notification["account_id"]), parse_mode="HTML")
                await db.mark_handoff_notified(notification["account_id"])
            except Exception:
                log.exception("не удалось доставить уведомление %s", notification["account_id"])
        stats = {"ok": 0, "dead": 0, "error": 0, "busy": 0, "ended": 0}
        ended = await db.ended_account_ids()
        for acc in await db.all_accounts():
            if acc.id in ended:                    # покупатель завершил сессию: бот к аккаунту больше не подключается
                continue
            try:
                status, _ = await check_account(bot, db, cipher, settings, acc)
                stats[status] += 1
            except Exception:  # noqa: BLE001
                log.exception("проверка аккаунта %s", acc.id)
                stats["error"] += 1
            await asyncio.sleep(2)           # не долбим Telegram
        return stats


async def monitor_loop(bot: Bot, db: Database, cipher, settings: Settings) -> None:
    interval = max(1, int(os.environ.get("HEALTH_INTERVAL_MIN", "1"))) * 60
    await asyncio.sleep(60)
    while True:
        try:
            await run_cycle(bot, db, cipher, settings)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("цикл мониторинга")
        await asyncio.sleep(interval)
