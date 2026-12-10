import os
import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands


# Lưu ngoài thư mục code để giữ các câu trả lời qua mỗi lần VPS cập nhật.
DATABASE = Path.home() / "autoreplies.sqlite3"


class Bot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        self.role_jobs = set()
        super().__init__(command_prefix=commands.when_mentioned, intents=intents)

    async def setup_hook(self):
        with closing(sqlite3.connect(DATABASE)) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS autoreplies (
                    guild_id INTEGER NOT NULL,
                    keyword TEXT NOT NULL,
                    reply TEXT NOT NULL,
                    PRIMARY KEY (guild_id, keyword)
                )
            """)
            db.execute("CREATE TABLE IF NOT EXISTS member_roles (guild_id INTEGER PRIMARY KEY, role_id INTEGER NOT NULL)")
            db.commit()

        await self.load_extension("cogs.boomviet")
        await self.load_extension("cogs.ticket")
        await self.load_extension("cogs.giveaway")
        await self.tree.sync()

    async def on_ready(self):
        print(f"Bot online: {self.user}", flush=True)

    async def on_member_join(self, member):
        if member.bot:
            return
        with closing(sqlite3.connect(DATABASE)) as db:
            row = db.execute("SELECT role_id FROM member_roles WHERE guild_id=?", (member.guild.id,)).fetchone()
        role = member.guild.get_role(row[0]) if row else None
        if role and role.is_assignable() and role not in member.roles:
            try:
                await member.add_roles(role, reason="Automatic Member role")
            except discord.HTTPException as exc:
                print(f"Auto role {member.id}: {exc}", flush=True)

    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot:
            return

        keyword = message.content.strip().casefold()
        if not keyword:
            return

        with closing(sqlite3.connect(DATABASE)) as db:
            row = db.execute(
                "SELECT reply FROM autoreplies WHERE guild_id = ? AND keyword = ?",
                (message.guild.id, keyword),
            ).fetchone()

        if row:
            await message.channel.send(
                row[0],
                allowed_mentions=discord.AllowedMentions.none(),
            )


bot = Bot()


@bot.tree.command(description="Kiểm tra bot có đang hoạt động không")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("Pong!")


@bot.tree.command(description="Đặt câu trả lời tự động cho một từ khóa")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(
    tukhoa="Tin nhắn người dùng cần nhập để kích hoạt",
    noidung="Nội dung bot sẽ trả lời",
)
async def autoreply(
    interaction: discord.Interaction,
    tukhoa: app_commands.Range[str, 1, 200],
    noidung: app_commands.Range[str, 1, 2000],
):
    if not interaction.permissions.manage_guild:
        await interaction.response.send_message(
            "Bạn cần quyền Quản lý máy chủ để dùng lệnh này.",
            ephemeral=True,
        )
        return

    keyword = tukhoa.strip().casefold()
    reply = noidung.strip()
    if not keyword or not reply:
        await interaction.response.send_message(
            "Từ khóa và nội dung trả lời phải có chữ.",
            ephemeral=True,
        )
        return

    with closing(sqlite3.connect(DATABASE)) as db:
        db.execute(
            """
            INSERT INTO autoreplies (guild_id, keyword, reply)
            VALUES (?, ?, ?)
            ON CONFLICT (guild_id, keyword)
            DO UPDATE SET reply = excluded.reply
            """,
            (interaction.guild_id, keyword, reply),
        )
        db.commit()

    await interaction.response.send_message(
        "Đã lưu câu trả lời tự động.",
        ephemeral=True,
    )


@bot.tree.command(description="Xóa câu trả lời tự động theo từ khóa")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(tukhoa="Từ khóa cần xóa")
async def delautoreply(
    interaction: discord.Interaction,
    tukhoa: app_commands.Range[str, 1, 200],
):
    if not interaction.permissions.manage_guild:
        await interaction.response.send_message(
            "Bạn cần quyền Quản lý máy chủ để dùng lệnh này.", ephemeral=True
        )
        return

    keyword = tukhoa.strip().casefold()
    with closing(sqlite3.connect(DATABASE)) as db:
        cursor = db.execute(
            "DELETE FROM autoreplies WHERE guild_id = ? AND keyword = ?",
            (interaction.guild_id, keyword),
        )
        deleted = cursor.rowcount
        db.commit()

    await interaction.response.send_message(
        "Đã xóa câu trả lời tự động." if deleted else "Không tìm thấy từ khóa này.",
        ephemeral=True,
    )


@bot.tree.command(description="Cấp role Member cho toàn bộ thành viên và người mới")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def setrole(interaction: discord.Interaction, role: discord.Role):
    guild = interaction.guild
    if not guild.me.guild_permissions.manage_roles or not role.is_assignable():
        return await interaction.response.send_message("Bot cần quyền Manage Roles và role của bot phải nằm trên role được chọn.", ephemeral=True)
    if role.permissions.value & ~discord.Permissions(view_channel=True, send_messages=True, read_message_history=True, add_reactions=True, connect=True, speak=True, use_voice_activation=True, embed_links=True, attach_files=True, use_external_emojis=True, use_external_stickers=True, change_nickname=True, use_application_commands=True, send_messages_in_threads=True, create_public_threads=True, create_private_threads=True, stream=True, send_tts_messages=True, send_voice_messages=True).value:
        return await interaction.response.send_message("Role có quyền ngoài nhóm quyền thành viên thông thường. Hãy chọn role Member không có quyền quản trị.", ephemeral=True)
    if guild.id in bot.role_jobs:
        return await interaction.response.send_message("Đang cấp role, vui lòng chờ.", ephemeral=True)
    bot.role_jobs.add(guild.id)
    try:
        await interaction.response.defer(ephemeral=True)
        with closing(sqlite3.connect(DATABASE)) as db:
            db.execute("INSERT INTO member_roles VALUES (?,?) ON CONFLICT(guild_id) DO UPDATE SET role_id=excluded.role_id", (guild.id,role.id))
            db.commit()
        added = skipped = failed = 0
        try:
            async for member in guild.fetch_members(limit=None):
                if member.bot or role in member.roles:
                    skipped += 1
                    continue
                try:
                    await member.add_roles(role, reason="Member role setup")
                    added += 1
                except discord.HTTPException:
                    failed += 1
                await asyncio.sleep(0.3)
        except discord.HTTPException as exc:
            print(f"Member role enumeration: {exc}", flush=True)
            failed += 1
        summary = f"Cấp role: {added} | Bỏ qua: {skipped} | Lỗi: {failed}. Đã bật tự cấp role cho thành viên mới."
        print(f"Guild {guild.id}: {summary}", flush=True)
        try:
            await interaction.followup.send(summary, ephemeral=True)
        except discord.HTTPException:
            pass
    finally:
        bot.role_jobs.discard(guild.id)


bot.run(os.environ["DISCORD_TOKEN"])
