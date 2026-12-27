import sys, types
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as M

for name in ("telethon", "telethon.errors", "telethon.sessions", "aiogram"):   # тест чистой логики, без сетевых библиотек
    if name not in sys.modules:
        try:
            __import__(name)
        except ImportError:
            sys.modules[name] = types.ModuleType(name)
sys.modules["aiogram"].Bot = object
sys.modules["telethon"].TelegramClient = object
sys.modules["telethon"].events = types.SimpleNamespace()
sys.modules["telethon.errors"].SessionPasswordNeededError = Exception
sys.modules["telethon.sessions"].StringSession = object

from app.telethon_mgr import parse_login_code, pick_fresh_code  # noqa: E402

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
msg = lambda i, text, age=1: M(id=i, message=text, date=NOW - timedelta(minutes=age))  # noqa: E731


def test_parse():
    assert parse_login_code("Login code: 12345. Do not give this code to anyone") == "12345"
    assert parse_login_code("Код для входа: 54321. Никому не сообщайте") == "54321"
    assert parse_login_code("New login. Dear X, we detected a login from device Chrome on 27 Dec 2026 12345678") is None
    assert parse_login_code("Вход с нового устройства 2026-12-27, IP 1234567") is None
    assert parse_login_code(None) is None


def test_picks_newest_and_skips_given():
    hist = [msg(30, "Login code: 33333."), msg(20, "Login code: 22222.", 2), msg(10, "Login code: 11111.", 4)]
    assert pick_fresh_code(hist, 0, NOW) == ("33333", 30)
    assert pick_fresh_code(hist, 30, NOW) is None           # уже выдан → ждём новый
    assert pick_fresh_code(hist, 20, NOW) == ("33333", 30)


def test_stale_and_noise_ignored():
    hist = [msg(40, "Новый вход с устройства, 2026"), msg(39, "Login code: 99999.", age=30)]
    assert pick_fresh_code(hist, 0, NOW) is None             # старше 10 минут / не код
