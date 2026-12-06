import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

import discord

from src.usn.api.status import SessionInfo, SessionStatus
from src.usn.discord.client import USNDiscordBot


class WeekdayChannelTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = USNDiscordBot(discord.Intents.none())

    async def test_concurrent_watches_share_weekday_channels(self):
        guild = Mock(id=123)
        channels = [Mock(spec=discord.TextChannel, id=10)]
        channels[0].name = "wednesday"

        async def fetch_channels():
            return channels.copy()

        async def create_channel(name):
            await asyncio.sleep(0)
            channel = Mock(spec=discord.TextChannel, id=10 + len(channels))
            channel.name = name
            channels.append(channel)
            return channel

        guild.fetch_channels = fetch_channels
        guild.create_text_channel = create_channel
        interaction = Mock(guild=guild, guild_id=guild.id, response=AsyncMock(), followup=AsyncMock())
        self.bot.usnotifier.requester.get_sport_title = Mock(side_effect=["Tennis", "Volleyball"])
        await asyncio.gather(self.bot.watch_url(interaction, "url1"), self.bot.watch_url(interaction, "url2"))

        self.assertCountEqual([c.name for c in channels], [
            "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"
        ])
        routes = self.bot.subscriptions[guild.id]
        self.assertEqual(routes["Tennis"], routes["Volleyball"])
        self.assertEqual(routes["Tennis"]["wednesday"], 10)
        self.assertEqual(self.bot.usnotifier.watched_urls, {"url1", "url2"})

    async def test_delivery_respects_session_day_course_and_server_subscriptions(self):
        self.bot.subscriptions = {
            1: {"Volleyball": {"monday": 10, "wednesday": 11}, "Tennis": {"wednesday": 11}},
            2: {"Tennis": {"wednesday": 21}},
        }
        channels = {channel_id: AsyncMock() for channel_id in (10, 11, 21)}
        self.bot.get_channel = channels.get

        def session(course, day):
            return SessionInfo(day, "12.12", "12:00", SessionStatus.AVAILABLE, course)

        sessions = [
            session("Volleyball", "Lundi"), session("Volleyball", " Mer. "),
            session("Tennis", "Wednesday"), session("Swimming", "Wednesday"),
        ]
        await self.bot.send_notification(sessions)
        for channel_id, expected in [(10, sessions[:1]), (11, sessions[1:3]), (21, sessions[2:3])]:
            channels[channel_id].send.assert_awaited_once_with(self.bot.format_session_infos(expected))
            channels[channel_id].send.reset_mock()

        interaction = Mock(guild_id=1, channel_id=11, response=AsyncMock())
        await self.bot.unsubscribe(interaction)
        await self.bot.send_notification(sessions)
        channels[11].send.assert_not_awaited()
        channels[10].send.assert_awaited_once()
        channels[21].send.assert_awaited_once()

        await self.bot.get_status(interaction)
        fields = interaction.response.send_message.await_args.kwargs["embed"].fields
        self.assertEqual([(f.name, f.value) for f in fields], [("Volleyball", "<#10>")])
