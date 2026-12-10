import asyncio
import html
import io
import sqlite3
from pathlib import Path
from contextlib import closing

import discord
from discord import app_commands
from discord.ext import commands

DB = Path.home() / "boom_tickets.sqlite3"
OPTIONS = ["Báo lỗi game", "Hỗ trợ tài khoản", "Hỗ trợ nạp thẻ", "Báo cáo người chơi", "Góp ý và vấn đề khác"]


class Panel(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.select(custom_id="boom:ticket:create", placeholder="Chọn danh mục hỗ trợ", options=[discord.SelectOption(label=x) for x in OPTIONS])
    async def select(self, interaction, select):
        await self.cog.open_ticket(interaction, select.values[0])


class Controls(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Tiếp nhận", style=discord.ButtonStyle.success, custom_id="boom:ticket:claim")
    async def claim(self, interaction, button):
        await self.cog.claim(interaction)

    @discord.ui.button(label="Đóng ticket", style=discord.ButtonStyle.danger, custom_id="boom:ticket:close")
    async def close(self, interaction, button):
        await self.cog.close_ticket(interaction)


class Ticket(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()
        with closing(sqlite3.connect(DB)) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS config (guild INTEGER PRIMARY KEY, role INTEGER, category INTEGER, log INTEGER);
            CREATE TABLE IF NOT EXISTS tickets (id INTEGER PRIMARY KEY AUTOINCREMENT, guild INTEGER, owner INTEGER, channel INTEGER UNIQUE, kind TEXT, staff INTEGER, closed INTEGER DEFAULT 0);
            """)
            db.commit()
        self.panel = Panel(self)
        self.controls = Controls(self)

    async def cog_load(self):
        self.bot.add_view(self.panel)
        self.bot.add_view(self.controls)

    def cog_unload(self):
        self.panel.stop()
        self.controls.stop()

    def query(self, sql, args=(), write=False):
        with closing(sqlite3.connect(DB)) as db:
            cur = db.execute(sql, args)
            if write:
                db.commit()
                return cur.lastrowid
            return cur.fetchone()

    def config(self, guild):
        return self.query("SELECT role, category, log FROM config WHERE guild=?", (guild,))

    def ticket(self, i):
        return self.query("SELECT id, owner, staff FROM tickets WHERE guild=? AND channel=? AND closed=0", (i.guild_id, i.channel_id))

    def staff(self, i):
        cfg = self.config(i.guild_id)
        return i.permissions.manage_guild or bool(cfg and any(r.id == cfg[0] for r in getattr(i.user, "roles", [])))

    @app_commands.command(description="Thiết lập bảng tạo ticket và đội hỗ trợ")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def setticket(self, i: discord.Interaction, kenh: discord.TextChannel, danh_muc: discord.CategoryChannel, role: discord.Role, log: discord.TextChannel):
        if role.is_default() or kenh.id == log.id or log.permissions_for(i.guild.default_role).view_channel:
            return await i.response.send_message("Chọn role hỗ trợ riêng và kênh log riêng tư.", ephemeral=True)
        await i.response.defer(ephemeral=True)
        self.query("INSERT OR REPLACE INTO config VALUES (?,?,?,?)", (i.guild_id, role.id, danh_muc.id, log.id), True)
        embed = discord.Embed(title="TRUNG TÂM HỖ TRỢ BOOM VIỆT", description="Bạn đang gặp vấn đề trong quá trình trải nghiệm game? Chọn danh mục bên dưới để tạo phiếu hỗ trợ riêng tư.", color=0x5865F2)
        embed.set_footer(text="BOOM VIỆT • Hỗ trợ người chơi")
        await kenh.send(embed=embed, view=self.panel)
        await i.followup.send("Đã thiết lập bảng ticket.", ephemeral=True)

    async def open_ticket(self, i, kind):
        await i.response.defer(ephemeral=True)
        async with self.lock:
            cfg = self.config(i.guild_id)
            if not cfg:
                return await i.followup.send("Ticket chưa được thiết lập.", ephemeral=True)
            role, category = i.guild.get_role(cfg[0]), i.guild.get_channel(cfg[1])
            if not role or not isinstance(category, discord.CategoryChannel):
                return await i.followup.send("Cấu hình ticket không còn hợp lệ.", ephemeral=True)
            old = self.query("SELECT channel FROM tickets WHERE guild=? AND owner=? AND closed=0", (i.guild_id, i.user.id))
            if old:
                if i.guild.get_channel(old[0]):
                    return await i.followup.send(f"Bạn đã có ticket: <#{old[0]}>", ephemeral=True)
                self.query("UPDATE tickets SET closed=1 WHERE channel=?", (old[0],), True)
            perms = {i.guild.default_role: discord.PermissionOverwrite(view_channel=False), i.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True), role: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True), i.guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, manage_channels=True)}
            ch = await i.guild.create_text_channel(f"ticket-{i.user.id}", category=category, overwrites=perms)
            try:
                num = self.query("INSERT INTO tickets (guild,owner,channel,kind) VALUES (?,?,?,?)", (i.guild_id,i.user.id,ch.id,kind), True)
                await ch.edit(name=f"ticket-{num:04d}")
                await ch.send(f"{i.user.mention} {role.mention}", embed=discord.Embed(title=f"PHIẾU HỖ TRỢ #{num:04d}", description=f"Danh mục: **{kind}**\nVui lòng mô tả vấn đề. Không gửi mật khẩu hoặc OTP.", color=0x5865F2), view=self.controls, allowed_mentions=discord.AllowedMentions(users=True, roles=True, everyone=False))
            except Exception:
                await ch.delete()
                self.query("UPDATE tickets SET closed=1 WHERE channel=?", (ch.id,), True)
                raise
            await i.followup.send(f"Đã tạo ticket: {ch.mention}", ephemeral=True)

    async def claim(self, i):
        async with self.lock:
            t = self.ticket(i)
            if not t or not self.staff(i):
                return await i.response.send_message("Bạn không có quyền tiếp nhận.", ephemeral=True)
            if t[2]:
                return await i.response.send_message(f"Đã được <@{t[2]}> tiếp nhận.", ephemeral=True)
            self.query("UPDATE tickets SET staff=? WHERE id=?", (i.user.id,t[0]), True)
            await i.response.send_message(f"Ticket được {i.user.mention} tiếp nhận.")

    async def close_ticket(self, i):
        await i.response.defer(ephemeral=True)
        async with self.lock:
            t = self.ticket(i)
            if not t or not (self.staff(i) or i.user.id == t[1]):
                return await i.followup.send("Bạn không có quyền đóng ticket.", ephemeral=True)
            cfg = self.config(i.guild_id)
            log = i.guild.get_channel(cfg[2]) if cfg else None
            if not log or log.permissions_for(i.guild.default_role).view_channel:
                return await i.followup.send("Kênh log riêng tư chưa hợp lệ; ticket chưa đóng.", ephemeral=True)
            parts = ['<!doctype html><meta charset="utf-8"><title>Ticket</title>']
            async for m in i.channel.history(limit=None, oldest_first=True):
                body = html.escape(m.content)
                attachments = " ".join(html.escape(a.url) for a in m.attachments)
                parts.append(f"<p><b>{html.escape(str(m.author))}</b> {m.created_at.isoformat()}<br>{body}<br>{attachments}</p>")
            data = "\n".join(parts).encode()
            await log.send(f"Ticket #{t[0]} • Người tạo: {t[1]} • Đóng bởi: {i.user.id}", file=discord.File(io.BytesIO(data), filename=f"ticket-{t[0]}.html"))
            await i.followup.send("Đã lưu lịch sử. Đang đóng ticket.", ephemeral=True)
            await i.channel.delete(reason="Ticket closed")
            self.query("UPDATE tickets SET closed=1 WHERE id=?", (t[0],), True)

    @app_commands.command(description="Đóng ticket hiện tại")
    @app_commands.guild_only()
    async def ticketclose(self, i: discord.Interaction):
        await self.close_ticket(i)

    @app_commands.command(description="Thêm thành viên vào ticket")
    @app_commands.guild_only()
    async def ticketadd(self, i: discord.Interaction, member: discord.Member):
        if not self.ticket(i) or not self.staff(i):
            return await i.response.send_message("Không có quyền.", ephemeral=True)
        await i.channel.set_permissions(member, view_channel=True, send_messages=True, read_message_history=True)
        await i.response.send_message(f"Đã thêm {member.mention}.")

    @app_commands.command(description="Xóa thành viên khỏi ticket")
    @app_commands.guild_only()
    async def ticketremove(self, i: discord.Interaction, member: discord.Member):
        t = self.ticket(i)
        if not t or not self.staff(i) or member.id == t[1] or member.bot:
            return await i.response.send_message("Không có quyền hoặc không thể xóa thành viên này.", ephemeral=True)
        await i.channel.set_permissions(member, overwrite=None)
        await i.response.send_message("Đã xóa quyền được thêm riêng của thành viên.")

    @app_commands.command(description="Đổi tên ticket")
    @app_commands.guild_only()
    async def ticketrename(self, i: discord.Interaction, ten: app_commands.Range[str, 1, 80]):
        if not self.ticket(i) or not self.staff(i):
            return await i.response.send_message("Không có quyền.", ephemeral=True)
        await i.channel.edit(name=ten)
        await i.response.send_message("Đã đổi tên.")

    @app_commands.command(description="Thống kê ticket")
    @app_commands.guild_only()
    async def ticketstats(self, i: discord.Interaction):
        if not self.staff(i):
            return await i.response.send_message("Không có quyền.", ephemeral=True)
        total, closed = self.query("SELECT COUNT(*), COALESCE(SUM(closed),0) FROM tickets WHERE guild=?", (i.guild_id,))
        await i.response.send_message(f"Tổng: {total} | Đang mở: {total-closed} | Đã đóng: {closed}", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Ticket(bot))
