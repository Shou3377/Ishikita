import unittest
from datetime import datetime, timedelta

from isikitabot import contests
from isikitabot.weekly import JST

# https://atcoder.jp/contests/ の「予定されたコンテスト」部分を簡略化したもの
SAMPLE_PAGE = '''
<div id="contest-table-permanent"><table><tbody>
<tr><td><a href="/contests/abs">AtCoder Beginners Selection</a></td></tr>
</tbody></table></div>
<div id="contest-table-upcoming">
<h3>予定されたコンテスト</h3>
<table><tbody>
<tr>
  <td class="text-center"><a href='x'><time class='fixtime fixtime-full'>2026-11-14 21:00:00+0900</time></a></td>
  <td ><span title="Algorithm">Ⓐ</span> <a href="/contests/abc484">AtCoder Beginner Contest 484</a></td>
  <td class="text-center">01:40</td>
  <td class="text-center"> ~ 1999</td>
</tr>
<tr>
  <td class="text-center"><a href='x'><time class='fixtime fixtime-full'>2026-11-20 20:00:00+0900</time></a></td>
  <td ><a href="/contests/c-league2026-3">AtCoder 企業対抗リーグ &amp; 第3戦</a></td>
  <td class="text-center">02:00</td>
  <td class="text-center">-</td>
</tr>
<tr>
  <td class="text-center"><a href='x'><time class='fixtime fixtime-full'>2026-11-22 21:00:00+0900</time></a></td>
  <td ><a href="/contests/arc225">AtCoder Regular Contest 225 (Div. 1)</a></td>
  <td class="text-center">02:00</td>
  <td class="text-center">1600 - 2999</td>
</tr>
</tbody></table></div>
<div id="contest-table-recent"><table><tbody>
<tr><td><time class='fixtime fixtime-full'>2026-11-08 21:00:00+0900</time></td>
<td><a href="/contests/abc483">AtCoder Beginner Contest 483</a></td><td class="text-center">01:40</td></tr>
</tbody></table></div>
'''


class ContestTests(unittest.TestCase):
    def test_parse_upcoming(self):
        parsed = contests.parse_upcoming(SAMPLE_PAGE)
        self.assertEqual([c.contest_id for c in parsed], ['abc484', 'c-league2026-3', 'arc225'])
        abc = parsed[0]
        self.assertEqual(abc.start, datetime(2026, 11, 14, 21, tzinfo=JST))
        self.assertEqual(abc.duration, timedelta(minutes=100))
        self.assertEqual(abc.contest_type, 'abc')
        self.assertEqual(parsed[1].name, 'AtCoder 企業対抗リーグ & 第3戦')
        self.assertIsNone(parsed[1].contest_type)
        self.assertEqual(parsed[2].contest_type, 'arc')

    def test_due_reminders(self):
        parsed = contests.parse_upcoming(SAMPLE_PAGE)
        abc_start = datetime(2026, 11, 14, 21, tzinfo=JST)
        due = lambda now, types={'abc'}: [c.contest_id for c in contests.due_reminders(parsed, types, now)]
        self.assertEqual(due(abc_start - timedelta(minutes=16)), [])
        self.assertEqual(due(abc_start - timedelta(minutes=15)), ['abc484'])
        self.assertEqual(due(abc_start - timedelta(seconds=1)), ['abc484'])
        self.assertEqual(due(abc_start), [])  # 開始後は送らない
        arc_soon = datetime(2026, 11, 22, 20, 50, tzinfo=JST)
        self.assertEqual(due(arc_soon), [])  # 既定は ABC のみ
        self.assertEqual(due(arc_soon, {'abc', 'arc'}), ['arc225'])

    def test_reminder_message(self):
        contest = contests.parse_upcoming(SAMPLE_PAGE)[0]
        message = contests.reminder_message(contest)
        self.assertIn('AtCoder Beginner Contest 484', message)
        self.assertIn('開始 21:00（100分）', message)
        self.assertIn('https://atcoder.jp/contests/abc484', message)

    def test_missing_table(self):
        self.assertEqual(contests.parse_upcoming('<html></html>'), [])


if __name__ == '__main__':
    unittest.main()
