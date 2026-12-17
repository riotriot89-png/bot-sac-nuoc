import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from discord.ext import commands

from cogs.blueprint import SAMPLE, Confirm, create, parse, plan, review


class FakeGuild:
    def __init__(self):
        self.id = 987
        self.me = Mock(guild_permissions=discord.Permissions.all())
        self.default_role = Mock()
        self.roles = []
        self.channels = []

    async def fetch_roles(self):
        return list(self.roles)

    async def fetch_channels(self):
        return list(self.channels)

    async def create_role(self, **kwargs):
        role = Mock(id=len(self.roles)+1, managed=False, permissions=kwargs["permissions"])
        role.name = kwargs["name"]
        self.roles.append(role)
        return role

    async def add(self, name, kind, overwrites, category=None, **kwargs):
        obj = SimpleNamespace(id=len(self.channels)+10, name=name, type=kind,
                              overwrites=overwrites, category_id=category.id if category else None)
        self.channels.append(obj)
        return obj

    async def create_category(self, name, **kwargs):
        return await self.add(name, discord.ChannelType.category, **kwargs)

    async def create_text_channel(self, **kwargs):
        return await self.add(kind=discord.ChannelType.text, **kwargs)

    async def create_voice_channel(self, **kwargs):
        return await self.add(kind=discord.ChannelType.voice, **kwargs)


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.doc = parse(SAMPLE.read_bytes())
        self.g = FakeGuild()

    def test_bad_data(self):
        for data in (b'{"version":1,"version":1}', b'[]', b'\xff', b'{'*140000, b'{'):
            with self.assertRaises(ValueError):
                parse(data)
        for where, attr, val in [
            ("role", "administrator", True), ("cat", "access", []),
            ("cat", "access", ["Unknown"]), ("channel", "type", "news"),
            ("channel", "readonly", 1), ("channel", "slowmode", 21601),
            ("channel", "name", "📣・thông-báo"), ("role", "name", "@everyone")
        ]:
            doc = json.loads(SAMPLE.read_bytes())
            cat = doc["categories"][0]
            obj = dict(role=doc["roles"][0], cat=cat, channel=cat["channels"][0])[where]
            obj[attr] = val
            with self.subTest(attr=attr), self.assertRaises(ValueError):
                parse(json.dumps(doc).encode())

    async def apply(self):
        report, roles, channels = await review(self.g, self.doc)
        done = []
        await create(self.g, self.doc, roles, channels, 42, done)
        self.assertEqual(report[0], len(done))
        return len(done)

    async def test_apply_and_repeat(self):
        self.assertEqual(await self.apply(), 11)
        self.assertEqual(await self.apply(), 0)
        self.assertEqual(self.g.roles[0].permissions.value, 0)
        for channel in self.g.channels[-3:]:
            self.assertFalse(channel.overwrites[self.g.default_role].view_channel)
            self.assertTrue(channel.overwrites[self.g.roles[0]].view_channel)
        self.assertFalse(self.g.channels[1].overwrites[self.g.default_role].send_messages)
        self.assertFalse(self.g.channels[1].overwrites[self.g.default_role].create_public_threads)

    async def test_resume_private(self):
        await self.apply()
        self.g.channels.pop()
        self.assertEqual(await self.apply(), 1)
        self.g.channels.pop()
        del self.doc["categories"][-1]["access"]
        with self.assertRaises(ValueError):
            await self.apply()

    async def test_ambiguous_role(self):
        await self.apply()
        with self.assertRaises(ValueError):
            plan(self.doc, self.g.roles*2, [])

    async def test_register(self):
        async with commands.Bot(command_prefix="!", intents=discord.Intents.none()) as bot:
            await bot.load_extension("cogs.blueprint")
            self.assertEqual({x.name for x in bot.tree.get_commands()}, {"thietke", "mausv"})
            cmd = bot.tree.get_command("thietke")
            self.assertTrue(cmd.guild_only and cmd.default_permissions.administrator)
            self.assertEqual(cmd.parameters[0].type, discord.AppCommandOptionType.attachment)

    async def test_confirmation(self):
        report, _, _ = await review(self.g, self.doc)
        view = Confirm(7, self.g.id, self.doc, report, asyncio.Lock())
        i = Mock(guild=self.g, guild_id=self.g.id, edit_original_response=AsyncMock(),
                 response=AsyncMock(), user=Mock(id=8, guild_permissions=discord.Permissions.all()))
        self.assertFalse(await view.interaction_check(i))
        i.user.id = 7
        self.assertTrue(await view.interaction_check(i))
        i.user.guild_permissions = discord.Permissions.none()
        self.assertFalse(await view.interaction_check(i))
        i.user.guild_permissions = discord.Permissions.all()
        await self.g.create_role(name=self.doc["roles"][0]["name"], permissions=discord.Permissions.none())
        await view.apply_layout.callback(i)
        self.assertEqual(self.g.channels, [])
        self.assertIn("thay đổi", i.edit_original_response.call_args.kwargs["content"])

    async def test_cancel(self):
        view = Confirm(7, self.g.id, self.doc, None, asyncio.Lock())
        i = Mock(response=AsyncMock())
        await view.cancel.callback(i)
        await view.apply_layout.callback(i)
        self.assertTrue(view.is_finished())
        i.response.send_message.assert_awaited_once()
