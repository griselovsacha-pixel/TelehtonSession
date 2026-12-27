import asyncio
import re
from datetime import datetime, timedelta, timezone
from aiogram import Bot
from telethon import TelegramClient, events
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

SERVICE_CHAT_ID = 777000
CODE_MAX_AGE = timedelta(minutes=10)
_CODE_RE = re.compile(r"(?i)(?:login code|код(?: для входа)?|code)\D{0,20}(\d{5,8})\b")
_ANY5_RE = re.compile(r"\b(\d{5,8})\b")


def parse_login_code(text: str | None) -> str | None:
    t = text or ""
    m = _CODE_RE.search(t)
    if m:
        return m.group(1)
    if re.search(r"(?i)вход|login|code|код", t):
        m = _ANY5_RE.search(t)
        if m:
            return m.group(1)
    return None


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


async def fetch_recent_code(
    api_id: int,
    api_hash: str,
    session_string: str,
) -> str | None:
    now = datetime.now(timezone.utc)
    client = TelegramClient(StringSession(session_string), api_id, api_hash)
    try:
        await asyncio.wait_for(client.connect(), timeout=30)
        msgs = await client.get_messages(SERVICE_CHAT_ID, limit=5)
        for m in msgs:
            if not m.date or now - m.date > CODE_MAX_AGE:
                continue
            code = parse_login_code(getattr(m, "message", None) or getattr(m, "text", None))
            if code:
                return code
        return None
    finally:
        await client.disconnect()


async def listen_777000_once(
    bot: Bot,
    api_id: int,
    api_hash: str,
    session_string: str,
    phone: str,
    target_user_id: int,
    timeout_sec: int = 300,
) -> None:
    # Сначала проверяем свежий код (не старше 10 минут)
    recent = await fetch_recent_code(api_id, api_hash, session_string)
    if recent:
        await bot.send_message(
            chat_id=target_user_id,
            text=f"Код для входа в аккаунт ({phone}) : <code>{recent}</code>",
            parse_mode="HTML",
        )
        return

    client = TelegramClient(StringSession(session_string), api_id, api_hash)
    found = asyncio.Event()
    extracted_code: str | None = None

    @client.on(events.NewMessage(from_users=SERVICE_CHAT_ID))
    async def handler(event: events.NewMessage.Event) -> None:
        nonlocal extracted_code
        code = parse_login_code(event.raw_text)
        extracted_code = code if code else (event.raw_text or "").strip()
        found.set()

    try:
        await client.connect()
        try:
            await asyncio.wait_for(found.wait(), timeout=timeout_sec)
            await bot.send_message(
                chat_id=target_user_id,
                text=f"Код для входа в аккаунт ({phone}) : <code>{extracted_code}</code>",
                parse_mode="HTML",
            )
        except asyncio.TimeoutError:
            await bot.send_message(
                chat_id=target_user_id,
                text=f"Таймаут ожидания кода 777000 для {phone} (5 мин).",
            )
    finally:
        await client.disconnect()
