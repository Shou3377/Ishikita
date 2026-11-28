"""週ごとのポイント集計. 週の区切りは土曜 0:00 = 金曜 24:00 (日本時間).

ポイント = 期間内に「初めて」AC した問題の difficulty 合計.
difficulty 未設定の問題は 0 点. 再 AC は数えない.

土日のコンテストの問題は difficulty が付くまで数日かかるため,
週末の直後ではなく金曜 24:00 で締めて集計する. 金曜夜のコンテストの問題は
difficulty が付くまで通知の作成を保留する (上限あり).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import atcoder, db

log = logging.getLogger(__name__)

JST = timezone(timedelta(hours=9))
WEEK_START_WEEKDAY = 5  # 土曜 (月曜 = 0)
# 週の終わりから数えた各種の上限時間
SYNC_RETRY_LIMIT = timedelta(hours=2)  # 提出を取得できない人がいても, これを過ぎたら前回取得分で集計する
DIFFICULTY_WAIT_LIMIT = timedelta(hours=48)  # difficulty 待ちの保留はここで打ち切る
REPORT_GRACE = DIFFICULTY_WAIT_LIMIT + timedelta(days=1)  # これを過ぎて未作成の通知は送らない
HOLD_RECHECK = timedelta(minutes=30)  # 保留中に集計し直す間隔
DISCORD_PAGE_LIMIT = 1900  # Discord の 2000 文字制限に余裕を持たせる


class ReportError(RuntimeError):
    """外部 API の失敗などで集計できなかった."""


@dataclass(frozen=True)
class Stats:
    ac_count: int
    points: int
    unrated: int


@dataclass(frozen=True)
class UserStatus:
    week_start: datetime
    now: datetime
    week: Stats
    total: Stats


def now_jst() -> datetime:
    return datetime.now(JST)


def week_start(now: datetime | None = None) -> datetime:
    """now を含む週の開始 (直近の土曜 0:00 JST)."""
    now = (now or now_jst()).astimezone(JST)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight - timedelta(days=(midnight.weekday() - WEEK_START_WEEKDAY) % 7)


def last_completed_week(now: datetime | None = None) -> tuple[datetime, datetime]:
    """直近に終了した週 [start, end)."""
    end = week_start(now)
    return end - timedelta(days=7), end


def period_stats(atcoder_user_id: str, start: datetime, end_second: int,
                 difficulties: dict[str, int]) -> Stats:
    problems = db.first_ac_problems(atcoder_user_id, int(start.timestamp()), end_second)
    return Stats(
        ac_count=len(problems),
        points=sum(difficulties.get(p, 0) for p in problems),
        unrated=sum(p not in difficulties for p in problems),
    )


def user_status(atcoder_user_id: str, now: datetime | None = None) -> UserStatus | None:
    """今週と累計の集計. 取得に失敗したら None."""
    now = (now or now_jst()).astimezone(JST)
    if not atcoder.sync_submissions(atcoder_user_id):
        return None
    difficulties = atcoder.get_difficulties()
    if difficulties is None:
        return None
    end_second = int(now.timestamp()) + 1  # 実行した秒の提出も含める
    start = week_start(now)
    return UserStatus(
        week_start=start,
        now=now,
        week=period_stats(atcoder_user_id, start, end_second, difficulties),
        total=period_stats(atcoder_user_id, datetime.fromtimestamp(0, JST), end_second, difficulties),
    )


@dataclass(frozen=True)
class RankingEntry:
    discord_id: str
    atcoder_id: str
    stats: Stats
    unrated_problems: tuple[str, ...]
    synced: bool  # False なら最新の提出を取得できず, DB にある前回までのデータで集計した


def collect_ranking(start: datetime, end_second: int) -> list[RankingEntry]:
    """登録ユーザー全員の提出を同期し, 期間内の集計を返す (並びは未整列).

    同期に失敗したユーザーも, DB にある取得済みデータで集計して synced=False で返す.
    """
    users = db.list_users()
    if not users:
        return []
    difficulties = atcoder.get_difficulties()
    if difficulties is None:
        raise ReportError('difficulty を取得できませんでした')

    entries = []
    for discord_id, atcoder_id in users:
        synced = atcoder.sync_submissions(atcoder_id)
        problems = db.first_ac_problems(atcoder_id, int(start.timestamp()), end_second)
        unrated = tuple(p for p in problems if p not in difficulties)
        stats = Stats(
            ac_count=len(problems),
            points=sum(difficulties.get(p, 0) for p in problems),
            unrated=len(unrated),
        )
        entries.append(RankingEntry(discord_id, atcoder_id, stats, unrated, synced))
    return entries


def ranking_lines(entries: list[RankingEntry], user_names: dict[str, str]) -> list[str]:
    """ポイントの高い順に整形する."""
    lines = []
    for entry in sorted(entries, key=lambda e: (-e.stats.points, -e.stats.ac_count)):
        name = user_names.get(entry.discord_id, entry.discord_id)
        detail = f'新規AC {entry.stats.ac_count}問'
        if entry.stats.unrated:
            detail += f'、diff未設定 {entry.stats.unrated}問'
        line = f'{name}: {entry.stats.points:,}pt（{detail}）'
        if not entry.synced:
            line += ' ⚠️最新の提出を取得できず、前回取得分で集計'
        lines.append(line)
    return lines


def paginate(header: str, lines: list[str]) -> list[str]:
    pages = []
    content = header
    for line in lines:
        if content != header and len(content) + len(line) + 1 > DISCORD_PAGE_LIMIT:
            pages.append(content)
            content = header
        content += line + '\n'
    pages.append(content)
    return pages


_WEEKDAYS = '月火水木金土日'


def format_jst(moment: datetime, *, end: bool = False) -> str:
    """'11/14(土) 00:00'. end=True なら 0:00 を前日の 24:00 と書く."""
    moment = moment.astimezone(JST)
    if end and (moment.hour, moment.minute) == (0, 0):
        prev = moment - timedelta(days=1)
        return f'{prev:%m/%d}({_WEEKDAYS[prev.weekday()]}) 24:00'
    return f'{moment:%m/%d}({_WEEKDAYS[moment.weekday()]}) {moment:%H:%M}'


def report_header(start: datetime, end: datetime) -> str:
    return f'週間獲得ポイント（日本時間）\n{format_jst(start)} ～ {format_jst(end, end=True)}\n'


def current_week_report(user_names: dict[str, str], now: datetime | None = None) -> list[str]:
    """今週 (土曜 0:00 から現在まで) のランキング. 取得できなかったユーザーは省く."""
    now = (now or now_jst()).astimezone(JST)
    start = week_start(now)
    entries = [e for e in collect_ranking(start, int(now.timestamp()) + 1) if e.synced]
    lines = ranking_lines(entries, user_names)
    return paginate(report_header(start, now), lines or ['登録ユーザーがいないか, データを取得できませんでした。'])


def awaits_difficulty(entries: list[RankingEntry], start: datetime, end: datetime) -> bool:
    """その週に終わったコンテストの問題で, まだ difficulty が付いていないものがあるか.

    コンテスト情報を取得できないときは判断できないので True (待つ) とする.
    """
    unrated = {p for e in entries for p in e.unrated_problems}
    if not unrated:
        return False
    contest_ends = atcoder.get_problem_contest_ends()
    if contest_ends is None:
        return True
    lo, hi = int(start.timestamp()), int(end.timestamp())
    return any(lo <= contest_ends.get(p, -1) < hi for p in unrated)


def needs_report_creation(now: datetime | None = None) -> bool:
    """直近の終了済み週の通知本文を, これから作る必要があるか (DB を見るだけで API は呼ばない)."""
    now = (now or now_jst()).astimezone(JST)
    _, end = last_completed_week(now)
    return not db.get_report_pages(int(end.timestamp())) and now - end <= REPORT_GRACE


_next_attempt: dict[int, datetime] = {}  # 保留中の週のキー → 次に集計し直す時刻


def pending_weekly_report(user_names: dict[str, str],
                          now: datetime | None = None) -> tuple[int, list[tuple[int, str]]]:
    """直近の終了済み週の通知のうち, 未送信のページを返す.

    本文は作成時に DB に保存するので, 再試行しても内容は変わらない.
    - その週に終わったコンテストの問題が difficulty 未設定なら, 付くまで作成を保留する
      (HOLD_RECHECK ごとに集計し直し, 週の終わりから DIFFICULTY_WAIT_LIMIT で打ち切る)
    - 提出を取得できないユーザーがいれば SYNC_RETRY_LIMIT まで再試行し,
      それを過ぎたら前回までのデータで集計して注記を付ける
    - 週の終わりから REPORT_GRACE を過ぎて未作成なら, 古いので送らない
      (長時間停止していた場合や, 週の区切りを変えた直後の誤送信を防ぐ).
      ただし作成に失敗し続けていた週なら, その旨のお知らせを 1 回だけ送る
    戻り値: (週のキー, [(page, content), ...])
    """
    now = (now or now_jst()).astimezone(JST)
    start, end = last_completed_week(now)
    key = int(end.timestamp())
    saved = db.get_report_pages(key)
    if not saved:
        if now - end > REPORT_GRACE:
            if db.report_failed_week() != key:
                return key, []
            db.save_report_pages(key, [report_header(start, end)
                                       + '⚠️ データを取得できなかったため, この週のランキングは作成できませんでした。\n'])
        else:
            if now < _next_attempt.get(key, now):
                return key, []
            try:
                pages = _build_report(start, end, user_names, now)
            except ReportError:
                db.set_report_failed_week(key)
                raise
            if pages is None:
                _next_attempt[key] = now + HOLD_RECHECK
                return key, []
            db.save_report_pages(key, pages)
        _next_attempt.pop(key, None)
        saved = db.get_report_pages(key)
    return key, [(page, content) for page, content, sent in saved if not sent]


def _build_report(start: datetime, end: datetime, user_names: dict[str, str],
                  now: datetime) -> list[str] | None:
    """週間通知の本文. まだ作るべきでない (保留する) なら None."""
    entries = collect_ranking(start, int(end.timestamp()))
    failed = [e.atcoder_id for e in entries if not e.synced]
    if failed and now - end < SYNC_RETRY_LIMIT:
        raise ReportError(f'{", ".join(failed)} の提出履歴を取得できませんでした')
    if now - end < DIFFICULTY_WAIT_LIMIT and awaits_difficulty(entries, start, end):
        log.info('difficulty 未設定の問題があるため, 週間通知の作成を保留します')
        return None
    lines = ranking_lines(entries, user_names)
    return paginate(report_header(start, end), lines or ['登録ユーザーはいません。'])


def mark_sent(key: int, page: int) -> None:
    db.mark_report_sent(key, page)
