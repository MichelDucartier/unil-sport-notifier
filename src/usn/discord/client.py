import asyncio
from collections import defaultdict
import logging
from typing import Dict, List

import discord
from discord import Intents, Interaction, app_commands
from discord.ext import commands

from ..api.notifier import USNotifier
from ..api.status import SessionInfo


# UNIL can display weekdays in French, while Discord channel names use English.
WEEKDAYS = {
    "monday": ("mon", "mo", "lundi", "lun", "lu"),
    "tuesday": ("tue", "tues", "tu", "mardi", "mar", "ma"),
    "wednesday": ("wed", "we", "mercredi", "mer", "me"),
    "thursday": ("thu", "thur", "thurs", "th", "jeudi", "jeu", "je"),
    "friday": ("fri", "fr", "vendredi", "ven", "ve"),
    "saturday": ("sat", "sa", "samedi", "sam"),
    "sunday": ("sun", "su", "dimanche", "dim", "di"),
}
DAY_TO_CHANNEL = {
    label: weekday
    for weekday, aliases in WEEKDAYS.items()
    for label in (weekday, *aliases)
}


class USNDiscordBot(commands.Bot):
    def __init__(self, intents: Intents):
        super().__init__(command_prefix="!", intents=intents)
        self.usnotifier = USNotifier(interval=60, callback=self.send_notification)
        # Server ID -> course title -> weekday -> channel ID
        self.subscriptions: Dict[int, Dict[str, Dict[str, int]]] = {}
        self.channel_setup_locks = defaultdict(asyncio.Lock)

        self.tree.command(name="watch", description="Watch a course in this server's weekday channels")(self.watch_url)
        self.tree.command(name="setinterval", description="Set an interval")(self.set_interval)
        self.tree.command(name="status", description="Status of the bot")(self.get_status)
        self.tree.command(name="unsubscribe", description="Unsubscribe this weekday channel from every course")(self.unsubscribe)

    @app_commands.guild_only()
    async def unsubscribe(self, interaction: Interaction):
        courses = self.subscriptions.get(interaction.guild_id, {})
        removed = []
        for title, channels in list(courses.items()):
            for weekday, channel_id in list(channels.items()):
                if channel_id == interaction.channel_id:
                    del channels[weekday]
                    removed.append(title)
            if not channels:
                del courses[title]

        if removed:
            message = f"Unsubscribed <#{interaction.channel_id}> from {', '.join(removed)}"
        else:
            message = "This channel has no course subscriptions."
        await interaction.response.send_message(message)

    @app_commands.guild_only()
    async def get_status(self, interaction: Interaction):
        status = discord.Embed(title="Status",
                               description=f"Status of USNotifier (pinging every {self.usnotifier.interval} seconds)",
                               color=0x00ff00)

        for course, channels in self.subscriptions.get(interaction.guild_id, {}).items():
            mentions = "\n".join(f"<#{channel_id}>" for channel_id in channels.values())
            status.add_field(name=course, value=mentions, inline=True)

        await interaction.response.send_message(embed=status)

    async def setup_hook(self):
        await self.tree.sync()

    async def on_ready(self):
        self.loop.create_task(self.usnotifier.start())
        print(f"Logged in as {self.user}")

    async def on_resumed(self):
        logging.info("Bot reconnected — ensuring notifier is running.")

        # If your notifier has a flag to check its state
        if not self.usnotifier.is_running and self.usnotifier.should_run:
            self.loop.create_task(self.usnotifier.start())

    async def weekday_channels(self, guild: discord.Guild) -> Dict[str, int]:
        # Fetch inside the lock so concurrent watches see channels just created.
        async with self.channel_setup_locks[guild.id]:
            existing = {
                channel.name: channel
                for channel in await guild.fetch_channels()
                if isinstance(channel, discord.TextChannel)
            }
            channels = {}
            for weekday in WEEKDAYS:
                channel = existing.get(weekday)
                if channel is None:
                    channel = await guild.create_text_channel(weekday)
                channels[weekday] = channel.id
            return channels

    @app_commands.guild_only()
    async def watch_url(self, interaction: Interaction, course_url: str):
        await interaction.response.defer(thinking=True)
        title = self.usnotifier.requester.get_sport_title(course_url)
        if title is None:
            await interaction.followup.send(f"Failed to watch {course_url}")
            return

        channels = await self.weekday_channels(interaction.guild)
        self.subscriptions.setdefault(interaction.guild_id, {})[title] = channels
        self.usnotifier.watched_urls.add(course_url)

        mentions = ", ".join(f"<#{channel_id}>" for channel_id in channels.values())
        await interaction.followup.send(f"Watching {title} in {mentions}")

    async def set_interval(self, interaction: discord.Interaction, interval: int):
        try:
            self.usnotifier.set_interval(interval)
        except ValueError as e:
            await interaction.response.send_message(f"Set interval failed with error {e}")
            return
        await interaction.response.send_message(f"Interval set to {interval} seconds")

    async def send_notification(self, session_infos: List[SessionInfo]):
        deliveries = defaultdict(list)
        for info in session_infos:
            weekday = DAY_TO_CHANNEL.get(info.day.strip().casefold().rstrip("."))
            if weekday is None:
                logging.warning("Unrecognized weekday %r for %s", info.day, info.sport_title)
                continue
            for courses in self.subscriptions.values():
                channel_id = courses.get(info.sport_title, {}).get(weekday)
                if channel_id is not None:
                    deliveries[channel_id].append(info)

        for channel_id, sessions in deliveries.items():
            channel = self.get_channel(channel_id)
            if channel is None:
                channel = await self.fetch_channel(channel_id)
            await channel.send(self.format_session_infos(sessions))

    def format_session_infos(self, session_infos: List[SessionInfo]) -> str:
        formatted_string = ""
        for info in session_infos:
            formatted_string += f"@everyone 🏐 {info.sport_title} on 📅 {info.day} {info.datetime} at 🕙 {info.hour}: {info.num_spots} available in 🏫 {info.room} !!\n"

        return formatted_string
