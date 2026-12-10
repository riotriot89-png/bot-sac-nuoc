import asyncio
import json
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
            db.execute("CREATE TABLE IF NOT EXISTS giveaway_config (guild INTEGER PRIMARY KEY, event_channel INTEGER, result_channel INTEGER, style TEXT DEFAULT '{}')")
            if "emoji" not in [col[1] for col in db.execute("PRAGMA table_info(giveaways)")]:
                db.execute("ALTER TABLE giveaways ADD COLUMN emoji TEXT NOT NULL DEFAULT '🎉'")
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
        if row["status"]:
            e.title = ("[ĐÃ HỦY] " if row["status"] == 3 else "[ĐÃ KẾT THÚC] ") + row["title"]
            e.title = e.title[:256]
            e.color = discord.Color.dark_grey()
            e.add_field(name="Trạng thái", value="Đã hủy" if row["status"] == 3 else "Đã kết thúc", inline=False)
        else:
            e.add_field(name="Kết thúc", value=f'<t:{row["ends"]}:F> (<t:{row["ends"]}:R>)', inline=False)
        e.add_field(name="Số người trúng", value=str(row["winners"]))
        if not row["status"]:
            e.add_field(name="Cách tham gia", value=f"Thả reaction {row['emoji']}")
        if row["banner"]:
            e.set_image(url=row["banner"])
        if row["footer"]:
            e.set_footer(text=row["footer"])
        if row["status"]:
            e.add_field(name="Kết quả", value=row["result"][:1024] or "Đã kết thúc", inline=False)
        return e

    def settings(self, guild):
        rows = self.db("SELECT * FROM giveaway_config WHERE guild=?", (guild,))
        return dict(rows[0]) if rows else None

    @app_commands.command(description="Cài đặt kênh và giao diện minigame")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.choices(loai=[app_commands.Choice(name="Bài minigame",value="event"),app_commands.Choice(name="Thông báo kết quả",value="result")])
    async def setminigame(self, i: discord.Interaction, kenh_event: str=None, kenh_ketqua: str=None, loai: app_commands.Choice[str]=None, tieude: str=None, noidung: str=None, mau: str=None, banner: str=None, footer: str=None):
        await i.response.defer(ephemeral=True)
        async with self.lock:
            cfg = self.settings(i.guild_id) or {}
            ids = []
            for val,key in [(kenh_event,"event_channel"),(kenh_ketqua,"result_channel")]:
                if val and val.strip():
                    match = re.fullmatch(r"(?:<#(\d+)>|(\d+))",val.strip())
                    if not match:
                        return await i.followup.send("Nhập ID kênh hoặc #mention kênh.",ephemeral=True)
                    cid = int(match.group(1) or match.group(2))
                else:
                    cid = cfg.get(key)
                if not cid:
                    return await i.followup.send("Cần thiết lập cả hai kênh lần đầu.",ephemeral=True)
                try:
                    ch = i.guild.get_channel(cid) or await i.guild.fetch_channel(cid)
                except discord.HTTPException:
                    return await i.followup.send("Không tìm thấy kênh hoặc bot không có quyền.",ephemeral=True)
                if not isinstance(ch,discord.TextChannel):
                    return await i.followup.send("Chọn kênh văn bản hoặc thông báo.",ephemeral=True)
                perms = ch.permissions_for(i.guild.me)
                if not (perms.view_channel and perms.send_messages and perms.embed_links and (key!="event_channel" or (perms.add_reactions and perms.read_message_history))):
                    return await i.followup.send("Bot thiếu quyền tại kênh đã chọn.",ephemeral=True)
                ids.append(cid)
            styles = json.loads(cfg.get("style","{}"))
            kind = loai.value if loai else "event"
            s = styles.get(kind,{})
            for key,val in [("title",tieude),("description",noidung),("color",mau),("banner",banner),("footer",footer)]:
                if val and val.strip():
                    s[key] = "" if key=="banner" and val.lower()=="none" else val
            try:
                self.validate(s.get("title","MINIGAME BOOM VIỆT"),s.get("description",""),s.get("color","#5865F2"),s.get("banner",""),s.get("footer",""))
            except ValueError as e:
                return await i.followup.send(str(e),ephemeral=True)
            styles[kind]=s
            self.db("INSERT INTO giveaway_config (guild,event_channel,result_channel,style) VALUES (?,?,?,?) ON CONFLICT(guild) DO UPDATE SET event_channel=excluded.event_channel,result_channel=excluded.result_channel,style=excluded.style",(i.guild_id,*ids,json.dumps(styles,ensure_ascii=False)),True)
        await i.followup.send(f"Đã lưu cấu hình. Event: <#{ids[0]}> | Kết quả: <#{ids[1]}>",ephemeral=True)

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
    @app_commands.describe(thoigian="Thời gian đếm ngược: 1p, 30p, 2h, 1h30p", soluong="Số người trúng thưởng")
    async def minigame(self, i: discord.Interaction, thoigian: str, soluong: app_commands.Range[int,1,50], noidung: str, emoji: str="🎉"):
        cfg = self.settings(i.guild_id)
        if not cfg:
            return await i.response.send_message("Chạy /setminigame trước.", ephemeral=True)
        kenh = i.guild.get_channel(cfg["event_channel"])
        if not isinstance(kenh, discord.TextChannel):
            return await i.response.send_message("Kênh event không hợp lệ.", ephemeral=True)
        s = json.loads(cfg["style"]).get("event", {})
        tieude = s.get("title","MINIGAME BOOM VIỆT")
        noidung = noidung or s.get("description","Thả reaction để tham gia nhận quà!")
        mau = s.get("color","#5865F2")
        banner = s.get("banner","")
        footer = s.get("footer","BOOM VIỆT • Minigame")
        try:
            value = thoigian.strip().lower().replace(" ", "")
            match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)p)?", value)
            if not match or not any(match.groups()):
                raise ValueError("Nhập thời gian như 1p, 30p, 2h hoặc 1h30p.")
            seconds = int(match.group(1) or 0)*3600 + int(match.group(2) or 0)*60
            if not 60 <= seconds <= 30*86400:
                raise ValueError("Thời gian từ 1 phút đến 30 ngày.")
            ends = int(datetime.now(timezone.utc).timestamp() + seconds)
            if ends <= datetime.now(timezone.utc).timestamp():
                raise ValueError("Thời gian kết thúc phải ở tương lai.")
            color = self.validate(tieude,noidung,mau,banner,footer)
        except ValueError as e:
            return await i.response.send_message(f"Kiểm tra lại dữ liệu: {e}", ephemeral=True)
        await i.response.defer(ephemeral=True)
        emoji = emoji.strip()
        row = dict(emoji=emoji,title=tieude,description=noidung.replace("\\n","\n"),ends=ends,winners=soluong,color=color,banner=banner,footer=footer,status=0)
        msg = await kenh.send(content="@everyone", embed=self.embed(row), allowed_mentions=discord.AllowedMentions(everyone=True, users=False, roles=False))
        try:
            await msg.add_reaction(discord.PartialEmoji.from_str(emoji))
            self.db("INSERT INTO giveaways (message,guild,channel,ends,winners,title,description,color,banner,footer,emoji) VALUES (?,?,?,?,?,?,?,?,?,?,?)",(msg.id,i.guild_id,kenh.id,ends,soluong,tieude,row["description"],color,banner,footer,emoji),True)
        except discord.HTTPException:
            await msg.delete()
            return await i.followup.send("Emoji không hợp lệ hoặc bot không có quyền thêm reaction.",ephemeral=True)
        except Exception:
            await msg.delete()
            raise
        await i.followup.send(f"Đã tạo minigame: {msg.jump_url}\nID: `{msg.id}`", ephemeral=True)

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
            reaction = next((r for r in msg.reactions if str(r.emoji)==row["emoji"] or (getattr(r.emoji,"id",None) is not None and getattr(r.emoji,"id",None)==discord.PartialEmoji.from_str(row["emoji"]).id)),None)
            users = [u.id async for u in reaction.users(limit=None) if not u.bot] if reaction else []
            winners = random.SystemRandom().sample(users,min(len(users),row["winners"]))
            row["result"] = ", ".join(f"<@{u}>" for u in winners) or "Không có người tham gia hợp lệ."
            row["status"] = 1
            self.db("UPDATE giveaways SET status=1,result=? WHERE message=?",(row["result"],row["message"]),True)
        await msg.edit(embed=self.embed(row))
        cfg = self.settings(row["guild"])
        dest = ch
        s = {}
        if cfg:
            dest = self.bot.get_channel(cfg["result_channel"]) or await self.bot.fetch_channel(cfg["result_channel"])
            s = json.loads(cfg["style"]).get("result", {})
        e = discord.Embed(title=s.get("title","CHÚC MỪNG NGƯỜI TRÚNG THƯỞNG"),description=s.get("description","Chúc mừng những người chơi may mắn! Vui lòng liên hệ đội ngũ hỗ trợ để nhận quà.").replace("\\n","\n"),color=int(s.get("color","#57F287").lstrip("#"),16))
        e.add_field(name="Minigame",value=row["title"],inline=False)
        result = row["result"]
        while result:
            cut = len(result) if len(result)<=1024 else result.rfind(", ",0,1024)
            if cut<=0:
                cut=1024
            e.add_field(name="Người trúng thưởng",value=result[:cut],inline=False)
            result=result[cut:].lstrip(", ")
        if s.get("banner"):
            e.set_image(url=s["banner"])
        if s.get("footer"):
            e.set_footer(text=s["footer"])
        await dest.send(content=row["result"] if row["result"].startswith("<@") else None, embed=e, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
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
