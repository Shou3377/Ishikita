import asyncio
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from isikitabot import atcoder, contests, db, weekly
from isikitabot.bot import AtCoderCog

from .helpers import use_temp_db

CHANNEL_ID = 100


class CogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        use_temp_db(self)
        self.channel = SimpleNamespace(id=CHANNEL_ID, send=AsyncMock(), guild=None)
        bot = MagicMock()
        bot.get_channel.return_value = self.channel
        self.cog = AtCoderCog(bot, CHANNEL_ID)
        self.ctx = SimpleNamespace(
            channel=self.channel,
            send=AsyncMock(),
            guild=object(),
            author=SimpleNamespace(id=1, guild_permissions=SimpleNamespace(manage_guild=True)),
            command=SimpleNamespace(name='weekly'),
        )

    async def test_channel_check(self):
        self.assertTrue(await self.cog.cog_check(self.ctx))
        self.ctx.channel = SimpleNamespace(id=-1)
        self.assertFalse(await self.cog.cog_check(self.ctx))
        self.ctx.command = SimpleNamespace(name='ping')
        self.assertTrue(await self.cog.cog_check(self.ctx))

    async def test_weekly_toggle(self):
        weekly_cmd = self.cog.weekly_settings.callback
        self.assertTrue(db.weekly_notifications_enabled())
        await weekly_cmd(self.cog, self.ctx, 'off')
        self.assertFalse(db.weekly_notifications_enabled())
        with patch.object(weekly, 'pending_weekly_report') as pending:
            await self.cog.send_pending_weekly_report()
            pending.assert_not_called()
        await weekly_cmd(self.cog, self.ctx, 'ON')
        self.assertTrue(db.weekly_notifications_enabled())

    async def test_weekly_toggle_requires_permission(self):
        self.ctx.author.guild_permissions.manage_guild = False
        await self.cog.weekly_settings.callback(self.cog, self.ctx, 'off')
        self.assertTrue(db.weekly_notifications_enabled())
        await self.cog.weekly_settings.callback(self.cog, self.ctx, 'invalid')
        self.assertTrue(db.weekly_notifications_enabled())

    async def test_report_sent_and_marked(self):
        with patch.object(weekly, 'pending_weekly_report', return_value=(1, [(0, 'p0'), (1, 'p1')])), \
                patch.object(weekly, 'mark_sent') as mark_sent:
            await self.cog.send_pending_weekly_report()
        self.assertEqual([c.args[0] for c in self.channel.send.await_args_list], ['p0', 'p1'])
        self.assertEqual([c.args for c in mark_sent.call_args_list], [(1, 0), (1, 1)])

    async def test_disable_during_report_preparation(self):
        def prepare(*_args):
            db.set_weekly_notifications(False)
            return 1, [(0, 'report')]
        with patch.object(weekly, 'pending_weekly_report', side_effect=prepare):
            await self.cog.send_pending_weekly_report()
        self.channel.send.assert_not_awaited()

    async def test_report_failure_is_logged_not_raised(self):
        with patch.object(weekly, 'pending_weekly_report', side_effect=weekly.ReportError('x')), \
                self.assertLogs('isikitabot.bot', 'ERROR'):
            await self.cog.send_pending_weekly_report()

    async def test_reminder_settings(self):
        reminder = self.cog.reminder_settings.callback
        self.assertEqual(db.reminder_types(contests.DEFAULT_TYPES), {'abc'})
        await reminder(self.cog, self.ctx, 'ARC', 'on')
        self.assertEqual(db.reminder_types(contests.DEFAULT_TYPES), {'abc', 'arc'})
        await reminder(self.cog, self.ctx, 'abc', 'off')
        self.assertEqual(db.reminder_types(contests.DEFAULT_TYPES), {'arc'})
        await reminder(self.cog, self.ctx, 'xyz', 'on')
        await reminder(self.cog, self.ctx, 'agc')
        self.assertEqual(db.reminder_types(contests.DEFAULT_TYPES), {'arc'})
        self.ctx.author.guild_permissions.manage_guild = False
        await reminder(self.cog, self.ctx, 'agc', 'on')
        self.assertEqual(db.reminder_types(contests.DEFAULT_TYPES), {'arc'})
        await reminder(self.cog, self.ctx)  # 確認だけなら権限不要
        self.assertIn('✅ ARC', self.ctx.send.await_args.args[0])

    async def test_reminder_sent_once(self):
        start = weekly.now_jst() + timedelta(minutes=10)
        upcoming = [
            contests.Contest('abc999', 'AtCoder Beginner Contest 999', start, timedelta(minutes=100)),
            contests.Contest('arc999', 'AtCoder Regular Contest 999', start, timedelta(minutes=120)),
        ]
        with patch.object(contests, 'upcoming_contests', return_value=upcoming):
            await self.cog.send_due_reminders()
            await self.cog.send_due_reminders()
        self.assertEqual(self.channel.send.await_count, 1)
        self.assertIn('ABC', self.channel.send.await_args.args[0].upper())
        self.assertTrue(db.reminder_sent('abc999'))
        self.assertFalse(db.reminder_sent('arc999'))

    async def test_names_fetched_only_when_creating_report(self):
        self.cog.display_names = AsyncMock(return_value={'1': 'Alice'})
        with patch.object(weekly, 'needs_report_creation', return_value=False), \
                patch.object(weekly, 'pending_weekly_report', return_value=(1, [])) as pending:
            await self.cog.send_pending_weekly_report()
        self.cog.display_names.assert_not_awaited()
        self.assertEqual(pending.call_args.args[0], {})
        with patch.object(weekly, 'needs_report_creation', return_value=True), \
                patch.object(weekly, 'pending_weekly_report', return_value=(1, [])) as pending:
            await self.cog.send_pending_weekly_report()
        self.assertEqual(pending.call_args.args[0], {'1': 'Alice'})

    async def test_display_names_cached(self):
        member = SimpleNamespace(display_name='Alice')
        guild = SimpleNamespace(get_member=MagicMock(return_value=None),
                                fetch_member=AsyncMock(return_value=member))
        self.channel.guild = guild
        db.register_user('1', 'alice')
        self.assertEqual(await self.cog.display_names(), {'1': 'Alice'})
        self.assertEqual(await self.cog.display_names(), {'1': 'Alice'})
        self.assertEqual(guild.fetch_member.await_count, 1)

    async def test_idregister_starts_sync(self):
        with patch.object(atcoder, 'user_exists', return_value=True), \
                patch.object(atcoder, 'sync_submissions', return_value=True) as sync:
            await self.cog.idregister.callback(self.cog, self.ctx, 'alice')
            await asyncio.gather(*self.cog._background_tasks)
        sync.assert_called_once_with('alice')
        self.assertEqual(db.get_atcoder_id('1'), 'alice')
        self.assertIn('完了しました', self.ctx.send.await_args.args[0])

    async def test_showstatus_unregistered(self):
        await self.cog.showstatus.callback(self.cog, self.ctx)
        self.assertIn('登録されていません', self.ctx.send.await_args.args[0])


if __name__ == '__main__':
    unittest.main()
