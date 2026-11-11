"""週ごとのポイント集計. 週の区切りは土曜 0:00 = 金曜 24:00 (日本時間).

ポイント = 期間内に「初めて」AC した問題の difficulty 合計.
difficulty 未設定の問題は 0 点. 再 AC は数えない.

土日のコンテストの問題は difficulty が付くまで数日かかるため,
週末の直後ではなく金曜 24:00 で締めて集計する.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import atcoder, db

JST = timezone(timedelta(hours=9))
WEEK_START_WEEKDAY = 5  # 土曜 (月曜 = 0)
REPORT_GRACE = timedelta(days=1)  # 週の終わりからこの時間を過ぎた未送信の通知は送らない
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


def ranking_lines(start: datetime, end_second: int, user_names: dict[str, str],
                  *, skip_failed: bool) -> list[str]:
    """登録ユーザー全員の期間内ポイントを, ポイントの高い順に整形する."""
    users = db.list_users()
    if not users:
        return []
    difficulties = atcoder.get_difficulties()
    if difficulties is None:
        raise ReportError('difficulty を取得できませんでした')

    results = []
    for discord_id, atcoder_id in users:
        if not atcoder.sync_submissions(atcoder_id):
            if skip_failed:
                continue
            raise ReportError(f'{atcoder_id} の提出履歴を取得できませんでした')
        stats = period_stats(atcoder_id, start, end_second, difficulties)
        results.append((user_names.get(discord_id, discord_id), stats))

    results.sort(key=lambda item: (-item[1].points, -item[1].ac_count))
    return [f'{name}: {stats.points:,}pt（新規AC {stats.ac_count}問）' for name, stats in results]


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
    lines = ranking_lines(start, int(now.timestamp()) + 1, user_names, skip_failed=True)
    return paginate(report_header(start, now), lines or ['登録ユーザーがいないか, データを取得できませんでした。'])


def pending_weekly_report(user_names: dict[str, str],
                          now: datetime | None = None) -> tuple[int, list[tuple[int, str]]]:
    """直近の終了済み週の通知のうち, 未送信のページを返す.

    初回呼び出し時に本文を作って DB に保存するので, 再試行しても内容は変わらない.
    週の終わりから REPORT_GRACE 以上たっていて未作成なら, 古いので送らない
    (長時間停止していた場合や, 週の区切りを変えた直後の誤送信を防ぐ).
    戻り値: (週のキー, [(page, content), ...])
    """
    now = (now or now_jst()).astimezone(JST)
    start, end = last_completed_week(now)
    key = int(end.timestamp())
    saved = db.get_report_pages(key)
    if not saved:
        if now - end > REPORT_GRACE:
            return key, []
        lines = ranking_lines(start, key, user_names, skip_failed=False)
        db.save_report_pages(key, paginate(report_header(start, end), lines or ['登録ユーザーはいません。']))
        saved = db.get_report_pages(key)
    return key, [(page, content) for page, content, sent in saved if not sent]


def mark_sent(key: int, page: int) -> None:
    db.mark_report_sent(key, page)
