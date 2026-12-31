"""Логика оповещений монитора: уведомляем только при переходе состояния. Работает и без установленных aiogram/telethon."""
import asyncio
import sys
import types
from types import SimpleNamespace as NS


def _stub(name, **attrs):
    try:
        __import__(name)
    except ImportError:
        m = types.ModuleType(name)
        m.__dict__.update(attrs)
        sys.modules[name] = m
        parent, _, child = name.rpartition(".")
        if parent in sys.modules:
            setattr(sys.modules[parent], child, m)


_stub("asyncpg")
_stub("aiogram", Bot=object)
_stub("aiogram.types", InlineKeyboardButton=lambda **k: k, InlineKeyboardMarkup=lambda **k: k)
_stub("telethon", TelegramClient=object, events=NS())
_stub("telethon.errors", SessionPasswordNeededError=Exception)
_stub("telethon.sessions", StringSession=object)

from app import monitor  # noqa: E402
from app.telethon_mgr import classify_exception  # noqa: E402


class FakeDB:
    def __init__(self):
        self.health = {}
        self.ended = set()

    async def get_health(self, i):
        return self.health.get(i)

    async def set_health(self, i, status, detail, fails):
        self.health[i] = {"status": status, "detail": detail, "fails": fails}

    async def mark_session_ended(self, i):
        fresh = i not in self.ended
        self.ended.add(i)
        return fresh

    async def mark_handoff_notified(self, i):
        pass

    async def get_buyer(self, i):
        return 777


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append(text)


ACC = NS(id=1, phone="+380", country="UA")
SET = NS(admin_id=1)


def run(db, bot, status, detail=None):
    asyncio.run(monitor.record(bot, db, SET, ACC, status, detail))


def test_dead_alert_only_once_and_recovery():
    db, bot = FakeDB(), FakeBot()
    run(db, bot, "ok")
    assert bot.sent == []
    run(db, bot, "dead", "AuthKeyUnregisteredError")
    assert len(bot.sent) == 2 and "слетела" in bot.sent[1] and "777" in bot.sent[1]
    run(db, bot, "dead", "AuthKeyUnregisteredError")
    assert len(bot.sent) == 2                       # повторно не спамим
    run(db, bot, "ok")
    assert len(bot.sent) == 3 and "снова жив" in bot.sent[2]


def test_network_errors_never_mark_dead():
    db, bot = FakeDB(), FakeBot()
    run(db, bot, "ok")
    for _ in range(3):
        run(db, bot, "error", "timeout")
    assert db.health[1]["status"] == "ok" and bot.sent == []
    run(db, bot, "error", "timeout")                 # 4-я подряд → одно предупреждение, статус по-прежнему ok
    assert len(bot.sent) == 1 and "Не удаётся проверить" in bot.sent[0] and db.health[1]["status"] == "ok"
    run(db, bot, "error", "timeout")
    assert len(bot.sent) == 1
    run(db, bot, "ok")
    assert db.health[1]["fails"] == 0


def test_classify():
    class AuthKeyUnregisteredError(Exception): ...
    class FloodWaitError(Exception): ...
    assert classify_exception(AuthKeyUnregisteredError()) == ("dead", "AuthKeyUnregisteredError")
    assert classify_exception(FloodWaitError()) == ("error", "FloodWaitError")
    assert classify_exception(ConnectionError()) == ("error", "ConnectionError")


def test_ban_does_not_finish_handoff():
    db, bot = FakeDB(), FakeBot()
    run(db, bot, "dead", "UserDeactivatedBanError")
    assert not db.ended
    assert len(bot.sent) == 1


def test_network_does_not_finish_handoff():
    db, bot = FakeDB(), FakeBot()
    run(db, bot, "error", "timeout")
    assert not db.ended
