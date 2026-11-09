"""起動: python -m isikitabot"""
from __future__ import annotations

import logging
import sys

import discord

from . import db
from .bot import IsikitaBot
from .config import PROJECT_ROOT, load_settings


def main() -> int:
    try:
        settings = load_settings()
    except ValueError as e:
        print(f'設定エラー: {e}', file=sys.stderr)
        return 1

    # 標準出力へのログは systemd (journalctl) がそのまま拾う.
    discord.utils.setup_logging(level=getattr(logging, settings.log_level, logging.INFO), root=True)
    log = logging.getLogger('isikitabot')

    legacy_db = PROJECT_ROOT / 'user_data.db'
    if not settings.db_path.exists() and legacy_db.exists() and legacy_db != settings.db_path:
        log.warning('旧DB %s があります。引き継ぐ場合は Bot を止めて %s に移動してください。',
                    legacy_db, settings.db_path)

    db.configure(settings.db_path)
    log.info('DB: %s', settings.db_path)

    try:
        IsikitaBot(settings.channel_id).run(settings.discord_token, log_handler=None)
    except discord.LoginFailure:
        log.error('Discord へのログインに失敗しました。DISCORD_TOKEN を確認してください。')
        return 1
    except discord.PrivilegedIntentsRequired:
        log.error('Developer Portal で MESSAGE CONTENT INTENT を有効にしてください。')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
