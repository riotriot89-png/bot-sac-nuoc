import asyncio
import hashlib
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
from PIL import Image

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

    async def browse(self, interaction, category, query=""):
        await interaction.response.defer(thinking=True)
        try:
            data, stale = await self.data("may" if category in ("may","vatpham") else "bst")
            if category == "vatpham":
                machines={m["id"]:m for m in data["may"] if m["id"] in REWARD_LAYOUT}
                view=RewardPosterView(self,interaction.user.id,machines)
                embed,file=await view.render()
                view.message=await interaction.followup.send(embed=embed,file=file,view=view,wait=True)
                return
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
        for label, category in [("🎰 Máy quay","may"),("👤 Nhân vật","nhan_vat"),("🐾 Thú cưng","pet"),("🎁 Thư viện vật phẩm","vatpham")]:
            button = discord.ui.Button(label=label, style=discord.ButtonStyle.primary)
            async def callback(i, cat=category):
                await self.browse(i, cat)
            button.callback = callback
            view.add_item(button)
        view.add_item(discord.ui.Button(label="Website",url=BASE))
        embed = discord.Embed(title="💧 THƯ VIỆN BOOM VIỆT",description="Chọn danh mục bên dưới để khám phá hình ảnh, chỉ số và phần thưởng.",color=0x2499F5)
        await interaction.response.send_message(embed=embed,view=view)

    @app_commands.command(name="mayquay", description="Xem ba máy quay thưởng")
    async def mayquay(self, interaction: discord.Interaction):
        await self.browse(interaction,"may")

    @app_commands.command(name="nhanvat", description="Tra cứu nhân vật và chỉ số")
    async def nhanvat(self, interaction: discord.Interaction, ten: str = ""):
        await self.browse(interaction,"nhan_vat",ten)

    @app_commands.command(name="thucung", description="Tra cứu thú cưng và kỹ năng")
    async def thucung(self, interaction: discord.Interaction, ten: str = ""):
        await self.browse(interaction,"pet",ten)

    @app_commands.command(name="vatpham", description="Xem thư viện vật phẩm của ba máy quay")
    async def vatpham(self, interaction: discord.Interaction):
        await self.browse(interaction,"vatpham")



# Verified poster row geometry: (first y, item count, columns, row pitch, crop height).
REWARD_LAYOUT = {
    "dap_trung": ("6f15458018a4cb203798fbeeb0ea289dd4f7a9dcab9ece792d1f1ffcdea469eb",10708,
        [(306,32),(1172,55),(2530,26),(3232,17),(3770,36),(4800,20)],
        [(5370,9),(5862,5),(6140,4),(6418,23)],
        [(7376,10),(7650,33),(8152,38),(8768,70),(9726,66)]),
    "bingbing": ("db70e7a220a32a3ef14e17a7bea074ae137406e4a5b74a246483e6a657d0c767",10494,
        [(306,32),(1172,55),(2530,26),(3232,17),(3770,36),(4800,20)],
        [(5370,6),(5648,5),(5926,4),(6204,23)],
        [(7162,10),(7436,33),(7938,38),(8554,70),(9512,66)]),
    "bing_xu": ("631124a6ae69bc1cf87d3f7d99857aa902ec79b100116e5367babf8cfca923d9",15350,
        [(306,65),(1992,108),(4662,54),(6020,33),(6886,72),(8736,40)],
        [(9798,7),(10290,10),(10782,4),(11060,23)],
        [(12018,8),(12178,30),(12680,37),(13296,58),(14140,83)])
}

def reward_groups(mid):
    _,_,clothes,other,decor = REWARD_LAYOUT[mid]
    return {
        "Trang phục mới": [(n,*v,7,164,163) for n,v in zip(("Cánh","Hiệu ứng","Mũ & tóc","Áo","Tóc theo nhân vật","Áo theo nhân vật"),clothes)],
        **{n:[(n,*v,6,214,198)] for n,v in zip(("Thú cưng","Bóng nước","Thẻ Vàng/EXP","Vật phẩm trận"),other)},
        "Trang trí ô": [(n,*v,9,114,110) for n,v in zip(("Pháo mừng","Hiệu ứng ô","Đồ trang trí","Cờ","Nền ô"),decor)]
    }

class RewardPosterView(discord.ui.View):
    def __init__(self,cog,owner,machines):
        super().__init__(timeout=300)
        self.cog,self.owner,self.machines=cog,owner,machines
        self.mid="dap_trung"
        self.group="Trang phục mới"
        self.sub="all"
        self.page=0
        self.message=None
        self.busy=asyncio.Lock()
        self.machine_select=discord.ui.Select(placeholder="Chọn máy quay",row=0)
        self.group_select=discord.ui.Select(placeholder="Danh mục chính",row=1)
        self.sub_select=discord.ui.Select(placeholder="Danh mục phụ",row=2)
        for select,action in ((self.machine_select,"machine"),(self.group_select,"group"),(self.sub_select,"sub")):
            async def callback(i,sel=select,act=action):
                await self.move(i,act,sel.values[0])
            select.callback=callback
            self.add_item(select)
        self.poster=discord.ui.Button(label="Poster gốc",url=BASE,row=4)
        self.add_item(self.poster)

    async def interaction_check(self,i):
        if i.user.id != self.owner:
            await i.response.send_message("Hãy dùng /vatpham để mở thư viện riêng.",ephemeral=True)
            return False
        return True

    async def render(self):
        groups=reward_groups(self.mid)
        machine=self.machines[self.mid]
        self.machine_select.options=[discord.SelectOption(label=self.machines[k]["ten"],value=k,default=k==self.mid) for k in REWARD_LAYOUT]
        self.group_select.options=[discord.SelectOption(label=k,value=k,default=k==self.group,description=str(sum(v[2] for v in vals))+" vật phẩm") for k,vals in groups.items()]
        sections=groups[self.group]
        self.sub_select.options=[discord.SelectOption(label="Tất cả",value="all",default=self.sub=="all")]+[discord.SelectOption(label=v[0],value=v[0],default=self.sub==v[0]) for v in sections]
        self.sub_select.disabled=len(sections)==1
        pages=[]
        for name,y,count,cols,pitch,height in sections:
            if self.sub!="all" and name!=self.sub:
                continue
            # Keep complete original rows and their printed labels.
            for offset in range(0,count,cols*2):
                n=min(cols*2,count-offset)
                top=y+(offset//cols)*pitch
                bottom=top+((n-1)//cols)*pitch+height
                pages.append((name,top,bottom,n))
        self.page=max(0,min(self.page,len(pages)-1))
        self.prev.disabled=self.page==0
        self.next.disabled=self.page==len(pages)-1
        name,top,bottom,n=pages[self.page]
        poster=machine["poster"]
        self.poster.url=asset_url(poster.get("p") or poster["w"])
        url=asset_url(poster["w"])
        digest,height,*_=REWARD_LAYOUT[self.mid]
        async with self.cog.lock:
            key="reward:"+url
            cached=self.cog.cache.get(key)
            if cached and time.monotonic()-cached[0]<TTL:
                raw=cached[1]
            else:
                raw=await self.cog.download(url)
                if hashlib.sha256(raw).hexdigest()!=digest:
                    raise ValueError("Poster changed")
                for k in list(self.cog.cache):
                    if k.startswith("reward:") and time.monotonic()-self.cog.cache[k][0]>=TTL:
                        del self.cog.cache[k]
                self.cog.cache[key]=(time.monotonic(),raw)
        def render_image():
            with Image.open(io.BytesIO(raw)) as im:
                if im.size!=(1080,height):
                    raise ValueError("Poster size changed")
                out=io.BytesIO()
                im.crop((0,top,1080,bottom)).save(out,format="PNG")
                out.seek(0)
                return discord.File(out,filename="rewards.png")
        file=await asyncio.to_thread(render_image)
        total=sum(v[2] for vals in groups.values() for v in vals)
        published=sum(v[1] for v in machine["nhom"])
        embed=discord.Embed(title=machine["ten"],description=f"**{self.group} • {name}**\n{n} vật phẩm trên trang này.\nPoster: {total}/{published} vật phẩm công bố.",color=0x2499F5)
        embed.set_image(url="attachment://rewards.png")
        embed.set_footer(text=f"Trang {self.page+1}/{len(pages)} • Ảnh và nhãn gốc Boom Việt")
        return embed,file

    async def move(self,i,action,value):
        await i.response.defer()
        async with self.busy:
            if action=="machine":
                self.mid,self.group,self.sub,self.page=value,"Trang phục mới","all",0
            elif action=="group":
                self.group,self.sub,self.page=value,"all",0
            elif action=="sub":
                self.sub,self.page=value,0
            else:
                self.page+=value
            try:
                embed,file=await self.render()
                await i.edit_original_response(embed=embed,view=self,attachments=[file])
            except Exception:
                log.exception("Reward poster navigation failed")
                await i.followup.send("Không tải được poster hoặc poster đã thay đổi.",ephemeral=True)

    @discord.ui.button(label="◀ Trước",style=discord.ButtonStyle.secondary,row=3)
    async def prev(self,i,button):
        await self.move(i,"page",-1)

    @discord.ui.button(label="Sau ▶",style=discord.ButtonStyle.primary,row=3)
    async def next(self,i,button):
        await self.move(i,"page",1)

    async def on_timeout(self):
        for item in self.children:
            if not isinstance(item,discord.ui.Button) or item.url is None:
                item.disabled=True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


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

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner:
            await interaction.response.send_message("Hãy dùng /boomviet để mở menu riêng.",ephemeral=True)
            return False
        return True

    def controls(self):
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
            embed.add_field(name="⭐ Vật phẩm nổi bật",value=" • ".join(str(x.get("ten","")) for x in it.get("bay",[]))[:1024] or "Chưa có dữ liệu",inline=False)
            poster = it.get("poster",{})
            self.poster.url = asset_url(poster.get("p") or poster["w"])
            embed.set_image(url=asset_url(poster.get("w") or poster["p"]))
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
