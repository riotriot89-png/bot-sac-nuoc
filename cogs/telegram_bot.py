import asyncio
import logging
import os

import aiohttp
from discord.ext import commands

log = logging.getLogger(__name__)


class TelegramBot(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.task = None

    async def cog_load(self):
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if token:
            self.task = asyncio.create_task(self.poll(token))
        else:
            log.info("Telegram disabled: TELEGRAM_BOT_TOKEN not configured")

    async def cog_unload(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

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


async def setup(bot):
    await bot.add_cog(TelegramBot(bot))
