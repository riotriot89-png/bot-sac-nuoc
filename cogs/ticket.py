import asyncio
import json
import re
import sqlite3
from pathlib import Path
from contextlib import closing

import discord
from discord import app_commands
from discord.ext import commands

DB = Path.home() / "boom_tickets.sqlite3"
OPTIONS = ["Báo lỗi game", "Hỗ trợ tài khoản", "Hỗ trợ nạp thẻ", "Báo cáo người chơi", "Góp ý và vấn đề khác"]


class Panel(discord.ui.View):
    def __init__(self, cog, options=None):
        super().__init__(timeout=None)
        self.cog = cog
        if options:
            self.select.options = [discord.SelectOption(label=x) for x in options]

    @discord.ui.select(custom_id="boom:ticket:create", placeholder="Chọn danh mục hỗ trợ", options=[discord.SelectOption(label=x) for x in OPTIONS])
    async def select(self, interaction, select):
        await self.cog.open_ticket(interaction, select.values[0])


class SaveStyle(discord.ui.View):
    def __init__(self, cog, owner, style):
        super().__init__(timeout=300)
        self.cog, self.owner, self.style = cog, owner, style

    @discord.ui.button(label="Lưu thay đổi", style=discord.ButtonStyle.success)
    async def save(self, i, button):
        if i.user.id != self.owner or not i.permissions.manage_guild:
            return await i.response.send_message("Không có quyền.", ephemeral=True)
        await i.response.defer(ephemeral=True)
        async with self.cog.lock:
            row = self.cog.query("SELECT channel,message FROM ticket_panel WHERE guild=?", (i.guild_id,))
            if row:
                try:
                    ch = i.guild.get_channel(row[0]) or await i.guild.fetch_channel(row[0])
                    msg = await ch.fetch_message(row[1])
                    await msg.edit(embed=self.cog.make_embed(self.style), view=Panel(self.cog, self.style["options"]))
                except discord.HTTPException:
                    return await i.followup.send("Không cập nhật được bảng cũ. Kiểm tra quyền bot hoặc chạy lại /setticket.", ephemeral=True)
            self.cog.query("INSERT OR REPLACE INTO ticket_style VALUES (?,?)", (i.guild_id,json.dumps(self.style, ensure_ascii=False)), True)
        self.stop()
        await i.edit_original_response(content="Đã lưu và cập nhật bảng." if row else "Đã lưu. Chạy /setticket để tạo bảng có giao diện mới.", view=None)

    @discord.ui.button(label="Hủy", style=discord.ButtonStyle.secondary)
    async def cancel(self, i, button):
        if i.user.id != self.owner:
            return await i.response.send_message("Không có quyền.", ephemeral=True)
        self.stop()
        await i.response.edit_message(content="Đã hủy.", view=None)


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
            CREATE TABLE IF NOT EXISTS ticket_style (guild INTEGER PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ticket_panel (guild INTEGER PRIMARY KEY, channel INTEGER, message INTEGER);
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
    async def setticket(self, i: discord.Interaction, kenh: discord.TextChannel, danh_muc: discord.CategoryChannel, role: discord.Role):
        if role.is_default():
            return await i.response.send_message("Chọn role hỗ trợ riêng.", ephemeral=True)
        await i.response.defer(ephemeral=True)
        self.query("INSERT OR REPLACE INTO config VALUES (?,?,?,?)", (i.guild_id, role.id, danh_muc.id, None), True)
        s = self.style(i.guild_id)
        msg = await kenh.send(embed=self.make_embed(s), view=Panel(self, s["options"]))
        self.query("INSERT OR REPLACE INTO ticket_panel VALUES (?,?,?)", (i.guild_id, kenh.id, msg.id), True)
        await i.followup.send("Đã thiết lập bảng ticket.", ephemeral=True)

    def style(self, guild):
        s = dict(title="TRUNG TÂM HỖ TRỢ BOOM VIỆT", description="Chọn danh mục bên dưới để tạo phiếu hỗ trợ riêng tư.", color=0x5865F2, banner="", thumbnail="", footer="BOOM VIỆT • Hỗ trợ người chơi", welcome="Vui lòng mô tả vấn đề.", options=OPTIONS)
        row = self.query("SELECT data FROM ticket_style WHERE guild=?", (guild,))
        if row:
            s.update(json.loads(row[0]))
        return s

    def make_embed(self, s):
        e = discord.Embed(title=s["title"], description=s["description"], color=s["color"])
        if s["footer"]:
            e.set_footer(text=s["footer"])
        if s["banner"]:
            e.set_image(url=s["banner"])
        if s["thumbnail"]:
            e.set_thumbnail(url=s["thumbnail"])
        return e

    @app_commands.command(description="Tùy chỉnh và xem trước bảng ticket")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def ticketembed(self, i: discord.Interaction, tieude: str = None, noidung: str = None, mau: str = None, banner: str = None, thumbnail: str = None, footer: str = None, chaomung: str = None, danhmuc: str = None):
        s = self.style(i.guild_id)
        for key, value, limit in [("title",tieude,256),("description",noidung,3500),("footer",footer,1000),("welcome",chaomung,3000)]:
            if value is not None:
                if len(value) > limit:
                    return await i.response.send_message(f"Nội dung quá dài: {key}.", ephemeral=True)
                s[key] = value.replace("\\n", "\n")
        if mau is not None:
            if not re.fullmatch(r"#?[0-9a-fA-F]{6}", mau):
                return await i.response.send_message("Màu phải có dạng #5865F2.", ephemeral=True)
            s["color"] = int(mau.lstrip("#"), 16)
        for key, value in [("banner",banner),("thumbnail",thumbnail)]:
            if value is not None:
                if value.lower() == "none":
                    s[key] = ""
                elif re.fullmatch(r"https?://[^\s]+", value) and len(value) <= 2048:
                    s[key] = value
                else:
                    return await i.response.send_message("Ảnh cần URL HTTP/HTTPS hoặc none để xóa.", ephemeral=True)
        if danhmuc is not None:
            opts = [x.strip() for x in danhmuc.split("|") if x.strip()]
            if not 1 <= len(opts) <= 25 or any(len(x)>100 for x in opts) or len(set(opts)) != len(opts):
                return await i.response.send_message("Nhập 1–25 danh mục khác nhau, cách nhau bằng |.", ephemeral=True)
            s["options"] = opts
        await i.response.send_message("Xem trước bảng ticket. Danh mục: " + discord.utils.escape_markdown(" | ".join(s["options"]))[:1500], embed=self.make_embed(s), view=SaveStyle(self, i.user.id, s), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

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
                await ch.send(f"{i.user.mention} {role.mention}", embed=discord.Embed(title=f"PHIẾU HỖ TRỢ #{num:04d}", description=f"Danh mục: **{kind}**\n{self.style(i.guild_id)['welcome']}\nKhông gửi mật khẩu hoặc OTP.", color=self.style(i.guild_id)["color"]), view=self.controls, allowed_mentions=discord.AllowedMentions(users=True, roles=True, everyone=False))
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
            await i.followup.send("Đang đóng ticket.", ephemeral=True)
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
