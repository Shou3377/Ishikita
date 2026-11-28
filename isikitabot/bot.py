"""Discord Bot 本体 (コマンドと週間通知タスク)."""
from __future__ import annotations

import asyncio
import logging
import time

import discord
from discord.ext import commands, tasks

from . import atcoder, contests, db, weekly

log = logging.getLogger(__name__)

WEEKLY_CHECK_MINUTES = 5
REMINDER_CHECK_MINUTES = 1
DISPLAY_NAME_CACHE_SECONDS = 10 * 60

HELP_TEXT = (
    '!idregister AtCoderユーザー名\n'
    '   自分のDiscordアカウントにAtCoder IDを登録し、提出履歴を取得します。例: !idregister chokudai\n'
    '!showstatus\n'
    '   今週と累計のAC数・獲得ポイントを表示します。\n'
    '!weeklyreport\n'
    '   今週の獲得ポイントランキングを表示します。\n'
    '!weekly / !weekly on / !weekly off\n'
    '   週間通知の状態確認 / 再開 / 停止（変更には「サーバー管理」権限が必要）。\n'
    '!reminder / !reminder arc on / !reminder abc off\n'
    '   コンテスト開始15分前リマインドの対象確認 / 変更（abc, arc, agc, ahc。変更には「サーバー管理」権限が必要）。\n'
    '!ping\n'
    '   Botが動いていれば pong! と返します。\n'
    '!help\n'
    '   この案内を表示します。\n'
    '\n'
    '週は金曜24時（日本時間）区切りです。その週に初めてACした問題のdifficulty合計がポイントです。\n'
    '再ACは数えず、difficulty未設定の問題は0点です。\n'
    '毎週金曜24時を過ぎると、その週（土曜0時〜金曜24時）のランキングを自動で通知します。\n'
    '金曜夜のコンテストの問題にdifficultyが付くまでは通知を待ちます（最大48時間）。'
)

NO_MENTIONS = discord.AllowedMentions.none()


class AtCoderCog(commands.Cog):
    def __init__(self, bot: commands.Bot, channel_id: int):
        self.bot = bot
        self.channel_id = channel_id
        self._report_lock = asyncio.Lock()
        self._names_cache: dict[str, str] | None = None
        self._names_cached_at = 0.0
        self._background_tasks: set[asyncio.Task] = set()

    async def cog_load(self) -> None:
        self.weekly_report_task.start()
        self.reminder_task.start()

    async def cog_unload(self) -> None:
        self.weekly_report_task.cancel()
        self.reminder_task.cancel()
        for task in self._background_tasks:
            task.cancel()

    async def cog_check(self, ctx: commands.Context) -> bool:
        # !ping 以外は指定チャンネルでのみ反応する.
        return ctx.command.name == 'ping' or ctx.channel.id == self.channel_id

    async def reply(self, ctx: commands.Context, content: str) -> None:
        await ctx.send(content, allowed_mentions=NO_MENTIONS)

    async def get_channel(self) -> discord.abc.Messageable:
        return self.bot.get_channel(self.channel_id) or await self.bot.fetch_channel(self.channel_id)

    async def display_names(self) -> dict[str, str]:
        """登録ユーザーの {Discord ID: サーバーでの表示名}. 引けない人は ID のまま.

        members intent が無いため 1 人ずつ fetch_member することになるので, 短時間キャッシュする.
        """
        if (self._names_cache is not None
                and time.monotonic() - self._names_cached_at < DISPLAY_NAME_CACHE_SECONDS):
            return self._names_cache
        channel = await self.get_channel()
        guild = getattr(channel, 'guild', None)
        names = {}
        for discord_id, _ in await asyncio.to_thread(db.list_users):
            try:
                member = guild and (guild.get_member(int(discord_id))
                                    or await guild.fetch_member(int(discord_id)))
            except (discord.HTTPException, ValueError):
                member = None
            if member:
                names[discord_id] = member.display_name
        self._names_cache, self._names_cached_at = names, time.monotonic()
        return names

    # ---- コマンド ----

    @commands.command(name='help')
    async def help_command(self, ctx: commands.Context) -> None:
        await self.reply(ctx, HELP_TEXT)

    @commands.command()
    @commands.cooldown(1, 5, commands.BucketType.channel)
    async def ping(self, ctx: commands.Context) -> None:
        await ctx.send('pong!')

    @commands.command()
    @commands.cooldown(1, 10, commands.BucketType.user)
    async def idregister(self, ctx: commands.Context, atcoder_user_id: str | None = None) -> None:
        if not atcoder_user_id:
            await self.reply(ctx, '使い方: !idregister AtCoderユーザー名')
            return
        if not await asyncio.to_thread(atcoder.user_exists, atcoder_user_id):
            await self.reply(ctx, 'AtCoder のユーザーが見つかりませんでした。IDを確認してもう一度入力してください。')
            return
        await asyncio.to_thread(db.register_user, str(ctx.author.id), atcoder_user_id)
        self._names_cache = None  # 新しく登録した人の表示名を引けるように
        await self.reply(ctx, f'{atcoder_user_id} を登録しました。提出履歴の取得を始めます（初回は少し時間がかかります）。')
        task = asyncio.create_task(self.initial_sync(ctx, atcoder_user_id))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def initial_sync(self, ctx: commands.Context, atcoder_user_id: str) -> None:
        """登録直後に提出履歴を取得しておき, 週間集計で全履歴を取りに行かずに済むようにする."""
        try:
            ok = await asyncio.to_thread(atcoder.sync_submissions, atcoder_user_id)
            if ok:
                await self.reply(ctx, f'{atcoder_user_id} の提出履歴の取得が完了しました。`!showstatus` で確認できます。')
            else:
                await self.reply(ctx, f'{atcoder_user_id} の提出履歴を取得できませんでした。'
                                      '`!showstatus` を実行すると再度取得します。')
        except Exception:
            log.exception('登録時の提出履歴の取得に失敗: %s', atcoder_user_id)

    @commands.command()
    @commands.cooldown(1, 30, commands.BucketType.user)
    async def showstatus(self, ctx: commands.Context) -> None:
        atcoder_user_id = await asyncio.to_thread(db.get_atcoder_id, str(ctx.author.id))
        if atcoder_user_id is None:
            await self.reply(ctx, 'AtCoder ID が登録されていません。`!idregister AtCoderユーザー名` で登録してください。')
            return

        async with ctx.typing():
            status = await asyncio.to_thread(weekly.user_status, atcoder_user_id)
        if status is None:
            await self.reply(ctx, 'AC一覧またはdifficultyを取得できませんでした。時間をおいて再度お試しください。')
            return

        week, total = status.week, status.total
        lines = [
            atcoder_user_id,
            f'   今週の新規AC数 : {week.ac_count}',
            f'   今週の獲得ポイント（diff合計） : {week.points:,}pt',
        ]
        if week.unrated:
            lines.append(f'   diff未設定 : {week.unrated}問（0点）')
        lines += [
            '',
            '累計 :',
            f'   累計AC数 : {total.ac_count}',
            f'   累計獲得ポイント（diff合計） : {total.points:,}pt',
        ]
        if total.unrated:
            lines.append(f'   diff未設定 : {total.unrated}問（0点）')
        lines += ['', f'https://atcoder.jp/users/{atcoder_user_id}']
        await self.reply(ctx, '\n'.join(lines))

    @commands.command()
    @commands.cooldown(1, 300, commands.BucketType.channel)
    async def weeklyreport(self, ctx: commands.Context) -> None:
        async with ctx.typing():
            try:
                pages = await asyncio.to_thread(weekly.current_week_report, await self.display_names())
            except weekly.ReportError:
                log.warning('今週のランキング作成に失敗', exc_info=True)
                await self.reply(ctx, 'difficultyの取得に失敗しました。時間をおいて再度お試しください。')
                return
        for page in pages:
            await self.reply(ctx, page)

    @commands.command(name='weekly')
    async def weekly_settings(self, ctx: commands.Context, mode: str | None = None) -> None:
        mode = mode.lower() if mode else None
        if mode not in (None, 'on', 'off'):
            await self.reply(ctx, '使い方: !weekly（状態確認） / !weekly on（再開） / !weekly off（停止）')
            return
        if mode is not None:
            if ctx.guild is None or not ctx.author.guild_permissions.manage_guild:
                await self.reply(ctx, '設定の変更には「サーバー管理」権限が必要です。')
                return
            await asyncio.to_thread(db.set_weekly_notifications, mode == 'on')

        enabled = await asyncio.to_thread(db.weekly_notifications_enabled)
        message = '週間通知はONです。' if enabled else '週間通知はOFFです。'
        if mode == 'on':
            message += '次回チェック時に、直近の終了済み週が未通知なら送信します。'
        await self.reply(ctx, message)

    @commands.command(name='reminder')
    async def reminder_settings(self, ctx: commands.Context,
                                contest_type: str | None = None, mode: str | None = None) -> None:
        usage = ('使い方: !reminder（状態確認） / !reminder <種類> on|off\n'
                 f'種類: {", ".join(contests.CONTEST_TYPES)}　例: !reminder arc on')
        types = await asyncio.to_thread(db.reminder_types, contests.DEFAULT_TYPES)

        if contest_type is not None:
            contest_type, mode = contest_type.lower(), (mode or '').lower()
            if contest_type not in contests.CONTEST_TYPES or mode not in ('on', 'off'):
                await self.reply(ctx, usage)
                return
            if ctx.guild is None or not ctx.author.guild_permissions.manage_guild:
                await self.reply(ctx, '設定の変更には「サーバー管理」権限が必要です。')
                return
            if mode == 'on':
                types.add(contest_type)
            else:
                types.discard(contest_type)
            await asyncio.to_thread(db.set_reminder_types, types)

        lines = ['コンテスト開始15分前のリマインド:']
        lines += [f'   {"✅" if t in types else "⬜"} {t.upper()}（{name}）'
                  for t, name in contests.CONTEST_TYPES.items()]
        await self.reply(ctx, '\n'.join(lines))

    # ---- コンテストのリマインド ----

    @tasks.loop(minutes=REMINDER_CHECK_MINUTES)
    async def reminder_task(self) -> None:
        await self.send_due_reminders()

    @reminder_task.before_loop
    async def before_reminder(self) -> None:
        await self.bot.wait_until_ready()

    async def send_due_reminders(self) -> None:
        """開始 15 分前を過ぎた未リマインドのコンテストを通知する."""
        try:
            upcoming = await asyncio.to_thread(contests.upcoming_contests)
            if not upcoming:
                return
            types = await asyncio.to_thread(db.reminder_types, contests.DEFAULT_TYPES)
            now = weekly.now_jst()
            for contest in contests.due_reminders(upcoming, types, now):
                if await asyncio.to_thread(db.reminder_sent, contest.contest_id):
                    continue
                channel = await self.get_channel()
                await channel.send(contests.reminder_message(contest), allowed_mentions=NO_MENTIONS)
                await asyncio.to_thread(db.mark_reminder_sent, contest.contest_id, int(now.timestamp()))
                log.info('リマインドを送信しました: %s', contest.contest_id)
        except Exception:
            log.exception('コンテストのリマインドに失敗しました。次回チェック時に再試行します。')

    # ---- 週間通知 ----

    @tasks.loop(minutes=WEEKLY_CHECK_MINUTES)
    async def weekly_report_task(self) -> None:
        await self.send_pending_weekly_report()

    @weekly_report_task.before_loop
    async def before_weekly_report(self) -> None:
        await self.bot.wait_until_ready()

    async def send_pending_weekly_report(self) -> None:
        """直近の終了済み週が未通知なら送る. 失敗しても次回チェックで再試行される."""
        async with self._report_lock:
            try:
                if not await asyncio.to_thread(db.weekly_notifications_enabled):
                    return
                # 表示名が要るのは本文を新しく作るときだけ (送信済みの週に毎回 fetch_member しない).
                now = weekly.now_jst()
                needs_names = await asyncio.to_thread(weekly.needs_report_creation, now)
                names = await self.display_names() if needs_names else {}
                key, pages = await asyncio.to_thread(weekly.pending_weekly_report, names, now)
                if not pages:
                    return
                channel = await self.get_channel()
                for page, content in pages:
                    if not await asyncio.to_thread(db.weekly_notifications_enabled):
                        return
                    await channel.send(content, allowed_mentions=NO_MENTIONS)
                    await asyncio.to_thread(weekly.mark_sent, key, page)
                log.info('週間通知を送信しました (week_end=%s)', key)
            except Exception:
                log.exception('週間通知に失敗しました。次回チェック時に再試行します。')


class IsikitaBot(commands.Bot):
    def __init__(self, channel_id: int):
        intents = discord.Intents.default()
        intents.message_content = True  # Developer Portal で MESSAGE CONTENT INTENT を有効化しておく
        super().__init__(command_prefix='!', intents=intents, help_command=None)
        self.channel_id = channel_id

    async def setup_hook(self) -> None:
        await self.add_cog(AtCoderCog(self, self.channel_id))

    async def on_ready(self) -> None:
        log.info('ログインしました: %s (ID: %s)', self.user, self.user.id)

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        # 連打 (クールダウン中) や対象外チャンネルからのコマンドは黙って無視する.
        if isinstance(error, (commands.CommandNotFound, commands.CheckFailure,
                              commands.CommandOnCooldown)):
            return
        log.error('コマンド %s でエラー', ctx.command, exc_info=error)
