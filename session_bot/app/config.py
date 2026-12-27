import os
from dataclasses import dataclass


def _parse_ids(raw: str) -> set[int]:
    result: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            result.add(int(part))
    return result


@dataclass(frozen=True)
class Settings:
    bot_token: str
    bot_username: str
    api_id: int
    api_hash: str
    admin_id: int
    allowed_user_ids: set[int]
    database_url: str
    encryption_key: str
    port: int


def load_settings() -> Settings:
    admin_id = int(os.environ["ADMIN_ID"])
    allowed = _parse_ids(os.environ.get("ALLOWED_USER_IDS", ""))
    allowed.add(admin_id)
    return Settings(
        bot_token=os.environ["BOT_TOKEN"],
        bot_username=os.environ["BOT_USERNAME"].lstrip("@"),
        api_id=int(os.environ["API_ID"]),
        api_hash=os.environ["API_HASH"],
        admin_id=admin_id,
        allowed_user_ids=allowed,
        database_url=os.environ["DATABASE_URL"],
        encryption_key=os.environ["ENCRYPTION_KEY"],
        port=int(os.environ.get("PORT", "10000")),
    )
