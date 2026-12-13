import asyncio
import logging
import os
import re
from pathlib import Path
import tempfile

import discord
from discord import app_commands

import aiohttp
from discord.ext import commands

log = logging.getLogger(__name__)


class TelegramBot(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.task = None
        self.lock = asyncio.Lock()
        self.token_path = Path.home() / '.config' / 'boomviet-telegram' / 'token'

    async def cog_load(self):
        try:
            token = self.token_path.read_text().strip()
        except OSError:
            token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if token:
            self.task = asyncio.create_task(self.poll(token))
        else:
            log.info("Telegram disabled: TELEGRAM_BOT_TOKEN not configured")

    async def cog_unload(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    telegram = app_commands.Group(name="telegram", description="Quản lý bot Telegram")

    @telegram.command(name="setup", description="Cấu hình token Telegram")
    async def setup_token(self, interaction: discord.Interaction):
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Chỉ chủ bot được sử dụng.", ephemeral=True)
            return
        await interaction.response.send_modal(TokenModal(self))

    async def configure(self, token):
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            return "Token không hợp lệ."
        async with self.lock:
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                    async with session.post("https://api.telegram.org/bot" + token + "/getMe") as response:
                        data = await response.json()
                        if not data.get("ok"):
                            return "Telegram từ chối token."
                self.token_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=self.token_path.parent)
                try:
                    with os.fdopen(fd, "w") as f:
                        f.write(token)
                    os.replace(tmp, self.token_path)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
            except Exception:
                return "Không thể xác minh hoặc lưu token. Kiểm tra kết nối và quyền ghi."
            await self.cog_unload()
            self.task = asyncio.create_task(self.poll(token))
            return "Đã xác minh và lưu token. Đang khởi chạy @" + data["result"]["username"] + ". Hãy thử /ping trên Telegram."

    async def poll(self, token):
        base = "https://api.telegram.org/bot" + token + "/"
        offset = None
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45)) as session:
            while True:
                try:
                    payload = {"timeout": 25, "allowed_updates": ["message"]}
                    if offset is not None:
                        payload["offset"] = offset
                    async with session.post(base + "getUpdates", json=payload) as response:
                        data = await response.json()
                        if not data.get("ok"):
                            log.warning("Telegram polling failed: HTTP %s", response.status)
                            await asyncio.sleep(15)
                            continue
                    for update in data.get("result", []):
                        offset = update["update_id"] + 1
                        msg = update.get("message", {})
                        chat = msg.get("chat", {})
                        if chat.get("type") != "private":
                            continue
                        command = msg.get("text", "").split(maxsplit=1)
                        if not command:
                            continue
                        name = command[0].split("@")[0]
                        if name in ("/start", "/help"):
                            reply = "Xin chào! Bot Telegram đã hoạt động.\n/start - Bắt đầu\n/help - Trợ giúp\n/ping - Kiểm tra kết nối"
                        elif name == "/ping":
                            reply = "Bot đang hoạt động."
                        else:
                            continue
                        async with session.post(base + "sendMessage", json={"chat_id": chat["id"], "text": reply}) as response:
                            if response.status != 200:
                                log.warning("Telegram send failed: HTTP %s", response.status)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    # Never log exceptions containing the token-bearing URL.
                    log.warning("Telegram connection failed; retrying")
                    await asyncio.sleep(10)


class TokenModal(discord.ui.Modal, title="Cấu hình Telegram"):
    token = discord.ui.TextInput(label="Token BotFather", max_length=200)

    def __init__(self, cog):
        super().__init__(timeout=180)
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        if not await self.cog.bot.is_owner(interaction.user):
            await interaction.response.send_message("Không có quyền.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.cog.configure(self.token.value.strip())
        await interaction.followup.send(result, ephemeral=True)


async def setup(bot):
    await bot.add_cog(TelegramBot(bot))
