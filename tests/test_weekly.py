import sqlite3
import unittest
from contextlib import closing
from datetime import datetime
from unittest.mock import patch

from isikitabot import atcoder, db, weekly
from isikitabot.weekly import JST, Stats

from .helpers import use_temp_db


class WeekBoundaryTests(unittest.TestCase):
    def test_friday_midnight_boundary(self):
        friday_night = datetime(2026, 11, 13, 23, 59, 59, tzinfo=JST)
        saturday = datetime(2026, 11, 14, tzinfo=JST)
        self.assertEqual(weekly.week_start(friday_night), datetime(2026, 11, 7, tzinfo=JST))
        self.assertEqual(weekly.week_start(saturday), saturday)
        self.assertEqual(weekly.last_completed_week(saturday),
                         (datetime(2026, 11, 7, tzinfo=JST), saturday))

    def test_header_uses_24_oclock(self):
        header = weekly.report_header(datetime(2026, 11, 7, tzinfo=JST), datetime(2026, 11, 14, tzinfo=JST))
        self.assertIn('11/07(土) 00:00 ～ 11/13(金) 24:00', header)

    def test_displayed_difficulty(self):
        self.assertEqual(atcoder.displayed_difficulty(1200), 1200)
        self.assertEqual(atcoder.displayed_difficulty(-500), 42)  # 400 * e^(-2.25)

    def test_paginate(self):
        self.assertEqual(weekly.paginate('H\n', ['a']), ['H\na\n'])
        pages = weekly.paginate('H\n', ['x' * 1000] * 3)
        self.assertEqual(len(pages), 3)
        self.assertTrue(all(page.startswith('H\n') for page in pages))


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.path = use_temp_db(self)

    def test_legacy_schema_migration(self):
        legacy = self.path.with_name('legacy.db')
        with closing(sqlite3.connect(legacy)) as conn, conn:
            conn.execute('CREATE TABLE atcoder_ac_problems (atcoder_user_id TEXT, problem_id TEXT, '
                         'PRIMARY KEY(atcoder_user_id, problem_id))')
            conn.execute('CREATE TABLE atcoder_sync (atcoder_user_id TEXT PRIMARY KEY, '
                         'last_submission_second INTEGER)')
            conn.execute("INSERT INTO atcoder_ac_problems VALUES ('user', 'old')")
            conn.execute("INSERT INTO atcoder_sync VALUES ('user', 100)")
        db.configure(legacy)
        self.assertEqual(db.get_sync_cursor('user'), -1)  # 履歴を取り直させる
        db.save_accepted('user', 100, {'old': 20})
        db.save_accepted('user', 50, {'old': 150})
        self.assertEqual(db.get_sync_cursor('user'), 100)  # カーソルは後退しない
        self.assertEqual(db.first_ac_problems('user', 20, 21), ['old'])  # 初AC時刻は小さい方

    def test_sync_submissions(self):
        responses = [
            [{'epoch_second': 10, 'problem_id': 'a', 'result': 'WA'},
             {'epoch_second': 20, 'problem_id': 'a', 'result': 'AC'},
             {'epoch_second': 30, 'problem_id': 'b', 'result': 'AC'}],
            [],
        ]
        calls = []

        def fake_get(url, **kwargs):
            calls.append(kwargs['params']['from_second'])
            return type('R', (), {'json': lambda self: responses.pop(0)})()

        with patch.object(atcoder, '_kenkoooo_get', side_effect=fake_get):
            self.assertTrue(atcoder.sync_submissions('user'))
        self.assertEqual(calls, [0, 31])
        self.assertEqual(db.first_ac_problems('user', 0, 100), ['a', 'b'])
        self.assertEqual(db.first_ac_problems('user', 21, 100), ['b'])


class ReportTests(unittest.TestCase):
    def setUp(self):
        use_temp_db(self)
        sync = patch.object(atcoder, 'sync_submissions', return_value=True)
        self.sync = sync.start()
        self.addCleanup(sync.stop)

    def test_user_status(self):
        now = datetime(2026, 10, 9, 12, tzinfo=JST)
        a = int(weekly.week_start(now).timestamp())
        b = int(now.timestamp())
        db.save_accepted('user', b + 1, {'old': a - 1, 'first': a, 'current': b,
                                          'future': b + 1, 'unrated': a + 1})
        diffs = {'old': 999, 'first': 100, 'current': 200, 'future': 999}
        with patch.object(atcoder, 'get_difficulties', return_value=diffs):
            status = weekly.user_status('user', now)
            self.assertEqual(status.week, Stats(3, 300, 1))
            self.assertEqual(status.total, Stats(4, 1299, 1))
            self.assertEqual(weekly.user_status('user', datetime(2026, 10, 10, tzinfo=JST)).week,
                             Stats(0, 0, 0))
        self.sync.return_value = False
        self.assertIsNone(weekly.user_status('user', now))

    def test_weekly_report_is_saved_and_retried(self):
        now = datetime(2026, 10, 10, 0, 3, tzinfo=JST)
        start, end = weekly.last_completed_week(now)
        a, b = int(start.timestamp()), int(end.timestamp())
        db.register_user('1', 'alice')
        db.register_user('2', 'bob')
        db.save_accepted('alice', b, {'old': a - 1, 'first': a, 'last': b - 1, 'next': b})
        db.save_accepted('bob', b, {'first': a + 5})
        diffs = {'old': 900, 'first': 100, 'last': 200, 'next': 500}
        with patch.object(atcoder, 'get_difficulties', return_value=diffs):
            key, pages = weekly.pending_weekly_report({'1': 'Alice'}, now)
        self.assertEqual(len(pages), 1)
        text = pages[0][1]
        self.assertIn('Alice: 300pt（新規AC 2問）', text)
        self.assertIn('2: 100pt（新規AC 1問）', text)  # 名前が引けなければ ID
        self.assertLess(text.index('Alice'), text.index('2: 100pt'))  # ポイント順

        # 2回目は保存済みの本文を返し, API を呼ばない.
        with patch.object(atcoder, 'get_difficulties', side_effect=AssertionError):
            self.assertEqual(weekly.pending_weekly_report({}, now), (key, pages))
            weekly.mark_sent(key, pages[0][0])
            self.assertEqual(weekly.pending_weekly_report({}, now), (key, []))

    def test_api_failure_saves_nothing(self):
        now = datetime(2026, 10, 10, 0, 3, tzinfo=JST)
        db.register_user('1', 'alice')
        with patch.object(atcoder, 'get_difficulties', return_value=None):
            with self.assertRaises(weekly.ReportError):
                weekly.pending_weekly_report({}, now)
        self.sync.return_value = False
        with patch.object(atcoder, 'get_difficulties', return_value={}):
            with self.assertRaises(weekly.ReportError):
                weekly.pending_weekly_report({}, now)
        self.assertEqual(db.get_report_pages(int(weekly.week_start(now).timestamp())), [])

    def test_stale_week_is_not_sent(self):
        db.register_user('1', 'alice')
        late = datetime(2026, 10, 11, 0, 1, tzinfo=JST)  # 週の終わりから 24 時間以上後
        with patch.object(atcoder, 'get_difficulties', side_effect=AssertionError):
            self.assertEqual(weekly.pending_weekly_report({}, late)[1], [])

    def test_current_week_report_skips_failed_users(self):
        db.register_user('1', 'alice')
        self.sync.return_value = False
        with patch.object(atcoder, 'get_difficulties', return_value={}):
            pages = weekly.current_week_report({})
        self.assertIn('取得できませんでした', pages[0])


if __name__ == '__main__':
    unittest.main()
