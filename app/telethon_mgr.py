import asyncio
import re
from datetime import datetime, timedelta, timezone
from aiogram import Bot
from telethon import TelegramClient, events
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

SERVICE_CHAT_ID = 777000
CODE_MAX_AGE = timedelta(minutes=10)
# Строго: цифры берём только сразу после слов «Login code» / «Код для входа».
# Раньше был запасной вариант «любое число рядом со словом вход/code», из-за него
# в ответ попадали даты, номера устройств и т.п., а при неудаче боту отдавался весь текст сообщения.
_CODE_RE = re.compile(r"(?i)(?:login code|код для входа|код подтверждения|код|code)\s*[:\-–—]?\s*(\d{5,6})(?!\d)")


def parse_login_code(text: str | None) -> str | None:
    m = _CODE_RE.search(text or "")
    return m.group(1) if m else None


def pick_fresh_code(messages, last_id: int, now: datetime, max_age: timedelta = CODE_MAX_AGE) -> tuple[str, int] | None:
    """Самый новый код, который ещё не выдавали (id > last_id) и который не старше max_age.
    messages — объекты с .id, .date, .message (новые первыми, как отдаёт Telethon)."""
    best: tuple[str, int] | None = None
    for m in messages:
        if m.id <= last_id or not m.date or now - m.date > max_age:
            continue
        code = parse_login_code(getattr(m, "message", None))
        if code and (best is None or m.id > best[1]):
            best = (code, m.id)
    return best


class LoginSession:
    def __init__(self, api_id: int, api_hash: str, phone: str) -> None:
        self.phone = phone
        self.client = TelegramClient(StringSession(), api_id, api_hash)
        self.phone_code_hash: str = ""

    async def start_code(self) -> None:
        await self.client.connect()
        sent = await self.client.send_code_request(self.phone)
        self.phone_code_hash = sent.phone_code_hash

    async def submit_code(self, code: str) -> tuple[bool, str | None]:
        try:
            await self.client.sign_in(phone=self.phone, code=code, phone_code_hash=self.phone_code_hash)
        except SessionPasswordNeededError:
            return False, "NEED_2FA"
        me = await self.client.get_me()
        session_str = self.client.session.save()
        await self.client.disconnect()
        return True, f"{me.id}:{session_str}"

    async def submit_2fa(self, password: str) -> tuple[int, str]:
        await self.client.sign_in(password=password)
        me = await self.client.get_me()
        session_str = self.client.session.save()
        await self.client.disconnect()
        return int(me.id), session_str



_locks: dict[int, asyncio.Lock] = {}


class SessionDead(Exception):
    pass


def is_waiting(account_id: int) -> bool:
    lock = _locks.get(account_id)
    return bool(lock and lock.locked())


async def wait_for_login_code(
    api_id: int,
    api_hash: str,
    session_string: str,
    account_id: int,
    last_id: int = 0,
    timeout_sec: int = 300,
) -> tuple[str, int] | None:
    """Одно подключение на аккаунт: сначала история 777000, потом ожидание нового сообщения.
    last_id — id последнего уже выданного сообщения (хранится в БД, переживает перезапуск).
    Возвращает (код, id сообщения) или None по таймауту. Второй параллельный вызов для того же аккаунта
    не допускается (два клиента на одной сессии = AuthKeyDuplicated)."""
    lock = _locks.setdefault(account_id, asyncio.Lock())
    async with lock:
        client = TelegramClient(StringSession(session_string), api_id, api_hash)
        try:
            await asyncio.wait_for(client.connect(), timeout=30)
            if not await client.is_user_authorized():
                raise SessionDead("сессия аккаунта не авторизована")
            hist = await client.get_messages(SERVICE_CHAT_ID, limit=15)
            found = pick_fresh_code(hist, last_id, datetime.now(timezone.utc))
            if found:
                return found

            fut: asyncio.Future[tuple[str, int]] = asyncio.get_running_loop().create_future()

            @client.on(events.NewMessage(from_users=SERVICE_CHAT_ID))
            async def _on_msg(event: events.NewMessage.Event) -> None:
                code = parse_login_code(event.raw_text)
                if code and event.message.id > last_id and not fut.done():
                    fut.set_result((code, event.message.id))   # прочие сообщения 777000 пропускаем

            try:
                return await asyncio.wait_for(fut, timeout=timeout_sec)
            except asyncio.TimeoutError:
                return None
        finally:
            await client.disconnect()


async def listen_777000_once(bot: Bot, db, api_id: int, api_hash: str, session_string: str, phone: str,
                             target_user_id: int, account_id: int, timeout_sec: int = 300) -> None:
    """Режим deep-link (/start watch_N): то же самое, но ответ уходит в личку."""
    try:
        res = await wait_for_login_code(api_id, api_hash, session_string, account_id,
                                        await db.get_last_code_msg(account_id), timeout_sec)
    except SessionDead:
        await bot.send_message(target_user_id, f"Сессия аккаунта {phone} не авторизована (слетела).")
        return
    except Exception as e:  # noqa: BLE001
        await bot.send_message(target_user_id, f"Не удалось получить код для {phone}: {type(e).__name__}")
        return
    if res:
        await db.set_last_code_msg(account_id, res[1])
        await bot.send_message(target_user_id, f"Код для входа в аккаунт ({phone}) : <code>{res[0]}</code>", parse_mode="HTML")
    else:
        await bot.send_message(target_user_id, f"Новый код для {phone} не пришёл за {timeout_sec // 60} мин.")


# Ошибки Telegram, после которых сессия окончательно непригодна (сравниваем по имени класса)
DEAD_ERRORS = {
    "AuthKeyUnregisteredError", "AuthKeyDuplicatedError", "AuthKeyInvalidError", "SessionRevokedError",
    "SessionExpiredError", "UserDeactivatedError", "UserDeactivatedBanError", "PhoneNumberBannedError",
}


def classify_exception(e: BaseException) -> tuple[str, str]:
    """dead — сессия мертва; error — временная проблема (сеть, FloodWait), аккаунт мёртвым не считаем."""
    name = type(e).__name__
    return ("dead", name) if name in DEAD_ERRORS else ("error", name)


async def check_session(api_id: int, api_hash: str, session_string: str, account_id: int) -> tuple[str, str | None]:
    """('ok'|'dead'|'error'|'busy', подробность). busy — аккаунт сейчас занят ожиданием кода."""
    lock = _locks.setdefault(account_id, asyncio.Lock())
    if lock.locked():
        return "busy", None
    async with lock:
        client = TelegramClient(StringSession(session_string), api_id, api_hash)
        try:
            await asyncio.wait_for(client.connect(), timeout=30)
            me = await asyncio.wait_for(client.get_me(), timeout=30)
            return ("ok", None) if me is not None else ("dead", "not authorized")
        except asyncio.TimeoutError:
            return "error", "timeout"
        except Exception as e:  # noqa: BLE001
            return classify_exception(e)
        finally:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass


async def logout_session(api_id: int, api_hash: str, session_string: str, account_id: int) -> str:
    """Завершает НАШУ сессию (после этого доступ продавца к аккаунту невозможен; вход покупателя остаётся).
    Возвращает 'ended' | 'already' (сессия и так мертва) | 'busy' | 'error'."""
    lock = _locks.setdefault(account_id, asyncio.Lock())
    if lock.locked():
        return "busy"
    async with lock:
        client = TelegramClient(StringSession(session_string), api_id, api_hash)
        try:
            await asyncio.wait_for(client.connect(), timeout=30)
            if not await client.is_user_authorized():
                return "already"
            await asyncio.wait_for(client.log_out(), timeout=30)
            return "ended"
        except Exception as e:  # noqa: BLE001
            return "already" if type(e).__name__ in {"SessionRevokedError", "AuthKeyUnregisteredError", "SessionExpiredError"} else "error"
        finally:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
