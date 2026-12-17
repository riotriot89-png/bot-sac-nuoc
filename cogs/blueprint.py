"""Create-only, reviewed Discord guild layouts."""
import asyncio
import io
import json
import logging
import re
import unicodedata
from pathlib import Path

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

SAMPLE = Path(__file__).with_name("mau-server.json")
MAX_BYTES = 128 * 1024
LOG = logging.getLogger(__name__)
NO_PING = discord.AllowedMentions.none()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "JSON có khóa trùng.")
    return obj


def fields(obj, keys, path):
    require(isinstance(obj, dict), f"{path} cần là một đối tượng.")
    extra = set(obj) - set(keys.split())
    require(not extra, f"{path} có trường lạ {sorted(extra)!r}")


def string(value, path, limit=100):
    require(isinstance(value, str) and 0 < len(value) <= limit and value == value.strip(),
            f"{path} phải có 1–{limit} ký tự, không có khoảng trắng ở hai đầu.")
    require(not any(unicodedata.category(c) in ('Cc', 'Cs', 'Zl', 'Zp') or
                    (unicodedata.category(c) == 'Cf' and c != '\u200d') for c in value),
            f"{path} chứa ký tự điều khiển hoặc ẩn.")
    return value


def key(name):
    return unicodedata.normalize("NFC", name).casefold()


def name_of(obj, seen, path):
    name = string(obj.get("name"), path + ".name")
    require(key(name) not in seen, f"{path} trùng tên {name}.")
    seen.add(key(name))
    return name


def number(obj, field, maximum, path):
    n = obj.get(field, 0)
    require(type(n) is int and 0 <= n <= maximum,
            f"{path}.{field} cần số nguyên từ 0 đến {maximum}.")


def parse(raw):
    require(len(raw) <= MAX_BYTES, "Tệp vượt quá 128 KiB.")
    try:
        doc = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON sai ở dòng {exc.lineno}, cột {exc.colno}.") from exc
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("Dùng JSON UTF-8, tránh lồng quá sâu.") from exc
    fields(doc, "version roles categories", "JSON")
    require(type(doc.get("version")) is int and doc["version"] == 1, "Cần version = 1.")
    roles = doc.setdefault("roles", [])
    cats = doc.get("categories")
    require(isinstance(roles, list) and len(roles) <= 50, "roles cần là danh sách tối đa 50 mục.")
    require(isinstance(cats, list) and 1 <= len(cats) <= 50, "Cần 1–50 danh mục.")
    seen = set()
    for i, r in enumerate(roles):
        p = f"roles[{i}]"
        fields(r, "name color hoist", p)
        require(key(name_of(r, seen, p)) not in ("@everyone", "@here"), f"{p} là tên dành riêng.")
        require(re.fullmatch(r"#[a-fA-F0-9]{6}", str(r.get("color", "#000000"))),
                f"{p}.color cần dạng #RRGGBB.")
        require(type(r.get("hoist", False)) is bool, f"{p}.hoist cần true/false.")
    names = {r["name"] for r in roles}
    seen = set()
    for i, cat in enumerate(cats):
        p = f"categories[{i}]"
        fields(cat, "name access channels", p)
        name_of(cat, seen, p)
        if "access" in cat:
            access = cat["access"]
            require(isinstance(access, list) and access and
                    all(isinstance(x, str) and x in names for x in access) and
                    len(access) == len(set(access)), f"{p}.access cần tên role có trong roles, không trùng.")
        channels = cat.get("channels")
        require(isinstance(channels, list) and 1 <= len(channels) <= 50, f"{p} cần 1–50 kênh.")
        local = set()
        for j, ch in enumerate(channels):
            q = f"{p}.channels[{j}]"
            fields(ch, "name type topic slowmode readonly limit", q)
            n = name_of(ch, local, q)
            require(ch.get("type") in ("text", "voice"), f"{q}.type cần text hoặc voice.")
            if ch["type"] == "text":
                require(not any(c.isspace() for c in n) and n == n.lower(),
                        f"{q} dùng chữ thường và dấu - thay khoảng trắng.")
                require("limit" not in ch and type(ch.get("readonly", False)) is bool,
                        f"{q} không dùng limit, readonly cần true/false.")
                if "topic" in ch:
                    string(ch["topic"], q + ".topic", 1024)
                number(ch, "slowmode", 21600, q)
            else:
                fields(ch, "type name limit", q)
                number(ch, "limit", 99, q)
    return doc


def match(items, name):
    found = [item for item in items if key(item.name) == key(name)]
    require(len(found) <= 1, f"Nhiều mục trùng tên {name}. Hãy đổi tên trước.")
    return found[0] if found else None


def plan(doc, roles, channels):
    # Include Discord IDs in the review so a replacement requires confirmation again.
    rows = []
    def record(item, kind, spec):
        state = f"Giữ #{item.id}" if item else "Tạo"
        rows.append(f"{state} | {kind} | {json.dumps(spec, ensure_ascii=False)}")
    nr = nc = 0
    for r in doc["roles"]:
        item = match(roles, r["name"])
        require(not item or not item.managed, f"Role {r['name']} do tích hợp quản lý.")
        nr += int(item is None)
        record(item, "role", r)
    for cat in doc["categories"]:
        parent = match([x for x in channels if x.type == discord.ChannelType.category], cat["name"])
        record(parent, "danh mục", {k:v for k,v in cat.items() if k != "channels"})
        nc += int(parent is None)
        children = [x for x in channels if x.category_id == parent.id] if parent else []
        added = 0
        for ch in cat["channels"]:
            item = match(children, ch["name"])
            require(not item or item.type.name == ch["type"], f"Kênh {ch['name']} khác loại.")
            added += int(item is None)
            record(item, "  kênh", ch)
        require(len(children) + added <= 50, f"{cat['name']} vượt 50 kênh.")
        nc += added
    require(len(roles) + nr <= 250 and len(channels) + nc <= 500, "Vượt giới hạn role hoặc kênh.")
    return nr + nc, "\n".join(rows)


def overwrites(guild, roles, cat, readonly=False):
    rules = {}
    everyone = discord.PermissionOverwrite()
    if "access" in cat:
        everyone.view_channel = False
        for name in cat["access"]:
            rules[roles[name]] = discord.PermissionOverwrite(view_channel=True)
    if readonly:
        everyone.send_messages = False
        everyone.send_messages_in_threads = False
        everyone.create_public_threads = False
        everyone.create_private_threads = False
    if not everyone.is_empty():
        rules[guild.default_role] = everyone
        rules[guild.me] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
    return rules


async def create(guild, doc, roles, channels, actor, done):
    reason = f"/thietke by {actor}"
    mapped = {}
    for r in doc["roles"]:
        role = match(roles, r["name"])
        if not role:
            role = await guild.create_role(name=r["name"], permissions=discord.Permissions.none(),
                colour=discord.Colour(int(r.get("color", "#000000")[1:], 16)),
                hoist=r.get("hoist", False), reason=reason)
            done.append(role.id)
        mapped[r["name"]] = role
    for cat in doc["categories"]:
        parent = match([x for x in channels if x.type == discord.ChannelType.category], cat["name"])
        if parent is None:
            parent = await guild.create_category(cat["name"], reason=reason,
                overwrites=overwrites(guild, mapped, cat))
            done.append(parent.id)
        children = [x for x in channels if x.category_id == parent.id]
        for ch in cat["channels"]:
            if match(children, ch["name"]):
                continue
            args = dict(name=ch["name"], category=parent, reason=reason,
                        overwrites=overwrites(guild, mapped, cat, ch.get("readonly", False)))
            if ch["type"] == "text":
                result = await guild.create_text_channel(**args, topic=ch.get("topic"),
                                                         slowmode_delay=ch.get("slowmode", 0))
            else:
                result = await guild.create_voice_channel(**args, user_limit=ch.get("limit", 0))
            done.append(result.id)
            require(key(result.name) == key(ch["name"]),
                    f"Discord đổi tên {ch['name']} thành {result.name}. Cập nhật JSON trước khi chạy lại.")


async def review(guild, doc):
    me = guild.me
    require(me is not None, "Chưa xác định được quyền bot.")
    perms = me.guild_permissions
    require(perms.manage_roles and perms.manage_channels and perms.view_channel and perms.send_messages,
            "Bot cần Manage Roles, Manage Channels, View Channels và Send Messages.")
    roles, channels = await asyncio.gather(guild.fetch_roles(), guild.fetch_channels())
    report = plan(doc, roles, channels)
    for cat in doc["categories"]:
        parent = match([x for x in channels if x.type == discord.ChannelType.category], cat["name"])
        if not parent:
            continue
        children = [x for x in channels if x.category_id == parent.id]
        if all(match(children, ch["name"]) for ch in cat["channels"]):
            continue
        mapped = {name: match(roles, name) for name in cat.get("access", [])}
        expected = overwrites(guild, mapped, cat) if all(mapped.values()) else None
        require(expected is not None and parent.overwrites == expected,
                f"Quyền danh mục {parent.name} khác mẫu. Hãy dùng tên danh mục mới.")
    return report, roles, channels


def admin(i):
    return i.guild is not None and i.user.guild_permissions.administrator


def error_text(exc):
    if isinstance(exc, ValueError):
        return discord.utils.escape_markdown(str(exc).encode("utf8", "replace").decode())[:1000]
    if isinstance(exc, discord.HTTPException):
        return f"Discord HTTP {exc.status}, mã {exc.code}. Kiểm tra quyền bot và giới hạn máy chủ."
    return "Lỗi kết nối hoặc xử lý. Kiểm tra nhật ký bot trước khi thử lại."


class Confirm(discord.ui.View):
    def __init__(self, user, guild, doc, report, lock):
        super().__init__(timeout=180)
        self.user_id = user
        self.guild_id = guild
        self.doc = doc
        self.report = report
        self.lock = lock
        self.used = False

    async def interaction_check(self, i):
        if i.user.id == self.user_id and i.guild_id == self.guild_id and admin(i):
            return True
        await i.response.send_message("Chỉ quản trị viên đã gửi mẫu được xác nhận.", ephemeral=True)
        return False

    @discord.ui.button(label="Áp dụng", style=discord.ButtonStyle.success)
    async def apply_layout(self, i, button):
        if self.used or self.lock.locked():
            return await i.response.send_message("Đang xử lý hoặc đã dùng bản xem trước.", ephemeral=True)
        self.used = True
        self.stop()
        done = []
        async with self.lock:
            await i.response.edit_message(content="Đang kiểm tra lại máy chủ…", view=None)
            try:
                report, roles, channels = await review(i.guild, self.doc)
                require(report == self.report, "Máy chủ đã thay đổi. Chạy /thietke để xem lại.")
                require(admin(i), "Bạn cần quyền Administrator.")
                await i.edit_original_response(content=f"Đang tạo {report[0]} mục…")
                await create(i.guild, self.doc, roles, channels, self.user_id, done)
                msg = f"Đã tạo {len(done)} mục. Giữ nguyên các mục cũ."
            except Exception as exc:
                if not isinstance(exc, ValueError):
                    LOG.exception("Layout creation failed for guild %s", self.guild_id)
                msg = (f"Đã dừng. Xác nhận tạo được {len(done)} mục. {error_text(exc)}\n"
                       "Không tự xóa mục đã tạo. Kiểm tra rồi chạy lại /thietke để bổ sung phần thiếu.")
            await i.edit_original_response(content=msg, allowed_mentions=NO_PING)

    @discord.ui.button(label="Hủy", style=discord.ButtonStyle.secondary)
    async def cancel(self, i, button):
        if self.used:
            return await i.response.send_message("Bản xem trước đã được dùng.", ephemeral=True)
        self.used = True
        self.stop()
        await i.response.edit_message(content="Đã hủy. Máy chủ giữ nguyên.", view=None, attachments=[])


class Blueprint(commands.Cog):
    def __init__(self):
        self.locks = {}

    @app_commands.command(name="mausv", description="Tải JSON mẫu để thiết kế máy chủ")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def sample(self, i: discord.Interaction):
        await i.response.send_message("Chỉnh tên, màu và kênh rồi tải lên bằng /thietke.",
                                      file=discord.File(SAMPLE), ephemeral=True)

    @app_commands.command(name="thietke", description="Xem trước và tạo cấu trúc máy chủ từ JSON")
    @app_commands.describe(tep="Tệp .json UTF-8, tối đa 128 KiB")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def design(self, i: discord.Interaction, tep: discord.Attachment):
        if not admin(i):
            return await i.response.send_message("Cần quyền Administrator.", ephemeral=True)
        await i.response.defer(ephemeral=True, thinking=True)
        try:
            require(tep.filename.lower().endswith(".json") and tep.size <= MAX_BYTES,
                    "Chọn tệp .json tối đa 128 KiB.")
            doc = parse(await tep.read())
            report, _, _ = await review(i.guild, doc)
        except (ValueError, discord.DiscordException, aiohttp.ClientError, asyncio.TimeoutError) as exc:
            return await i.edit_original_response(content=error_text(exc), allowed_mentions=NO_PING)
        count, details = report
        view = None
        if count:
            lock = self.locks.setdefault(i.guild_id, asyncio.Lock())
            view = Confirm(i.user.id, i.guild_id, doc, report, lock)
        message = (f"**{discord.utils.escape_markdown(i.guild.name)}** · {len(doc['roles'])} role · "
                   f"{len(doc['categories'])} danh mục · "
                   f"{sum(len(c['channels']) for c in doc['categories'])} kênh\n"
                   f"**Sẽ tạo {count} mục.** Mục trùng tên giữ nguyên cả quyền và cài đặt. "
                   "Role cũ có trong access sẽ cho người đang giữ role xem kênh mới. "
                   "Không có access nghĩa là dùng quyền máy chủ.\n")
        tree = []
        for cat in doc["categories"]:
            access = ", ".join(cat.get("access", [])) or "quyền máy chủ"
            tree.append(f"{cat['name']}  [{access}]")
            for ch in cat["channels"]:
                kind = "#" if ch["type"] == "text" else "◖"
                flag = " · chỉ đọc" if ch.get("readonly") else ""
                tree.append(f"  {kind} {ch['name']}{flag}")
        outline = "\n".join(tree).replace("`", "ˋ")
        if len(outline) > 750:
            outline = outline[:747] + "…"
        message += f"```\n{outline}\n```\n"
        if count:
            message += "Kiểm tra tệp chi tiết trước khi xác nhận trong 3 phút."
        await i.edit_original_response(content=message, view=view, allowed_mentions=NO_PING,
            attachments=[discord.File(io.BytesIO(details.encode()), filename="xem-truoc.txt")])


async def setup(bot):
    await bot.add_cog(Blueprint())
