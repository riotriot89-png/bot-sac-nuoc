import asyncio
import json
import re

import discord
from discord import app_commands
from discord.ext import commands

REASON = "Server builder /taokenh"
TYPES = {"text", "voice", "announcement", "forum"}
SAFE = {"view_channel", "send_messages", "read_message_history", "connect", "speak", "add_reactions", "attach_files", "embed_links", "send_messages_in_threads", "create_public_threads"}

def name(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 100 or value != value.strip():
        raise ValueError("Tên phải dài 1–100 ký tự, không có khoảng trắng thừa.")
    return value

def validate(data):
    if not isinstance(data, dict) or set(data) - {"roles", "categories"}:
        raise ValueError("JSON chỉ nhận roles và categories.")
    roles = data.get("roles", [])
    cats = data.get("categories", [])
    if not isinstance(roles, list) or not isinstance(cats, list):
        raise ValueError("roles/categories phải là mảng.")
    seen = set()
    for role in roles:
        if not isinstance(role, dict) or set(role) - {"name", "color", "permissions"}:
            raise ValueError("Role không hợp lệ.")
        n = name(role.get("name"))
        if n == "@everyone" or n in seen:
            raise ValueError("Role trùng hoặc bị cấm.")
        seen.add(n)
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", role.get("color", "#000000")):
            raise ValueError("Màu role phải là #RRGGBB.")
        p = role.get("permissions", [])
        if not isinstance(p, list) or any(x not in SAFE for x in p):
            raise ValueError("Quyền role không được hỗ trợ.")
    def overwrites(obj):
        p = obj.get("overwrites", {})
        if not isinstance(p, dict):
            raise ValueError("overwrites phải là object.")
        for target, flags in p.items():
            name(target)
            if not isinstance(flags, dict) or any(k not in SAFE or type(v) is not bool for k,v in flags.items()):
                raise ValueError("Quyền kênh không hợp lệ.")
    count = len(roles)
    seen = set()
    for cat in cats:
        if not isinstance(cat, dict) or set(cat) - {"name", "channels", "overwrites"}:
            raise ValueError("Category không hợp lệ.")
        n = name(cat.get("name"))
        if n in seen:
            raise ValueError("Category trùng.")
        seen.add(n)
        overwrites(cat)
        channels = cat.get("channels", [])
        if not isinstance(channels, list) or len(channels) > 50:
            raise ValueError("Tối đa 50 kênh mỗi category.")
        count += 1 + len(channels)
        local = set()
        for ch in channels:
            if not isinstance(ch, dict) or set(ch) - {"name", "type", "topic", "slowmode", "overwrites"}:
                raise ValueError("Kênh không hợp lệ.")
            n = name(ch.get("name"))
            t = ch.get("type", "text")
            if t not in TYPES or n in local:
                raise ValueError("Loại kênh sai hoặc tên trùng.")
            if t != "voice" and (n != n.lower() or any(c.isspace() for c in n)):
                raise ValueError("Tên kênh chữ phải viết thường, không có khoảng trắng.")
            local.add(n)
            topic = ch.get("topic", "")
            slow = ch.get("slowmode", 0)
            if not isinstance(topic, str) or len(topic) > 1024 or type(slow) is not int or not 0 <= slow <= 21600:
                raise ValueError("Topic hoặc slowmode không hợp lệ.")
            if t == "voice" and ("topic" in ch or "slowmode" in ch):
                raise ValueError("Kênh thoại không nhận topic/slowmode.")
            overwrites(ch)
    if not 1 <= count <= 100:
        raise ValueError("Mỗi lần tạo từ 1 đến 100 mục.")
    return roles, cats

class Confirm(discord.ui.View):
    def __init__(self, cog, user, data):
        super().__init__(timeout=120)
        self.cog, self.user, self.data = cog, user, data

    async def interaction_check(self, interaction):
        if interaction.user.id != self.user or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Không có quyền xác nhận.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Xác nhận tạo", style=discord.ButtonStyle.success)
    async def confirm(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Đang tạo cấu trúc server...", view=None)
        await self.cog.build(interaction, self.data)

    @discord.ui.button(label="Huỷ bỏ", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Đã huỷ.", view=None)

class JsonModal(discord.ui.Modal, title="Tạo server từ JSON"):
    source = discord.ui.TextInput(label="Dán nội dung JSON", style=discord.TextStyle.paragraph, max_length=4000, placeholder='{"categories": [...], "roles": [...]}')

    def __init__(self, cog):
        super().__init__(timeout=300)
        self.cog = cog

    async def on_submit(self, interaction):
        await self.cog.preview(interaction, self.source.value)

class DeleteChannels(discord.ui.Modal, title="Xác nhận xoá toàn bộ kênh"):
    confirm = discord.ui.TextInput(label="Nhập XOA TAT CA để xác nhận", max_length=20)

    def __init__(self, cog):
        super().__init__(timeout=120)
        self.cog = cog

    async def on_submit(self, interaction):
        guild = interaction.guild
        if interaction.user.id != guild.owner_id or self.confirm.value.strip().upper() != "XOA TAT CA":
            return await interaction.response.send_message("Đã huỷ.", ephemeral=True)
        if guild.id in self.cog.busy:
            return await interaction.response.send_message("Đang có tác vụ khác.", ephemeral=True)
        self.cog.busy.add(guild.id)
        try:
            await interaction.response.defer(ephemeral=True)
            channels = await guild.fetch_channels()
            keep = {interaction.channel_id, getattr(guild.rules_channel, "id", None), getattr(guild.public_updates_channel, "id", None), getattr(getattr(guild, "safety_alerts_channel", None), "id", None)}
            for channel in channels:
                if channel.id in keep and getattr(channel, "category_id", None):
                    keep.add(channel.category_id)
            deleted = 0
            failed = []
            for channel in sorted(channels, key=lambda c: isinstance(c, discord.CategoryChannel)):
                if channel.id in keep:
                    continue
                try:
                    await channel.delete(reason="Owner confirmed /xoakenh")
                    deleted += 1
                except discord.HTTPException as exc:
                    failed.append(f"{channel.name}: {exc}")
            await interaction.followup.send(f"Đã xoá {deleted} mục, lỗi {len(failed)}. Giữ kênh đang dùng và kênh Community bắt buộc.\n" + "\n".join(failed)[:1200], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        except Exception as exc:
            await interaction.followup.send(f"Lỗi xoá kênh: {type(exc).__name__}: {str(exc)[:500]}", ephemeral=True)
        finally:
            self.cog.busy.discard(guild.id)

class ServerBuilder(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.busy = set()

    @app_commands.command(name="taokenh", description="Dán JSON để tạo cấu trúc server")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def taokenh(self, interaction: discord.Interaction):
        if not interaction.user.guild_permissions.administrator:
            return await interaction.response.send_message("Chỉ Administrator được sử dụng.", ephemeral=True)
        await interaction.response.send_modal(JsonModal(self))

    @app_commands.command(name="xoakenh", description="Xoá kênh và danh mục cũ, giữ kênh thiết lập")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def xoakenh(self, interaction: discord.Interaction):
        if interaction.user.id != interaction.guild.owner_id:
            return await interaction.response.send_message("Chỉ chủ máy chủ được xoá hàng loạt.", ephemeral=True)
        await interaction.response.send_modal(DeleteChannels(self))

    async def preview(self, interaction, raw):
        if not interaction.user.guild_permissions.administrator:
            return await interaction.response.send_message("Chỉ Administrator được sử dụng.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        try:
            raw = raw.strip()
            if raw.startswith("```") and raw.endswith("```"):
                raw = raw.split("\n", 1)[1][:-3].strip()
            roles, cats = validate(json.loads(raw))
        except (ValueError, TypeError, IndexError) as exc:
            return await interaction.followup.send(f"JSON không hợp lệ: {str(exc)[:500]}", ephemeral=True)
        lines = ["Role: " + r["name"] for r in roles]
        for cat in cats:
            lines.append("Category: " + cat["name"])
            lines.extend("  " + c.get("type", "text") + ": " + c["name"] for c in cat.get("channels", []))
        preview = "\n".join(lines)
        await interaction.followup.send(f"**Xem trước: {len(lines)} mục**\n" + preview[:1600] + ("\n… (còn mục khác)" if len(preview)>1600 else "") + "\nKhông sửa/xoá mục đã có.", view=Confirm(self, interaction.user.id, (roles,cats)), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    async def build(self, interaction, data):
        guild = interaction.guild
        if guild.id in self.busy:
            return await interaction.followup.send("Server đang có một tác vụ tạo kênh.", ephemeral=True)
        self.busy.add(guild.id)
        created = skipped = 0
        errors = []
        try:
            me = guild.me
            if not me or not me.guild_permissions.manage_channels or not me.guild_permissions.manage_roles:
                raise ValueError("Bot cần Manage Channels và Manage Roles.")
            roles, cats = data
            existing_roles = await guild.fetch_roles()
            existing_channels = await guild.fetch_channels()
            mapping = {"@everyone": guild.default_role}
            for role in existing_roles:
                if role != guild.default_role:
                    if role.name in mapping:
                        mapping[role.name] = None
                    else:
                        mapping[role.name] = role
            targets = set(mapping) | {r["name"] for r in roles}
            for cat in cats:
                for obj in [cat, *cat.get("channels", [])]:
                    for target in obj.get("overwrites", {}):
                        if target not in targets or (target in mapping and mapping[target] is None):
                            raise ValueError("Role phân quyền không tồn tại hoặc trùng tên: " + target)
                if any(c.get("type") in {"announcement","forum"} for c in cat.get("channels", [])) and "COMMUNITY" not in guild.features:
                    raise ValueError("Server cần bật Community để tạo kênh thông báo/diễn đàn.")
            for spec in roles:
                n = spec["name"]
                if n in mapping:
                    skipped += 1
                    continue
                permissions = discord.Permissions.none()
                for p in spec.get("permissions", []):
                    setattr(permissions, p, True)
                role = await guild.create_role(name=n, colour=discord.Colour(int(spec.get("color","#000000")[1:],16)), permissions=permissions, reason=REASON)
                mapping[n] = role
                created += 1
            def perms(obj):
                return {mapping[k]: discord.PermissionOverwrite(**v) for k,v in obj.get("overwrites", {}).items()}
            for spec in cats:
                matches = [c for c in existing_channels if isinstance(c, discord.CategoryChannel) and c.name == spec["name"]]
                if len(matches)>1:
                    errors.append("Category trùng: " + spec["name"])
                    continue
                if matches:
                    cat = matches[0]
                    skipped += 1
                else:
                    cat = await guild.create_category(spec["name"], overwrites=perms(spec), reason=REASON)
                    created += 1
                for ch in spec.get("channels", []):
                    n,t = ch["name"],ch.get("type","text")
                    if any(c.category_id == cat.id and c.name == n for c in existing_channels if hasattr(c,"category_id")):
                        skipped += 1
                        continue
                    kw = {"category":cat,"reason":REASON}
                    if "overwrites" in ch:
                        kw["overwrites"] = perms(ch)
                    elif "overwrites" in spec:
                        kw["overwrites"] = perms(spec)
                    if t != "voice":
                        kw.update(topic=ch.get("topic",""), slowmode_delay=ch.get("slowmode",0))
                    try:
                        if t == "voice":
                            await guild.create_voice_channel(n, **kw)
                        elif t == "forum":
                            await guild.create_forum(n, **kw)
                        else:
                            await guild.create_text_channel(n, news=t=="announcement", **kw)
                        created += 1
                    except (discord.HTTPException, TypeError, ValueError) as exc:
                        errors.append(n + ": " + str(exc)[:150])
        except (discord.HTTPException, ValueError, TypeError) as exc:
            errors.append(str(exc)[:300])
        finally:
            self.busy.discard(guild.id)
        await interaction.followup.send(f"Đã tạo: {created} | Bỏ qua: {skipped} | Lỗi: {len(errors)}\n" + "\n".join(errors)[:1500], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

async def setup(bot):
    await bot.add_cog(ServerBuilder(bot))
