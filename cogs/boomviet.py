import asyncio
import io
import json
import logging
import time
import unicodedata
from urllib.parse import urljoin, urlsplit
from html.parser import HTMLParser

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFont

BASE = "https://boomviet.com/client/"
TTL = 1800
log = logging.getLogger(__name__)


def normalize(value):
    return "".join(c for c in unicodedata.normalize("NFD", str(value).casefold().replace("đ", "d")) if not unicodedata.combining(c))


def asset_url(path):
    url = urljoin(BASE, path)
    p = urlsplit(url)
    if p.scheme != "https" or p.netloc != "boomviet.com" or not p.path.startswith("/client/"):
        raise ValueError("Invalid asset URL")
    return url


class InlineData(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "bst-data":
            self.active = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)


class BoomViet(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.cache = {}
        self.lock = asyncio.Lock()

    async def download(self, path, limit=20_000_000):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            async with session.get(asset_url(path), allow_redirects=False) as response:
                response.raise_for_status()
                if response.status != 200:
                    raise ValueError("Unexpected HTTP status")
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    data.extend(chunk)
                    if len(data) > limit:
                        raise ValueError("Resource too large")
                return bytes(data)

    async def data(self, key):
        async with self.lock:
            old = self.cache.get(key)
            if old and time.monotonic() - old[0] < TTL:
                return old[1], False
            try:
                try:
                    data = json.loads(await self.download("data/" + key + ".json"))
                except Exception:
                    if key != "bst":
                        raise
                    parser = InlineData()
                    parser.feed((await self.download(BASE)).decode("utf-8"))
                    data = json.loads("".join(parser.parts))
                required = ("may",) if key == "may" else ("nhan_vat", "pet")
                if not all(isinstance(data.get(k), list) for k in required):
                    raise ValueError("Unexpected catalog schema")
                self.cache[key] = (time.monotonic(), data)
                return data, False
            except Exception:
                log.exception("BoomViet catalog refresh failed")
                if old:
                    return old[1], True
                raise

    async def crop(self, art):
        entry = art["at"][0]
        raw = await self.download(entry.get("w") or entry["p"])
        def render():
            with Image.open(io.BytesIO(raw)) as im:
                x, y, w, h = (int(art[k]) for k in ("x", "y", "w", "h"))
                if min(x,y) < 0 or min(w,h) <= 0 or x+w > im.width or y+h > im.height:
                    raise ValueError("Invalid sprite bounds")
                frame = im.crop((x,y,x+w,y+h)).convert("RGBA")
                bounds = frame.getbbox()
                if bounds:
                    frame = frame.crop(bounds)
                scale = max(1, min(4, 320 // max(frame.size)))
                frame = frame.resize((frame.width*scale,frame.height*scale), Image.Resampling.NEAREST)
                out = io.BytesIO()
                frame.save(out, format="PNG")
                out.seek(0)
                return discord.File(out, filename="boomviet.png")
        return await asyncio.to_thread(render)

    async def showcase(self, machine):
        items = machine.get("bay", [])[:10]
        if not items:
            return None
        async def get_sprite(item):
            try:
                art = item.get("anh") if item.get("loai") == "pet" else item
                file = await self.crop(art)
                try:
                    with Image.open(file.fp) as im:
                        return im.convert("RGBA")
                finally:
                    file.close()
            except Exception:
                log.exception("Showcase sprite failed")
                return None
        # Bound concurrent requests to the game website.
        sem = asyncio.Semaphore(3)
        async def bounded(item):
            async with sem:
                return await get_sprite(item)
        sprites = await asyncio.gather(*(bounded(item) for item in items))
        if not any(sprite is not None for sprite in sprites):
            return None
        def render():
            canvas = Image.new("RGB", (1000, 400), "#10283e")
            draw = ImageDraw.Draw(canvas)
            font = ImageFont.load_default(size=22)
            for i, sprite in enumerate(sprites):
                x, y = (i % 5)*200, (i // 5)*200
                draw.rounded_rectangle((x+7,y+7,x+193,y+193),radius=14,fill="#173c59",outline="#37bdf8",width=2)
                if sprite is not None:
                    sprite.thumbnail((166,145), Image.Resampling.NEAREST)
                    canvas.paste(sprite,(x+(200-sprite.width)//2,y+12+(145-sprite.height)//2),sprite)
                draw.text((x+100,y+174),str(i+1),font=font,anchor="mm",fill="white")
            out = io.BytesIO()
            canvas.save(out,format="PNG")
            out.seek(0)
            return discord.File(out,filename="showcase.png")
        return await asyncio.to_thread(render)

    async def browse(self, interaction, category, query=""):
        await interaction.response.defer(thinking=True)
        try:
            data, stale = await self.data("may" if category in ("may","vatpham") else "bst")
            if category == "may":
                rows = [(m, None) for m in data["may"]]
            elif category == "vatpham":
                rows = [(it, m["ten"]) for m in data["may"] for it in m.get("bay", [])]
            else:
                rows = [(it, None) for it in data[category]]
            rows = [(it, source) for it, source in rows if normalize(query) in normalize(it.get("ten",""))]
            if not rows:
                await interaction.followup.send("Không tìm thấy kết quả.")
                return
            view = CatalogView(self, interaction.user.id, category, rows, stale)
            embed, file = await view.render()
            kwargs = {"embed":embed,"view":view,"wait":True}
            if file:
                kwargs["file"] = file
            view.message = await interaction.followup.send(**kwargs)
        except Exception:
            log.exception("BoomViet browse failed")
            await interaction.followup.send("Không tải được dữ liệu BoomViet. Vui lòng thử lại sau.")

    @app_commands.command(name="boomviet", description="Mở thư viện BoomViet")
    async def boomviet(self, interaction: discord.Interaction):
        view = discord.ui.View(timeout=180)
        for label, category in [("🥚 Đập Trứng","may:Đập Trứng"),("🎰 BingBing","may:Quay BingBing"),("💎 Bing Xu","may:Bing Xu"),("👤 Nhân vật","nhan_vat"),("🐾 Thú cưng","pet"),("🎁 Vật phẩm nổi bật","vatpham")]:
            button = discord.ui.Button(label=label, style=discord.ButtonStyle.primary)
            async def callback(i, cat=category):
                await self.browse(i, "may", cat.split(":",1)[1]) if cat.startswith("may:") else await self.browse(i, cat)
            button.callback = callback
            view.add_item(button)
        view.add_item(discord.ui.Button(label="Website",url=BASE))
        embed = discord.Embed(title="💧 THƯ VIỆN BOOM VIỆT",description="Chọn danh mục bên dưới để khám phá hình ảnh, chỉ số và phần thưởng.",color=0x2499F5)
        await interaction.response.send_message(embed=embed,view=view)

    @app_commands.command(name="daptrung", description="Xem phần thưởng Đập Trứng")
    async def daptrung(self, interaction: discord.Interaction):
        await self.browse(interaction, "may", "Đập Trứng")

    @app_commands.command(name="bingbing", description="Xem phần thưởng Quay BingBing")
    async def bingbing(self, interaction: discord.Interaction):
        await self.browse(interaction, "may", "Quay BingBing")

    @app_commands.command(name="bingxu", description="Xem phần thưởng Bing Xu")
    async def bingxu(self, interaction: discord.Interaction):
        await self.browse(interaction, "may", "Bing Xu")

    @app_commands.command(name="nhanvat", description="Tra cứu nhân vật và chỉ số")
    async def nhanvat(self, interaction: discord.Interaction, ten: str = ""):
        await self.browse(interaction,"nhan_vat",ten)

    @app_commands.command(name="thucung", description="Tra cứu thú cưng và kỹ năng")
    async def thucung(self, interaction: discord.Interaction, ten: str = ""):
        await self.browse(interaction,"pet",ten)

    @app_commands.command(name="vatpham", description="Tìm vật phẩm nổi bật trong máy quay")
    async def vatpham(self, interaction: discord.Interaction, ten: str = ""):
        await self.browse(interaction,"vatpham",ten)


class CatalogView(discord.ui.View):
    def __init__(self, cog, owner, category, rows, stale):
        super().__init__(timeout=300)
        self.cog, self.owner, self.category, self.rows, self.stale = cog, owner, category, rows, stale
        self.index = 0
        self.message = None
        self.busy = asyncio.Lock()
        self.poster = discord.ui.Button(label="Mở poster gốc", style=discord.ButtonStyle.link, url=BASE)
        if category == "may":
            self.add_item(self.poster)
        self.select = discord.ui.Select(placeholder="Chọn nhanh", row=1)
        self.select.callback = self.choose
        self.add_item(self.select)
        if category == "may":
            self.remove_item(self.prev)
            self.remove_item(self.next)
            self.remove_item(self.select)
            self.machine_buttons = []
            self.group = discord.ui.Select(placeholder="Chọn nhóm phần thưởng", row=0)
            self.group.options = [discord.SelectOption(label="Vật phẩm nổi bật", value="featured")]
            for i, q in enumerate(rows[0][0].get("nhom", [])[:24]):
                self.group.options.append(discord.SelectOption(label=str(q[0])[:100], value=str(i), description=f"{q[1]} vật phẩm"[:100]))
            self.group.callback = self.choose_group
            self.add_item(self.group)
            self.selected_group = "featured"
            self.poster.row = 1

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner:
            await interaction.response.send_message("Hãy dùng /boomviet để mở menu riêng.",ephemeral=True)
            return False
        return True

    def controls(self):
        if self.category == "may":
            for i, button in enumerate(self.machine_buttons):
                button.style = discord.ButtonStyle.primary if i == self.index else discord.ButtonStyle.secondary
                button.disabled = i == self.index
            return
        self.prev.disabled = self.index == 0
        self.next.disabled = self.index == len(self.rows)-1
        start = self.index // 25 * 25
        self.select.options = [discord.SelectOption(label=str(it.get("ten","Vật phẩm"))[:100],value=str(i),default=i==self.index) for i,(it,_) in enumerate(self.rows[start:start+25],start)]

    async def render(self):
        self.controls()
        it, source = self.rows[self.index]
        embed = discord.Embed(title=str(it.get("ten","BoomViet"))[:256],color=0xFFC928 if self.category=="may" else 0x2499F5,url=BASE)
        file = None
        art = None
        if self.category == "may":
            embed.description = str(it.get("ve",""))[:4096]
            embed.add_field(name="🎁 Nhóm phần thưởng",value="\n".join(f"**{q[0]}:** {q[1]}" for q in it.get("nhom",[]))[:1024] or "Chưa có dữ liệu",inline=False)
            embed.add_field(name="⭐ Vật phẩm nổi bật",value="\n".join(f"**{i+1}.** {x.get('ten','')}" for i,x in enumerate(it.get("bay",[])[:10]))[:1024] or "Chưa có dữ liệu",inline=False)
            poster = it.get("poster",{})
            self.poster.url = asset_url(poster.get("p") or poster["w"])
            if self.selected_group == "featured":
                file = await self.cog.showcase(it)
                if file:
                    embed.set_image(url="attachment://showcase.png")
            else:
                q = it["nhom"][int(self.selected_group)]
                embed.clear_fields()
                embed.add_field(name=str(q[0])[:256], value=f"**{q[1]} vật phẩm**", inline=False)
                embed.add_field(name="Danh sách đầy đủ", value="Website cung cấp danh sách nhóm trong poster tổng hợp. Bấm Mở poster gốc để xem toàn bộ ảnh và tên.", inline=False)
            for option in self.group.options:
                option.default = option.value == self.selected_group
        elif self.category == "nhan_vat":
            embed.description = str(it.get("mo_ta",""))[:4096]
            for key,label in [("bong","💧 Bóng nước"),("suc_no","💥 Sức nổ"),("toc_do","⚡ Tốc độ")]:
                v = it.get("chi_so",{}).get(key,[])
                if len(v)>=2:
                    embed.add_field(name=label,value=f"{v[0]} → {v[1]}")
            embed.add_field(name="Sở hữu",value="Miễn phí" if it.get("mien_phi") else "Cửa hàng")
            art = it.get("anh",{}).get("chop")
        elif self.category == "pet":
            for key,label in [("chu_dong","⚔️ Kỹ năng chủ động"),("bi_dong","🛡️ Kỹ năng bị động"),("nguon","📍 Nguồn sở hữu")]:
                embed.add_field(name=label,value="\n".join(map(str,it.get(key,[])))[:1024] or "Chưa có dữ liệu",inline=False)
            art = it.get("anh",{}).get("chop")
        else:
            embed.description = f"🎰 Máy quay: **{source}**\nVật phẩm trưng bày trên website."
            art = it.get("anh") if it.get("loai")=="pet" else it
        if art:
            try:
                file = await self.cog.crop(art)
                embed.set_thumbnail(url="attachment://boomviet.png")
            except Exception:
                log.exception("BoomViet sprite failed")
        embed.set_footer(text=f"BoomViet • {self.index+1}/{len(self.rows)}" + (" • Dữ liệu lưu tạm" if self.stale else " • Nguồn website"))
        return embed,file

    async def move(self, interaction, index):
        await interaction.response.defer()
        async with self.busy:
            self.index = max(0,min(len(self.rows)-1,index))
            try:
                embed,file = await self.render()
                await interaction.edit_original_response(embed=embed,view=self,attachments=[file] if file else [])
            except Exception:
                log.exception("Catalog navigation failed")
                await interaction.followup.send("Không thể mở mục này.",ephemeral=True)

    async def choose_group(self, interaction):
        self.selected_group = self.group.values[0]
        await self.move(interaction, 0)

    async def choose(self, interaction):
        await self.move(interaction,int(self.select.values[0]))

    @discord.ui.button(label="◀ Trước",style=discord.ButtonStyle.secondary)
    async def prev(self, interaction, button):
        await self.move(interaction,self.index-1)

    @discord.ui.button(label="Sau ▶",style=discord.ButtonStyle.primary)
    async def next(self, interaction, button):
        await self.move(interaction,self.index+1)

    async def on_timeout(self):
        for item in self.children:
            if not isinstance(item,discord.ui.Button) or item.url is None:
                item.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


async def setup(bot):
    await bot.add_cog(BoomViet(bot))
