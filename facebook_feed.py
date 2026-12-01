"""Best-effort public Facebook feed. No login or access-control bypass."""
import asyncio
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
import re

import discord
from discord import app_commands
from discord.ext import tasks

GROUP = "1139628241889686"
URL = f"https://www.facebook.com/groups/{GROUP}/?sorting_setting=CHRONOLOGICAL"
DB = Path.home() / "facebook_feed.sqlite3"
log = logging.getLogger(__name__)


async def read_posts():
    from playwright.async_api import async_playwright
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            response = await page.goto(URL, wait_until="domcontentloaded", timeout=30000)
            if not response or response.status >= 400:
                raise RuntimeError("Facebook không cho truy cập")
            await page.locator('[role="article"]').first.wait_for(timeout=15000)
            for _ in range(3):
                await page.mouse.wheel(0, 1600)
                await page.wait_for_timeout(800)
            rows = await page.locator('[role="article"]').evaluate_all("""articles => articles.map(a => ({
                links: Array.from(a.querySelectorAll('a[href]'), x => x.href),
                text: Array.from(a.querySelectorAll('[data-ad-preview="message"], [data-ad-comet-preview="message"]'), x => x.innerText).join('\\n'),
                author: a.querySelector('h2,h3,h4,[role="heading"]')?.innerText || '',
                images: Array.from(a.querySelectorAll('img'), x => ({url:x.currentSrc, w:x.naturalWidth,h:x.naturalHeight}))
            }))""")
            posts = {}
            for row in rows:
                for link in row["links"]:
                    u = urlsplit(link)
                    if u.hostname not in ("www.facebook.com", "facebook.com", "m.facebook.com"):
                        continue
                    match = re.fullmatch(r"/groups/" + GROUP + r"/(?:posts|permalink)/(\d+)/?", u.path)
                    if not match:
                        continue
                    pid = match.group(1)
                    image = next((i["url"] for i in row["images"] if i["w"] >= 300 and i["h"] >= 200 and i["url"].startswith("https://")), None)
                    posts.setdefault(pid, (row["author"], row["text"], image))
                    break
            if not posts:
                raise RuntimeError("Không tìm thấy bài công khai; có thể Facebook yêu cầu đăng nhập hoặc đổi giao diện")
            return posts
        finally:
            await browser.close()


def install(bot):
    with closing(sqlite3.connect(DB)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS settings(guild INTEGER PRIMARY KEY, channel INTEGER NOT NULL, enabled INTEGER DEFAULT 0, seeded INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS seen(guild INTEGER, post TEXT, PRIMARY KEY(guild,post));
        """)
    state = {"status": "Chưa quét"}
    lock = asyncio.Lock()
    group = app_commands.Group(name="fb", description="Theo dõi Facebook công khai", guild_only=True, default_permissions=discord.Permissions(manage_guild=True))

    async def allowed(i):
        if i.guild_id and i.permissions.manage_guild:
            return True
        await i.response.send_message("Bạn cần quyền Quản lý máy chủ.", ephemeral=True)
        return False

    def embed(pid, post):
        author, body, image = post
        e = discord.Embed(title="Bài đăng Facebook", url=f"https://www.facebook.com/groups/{GROUP}/posts/{pid}/", description=body[:3900] or "Mở bài viết gốc để xem nội dung.", color=0x1877F2)
        if author:
            e.set_author(name=author[:256])
        if image:
            e.set_image(url=image)
        e.set_footer(text="Facebook • Bài đăng công khai")
        return e

    @tasks.loop(seconds=60)
    async def poll():
        try:
            with closing(sqlite3.connect(DB)) as db:
                configs = db.execute("SELECT guild,channel,seeded FROM settings WHERE enabled=1").fetchall()
            if not configs:
                return
            async with lock:
                posts = await read_posts()
            state["status"] = f"Quét được {len(posts)} bài hiển thị"
            for guild, channel, seeded in configs:
                try:
                    with closing(sqlite3.connect(DB)) as db:
                        if not seeded:
                            db.executemany("INSERT OR IGNORE INTO seen VALUES (?,?)", [(guild,p) for p in posts])
                            db.execute("UPDATE settings SET seeded=1 WHERE guild=?", (guild,))
                            db.commit()
                            continue
                        for pid, post in reversed(list(posts.items())):
                            current = db.execute("SELECT enabled,channel FROM settings WHERE guild=?", (guild,)).fetchone()
                            if current != (1,channel):
                                break
                            if db.execute("SELECT 1 FROM seen WHERE guild=? AND post=?", (guild,pid)).fetchone():
                                continue
                            target = bot.get_channel(channel) or await bot.fetch_channel(channel)
                            if getattr(target, "guild", None) is None or target.guild.id != guild:
                                raise RuntimeError("Kênh không hợp lệ")
                            await target.send(embed=embed(pid,post), allowed_mentions=discord.AllowedMentions.none())
                            db.execute("INSERT OR IGNORE INTO seen VALUES (?,?)", (guild,pid))
                            db.commit()
                except Exception as exc:
                    state["status"] = f"Lỗi gửi: {type(exc).__name__}"
                    log.warning("Facebook delivery failed: %s", type(exc).__name__)
        except Exception as exc:
            state["status"] = f"Lỗi quét: {type(exc).__name__}. Kiểm tra Chromium và quyền truy cập Facebook."
            log.warning("Facebook scan failed: %s", type(exc).__name__)

    @poll.before_loop
    async def ready():
        await bot.wait_until_ready()

    @group.command(name="setup", description="Chọn kênh nhận bài Facebook")
    async def setup(i: discord.Interaction, channel: discord.TextChannel):
        if not await allowed(i):
            return
        perms = channel.permissions_for(i.guild.me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links):
            await i.response.send_message("Bot thiếu quyền gửi tin hoặc Embed trong kênh.", ephemeral=True)
            return
        with closing(sqlite3.connect(DB)) as db:
            db.execute("INSERT INTO settings(guild,channel) VALUES (?,?) ON CONFLICT(guild) DO UPDATE SET channel=excluded.channel", (i.guild_id,channel.id))
            db.commit()
        await i.response.send_message(f"Đã chọn {channel.mention}. Dùng /fb start để bật.", ephemeral=True)

    @group.command(name="start", description="Bật theo dõi Facebook")
    async def start(i: discord.Interaction):
        if not await allowed(i):
            return
        with closing(sqlite3.connect(DB)) as db:
            cur = db.execute("UPDATE settings SET enabled=1 WHERE guild=?", (i.guild_id,))
            db.commit()
        await i.response.send_message("Đã bật; lần quét đầu chỉ ghi nhận bài hiện có." if cur.rowcount else "Dùng /fb setup trước.", ephemeral=True)

    @group.command(name="stop", description="Dừng theo dõi Facebook")
    async def stop(i: discord.Interaction):
        if not await allowed(i):
            return
        with closing(sqlite3.connect(DB)) as db:
            db.execute("UPDATE settings SET enabled=0 WHERE guild=?", (i.guild_id,))
            db.commit()
        await i.response.send_message("Đã dừng.", ephemeral=True)

    @group.command(name="status", description="Xem trạng thái theo dõi")
    async def status(i: discord.Interaction):
        if not await allowed(i):
            return
        with closing(sqlite3.connect(DB)) as db:
            row = db.execute("SELECT channel,enabled FROM settings WHERE guild=?", (i.guild_id,)).fetchone()
        await i.response.send_message((f"Kênh: <#{row[0]}> | {'Bật' if row[1] else 'Tắt'}" if row else "Chưa cài đặt") + "\n" + state["status"], ephemeral=True)

    @group.command(name="test", description="Thử đọc bài Facebook công khai")
    async def test(i: discord.Interaction):
        if not await allowed(i):
            return
        await i.response.defer(ephemeral=True)
        try:
            async with lock:
                posts = await read_posts()
            pid, post = next(iter(posts.items()))
            await i.followup.send(embed=embed(pid,post), ephemeral=True)
        except Exception as exc:
            await i.followup.send(f"Không đọc được Facebook: {type(exc).__name__}. Kiểm tra Playwright, Chromium và truy cập công khai.", ephemeral=True)

    bot.tree.add_command(group)
    poll.start()
