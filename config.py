from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    gemini_api_key: str
    primary_models: tuple[str, ...]
    deep_models: tuple[str, ...]
    db_path: Path
    max_history_messages: int
    allowed_user_ids: frozenset[int]


def _parse_csv(raw: str, default: tuple[str, ...]) -> tuple[str, ...]:
    items = [item.strip() for item in raw.split(",") if item.strip()]
    return tuple(items) if items else default


def _parse_user_ids(raw: str) -> frozenset[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if part:
            ids.add(int(part))
    return frozenset(ids)


def load_settings(env_path: str | Path | None = None) -> Settings:
    if env_path is not None:
        load_dotenv(env_path)
    else:
        load_dotenv()

    telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()

    if not telegram_bot_token:
        raise ValueError("Не задана переменная окружения TELEGRAM_BOT_TOKEN")
    if not gemini_api_key:
        raise ValueError("Не задана переменная окружения GEMINI_API_KEY")

    default_primary = (
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemma-4-31b-it",
        "gemini-helium",
    )
    default_deep = (
        "gemini-helium",
        "gemini-4-hydrogen",
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
    )

    primary_models = _parse_csv(os.getenv("GEMINI_PRIMARY_MODELS", ""), default_primary)
    deep_models = _parse_csv(os.getenv("GEMINI_DEEP_MODELS", ""), default_deep)
    db_path = Path(os.getenv("DRGOOD_DB_PATH", "drgood.sqlite3"))
    max_history_messages = int(os.getenv("DRGOOD_MAX_HISTORY", "12"))
    allowed_user_ids = _parse_user_ids(os.getenv("ALLOWED_USER_IDS", ""))

    return Settings(
        telegram_bot_token=telegram_bot_token,
        gemini_api_key=gemini_api_key,
        primary_models=primary_models,
        deep_models=deep_models,
        db_path=db_path,
        max_history_messages=max_history_messages,
        allowed_user_ids=allowed_user_ids,
    )
