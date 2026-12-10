import asyncio
import random
import sqlite3
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from contextlib import closing

import discord
from discord import app_commands
from discord.ext import commands, tasks

DB = Path.home() / "boom_giveaways.sqlite3"
REACTION = "🎉"
VN = timezone(timedelta(hours=7))


class Giveaway(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()
        with closing(sqlite3.connect(DB)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS giveaways (
                message INTEGER PRIMARY KEY, guild INTEGER, channel INTEGER,
                ends INTEGER, winners INTEGER, title TEXT, description TEXT,
                color INTEGER, banner TEXT, footer TEXT, status INTEGER DEFAULT 0,
                result TEXT DEFAULT ''
            )""")
            db.commit()

    def db(self, sql, args=(), write=False):
        with closing(sqlite3.connect(DB)) as db:
            db.row_factory = sqlite3.Row
            cur = db.execute(sql, args)
            if write:
                db.commit()
                return
            return cur.fetchall()

    async def cog_load(self):
        self.scheduler.start()

    def cog_unload(self):
        self.scheduler.cancel()

    def embed(self, row):
        e = discord.Embed(title=row["title"], description=row["description"], color=row["color"])
        e.add_field(name="Kết thúc", value=f'<t:{row["ends"]}:F> (<t:{row["ends"]}:R>)', inline=False)
        e.add_field(name="Số người trúng", value=str(row["winners"]))
        e.add_field(name="Cách tham gia", value=f"Thả reaction {REACTION}")
        if row["banner"]:
            e.set_image(url=row["banner"])
        if row["footer"]:
            e.set_footer(text=row["footer"])
        if row["status"]:
            e.add_field(name="Kết quả", value=row["result"][:1024] or "Đã kết thúc", inline=False)
        return e

    def parse_time(self, value):
        return int(datetime.strptime(value, "%d/%m/%Y %H:%M").replace(tzinfo=VN).timestamp())

    def validate(self, title, description, color, banner, footer):
        if not title.strip() or len(title)>256 or len(description)>3500 or len(footer)>1000:
            raise ValueError("Tiêu đề hoặc nội dung không hợp lệ.")
        if not re.fullmatch(r"#?[0-9a-fA-F]{6}", color):
            raise ValueError("Màu phải có dạng #5865F2.")
        if banner and not re.fullmatch(r"https?://[^\s]+", banner):
            raise ValueError("Banner phải là URL ảnh hoặc GIF.")
        return int(color.lstrip("#"),16)

    @app_commands.command(description="Tạo minigame reaction phát quà")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.describe(ketthuc="Ngày giờ Việt Nam, DD/MM/YYYY HH:MM", soluong="Số người trúng thưởng")
    async def minigame(self, i: discord.Interaction, kenh: discord.TextChannel, ketthuc: str, soluong: app_commands.Range[int,1,50], tieude: str, noidung: str, mau: str="#5865F2", banner: str="", footer: str="BOOM VIỆT • Minigame"):
        try:
            ends = self.parse_time(ketthuc)
            if ends <= datetime.now(timezone.utc).timestamp():
                raise ValueError("Thời gian kết thúc phải ở tương lai.")
            color = self.validate(tieude,noidung,mau,banner,footer)
        except ValueError as e:
            return await i.response.send_message(f"Kiểm tra lại dữ liệu: {e}", ephemeral=True)
        await i.response.defer(ephemeral=True)
        row = dict(title=tieude,description=noidung.replace("\\n","\n"),ends=ends,winners=soluong,color=color,banner=banner,footer=footer,status=0)
        msg = await kenh.send(embed=self.embed(row), allowed_mentions=discord.AllowedMentions.none())
        try:
            await msg.add_reaction(REACTION)
            self.db("INSERT INTO giveaways (message,guild,channel,ends,winners,title,description,color,banner,footer) VALUES (?,?,?,?,?,?,?,?,?,?)",(msg.id,i.guild_id,kenh.id,ends,soluong,tieude,row["description"],color,banner,footer),True)
        except Exception:
            await msg.delete()
            raise
        await i.followup.send(f"Đã tạo minigame: {msg.jump_url}\nID: `{msg.id}`", ephemeral=True)

    @app_commands.command(description="Sửa embed hoặc thời gian minigame đang chạy")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def minigameedit(self, i: discord.Interaction, id_tinnhan: str, tieude: str=None, noidung: str=None, mau: str=None, banner: str=None, footer: str=None, ketthuc: str=None, soluong: app_commands.Range[int,1,50]=None):
        await i.response.defer(ephemeral=True)
        async with self.lock:
            rows = self.db("SELECT * FROM giveaways WHERE message=? AND guild=? AND status=0",(id_tinnhan,i.guild_id))
            if not rows:
                return await i.followup.send("Không tìm thấy minigame đang chạy.", ephemeral=True)
            row = dict(rows[0])
            if row["ends"] <= datetime.now(timezone.utc).timestamp():
                return await i.followup.send("Minigame đã hết giờ.", ephemeral=True)
            for key,val in [("title",tieude),("description",noidung),("banner",banner),("footer",footer),("winners",soluong)]:
                if val is not None and val != "":
                    row[key] = "" if key=="banner" and val.lower()=="none" else val
            try:
                row["color"] = self.validate(row["title"],row["description"],mau or f'{row["color"]:06x}',row["banner"],row["footer"])
                if ketthuc:
                    row["ends"] = self.parse_time(ketthuc)
                    if row["ends"] <= datetime.now(timezone.utc).timestamp():
                        raise ValueError("Thời gian phải ở tương lai.")
            except ValueError as e:
                return await i.followup.send(str(e), ephemeral=True)
            row["description"] = row["description"].replace("\\n","\n")
            ch = self.bot.get_channel(row["channel"]) or await self.bot.fetch_channel(row["channel"])
            msg = await ch.fetch_message(row["message"])
            await msg.edit(embed=self.embed(row))
            self.db("UPDATE giveaways SET title=?,description=?,color=?,banner=?,footer=?,ends=?,winners=? WHERE message=?",tuple(row[k] for k in ("title","description","color","banner","footer","ends","winners","message")),True)
        await i.followup.send("Đã cập nhật bài minigame.", ephemeral=True)

    @tasks.loop(seconds=15)
    async def scheduler(self):
        async with self.lock:
            for row in self.db("SELECT * FROM giveaways WHERE status IN (0,1) AND ends<=?",(int(datetime.now(timezone.utc).timestamp()),)):
                try:
                    await self.finish(dict(row))
                except discord.NotFound:
                    self.db("UPDATE giveaways SET status=3 WHERE message=?",(row["message"],),True)
                except Exception as e:
                    print(f"Giveaway {row['message']}: {e}", flush=True)

    @scheduler.before_loop
    async def before_scheduler(self):
        await self.bot.wait_until_ready()

    async def finish(self, row):
        ch = self.bot.get_channel(row["channel"]) or await self.bot.fetch_channel(row["channel"])
        msg = await ch.fetch_message(row["message"])
        if row["status"] == 0:
            reaction = next((r for r in msg.reactions if str(r.emoji)==REACTION),None)
            users = [u.id async for u in reaction.users(limit=None) if not u.bot] if reaction else []
            winners = random.SystemRandom().sample(users,min(len(users),row["winners"]))
            row["result"] = ", ".join(f"<@{u}>" for u in winners) or "Không có người tham gia hợp lệ."
            row["status"] = 1
            self.db("UPDATE giveaways SET status=1,result=? WHERE message=?",(row["result"],row["message"]),True)
        await msg.edit(embed=self.embed(row))
        await ch.send(f'Kết quả minigame **{discord.utils.escape_markdown(row["title"])}**: {row["result"]}\n{msg.jump_url}',allowed_mentions=discord.AllowedMentions(users=True,roles=False,everyone=False))
        self.db("UPDATE giveaways SET status=2 WHERE message=?",(row["message"],),True)

    @app_commands.command(description="Hủy minigame đang chạy")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def minigamecancel(self, i: discord.Interaction, id_tinnhan: str):
        await i.response.defer(ephemeral=True)
        async with self.lock:
            rows = self.db("SELECT * FROM giveaways WHERE message=? AND guild=? AND status=0",(id_tinnhan,i.guild_id))
            if not rows:
                return await i.followup.send("Không tìm thấy minigame đang chạy.",ephemeral=True)
            row = dict(rows[0])
            ch = self.bot.get_channel(row["channel"]) or await self.bot.fetch_channel(row["channel"])
            msg = await ch.fetch_message(row["message"])
            row.update(status=3,result="Minigame đã bị hủy.")
            await msg.edit(embed=self.embed(row))
            self.db("UPDATE giveaways SET status=3,result=? WHERE message=?",(row["result"],row["message"]),True)
        await i.followup.send("Đã hủy minigame.",ephemeral=True)


async def setup(bot):
    await bot.add_cog(Giveaway(bot))
