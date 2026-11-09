"""環境変数 (.env) から設定を読み込む."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / 'data' / 'user_data.db'


@dataclass(frozen=True)
class Settings:
    discord_token: str
    channel_id: int
    db_path: Path
    log_level: str


def load_settings() -> Settings:
    """プロジェクト直下の .env と環境変数から設定を作る. 不足があれば ValueError."""
    load_dotenv(PROJECT_ROOT / '.env', encoding='utf-8-sig')

    token = os.getenv('DISCORD_TOKEN')
    if not token:
        raise ValueError('DISCORD_TOKEN が設定されていません (.env を確認してください)')

    raw_channel = os.getenv('CHANNEL_ID') or os.getenv('DISCORD_CHANNEL_ID')
    if not raw_channel:
        raise ValueError('CHANNEL_ID が設定されていません (.env を確認してください)')
    try:
        channel_id = int(raw_channel)
    except ValueError:
        raise ValueError(f'CHANNEL_ID は数値で指定してください: {raw_channel!r}') from None

    db_path = Path(os.getenv('DB_PATH') or DEFAULT_DB_PATH)
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path

    return Settings(
        discord_token=token,
        channel_id=channel_id,
        db_path=db_path,
        log_level=(os.getenv('LOG_LEVEL') or 'INFO').upper(),
    )
