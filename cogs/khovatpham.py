import asyncio
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

ROOT = Path(__file__).resolve().parents[1] / "assets" / "vatpham"
DB = Path.home() / "autoreplies.sqlite3"
MACHINES = {"egg": "Đập Trứng", "regular": "Bing Bing thường", "coin": "Bing Bing Xu"}
CATEGORIES = ("Cánh", "Hiệu ứng", "Mũ & tóc", "Áo", "Tóc theo nhân vật",
              "Áo theo nhân vật", "Thú cưng", "Bóng nước", "Thẻ Vàng / EXP",
              "Vật phẩm trận", "Pháo mừng", "Hiệu ứng ô", "Đồ trang trí", "Cờ", "Nền ô")
log = logging.getLogger(__name__)


class Gallery(discord.ui.View):
    def __init__(self, machine):
        super().__init__(timeout=600)
        self.machine = machine
        self.lock = asyncio.Lock()
        self.menu = discord.ui.Select(
            placeholder="Chọn danh mục vật phẩm",
            options=[discord.SelectOption(label=name, value=str(n))
                     for n, name in enumerate(CATEGORIES, 1)])
        self.menu.callback = self.choose
        self.add_item(self.menu)

    async def choose(self, i):
        n = int(i.data["values"][0])
        await i.response.defer()
        async with self.lock:
            try:
                for option in self.menu.options:
                    option.default = option.value == str(n)
                path = ROOT / self.machine / f"{n:02}.png"
                with closing(discord.File(path, filename=f"{self.machine}-{n}.png")) as image:
                    await i.edit_original_response(
                        content=f"**{MACHINES[self.machine]} • {CATEGORIES[n-1]}**",
                        attachments=[image], view=self)
            except (OSError, discord.HTTPException):
                log.exception("Could not show item group")
                await i.followup.send("Không tải được ảnh. Bạn thử chọn lại nhé.", ephemeral=True)


class MachineButton(discord.ui.Button):
    def __init__(self, key):
        super().__init__(label=MACHINES[key], custom_id=f"bv:items:v1:{key}",
                         style=discord.ButtonStyle.primary)
        self.key = key

    async def callback(self, i):
        await i.response.send_message(f"**{self.label}** · Chọn danh mục bên dưới nhé.",
                                      view=Gallery(self.key), ephemeral=True)


class Panel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        for key in MACHINES:
            self.add_item(MachineButton(key))


class ItemPanel(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()
        self.panel = Panel()

    async def cog_load(self):
        with closing(sqlite3.connect(DB)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS item_panels(channel INTEGER PRIMARY KEY, message INTEGER)")
        self.bot.add_view(self.panel)

    async def cog_unload(self):
        self.panel.stop()

    @app_commands.command(name="setvatpham", description="Đăng hoặc sửa bảng tra cứu vật phẩm trong kênh")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(kenh="Mặc định là kênh hiện tại", tieude="Tiêu đề bảng",
                           noidung="Hướng dẫn trên bảng", banner="Ảnh hoặc GIF mới",
                           xoabanner="Gỡ banner đang dùng")
    async def configure(self, i: discord.Interaction, kenh: discord.TextChannel = None,
                        tieude: app_commands.Range[str, 1, 256] = None,
                        noidung: app_commands.Range[str, 1, 4096] = None,
                        banner: discord.Attachment = None, xoabanner: bool = False):
        channel = kenh or i.channel
        if not isinstance(channel, discord.TextChannel):
            return await i.response.send_message("Bạn chọn kênh văn bản nhé.", ephemeral=True)
        if banner and (xoabanner or (banner.content_type or "") not in
                       {"image/png", "image/jpeg", "image/gif", "image/webp"}):
            return await i.response.send_message("Chọn một ảnh PNG, JPG, GIF, WebP hoặc gỡ banner.", ephemeral=True)
        await i.response.defer(ephemeral=True)
        try:
            async with self.lock:
                msg = await self.publish(channel, tieude, noidung, banner, xoabanner)
        except discord.Forbidden:
            return await i.edit_original_response(content="Bot cần quyền xem kênh, đọc lịch sử, gửi tin, nhúng liên kết và đính kèm tệp.")
        except (discord.HTTPException, sqlite3.Error, OSError):
            log.exception("Failed to configure item panel")
            return await i.edit_original_response(content="Không cập nhật được bảng. Kiểm tra ảnh và nhật ký bot nhé.")
        await i.edit_original_response(content=f"Đã cập nhật [bảng vật phẩm]({msg.jump_url}).")

    async def publish(self, channel, title, description, banner, remove):
        with closing(sqlite3.connect(DB)) as db:
            row = db.execute("SELECT message FROM item_panels WHERE channel=?", (channel.id,)).fetchone()
        old = None
        if row:
            try:
                old = await channel.fetch_message(row[0])
            except discord.NotFound:
                pass
        previous = old.embeds[0] if old and old.embeds else None
        embed = discord.Embed(
            title=title or (previous and previous.title) or "🎁 KHO VẬT PHẨM BOOMVIET",
            description=description or (previous and previous.description) or
            "Bấm chọn máy rồi chọn danh mục để xem ảnh phần thưởng. Chỉ bạn thấy kết quả.",
            color=0x1487DB)
        files = []
        if banner:
            files = [await banner.to_file(filename="banner" + Path(banner.filename).suffix)]
        elif old and not remove:
            files = old.attachments
        if files:
            embed.set_image(url=f"attachment://{files[0].filename}")
        if old:
            return await old.edit(embed=embed, view=Panel(), attachments=files)
        msg = await channel.send(embed=embed, view=Panel(), files=files)
        with closing(sqlite3.connect(DB)) as db:
            db.execute("INSERT OR REPLACE INTO item_panels VALUES (?,?)", (channel.id, msg.id))
            db.commit()
        return msg


async def setup(bot):
    await bot.add_cog(ItemPanel(bot))
