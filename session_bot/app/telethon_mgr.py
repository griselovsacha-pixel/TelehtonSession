import asyncio
import re
from aiogram import Bot
from telethon import TelegramClient, events
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

CODE_RE = re.compile(r"\b(\d{5,8})\b")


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


async def listen_777000_once(
    bot: Bot,
    api_id: int,
    api_hash: str,
    session_string: str,
    phone: str,
    target_user_id: int,
    timeout_sec: int = 300,
) -> None:
    client = TelegramClient(StringSession(session_string), api_id, api_hash)
    found = asyncio.Event()
    extracted_code: str | None = None

    @client.on(events.NewMessage(from_users=777000))
    async def handler(event: events.NewMessage.Event) -> None:
        nonlocal extracted_code
        text = event.raw_text or ""
        match = CODE_RE.search(text)
        extracted_code = match.group(1) if match else text.strip()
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
