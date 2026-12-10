from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Config:
    bot_token: str
    channel_id: str | int
    channel_url: str
    chat_id: int | None
    chat_title_fallback: str
    db_path: Path
    proxy_url: str | None


def _parse_chat_or_channel_id(raw: str) -> str | int:
    value = raw.strip()
    if value.lstrip("-").isdigit():
        return int(value)
    if not value.startswith("@"):
        return f"@{value}"
    return value


def load_config(env_path: str | Path | None = None) -> Config:
    base_dir = Path(__file__).resolve().parent
    load_dotenv(env_path or (base_dir / ".env"), override=True)

    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if not bot_token or bot_token == "PASTE_YOUR_BOT_TOKEN_HERE":
        raise ValueError(
            "Не заполнен BOT_TOKEN в файле .env. "
            "Создайте бота @marketzverkybot через @BotFather и вставьте токен в .env."
        )

    raw_channel_id = os.getenv("CHANNEL_ID", "").strip()
    if not raw_channel_id or raw_channel_id in ("@your_channel_username", "-1001234567890"):
        raise ValueError(
            "Не заполнен CHANNEL_ID в файле .env. "
            "Укажите @username публичного канала «САМАЯ ВЫГОДА» или его числовой ID (-100...)."
        )
    channel_id = _parse_chat_or_channel_id(raw_channel_id)

    channel_url = os.getenv("CHANNEL_URL", "").strip()
    if not channel_url:
        if isinstance(channel_id, str) and channel_id.startswith("@"):
            channel_url = f"https://t.me/{channel_id.lstrip('@')}"
        else:
            raise ValueError(
                "Не заполнен CHANNEL_URL в файле .env. "
                "Для приватного канала (с числовым ID) обязательно укажите пригласительную ссылку https://t.me/..."
            )

    raw_chat_id = os.getenv("CHAT_ID", "").strip()
    chat_id: int | None = None
    if raw_chat_id:
        if not raw_chat_id.lstrip("-").isdigit():
            raise ValueError(
                f"Некорректный CHAT_ID='{raw_chat_id}'. "
                "Укажите числовой ID супергруппы (например -1001234567890) или оставьте поле пустым."
            )
        chat_id = int(raw_chat_id)

    chat_title_fallback = os.getenv("CHAT_TITLE", "обмен зверьков ЯМ").strip() or "обмен зверьков ЯМ"
    db_path = Path(os.getenv("DB_PATH", str(base_dir / "bot_data.db"))).expanduser()
    proxy_url = os.getenv("PROXY_URL", "").strip() or None

    return Config(
        bot_token=bot_token,
        channel_id=channel_id,
        channel_url=channel_url,
        chat_id=chat_id,
        chat_title_fallback=chat_title_fallback,
        db_path=db_path,
        proxy_url=proxy_url,
    )
