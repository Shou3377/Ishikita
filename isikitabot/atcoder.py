"""AtCoder / AtCoder Problems (kenkoooo) からのデータ取得.

どの関数もブロッキング I/O を行うので, Bot からは asyncio.to_thread 経由で呼ぶ.
"""
from __future__ import annotations

import logging
import math
import re
import sqlite3
import threading
import time

import requests

from . import db

log = logging.getLogger(__name__)

PROBLEM_MODELS_URL = 'https://kenkoooo.com/atcoder/resources/problem-models.json'
SUBMISSIONS_URL = 'https://kenkoooo.com/atcoder/atcoder-api/v3/user/submissions'
CONTESTS_URL = 'https://kenkoooo.com/atcoder/resources/contests.json'
CONTEST_PROBLEMS_URL = 'https://kenkoooo.com/atcoder/resources/contest-problem.json'
USER_PAGE_URL = 'https://atcoder.jp/users/{}'

DIFFICULTY_CACHE_SECONDS = 3600
REQUEST_INTERVAL_SECONDS = 1.0  # kenkoooo API へのリクエスト間隔 (マナーとして 1 秒以上)

_USER_ID_RE = re.compile(r'^[A-Za-z0-9_]{3,16}$')

_session = requests.Session()
_session.headers['User-Agent'] = 'IsikitaBot (Discord bot)'

_throttle_lock = threading.Lock()
_last_request_at = 0.0

_difficulty_lock = threading.Lock()
_difficulty_cache: dict[str, int] | None = None
_difficulty_cached_at = 0.0

_contest_end_lock = threading.Lock()
_contest_end_cache: dict[str, int] | None = None
_contest_end_cached_at = 0.0

# difficulty が付く見込みのあるコンテストの上限時間. これより長いもの (長期のヒューリスティック等) は除く.
MAX_RATED_CONTEST_SECONDS = 5 * 3600


def _kenkoooo_get(url: str, **kwargs) -> requests.Response:
    """kenkoooo API へのリクエスト. スレッドをまたいで間隔を空ける."""
    global _last_request_at
    with _throttle_lock:
        wait = _last_request_at + REQUEST_INTERVAL_SECONDS - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            response = _session.get(url, timeout=30, **kwargs)
        finally:
            _last_request_at = time.monotonic()
    response.raise_for_status()
    return response


def is_valid_user_id(atcoder_user_id: str) -> bool:
    return bool(_USER_ID_RE.fullmatch(atcoder_user_id))


def user_exists(atcoder_user_id: str) -> bool:
    if not is_valid_user_id(atcoder_user_id):
        return False
    try:
        response = _session.get(USER_PAGE_URL.format(atcoder_user_id), timeout=10)
    except requests.RequestException:
        log.warning('AtCoder のユーザーページ取得に失敗: %s', atcoder_user_id, exc_info=True)
        return False
    return response.status_code == 200


def displayed_difficulty(raw: float) -> int:
    """AtCoder Problems と同じく, 400 未満の difficulty を補正して整数に丸める."""
    value = raw if raw >= 400 else 400 * math.exp(raw / 400 - 1)
    return math.floor(value + 0.5)


def get_difficulties() -> dict[str, int] | None:
    """{problem_id: 表示 difficulty}. 1 時間キャッシュする. 失敗時は None."""
    global _difficulty_cache, _difficulty_cached_at
    with _difficulty_lock:
        if (_difficulty_cache is not None
                and time.monotonic() - _difficulty_cached_at < DIFFICULTY_CACHE_SECONDS):
            return _difficulty_cache
        try:
            models = _kenkoooo_get(PROBLEM_MODELS_URL).json()
        except (requests.RequestException, ValueError):
            log.warning('difficulty の取得に失敗', exc_info=True)
            return _difficulty_cache  # 古いキャッシュがあればそれを使う

        if not isinstance(models, dict) or not models:
            log.warning('difficulty のレスポンス形式が不正です')
            return _difficulty_cache
        difficulties = {}
        for problem_id, model in models.items():
            raw = model.get('difficulty') if isinstance(model, dict) else None
            if type(raw) in (int, float) and math.isfinite(raw):
                difficulties[problem_id] = displayed_difficulty(raw)
        _difficulty_cache = difficulties
        _difficulty_cached_at = time.monotonic()
        return difficulties


def expects_difficulty(contest: dict) -> bool:
    """difficulty が付く見込みのあるコンテストか (レート変動あり・アルゴリズム).

    AHC などのヒューリスティックや unrated のコンテストは, 待っても difficulty が付かない.
    """
    contest_id = contest.get('id')
    duration = contest.get('duration_second')
    return (isinstance(contest_id, str) and not contest_id.startswith('ahc')
            and contest.get('rate_change') not in (None, '-')
            and type(duration) is int and 0 < duration <= MAX_RATED_CONTEST_SECONDS)


def get_problem_contest_ends() -> dict[str, int] | None:
    """{problem_id: difficulty が付く見込みのあるコンテストの終了時刻 (epoch 秒)}.

    同じ問題が複数のコンテストにある場合は遅い方. 1 時間キャッシュする. 失敗時は None
    (古いキャッシュがあればそれ).
    """
    global _contest_end_cache, _contest_end_cached_at
    with _contest_end_lock:
        if (_contest_end_cache is not None
                and time.monotonic() - _contest_end_cached_at < DIFFICULTY_CACHE_SECONDS):
            return _contest_end_cache
        try:
            contests = _kenkoooo_get(CONTESTS_URL).json()
            contest_problems = _kenkoooo_get(CONTEST_PROBLEMS_URL).json()
        except (requests.RequestException, ValueError):
            log.warning('コンテスト情報の取得に失敗', exc_info=True)
            return _contest_end_cache
        if not isinstance(contests, list) or not isinstance(contest_problems, list):
            log.warning('コンテスト情報のレスポンス形式が不正です')
            return _contest_end_cache

        contest_ends = {}
        for contest in contests:
            if isinstance(contest, dict) and expects_difficulty(contest) \
                    and type(contest.get('start_epoch_second')) is int:
                contest_ends[contest['id']] = contest['start_epoch_second'] + contest['duration_second']
        problem_ends: dict[str, int] = {}
        for item in contest_problems:
            if not isinstance(item, dict):
                continue
            end = contest_ends.get(item.get('contest_id'))
            problem_id = item.get('problem_id')
            if end is not None and isinstance(problem_id, str):
                problem_ends[problem_id] = max(problem_ends.get(problem_id, end), end)
        _contest_end_cache = problem_ends
        _contest_end_cached_at = time.monotonic()
        return problem_ends


def sync_submissions(atcoder_user_id: str) -> bool:
    """前回以降の提出を取得し, AC 問題と初 AC 時刻を DB に保存する.

    初回は全提出履歴を取得するため時間がかかる. 成功すれば True.
    """
    try:
        from_second = db.get_sync_cursor(atcoder_user_id) + 1
        while True:
            submissions = _kenkoooo_get(
                SUBMISSIONS_URL,
                params={'user': atcoder_user_id, 'from_second': from_second},
            ).json()
            if not isinstance(submissions, list):
                log.warning('提出一覧のレスポンス形式が不正です: %s', atcoder_user_id)
                return False
            if not submissions:
                return True

            first_ac: dict[str, int] = {}
            latest = from_second - 1
            for sub in submissions:
                second = sub.get('epoch_second') if isinstance(sub, dict) else None
                problem_id = sub.get('problem_id') if isinstance(sub, dict) else None
                if type(second) is not int or not isinstance(problem_id, str) or not problem_id:
                    log.warning('提出データの形式が不正です: %s', atcoder_user_id)
                    return False
                latest = max(latest, second)
                if sub.get('result') == 'AC':
                    first_ac[problem_id] = min(first_ac.get(problem_id, second), second)

            if latest < from_second:  # 念のため無限ループを防ぐ
                return True
            db.save_accepted(atcoder_user_id, latest, first_ac)
            from_second = latest + 1
    except (requests.RequestException, ValueError, sqlite3.Error):
        log.warning('提出履歴の同期に失敗: %s', atcoder_user_id, exc_info=True)
        return False
