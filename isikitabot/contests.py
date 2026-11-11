"""AtCoder の予定されたコンテスト一覧 (https://atcoder.jp/contests/) の取得.

公式 API が無いため, コンテスト一覧ページの「予定されたコンテスト」の表を読む.
ブロッキング I/O を行うので, Bot からは asyncio.to_thread 経由で呼ぶ.
"""
from __future__ import annotations

import html
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

import requests

log = logging.getLogger(__name__)

CONTESTS_URL = 'https://atcoder.jp/contests/?lang=ja'
CACHE_SECONDS = 30 * 60

# リマインド対象にできる種類. コンテスト ID の先頭 (abc484 など) で判定する.
CONTEST_TYPES = {
    'abc': 'AtCoder Beginner Contest',
    'arc': 'AtCoder Regular Contest',
    'agc': 'AtCoder Grand Contest',
    'ahc': 'AtCoder Heuristic Contest',
}
DEFAULT_TYPES = frozenset({'abc'})

_ROW_RE = re.compile(
    r"<tr>.*?<time[^>]*>(?P<start>[^<]+)</time>"
    r".*?<a href=\"/contests/(?P<id>[^\"/]+)\">(?P<name>[^<]+)</a>"
    r".*?<td[^>]*>\s*(?P<duration>\d+:\d{2})\s*</td>",
    re.DOTALL,
)
_TYPE_RE = re.compile(r'^(abc|arc|agc|ahc)\d+$')

_lock = threading.Lock()
_cache: list[Contest] | None = None
_cached_at = 0.0


@dataclass(frozen=True)
class Contest:
    contest_id: str
    name: str
    start: datetime
    duration: timedelta

    @property
    def contest_type(self) -> str | None:
        """'abc' / 'arc' / 'agc' / 'ahc'. それ以外 (企業コンなど) は None."""
        match = _TYPE_RE.match(self.contest_id)
        return match.group(1) if match else None

    @property
    def url(self) -> str:
        return f'https://atcoder.jp/contests/{self.contest_id}'


def parse_upcoming(page: str) -> list[Contest]:
    """コンテスト一覧ページの HTML から「予定されたコンテスト」を取り出す."""
    begin = page.find('id="contest-table-upcoming"')
    if begin < 0:
        return []
    end = page.find('</table>', begin)
    table = page[begin:end if end >= 0 else len(page)]

    contests = []
    for row in _ROW_RE.finditer(table):
        try:
            start = datetime.strptime(row['start'].strip(), '%Y-%m-%d %H:%M:%S%z')
        except ValueError:
            log.warning('コンテストの開始時刻を読めません: %r', row['start'])
            continue
        hours, minutes = map(int, row['duration'].split(':'))
        contests.append(Contest(
            contest_id=row['id'],
            name=html.unescape(row['name']).strip(),
            start=start,
            duration=timedelta(hours=hours, minutes=minutes),
        ))
    return contests


REMIND_BEFORE = timedelta(minutes=15)


def due_reminders(contests: list[Contest], types: set[str], now: datetime) -> list[Contest]:
    """開始 15 分前を過ぎ, まだ始まっていない対象コンテスト."""
    return [c for c in contests
            if c.contest_type in types and c.start - REMIND_BEFORE <= now < c.start]


def reminder_message(contest: Contest) -> str:
    total = int(contest.duration.total_seconds()) // 60
    minutes_left = max(1, round((contest.start - datetime.now(contest.start.tzinfo)).total_seconds() / 60))
    return (
        f'⏰ あと{minutes_left}分で **{contest.name}** が始まります！\n'
        f'開始 {contest.start:%H:%M}（{total}分）\n'
        f'{contest.url}'
    )


def upcoming_contests() -> list[Contest] | None:
    """予定されたコンテスト. 30 分キャッシュし, 取得失敗時は古いキャッシュ (無ければ None)."""
    global _cache, _cached_at
    with _lock:
        if _cache is not None and time.monotonic() - _cached_at < CACHE_SECONDS:
            return _cache
        try:
            response = requests.get(CONTESTS_URL, timeout=30,
                                    headers={'User-Agent': 'IsikitaBot (Discord bot)'})
            response.raise_for_status()
        except requests.RequestException:
            log.warning('コンテスト一覧の取得に失敗', exc_info=True)
            return _cache
        contests = parse_upcoming(response.text)
        if not contests and 'contest-table-upcoming' not in response.text:
            log.warning('コンテスト一覧ページの形式が変わった可能性があります')
            return _cache
        _cache = contests
        _cached_at = time.monotonic()
        return contests
