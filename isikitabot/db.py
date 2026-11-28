"""SQLite へのアクセスをまとめたモジュール.

テーブル (旧バージョンの user_data.db とそのまま互換):
    user_mapping         Discord ユーザー ID と AtCoder ID の対応
    atcoder_sync         AtCoder ID ごとの取得済み提出時刻 (差分取得のカーソル)
    atcoder_ac_problems  AtCoder ID ごとの AC 済み問題と初 AC 時刻
    bot_settings         Bot の設定値 (週間通知の ON/OFF, リマインド対象)
    weekly_reports       週間通知の本文と送信済みフラグ
    contest_reminders    リマインド送信済みのコンテスト
"""
from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

from .config import DEFAULT_DB_PATH

_db_path: Path = DEFAULT_DB_PATH


def configure(path: Path) -> None:
    """DB ファイルの場所を設定し, テーブルを用意する."""
    global _db_path
    _db_path = Path(path)
    _db_path.parent.mkdir(parents=True, exist_ok=True)
    init_db()


def db_path() -> Path:
    return _db_path


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    """接続を開き, ブロックを抜けたら commit (例外時は rollback) して閉じる."""
    with closing(sqlite3.connect(_db_path, timeout=30)) as conn, conn:
        yield conn


def init_db() -> None:
    with _connect() as conn:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS user_mapping (
                discord_user_id TEXT PRIMARY KEY,
                atcoder_user_id TEXT NOT NULL,
                point INTEGER DEFAULT 0,
                num_of_ac INTEGER DEFAULT 0
            )''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS atcoder_sync (
                atcoder_user_id TEXT PRIMARY KEY,
                last_submission_second INTEGER NOT NULL
            )''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS atcoder_ac_problems (
                atcoder_user_id TEXT NOT NULL,
                problem_id TEXT NOT NULL,
                first_ac_second INTEGER,
                PRIMARY KEY (atcoder_user_id, problem_id)
            )''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS bot_settings (
                name TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS weekly_reports (
                week_end INTEGER,
                page INTEGER,
                content TEXT NOT NULL,
                sent INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (week_end, page)
            )''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS contest_reminders (
                contest_id TEXT PRIMARY KEY,
                sent_at INTEGER NOT NULL
            )''')

        # 旧形式: first_ac_second が無い場合は列を追加し, 履歴を取り直させる.
        columns = {row[1] for row in conn.execute('PRAGMA table_info(atcoder_ac_problems)')}
        if 'first_ac_second' not in columns:
            conn.execute('ALTER TABLE atcoder_ac_problems ADD COLUMN first_ac_second INTEGER')
            conn.execute('DELETE FROM atcoder_sync')


# ---- ユーザー登録 ----

def register_user(discord_user_id: str, atcoder_user_id: str) -> None:
    with _connect() as conn:
        conn.execute('''
            INSERT INTO user_mapping (discord_user_id, atcoder_user_id) VALUES (?, ?)
            ON CONFLICT(discord_user_id) DO UPDATE SET atcoder_user_id = excluded.atcoder_user_id
        ''', (discord_user_id, atcoder_user_id))


def get_atcoder_id(discord_user_id: str) -> str | None:
    with _connect() as conn:
        row = conn.execute(
            'SELECT atcoder_user_id FROM user_mapping WHERE discord_user_id = ?',
            (discord_user_id,),
        ).fetchone()
    return row[0] if row else None


def list_users() -> list[tuple[str, str]]:
    """(discord_user_id, atcoder_user_id) の一覧."""
    with _connect() as conn:
        return conn.execute(
            'SELECT discord_user_id, atcoder_user_id FROM user_mapping ORDER BY discord_user_id'
        ).fetchall()


# ---- AC キャッシュ ----

def get_sync_cursor(atcoder_user_id: str) -> int:
    """取得済みの最新提出時刻 (epoch 秒). 未取得なら -1."""
    with _connect() as conn:
        row = conn.execute(
            'SELECT last_submission_second FROM atcoder_sync WHERE atcoder_user_id = ?',
            (atcoder_user_id,),
        ).fetchone()
    return row[0] if row else -1


def save_accepted(atcoder_user_id: str, last_submission_second: int,
                  first_ac: dict[str, int]) -> None:
    """AC 問題 {problem_id: 初AC時刻} とカーソルを同一トランザクションで保存する.

    初 AC 時刻は小さい方を残し, カーソルは後退しない.
    """
    with _connect() as conn:
        conn.executemany('''
            INSERT INTO atcoder_ac_problems (atcoder_user_id, problem_id, first_ac_second)
            VALUES (?, ?, ?)
            ON CONFLICT(atcoder_user_id, problem_id) DO UPDATE SET
                first_ac_second = CASE WHEN first_ac_second IS NULL THEN excluded.first_ac_second
                    ELSE MIN(first_ac_second, excluded.first_ac_second) END
        ''', [(atcoder_user_id, pid, sec) for pid, sec in first_ac.items()])
        conn.execute('''
            INSERT INTO atcoder_sync (atcoder_user_id, last_submission_second) VALUES (?, ?)
            ON CONFLICT(atcoder_user_id) DO UPDATE SET
                last_submission_second = MAX(last_submission_second, excluded.last_submission_second)
        ''', (atcoder_user_id, last_submission_second))


def first_ac_problems(atcoder_user_id: str, start_second: int, end_second: int) -> list[str]:
    """初 AC 時刻が [start_second, end_second) の問題 ID 一覧."""
    with _connect() as conn:
        rows = conn.execute('''
            SELECT problem_id FROM atcoder_ac_problems
            WHERE atcoder_user_id = ? AND first_ac_second >= ? AND first_ac_second < ?
            ORDER BY problem_id
        ''', (atcoder_user_id, start_second, end_second)).fetchall()
    return [row[0] for row in rows]


# ---- 設定 ----

def _get_setting(name: str) -> str | None:
    with _connect() as conn:
        row = conn.execute('SELECT value FROM bot_settings WHERE name = ?', (name,)).fetchone()
    return row[0] if row else None


def _set_setting(name: str, value: str) -> None:
    with _connect() as conn:
        conn.execute('''
            INSERT INTO bot_settings (name, value) VALUES (?, ?)
            ON CONFLICT(name) DO UPDATE SET value = excluded.value
        ''', (name, value))


def weekly_notifications_enabled() -> bool:
    return _get_setting('weekly_notifications') != 'off'


def set_weekly_notifications(enabled: bool) -> None:
    _set_setting('weekly_notifications', 'on' if enabled else 'off')


def reminder_types(default: frozenset[str]) -> set[str]:
    """リマインド対象のコンテスト種類 ({'abc', 'arc'} など). 未設定なら default."""
    value = _get_setting('reminder_types')
    if value is None:
        return set(default)
    return {t for t in value.split(',') if t}


def set_reminder_types(types: set[str]) -> None:
    _set_setting('reminder_types', ','.join(sorted(types)))


def report_failed_week() -> int | None:
    """週間通知の作成に失敗したことがある週のキー (最後の 1 件)."""
    value = _get_setting('weekly_report_failed')
    return int(value) if value is not None else None


def set_report_failed_week(week_end: int) -> None:
    _set_setting('weekly_report_failed', str(week_end))


# ---- コンテストのリマインド ----

def reminder_sent(contest_id: str) -> bool:
    with _connect() as conn:
        return conn.execute(
            'SELECT 1 FROM contest_reminders WHERE contest_id = ?', (contest_id,)
        ).fetchone() is not None


def mark_reminder_sent(contest_id: str, sent_at: int) -> None:
    with _connect() as conn:
        conn.execute('INSERT OR IGNORE INTO contest_reminders (contest_id, sent_at) VALUES (?, ?)',
                     (contest_id, sent_at))


# ---- 週間通知 ----

def get_report_pages(week_end: int) -> list[tuple[int, str, bool]]:
    """保存済みの (page, content, sent). 未作成なら空リスト."""
    with _connect() as conn:
        rows = conn.execute(
            'SELECT page, content, sent FROM weekly_reports WHERE week_end = ? ORDER BY page',
            (week_end,),
        ).fetchall()
    return [(page, content, bool(sent)) for page, content, sent in rows]


def save_report_pages(week_end: int, pages: list[str]) -> None:
    with _connect() as conn:
        conn.executemany(
            'INSERT OR IGNORE INTO weekly_reports (week_end, page, content) VALUES (?, ?, ?)',
            [(week_end, page, content) for page, content in enumerate(pages)],
        )


def mark_report_sent(week_end: int, page: int) -> None:
    with _connect() as conn:
        conn.execute(
            'UPDATE weekly_reports SET sent = 1 WHERE week_end = ? AND page = ?',
            (week_end, page),
        )
