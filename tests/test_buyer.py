"""Чистая логика кабинета покупателя: гарантия, флаги, текст карточки, кнопки. Не требует aiogram/telethon."""
import sys
import types
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS


def _stub(name):
    try:
        __import__(name)
    except ImportError:
        m = types.ModuleType(name)
        m.__getattr__ = lambda attr: type(attr, (), {"__init__": lambda self, *a, **k: self.__dict__.update(k)}) if not attr.startswith("__") else (_ for _ in ()).throw(AttributeError(attr))
        sys.modules[name] = m


for n in ("asyncpg", "aiogram", "aiogram.exceptions", "aiogram.filters", "aiogram.fsm", "aiogram.fsm.context", "aiogram.fsm.state", "aiogram.types",
          "telethon", "telethon.errors", "telethon.sessions", "cryptography", "cryptography.fernet"):
    _stub(n)

from app import buyer  # noqa: E402

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
ACC = NS(id=7, phone="+4915238992322", country="DE", telegram_id=5873593866)


def kb_texts(kb):
    return [b.text for row in kb.inline_keyboard for b in row]


def test_flag():
    assert buyer.flag("DE") == "🇩🇪" and buyer.flag("ua") == "🇺🇦"
    assert buyer.flag("UA/DE") == "" and buyer.flag("Германия") == "" and buyer.flag("") == ""


def test_guarantee():
    assert buyer.guarantee_left(NOW - timedelta(hours=1), NOW) == buyer.GUARANTEE - timedelta(hours=1)
    assert buyer.guarantee_left(NOW - timedelta(days=1), NOW) == timedelta(0)
    assert buyer.fmt_left(timedelta(minutes=135)) == "2 ч 15 мин" and buyer.fmt_left(timedelta(minutes=9)) == "9 мин"


def test_card_text_hides_2fa_and_escapes():
    t = buyer.card_text(NS(**{**ACC.__dict__, "country": "<b>x"}), "p<w>", NOW - timedelta(minutes=30), False, NOW)
    assert "<tg-spoiler>p&lt;w&gt;</tg-spoiler>" in t and "&lt;b&gt;x" in t and "осталось" in t
    ended = buyer.card_text(ACC, "", NOW - timedelta(days=2), True, NOW, extra="ok")
    assert "Сессия завершена" in ended and "не указана" in ended and ended.endswith("ok")


def test_buttons_by_state():
    active = kb_texts(buyer.card_kb(7, ended=False, in_guarantee=True, has_tdata=True))
    assert "Получить код входа" in active and "↩️ Вернуть" not in active and "Получить tdata" in active
    late = kb_texts(buyer.card_kb(7, ended=False, in_guarantee=False, has_tdata=False))
    assert "↩️ Вернуть" not in late and "Получить tdata" not in late
    closed = kb_texts(buyer.card_kb(7, ended=True, in_guarantee=True, has_tdata=False))
    assert "Получить код входа" not in closed and "Завершить сессию бота" not in closed and "Проблема" in closed


def test_claim_card_has_no_secrets():
    text, kb = buyer.claim_card(ACC)
    assert "+4915" not in text and str(ACC.telegram_id) not in text and kb.inline_keyboard[0][0].callback_data == "claim:7"
