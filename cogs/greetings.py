import json
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlparse
import discord
from discord import app_commands
from discord.ext import commands

DB = Path.home() / "boomviet_greetings.sqlite3"
KINDS = [app_commands.Choice(name="Welcome", value="welcome"), app_commands.Choice(name="Goodbye", value="goodbye")]

class Greetings(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        with closing(sqlite3.connect(DB)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS greetings (guild INTEGER, kind TEXT, config TEXT, PRIMARY KEY(guild, kind))")

    def get(self, guild, kind):
        with closing(sqlite3.connect(DB)) as db:
            row = db.execute("SELECT config FROM greetings WHERE guild=? AND kind=?", (guild, kind)).fetchone()
        return json.loads(row[0]) if row else {}

    def save(self, guild, kind, config):
        with closing(sqlite3.connect(DB)) as db, db:
            db.execute("INSERT OR REPLACE INTO greetings VALUES (?, ?, ?)", (guild, kind, json.dumps(config, ensure_ascii=False)))

    def embed(self, member, kind, config):
        def render(value):
            for key, replacement in {"user": member.mention, "name": member.display_name, "server": member.guild.name, "count": str(member.guild.member_count or 0)}.items():
                value = value.replace("{" + key + "}", replacement)
            return value
        welcome = kind == "welcome"
        e = discord.Embed(title=render(config.get("title", "Chào mừng đến BoomViet!" if welcome else "Hẹn gặp lại!"))[:256] or None,
                          description=render(config.get("description", "Chào {user}, bạn là thành viên của {server}!" if welcome else "{name} đã rời máy chủ."))[:4096] or None,
                          color=config.get("color", 0x3498db if welcome else 0x95a5a6))
        if config.get("avatar", True):
            e.set_thumbnail(url=member.display_avatar.url)
        if config.get("image"):
            e.set_image(url=config["image"])
        if config.get("footer"):
            e.set_footer(text=render(config["footer"])[:2048])
        return e

    @app_commands.command(name="setgreeting", description="Cấu hình welcome hoặc goodbye; bỏ trống để giữ nguyên")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.choices(kind=KINDS)
    async def configure(self, interaction: discord.Interaction, kind: str, channel: discord.TextChannel = None, title: str = None, description: str = None, color: str = None, gif: str = None, footer: str = None, avatar: bool = None, enabled: bool = None, clear_gif: bool = False):
        c = self.get(interaction.guild_id, kind)
        if channel is not None:
            c["channel"] = channel.id
        for key, value, limit in [("title", title, 256), ("description", description, 4096), ("footer", footer, 2048)]:
            if value is not None:
                if len(value) > limit:
                    return await interaction.response.send_message(f"{key} quá dài.", ephemeral=True)
                c[key] = value
        if color is not None:
            try:
                n = int(color.removeprefix("#"), 16)
                if not 0 <= n <= 0xffffff:
                    raise ValueError()
                c["color"] = n
            except ValueError:
                return await interaction.response.send_message("Màu phải là mã HEX, ví dụ #3498DB.", ephemeral=True)
        if gif is not None:
            try:
                u = urlparse(gif)
                if u.scheme not in ("https", "http") or not u.hostname or len(gif) > 2048:
                    raise ValueError()
            except ValueError:
                return await interaction.response.send_message("Cần URL ảnh/GIF trực tiếp hợp lệ.", ephemeral=True)
            c["image"] = gif
        if clear_gif:
            c.pop("image", None)
        if avatar is not None:
            c["avatar"] = avatar
        if enabled is not None:
            c["enabled"] = enabled
        self.save(interaction.guild_id, kind, c)
        await interaction.response.send_message("Đã lưu cấu hình. Dùng /previewgreeting để xem trước.", ephemeral=True)

    @app_commands.command(name="previewgreeting", description="Xem trước embed welcome hoặc goodbye")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.choices(kind=KINDS)
    async def preview(self, interaction: discord.Interaction, kind: str):
        await interaction.response.send_message(embed=self.embed(interaction.user, kind, self.get(interaction.guild_id, kind)), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    async def send(self, member, kind):
        if member.bot:
            return
        c = self.get(member.guild.id, kind)
        if not c.get("enabled", True) or not c.get("channel"):
            return
        channel = member.guild.get_channel(c["channel"])
        if channel is None:
            return
        try:
            await channel.send(embed=self.embed(member, kind, c), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            import logging
            logging.getLogger(__name__).exception("Greeting send failed")

    @commands.Cog.listener()
    async def on_member_join(self, member):
        await self.send(member, "welcome")

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        await self.send(member, "goodbye")

async def setup(bot):
    await bot.add_cog(Greetings(bot))
