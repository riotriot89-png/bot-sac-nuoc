import json
import math
import random
import re
import sqlite3
import time
import logging
from contextlib import closing
from pathlib import Path
import discord
from discord import app_commands
from discord.ext import commands

DB = Path.home() / "boomviet_levels.sqlite3"
log = logging.getLogger(__name__)

def threshold(level):
    return 10*(level-1)*level*(2*level-1)//6 + 10*level*(level-1) + 50*level

def level_of(xp, difficulty):
    lo, hi = 0, 1
    while threshold(hi)*difficulty <= xp:
        hi *= 2
    while hi-lo > 1:
        mid = (lo+hi)//2
        if threshold(mid)*difficulty <= xp:
            lo = mid
        else:
            hi = mid
    return lo

class Levels(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.locks = {}
        with closing(sqlite3.connect(DB)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS config(guild INTEGER PRIMARY KEY, data TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS xp(guild INTEGER, user INTEGER, points INTEGER DEFAULT 0, last REAL DEFAULT 0, content TEXT DEFAULT '', day INTEGER DEFAULT 0, earned INTEGER DEFAULT 0, PRIMARY KEY(guild,user))")

    def config(self, guild):
        with closing(sqlite3.connect(DB)) as db:
            row = db.execute("SELECT data FROM config WHERE guild=?", (guild,)).fetchone()
        return json.loads(row[0]) if row else {}

    def save(self, guild, c):
        with closing(sqlite3.connect(DB)) as db, db:
            db.execute("INSERT OR REPLACE INTO config VALUES (?,?)", (guild,json.dumps(c,ensure_ascii=False)))

    def points(self, guild, user):
        with closing(sqlite3.connect(DB)) as db:
            row = db.execute("SELECT points FROM xp WHERE guild=? AND user=?", (guild,user)).fetchone()
        return row[0] if row else 0

    def embed(self, member, level, xp, c):
        roles = c.get("roles", {})
        eligible = [int(k) for k in roles if int(k)<=level]
        role = member.guild.get_role(roles[str(max(eligible))]) if eligible else None
        def render(s):
            for k,v in {"user":member.mention,"name":member.display_name,"level":str(level),"xp":str(xp),"role":role.name if role else "Thành viên","server":member.guild.name}.items():
                s=s.replace("{"+k+"}",v)
            return s
        e=discord.Embed(title=render(c.get("title","CHÚC MỪNG THĂNG CẤP!"))[:256],description=render(c.get("description","Chúc mừng {user} đã đạt **Level {level}**!"))[:4096],color=c.get("color",0x00bfff))
        if c.get("avatar",True):
            e.set_thumbnail(url=member.display_avatar.url)
        if c.get("gif"):
            e.set_image(url=c["gif"])
        if c.get("footer"):
            e.set_footer(text=render(c["footer"])[:2048])
        return e

    async def roles(self, member, level, c):
        mapping=c.get("roles",{})
        eligible=[int(k) for k in mapping if int(k)<=level]
        target=mapping[str(max(eligible))] if eligible else None
        me=member.guild.me
        if not me or not me.guild_permissions.manage_roles:
            return
        remove=[r for r in member.roles if r.id in mapping.values() and r.id!=target and not r.managed and r<me.top_role]
        add=member.guild.get_role(target) if target else None
        try:
            if add and add not in member.roles and not add.managed and add<me.top_role:
                await member.add_roles(add,reason="BoomViet level")
            if remove:
                await member.remove_roles(*remove,reason="BoomViet level")
        except discord.HTTPException:
            log.exception("Level role update failed")

    @commands.Cog.listener()
    async def on_message(self, message):
        if not message.guild or message.author.bot or not isinstance(message.author,discord.Member) or message.webhook_id:
            return
        c=self.config(message.guild.id)
        if not c.get("enabled",True) or message.channel.id in c.get("excluded",[]) or getattr(message.channel,"parent_id",None) in c.get("excluded",[]):
            return
        content=" ".join(message.content.casefold().split())
        if len(re.sub(r"[^\w]","",content))<5 or content.startswith(("/","!","?","<@")):
            return
        now=time.time()
        day=int((now+7*3600)//86400)
        guild,user=message.guild.id,message.author.id
        with closing(sqlite3.connect(DB)) as db, db:
            row=db.execute("SELECT points,last,content,day,earned FROM xp WHERE guild=? AND user=?",(guild,user)).fetchone() or (0,0,"",0,0)
            old,last,previous,old_day,earned=row
            if now-last<30 or content==previous:
                return
            earned=earned if old_day==day else 0
            gain=min(random.randint(10,20),max(0,c.get("cap",1500)-earned))
            if not gain:
                return
            new=old+gain
            db.execute("INSERT OR REPLACE INTO xp VALUES (?,?,?,?,?,?,?)",(guild,user,new,now,content,day,earned+gain))
        difficulty=c.get("difficulty",2)
        before,after=level_of(old,difficulty),level_of(new,difficulty)
        if after>before:
            await self.roles(message.author,after,c)
            channel=message.guild.get_channel(c.get("channel",0))
            if channel and c.get("announce",True):
                try:
                    await channel.send(embed=self.embed(message.author,after,new,c),allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    log.exception("Level announcement failed")

    @app_commands.command(name="rank",description="Xem cấp độ và EXP")
    @app_commands.guild_only()
    async def rank(self, interaction:discord.Interaction, member:discord.Member=None):
        member=member or interaction.user
        c=self.config(interaction.guild_id)
        xp=self.points(interaction.guild_id,member.id)
        d=c.get("difficulty",2)
        lv=level_of(xp,d)
        start,end=threshold(lv)*d,threshold(lv+1)*d
        progress=(xp-start)/(end-start)
        with closing(sqlite3.connect(DB)) as db:
            rank=db.execute("SELECT COUNT(*)+1 FROM xp WHERE guild=? AND points>?",(interaction.guild_id,xp)).fetchone()[0]
        e=discord.Embed(title=f"LEVEL {lv} | {member.display_name}",description=f"Hạng #{rank} • Tổng EXP: {xp:,}\n\n"+("█"*int(progress*20)+"░"*(20-int(progress*20)))+f"\n{xp-start:,}/{end-start:,} EXP",color=0x00bfff)
        e.set_thumbnail(url=member.display_avatar.url)
        await interaction.response.send_message(embed=e,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="leaderboard",description="Top EXP máy chủ")
    @app_commands.guild_only()
    async def leaderboard(self, interaction:discord.Interaction, page:app_commands.Range[int,1,1000]=1):
        d=self.config(interaction.guild_id).get("difficulty",2)
        with closing(sqlite3.connect(DB)) as db:
            rows=db.execute("SELECT user,points FROM xp WHERE guild=? AND points>0 ORDER BY points DESC,user LIMIT 10 OFFSET ?",(interaction.guild_id,(page-1)*10)).fetchall()
        desc="\n".join(f"**{(page-1)*10+i}.** <@{u}> — Level {level_of(x,d)} | {x:,} EXP" for i,(u,x) in enumerate(rows,1)) or "Chưa có dữ liệu."
        await interaction.response.send_message(embed=discord.Embed(title=f"BẢNG XẾP HẠNG • Trang {page}",description=desc,color=0x00bfff),allowed_mentions=discord.AllowedMentions.none())

    setup_group=app_commands.Group(name="levelsetup",description="Quản lý hệ thống level",guild_only=True,default_permissions=discord.Permissions(manage_guild=True))

    @setup_group.command(name="settings",description="Cài kênh, độ khó, giới hạn EXP và bật tắt")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def settings(self, interaction:discord.Interaction, channel:discord.TextChannel=None, difficulty:app_commands.Range[int,1,20]=None, daily_cap:app_commands.Range[int,100,10000]=None, enabled:bool=None, announce:bool=None):
        c=self.config(interaction.guild_id)
        for k,v in {"channel":channel.id if channel else None,"difficulty":difficulty,"cap":daily_cap,"enabled":enabled,"announce":announce}.items():
            if v is not None:
                c[k]=v
        self.save(interaction.guild_id,c)
        await interaction.response.send_message(f"Đã lưu. Kênh: <#{c.get('channel',0)}> | Độ khó: {c.get('difficulty',2)} | EXP/ngày: {c.get('cap',1500)} | Bật: {c.get('enabled',True)} | Thông báo: {c.get('announce',True)}",ephemeral=True)

    @setup_group.command(name="embed",description="Chỉnh thông báo thăng cấp; bỏ trống để giữ nguyên")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def edit_embed(self, interaction:discord.Interaction, title:str=None, description:str=None, color:str=None, gif:str=None, footer:str=None, avatar:bool=None, clear_gif:bool=False):
        c=self.config(interaction.guild_id)
        for k,v in {"title":title,"description":description,"gif":gif,"footer":footer,"avatar":avatar}.items():
            if v is not None:
                c[k]=v
        if color is not None:
            if not re.fullmatch(r"#?[0-9a-fA-F]{6}",color):
                return await interaction.response.send_message("Mã màu HEX không hợp lệ.",ephemeral=True)
            c["color"]=int(color.lstrip("#"),16)
        if gif and not re.match(r"https?://[^\s]+$",gif):
            return await interaction.response.send_message("Link GIF không hợp lệ.",ephemeral=True)
        if clear_gif:
            c.pop("gif",None)
        self.save(interaction.guild_id,c)
        await interaction.response.send_message("Đã lưu embed.",embed=self.embed(interaction.user,30,10000,c),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @setup_group.command(name="role",description="Gán hoặc xóa role tại mốc level; bỏ role để xóa")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def role(self, interaction:discord.Interaction, level:app_commands.Range[int,0,1000], role:discord.Role=None):
        c=self.config(interaction.guild_id)
        mapping=c.setdefault("roles",{})
        if role:
            if role.is_default() or role.managed or role>=interaction.guild.me.top_role or role.permissions.administrator or role.permissions.manage_guild or role.permissions.manage_roles or role.permissions.ban_members or role.permissions.kick_members:
                return await interaction.response.send_message("Chỉ chọn role cấp bậc thường, nằm dưới role bot.",ephemeral=True)
            mapping[str(level)]=role.id
        else:
            mapping.pop(str(level),None)
        self.save(interaction.guild_id,c)
        await interaction.response.send_message("Đã lưu mốc role. Áp dụng khi thành viên lên cấp tiếp theo hoặc được chỉnh EXP.",ephemeral=True)

    @setup_group.command(name="autoroles",description="Tự tạo và thiết lập 10 role cấp bậc BoomViet")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def autoroles(self, interaction:discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild=interaction.guild
        me=guild.me
        if not me or not me.guild_permissions.manage_roles:
            return await interaction.followup.send("Bot cần quyền Manage Roles.",ephemeral=True)
        c=self.config(guild.id)
        mapping=c.setdefault("roles",{})
        presets=[(1,"Tân Binh Làng Boom",0x95a5a6),(5,"Cư Dân Làng Boom",0x2ecc71),(10,"Chiến Binh Bóng Nước",0x3498db),(20,"Cao Thủ Làng Boom",0x1abc9c),(30,"Bậc Thầy Bóng Nước",0x9b59b6),(40,"Siêu Chiến Binh",0xe67e22),(50,"Chiến Binh Truyền Thuyết",0xe74c3c),(70,"Huyền Thoại Làng Boom",0xe84393),(90,"Thần Thoại BoomViet",0xf1c40f),(100,"Huyền Thoại Bất Tử",0xff4545)]
        results=[]
        for level,name,color in presets:
            key=str(level)
            role=guild.get_role(mapping.get(key,0))
            if role and not role.managed and role<me.top_role and not role.permissions.value:
                results.append(f"Lv {level}: giữ nguyên {role.name}")
                continue
            try:
                role=await guild.create_role(name=name,colour=discord.Colour(color),permissions=discord.Permissions.none(),reason="BoomViet level ranks")
                mapping[key]=role.id
                self.save(guild.id,c)
                results.append(f"Lv {level}: {role.name}")
            except discord.HTTPException:
                results.append(f"Lv {level}: tạo thất bại")
        await interaction.followup.send("\\n".join(results).replace("\\n","\n"),ephemeral=True)

    @setup_group.command(name="exclude",description="Bật hoặc bỏ loại trừ kênh khỏi tính EXP")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def exclude(self, interaction:discord.Interaction, channel:discord.TextChannel, excluded:bool=True):
        c=self.config(interaction.guild_id)
        ids=set(c.get("excluded",[]))
        if excluded:
            ids.add(channel.id)
        else:
            ids.discard(channel.id)
        c["excluded"]=list(ids)
        self.save(interaction.guild_id,c)
        await interaction.response.send_message("Đã lưu.",ephemeral=True)

    @setup_group.command(name="exp",description="Cộng hoặc trừ EXP; bật reset để đặt về 0")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def edit_exp(self, interaction:discord.Interaction, member:discord.Member, amount:app_commands.Range[int,-100000000,100000000]=0, reset:bool=False):
        await interaction.response.defer(ephemeral=True)
        guild=interaction.guild_id
        old=self.points(guild,member.id)
        new=0 if reset else max(0,old+amount)
        with closing(sqlite3.connect(DB)) as db, db:
            db.execute("INSERT INTO xp(guild,user,points) VALUES (?,?,?) ON CONFLICT(guild,user) DO UPDATE SET points=excluded.points",(guild,member.id,new))
        c=self.config(guild)
        await self.roles(member,level_of(new,c.get("difficulty",2)),c)
        await interaction.followup.send(f"EXP: {old:,} → {new:,}",ephemeral=True)

    @setup_group.command(name="preview",description="Xem thử thông báo lên cấp")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def preview(self, interaction:discord.Interaction):
        await interaction.response.send_message(embed=self.embed(interaction.user,30,10000,self.config(interaction.guild_id)),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

async def setup(bot):
    await bot.add_cog(Levels(bot))
