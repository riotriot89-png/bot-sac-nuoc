import os
import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

import discord
import duckrace
from discord import app_commands
from discord.ext import commands


# Lưu ngoài thư mục code để giữ các câu trả lời qua mỗi lần VPS cập nhật.
DATABASE = Path.home() / "autoreplies.sqlite3"


NOEL_DB = DATABASE.with_name("boomviet_noel_trial.sqlite3")


def _noel_storage(version):
    import secrets
    NOEL_DB.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(NOEL_DB, timeout=3)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS readiness (version INTEGER PRIMARY KEY, marker TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO readiness VALUES (?,?)", (version, secrets.token_hex(5)))
        return dict(db.execute("SELECT version, marker FROM readiness"))


def _noel_score(seed, trail):
    # Match game.js step(): one basket position per 50 ms.
    if not isinstance(trail, list) or len(trail) != 1200:
        raise ValueError
    last = 360
    for pos in trail:
        if type(pos) is not int or not 40 <= pos <= 680 or abs(pos-last) > 15:
            raise ValueError
        last = pos
    tick = score = 0
    hits = []
    while tick < 1200:
        seed = (1664525 * seed + 1013904223) & 0xffffffff
        x = 26 + seed % 669
        seed = (1664525 * seed + 1013904223) & 0xffffffff
        u = seed % 100
        speed = 6 + tick // 200
        hit = tick + (374 - 1) // speed
        if hit < 1200 and abs(trail[hit] - x) <= 50:
            hits.append((hit, tick, -50 if u < 18 else 100 if u < 23 else 50 if u < 40 else 10))
        tick += max(7, 14 - tick // 160)
    for _, _, value in sorted(hits):
        score = max(0, score + value)
    return score


def _event(db, now):
    enabled, start, end, a, b, c = db.execute("SELECT * FROM noel_event").fetchone()
    return dict(enabled=bool(enabled), start=start, end=end, prizes=[a,b,c],
                open=bool(enabled and start <= now and (not end or now < end)))


def _manage(db, data, now, memory=False):
    op = data.get("op")
    if op in ("login","configure"):
        import secrets, hashlib, re
        password, user = data.get("password"), data.get("user")
        if not isinstance(password,str) or not 8 <= len(password) <= 128 or not isinstance(user,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}",user):
            raise ValueError
        if op=="login":
            matches = db.execute("""SELECT user,salt,digest,'owner' FROM noel_auth WHERE user=?
                UNION ALL SELECT user,salt,digest,'staff' FROM noel_staff WHERE user=?""",(user,user)).fetchall()
            stored = matches[0] if len(matches)==1 else None
        else:
            role = data["_role"]
            table = {"owner":"noel_auth","staff":"noel_staff"}[role]
            other = "noel_staff" if role=="owner" else "noel_auth"
            if db.execute(f"SELECT 1 FROM {other} WHERE user=? COLLATE NOCASE",(user,)).fetchone():
                raise ValueError
            stored = None
        salt = stored[1] if op=="login" and stored else secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256",password.encode(),salt,600000)
        if op=="login":
            if not stored or user!=stored[0] or not secrets.compare_digest(stored[2],digest):
                raise PermissionError
            return {"role":stored[3]}
        else:
            db.execute(f"DELETE FROM {table}")
            if role=="staff":
                db.execute("INSERT INTO noel_staff VALUES (?,?,?,?)",(user,salt,digest,data["discord_id"]))
            else:
                db.execute("INSERT INTO noel_auth VALUES (?,?,?)",(user,salt,digest))
            db.execute("INSERT INTO noel_log VALUES (?,?)",(now,"Đổi tài khoản qua Discord · "+role))
        return {}
    if op == "settings":
        values = [data.get("start"), data.get("end")]
        prizes = data.get("prizes")
        if (type(data.get("enabled")) is not bool or not isinstance(prizes,list) or len(prizes)!=3
            or any(type(n) is not int or not 0<=n<=100000 for n in prizes)
            or any(type(n) is not int or not 0<=n<4102444800000 for n in values)
            or (values[1] and values[1]<=values[0])):
            raise ValueError
        db.execute("UPDATE noel_event SET enabled=?,start=?,end=?,a=?,b=?,c=?",
                   (data["enabled"],*values,*prizes))
        note = f"Cập nhật sự kiện · {data['enabled']} · {values} · {prizes}"
    elif op in ("edit","reset","all"):
        reason = data.get("reason")
        if not isinstance(reason,str) or not 1<=len(reason.strip())<=120:
            raise ValueError
        if op == "all":
            if data.get("confirm")!="RESET" or _event(db,now)["enabled"]:
                raise ValueError
            count = db.execute("UPDATE official SET archived=1 WHERE archived=0").rowcount
            note = f"Đặt lại toàn bộ ({count})"
        else:
            player = data.get("player")
            if not isinstance(player,str) or not 1<=len(player)<=24:
                raise ValueError
            if op == "reset":
                count = db.execute("UPDATE official SET archived=1 WHERE player=? COLLATE NOCASE AND archived=0",(player,)).rowcount
                if not count:
                    raise ValueError
                note = f"Đặt lại {player} ({count})"
            else:
                rid, old, new = (data.get(k) for k in ("rid","old","score"))
                if any(type(n) is not int or not 0<=n<=2147483647 for n in (rid,old,new)) or (not memory and new>100000):
                    raise ValueError
                if db.execute("UPDATE official SET score=? WHERE rowid=? AND player=? AND score=? AND archived=0",
                              (new,rid,player,old)).rowcount!=1:
                    raise ValueError
                note = f"{player} · lượt {rid} · {old} → {new}"
        note += " · " + reason.strip()
    elif op != "view":
        raise ValueError
    if op != "view":
        db.execute("INSERT INTO noel_log VALUES (?,?)",(now, data["_role"]+" · "+note))
    query = data.get("filter","")
    page = data.get("page",0)
    if not isinstance(query,str) or len(query)>24 or type(page) is not int or not 0<=page<=1000000:
        raise ValueError
    rows=db.execute("""SELECT rowid,player,score,finished FROM official
        WHERE archived=0 AND finished IS NOT NULL AND instr(lower(player),lower(?))>0
        ORDER BY score DESC,finished,rowid LIMIT 51 OFFSET ?""",(query,page*50)).fetchall()
    shared = dict(db.execute("""SELECT o.rowid, count(DISTINCT other.player)
        FROM noel_sources s JOIN official o ON o.ticket=s.ticket
        JOIN noel_sources other ON other.day=s.day AND other.network=s.network
        WHERE s.day=? AND o.rowid IN (SELECT rowid FROM official WHERE archived=0 AND finished IS NOT NULL
        AND instr(lower(player),lower(?))>0 ORDER BY score DESC,finished,rowid LIMIT 50 OFFSET ?)
        GROUP BY o.rowid HAVING count(DISTINCT other.player)>2""",(_vn_day(now),query,page*50)))
    return dict(event=_event(db,now),rows=rows[:50],more=len(rows)>50,shared=shared,
                log=db.execute("SELECT * FROM noel_log ORDER BY rowid DESC LIMIT 20").fetchall())


def _lei_query(action,data):
    import json, re, secrets, sqlite3, time
    from contextlib import closing
    with closing(sqlite3.connect(DATABASE.with_name('lei.sqlite3'),timeout=4)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS lei_changes(id INTEGER PRIMARY KEY,rid INTEGER,changed INTEGER,actor TEXT,previous INTEGER)")
        db.execute("CREATE TABLE IF NOT EXISTS lei_closed(rid INTEGER PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS rounds(id INTEGER PRIMARY KEY, start INTEGER, end INTEGER, answer INTEGER, prizes TEXT, actor TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS guesses(seq INTEGER PRIMARY KEY, rid INTEGER, player TEXT COLLATE NOCASE, guess INTEGER, at INTEGER, UNIQUE(rid,player))")
        db.execute("BEGIN" if action=='event' else "BEGIN IMMEDIATE")
        now=int(time.time()*1000)
        latest=db.execute('SELECT coalesce(max(id),0) FROM rounds').fetchone()[0]
        rid=data.get('rid',latest)
        if type(rid)!=int or not 0<=rid<=latest: raise ValueError
        op=data.get('op','view') if action=='admin' else 'view'
        if op not in ('view','open','close','archive','change'): raise ValueError
        if rid and not db.execute("SELECT 1 FROM rounds WHERE id=?",(rid,)).fetchone(): raise ValueError
        archived=bool(db.execute("SELECT 1 FROM lei_closed WHERE rid=?",(rid,)).fetchone())
        rev,changed=db.execute('SELECT count(*),max(changed) FROM lei_changes WHERE rid=?',(rid,)).fetchone()
        if op=='change':
            number=data.get('answer')
            if not rid or rid!=latest or data.get('rid')!=rid or data.get('revision')!=rev or not isinstance(number,str) or not re.fullmatch('[0-9]{3}',number): raise ValueError
            old=db.execute('SELECT answer FROM rounds WHERE id=? AND end>?',(rid,now)).fetchone()
            if not old: raise ValueError
            if old[0]!=int(number):
                db.execute('INSERT INTO lei_changes(rid,changed,actor,previous) VALUES(?,?,?,?)',(rid,now,data['_role'],old[0]))
                db.execute('UPDATE rounds SET answer=? WHERE id=?',(int(number),rid))
                rev+=1
                changed=now
        elif op=='archive':
            if not rid or rid!=latest or archived or not db.execute("SELECT 1 FROM rounds WHERE id=? AND end<=?",(rid,now)).fetchone(): raise ValueError
            db.execute("INSERT INTO lei_closed VALUES(?)",(rid,))
            archived=True
            cutoff=rid-5
            if cutoff>0:
                for table in ('guesses','lei_changes','lei_closed','lei_receipts'):
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                        db.execute('DELETE FROM '+table+' WHERE rid<=?',(cutoff,))
                db.execute('DELETE FROM rounds WHERE id<=?',(cutoff,))
        elif op!='view':
            if rid!=latest: raise ValueError
            if op=='open':
                if db.execute('SELECT 1 FROM rounds WHERE id=? AND end>?',(latest,now)).fetchone(): raise ValueError
                if latest and not archived: raise ValueError
                custom=data.get('answer','')
                if not isinstance(custom,str) or custom and not re.fullmatch('[0-9]{3}',custom): raise ValueError
                rev,changed=0,None
                archived=False
                minutes=data.get('minutes')
                prizes=data.get('prizes')
                if type(minutes)!=int or not 1<=minutes<=43200: raise ValueError
                if not isinstance(prizes,list) or not 1<=len(prizes)<=100 or any(not isinstance(p,str) or not p.strip() or len(p)>80 for p in prizes): raise ValueError
                rid=latest=latest+1
                db.execute('INSERT INTO rounds VALUES(?,?,?,?,?,?)',(rid,now,now+minutes*60000,int(custom) if custom else secrets.randbelow(1000),json.dumps(prizes,ensure_ascii=False),data['_role']))
            elif not db.execute('UPDATE rounds SET end=? WHERE id=? AND end>?',(now,rid,now)).rowcount: raise ValueError
        history=db.execute("SELECT id,end FROM rounds JOIN lei_closed ON id=rid ORDER BY id DESC LIMIT 5").fetchall()
        if rid and rid!=latest and rid not in [h[0] for h in history]: raise ValueError
        if archived and action=="event" and "rid" not in data: rid=0
        if not rid:
            if action=='join': raise ValueError
            return dict(history=history,id=0,latest=latest,now=now,open=False,count=0,prizes=[],rows=[])
        start,end,value,raw=db.execute('SELECT start,end,answer,prizes FROM rounds WHERE id=?',(rid,)).fetchone()
        if action=='join':
            name,num=data.get('id'),data.get('guess')
            if rid!=latest or data.get('rid')!=rid or now>=end: return dict(error='closed')
            if not isinstance(name,str) or not re.fullmatch('[a-zA-Z0-9_.-]{1,24}',name) or not isinstance(num,str) or not re.fullmatch('[0-9]{3}',num): raise ValueError
            if db.execute('SELECT 1 FROM guesses WHERE rid=? AND player=?',(rid,name)).fetchone():
                return dict(error='duplicate')
            if data.get('revision',0)!=rev: return dict(error='changed')
            db.execute('INSERT INTO guesses(rid,player,guess,at) VALUES(?,?,?,?)',(rid,name,int(num),now))
            return dict(id=name,guess=num,rid=rid,at=now)
        prizes=json.loads(raw)
        answer=f'{value:03d}'
        out=dict(history=history,archived=archived,id=rid,latest=latest,start=start,end=end,open=now<end,now=now,prizes=prizes,revision=rev,changed=changed,rows=[],
                 count=db.execute('SELECT count(*) FROM guesses WHERE rid=?',(rid,)).fetchone()[0])
        if now>=end:
            out['answer']=answer
            out['rows']=db.execute("SELECT player,printf('%03d',guess),abs(guess-?),at FROM guesses WHERE rid=? ORDER BY 3,seq LIMIT ?",(value,rid,max(3,len(prizes)))).fetchall()
            out['podium']=[r if i<len(prizes) else ('ID ẩn',r[1],r[2],0) for i,r in enumerate(out['rows'][:3])]
            if action!='admin': out['rows']=out['rows'][:len(prizes)]
        if action=='admin':
            page=data.get('offset',0)
            if type(page)!=int or not 0<=page<=10000000: raise ValueError
            out['offset']=page
            out['adminAnswer']=answer
            term=data.get('search','')
            if not isinstance(term,str) or len(term)>24: raise ValueError
            term=term.strip().lower()
            out['matches']=db.execute("SELECT count(*) FROM guesses WHERE rid=? AND instr(lower(player),?)>0",(rid,term)).fetchone()[0]
            out['entries']=db.execute("SELECT player,printf('%03d',guess),at FROM guesses WHERE rid=? AND instr(lower(player),?)>0 ORDER BY (lower(player)=?) DESC, seq LIMIT 50 OFFSET ?",(rid,term,term,page)).fetchall()
        return out


async def _admin_request(bot, data, client, memory=False, duck=False, lei=False):
    import secrets
    from aiohttp import web
    now = asyncio.get_running_loop().time()
    if data.get("op")=="login":
        attempts = getattr(bot,"login_attempts",[])
        attempts = [(t,ip) for t,ip in attempts if t>now-300]
        if len(attempts)>=100 or sum(ip==client for _,ip in attempts)>=5:
            raise web.HTTPTooManyRequests()
        record = (now,client)
        attempts.append(record)
        bot.login_attempts = attempts
        generation = getattr(bot,"admin_generation",0)
        try:
            result = await asyncio.to_thread(_noel_query,"admin",{
                "op":"login","user":data.get("user"),"password":data.get("password")})
        except (ValueError,PermissionError):
            raise web.HTTPUnauthorized()
        if generation != getattr(bot,"admin_generation",0):
            raise web.HTTPUnauthorized()
        if record in bot.login_attempts:
            bot.login_attempts.remove(record)
        session = secrets.token_urlsafe(32)
        role = result["role"]
        setattr(bot,"admin_session_"+role,(session,now+1800))
        return {"token":session,"role":role}
    token = data.pop("token",None)
    if not isinstance(token,str) or not token.isascii():
        raise web.HTTPUnauthorized()
    for role in ("owner","staff"):
        expected, expiry = getattr(bot,"admin_session_"+role,("",0))
        if expected and now<expiry and secrets.compare_digest(expected,token):
            break
    else:
        raise web.HTTPUnauthorized()
    if data.get("op")=="logout":
        setattr(bot,"admin_session_"+role,("",0))
        return {}
    if lei:
        data["_role"]=role
        return await asyncio.to_thread(_lei_query,"admin",data)
    if duck:
        data["_role"]=role
        return await asyncio.to_thread(duckrace.query,"admin",data)
    if data.get("op") not in ("view","settings","edit","reset","all"):
        raise web.HTTPForbidden()
    data["_role"]=role
    return await asyncio.to_thread(_noel_query,"admin",data,memory)


class _AdminForm(discord.ui.Modal, title="Tài khoản quản trị Boom Việt"):
    username = discord.ui.TextInput(label="Tài khoản", default="bvadmin", min_length=3, max_length=32)
    password = discord.ui.TextInput(label="Mật khẩu mới (hiện rõ khi nhập)", min_length=8, max_length=128)
    repeat = discord.ui.TextInput(label="Nhập lại mật khẩu", min_length=8, max_length=128)

    confirm_code = discord.ui.TextInput(label="Mã cấu hình từ tin nhắn của bot",min_length=6,max_length=6)

    def __init__(self, owner, setup, role="owner"):
        super().__init__(timeout=180)
        self.owner = owner
        self.setup = setup
        self.role = role
        if role=="staff":
            self.username.default="bvstaff"
            self.staff_id=discord.ui.TextInput(label="ID Discord của admin phụ",min_length=15,max_length=20)
            self.add_item(self.staff_id)

    async def on_submit(self, interaction):
        if interaction.guild_id is not None or interaction.user.id != self.owner:
            return
        app = interaction.client.application
        if not app or self.owner != (app.team.owner_id if app.team else app.owner.id):
            return
        bot = interaction.client
        if (getattr(bot,"admin_setup",None) is not self.setup or
                asyncio.get_running_loop().time()>=self.setup.expires or
                self.confirm_code.value!=self.setup.code):
            return await interaction.response.send_message("Mã sai hoặc đã hết hạn. Nhắn bv admin setup để làm lại.",ephemeral=True)
        uid = self.staff_id.value.strip() if self.role=="staff" else str(self.owner)
        if not uid.isascii() or not uid.isdigit() or (self.role=="staff" and (str(int(uid))!=uid or int(uid)==self.owner)):
            return await interaction.response.send_message("ID Discord admin phụ không hợp lệ.",ephemeral=True)
        if self.password.value != self.repeat.value:
            return await interaction.response.send_message("Mật khẩu không khớp.",ephemeral=True)
        bot.admin_setup = None
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            await asyncio.to_thread(_noel_query,"admin",dict(op="configure",_role=self.role,discord_id=uid,user=self.username.value,password=self.password.value))
        except (sqlite3.Error, ValueError):
            return await interaction.followup.send("Chưa lưu được. Chọn tên khác tài khoản còn lại. Tên dùng chữ không dấu, số, dấu chấm, gạch dưới hoặc gạch ngang.",ephemeral=True)
        bot = interaction.client
        bot.admin_generation = getattr(bot,"admin_generation",0)+1
        setattr(bot,"admin_session_"+self.role,("",0))
        await interaction.followup.send("Đã lưu. Đăng nhập bằng tài khoản và mật khẩu tại https://abcdzxx.vercel.app/adminbvv/",ephemeral=True)


class _AdminSetup(discord.ui.View):
    def __init__(self, owner):
        import secrets
        super().__init__(timeout=180)
        self.owner = owner
        self.code = f"{secrets.randbelow(1000000):06d}"
        self.expires = asyncio.get_running_loop().time()+180

    @discord.ui.button(label="Chủ quản",style=discord.ButtonStyle.primary)
    async def configure(self, interaction, button):
        if interaction.guild_id is None and interaction.user.id==self.owner:
            await interaction.response.send_modal(_AdminForm(self.owner,self))
            self.stop()


    @discord.ui.button(label="Admin phụ",style=discord.ButtonStyle.secondary)
    async def staff(self, interaction, button):
        if interaction.guild_id is None and interaction.user.id==self.owner:
            await interaction.response.send_modal(_AdminForm(self.owner,self,"staff"))
            self.stop()


def _is_staff(uid):
    try:
        with closing(sqlite3.connect(NOEL_DB, timeout=2)) as db:
            return bool(db.execute("SELECT 1 FROM noel_staff WHERE discord_id=?",(str(uid),)).fetchone())
    except sqlite3.Error:
        return False


def _vn_day(now):
    return (now + 25200000) // 86400000 * 86400000 - 25200000


MEMORY_DB = DATABASE.with_name("boomviet_memory.sqlite3")


def _memory_board(db, ticket, level, points, now):
    import secrets
    # Each round is issued by the server. No client-supplied score or stage settings.
    pairs = min(12, 5 + level)
    pool = list(range(12))
    rng = secrets.SystemRandom()
    deck = rng.sample(pool, pairs) * 2
    rng.shuffle(deck)
    preview = 3000
    seconds = max(32, pairs * 5 + 10 - max(0, level - 7) * 2)
    lives = max(8, pairs * 2 - max(0, level - 7) // 2)
    db.execute("""INSERT OR REPLACE INTO rounds
        (ticket,level,deck,issued,points,preview,seconds,lives) VALUES(?,?,?,?,?,?,?,?)""",
        (ticket,level,bytes(deck),now,points,preview,seconds,lives))
    return dict(level=level,deck=deck,preview=preview,seconds=seconds,lives=lives,score=points)


def _memory_finish(db, data, ticket, now):
    import json
    row = db.execute("""SELECT r.level,r.deck,r.issued,r.points,r.preview,r.seconds,r.lives,
        r.previous,o.finished,o.score FROM rounds r JOIN official o USING(ticket)
        WHERE r.ticket=? AND o.archived=0""",(ticket,)).fetchone()
    if not row:
        raise ValueError
    level,deck,issued,score,preview,seconds,lives,previous,finished,final = row
    if finished is not None:
        return dict(done=True,score=final,at=finished)
    if type(data.get("level")) is not int:
        raise ValueError
    if data["level"] == level-1 and previous:
        return json.loads(previous)
    if data['level'] != level or now-issued > 120000:
        raise ValueError
    moves = data.get("moves")
    if type(data.get("stop",False)) is not bool or not isinstance(moves,list) or len(moves)>len(deck)//2+lives:
        raise ValueError
    matched = set()
    last = -1
    for move in moves:
        if not isinstance(move,list) or len(move)!=3 or any(type(i) is not int for i in move):
            raise ValueError
        a,b,t = move
        if (not lives or not 0<=a<len(deck) or not 0<=b<len(deck) or a==b or
                a in matched or b in matched or not last<=t<seconds*1000):
            raise ValueError
        if deck[a]==deck[b]:
            matched.update((a,b))
            last = t
        else:
            lives -= 1
            last = t + 450
    won = len(matched)==len(deck)
    elapsed = moves[-1][2] if moves else 0
    if now-issued < preview+elapsed-150 or now-issued > preview+seconds*1000+30000:
        raise ValueError
    bonus = 0
    if won:
        # Allow for transit, but never credit more time than the last reported pair.
        used = max(elapsed, now - issued - preview - 2000)
        bonus = max(0, seconds * 1000 - used) // 100
        score += bonus
    if won and not data.get("stop"):
        result = _memory_board(db,ticket,level+1,score,now)
        result["bonus"] = bonus
        db.execute("UPDATE rounds SET previous=? WHERE ticket=?",(json.dumps(result),ticket))
        return result
    db.execute("UPDATE official SET score=?,finished=? WHERE ticket=? AND finished IS NULL",
               (score,now,ticket))
    return dict(done=True,score=score,at=now)


def _noel_query(action, data, memory=False):
    import re
    import time
    import secrets
    now = int(time.time() * 1000)
    with closing(sqlite3.connect(MEMORY_DB if memory else NOEL_DB, timeout=2)) as db, db:
        if action == 'init':
            db.execute("""CREATE TABLE IF NOT EXISTS official (
                ticket TEXT PRIMARY KEY, player TEXT NOT NULL, seed INTEGER NOT NULL,
                started INTEGER NOT NULL, score INTEGER, finished INTEGER, archived INTEGER NOT NULL DEFAULT 0)""")
            db.execute("CREATE INDEX IF NOT EXISTS official_pending ON official(started) WHERE finished IS NULL")
            db.execute("CREATE INDEX IF NOT EXISTS official_id_day ON official(player COLLATE NOCASE,started)")
            db.execute("""CREATE TABLE IF NOT EXISTS noel_sources(
                ticket TEXT PRIMARY KEY, day INTEGER NOT NULL, browser TEXT NOT NULL,
                player TEXT NOT NULL, network TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS noel_browser ON noel_sources(day,browser,player)")
            db.execute("CREATE INDEX IF NOT EXISTS noel_network ON noel_sources(day,network,player)")
            db.execute("CREATE TABLE IF NOT EXISTS noel_daily_key(day INTEGER PRIMARY KEY, secret BLOB)")
            db.execute("CREATE TABLE IF NOT EXISTS noel_staff(user TEXT,salt BLOB,digest BLOB,discord_id TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS noel_auth(user TEXT,salt BLOB,digest BLOB)")
            db.execute("CREATE TABLE IF NOT EXISTS noel_event(enabled INTEGER,start INTEGER,end INTEGER,a INTEGER,b INTEGER,c INTEGER)")
            if memory:
                db.execute("""CREATE TABLE IF NOT EXISTS rounds(ticket TEXT PRIMARY KEY,level INTEGER,
                    deck BLOB,issued INTEGER,points INTEGER,preview INTEGER,seconds INTEGER,lives INTEGER,previous TEXT)""")
            db.execute("INSERT INTO noel_event SELECT 0,0,0,?,?,? WHERE NOT EXISTS (SELECT 1 FROM noel_event)",
                       (0,0,0) if memory else (50,30,10))
            db.execute("CREATE TABLE IF NOT EXISTS noel_log(at INTEGER,note TEXT)")
            return
        if action == 'admin':
            db.execute("BEGIN IMMEDIATE")
            return _manage(db,data,now,memory)
        if action == 'event':
            return _event(db,now)
        if action == 'health':
            db.execute("SELECT 1 FROM official LIMIT 1")
            return {'service':'bv-noel-v3', 'version':3}
        if action == 'rank':
            rows = db.execute("""WITH best AS (
                SELECT player, score, finished, row_number() OVER (
                PARTITION BY lower(player) ORDER BY score DESC, finished, rowid) AS rn
                FROM official WHERE archived=0 AND finished IS NOT NULL)
                SELECT player, score FROM best WHERE rn=1 ORDER BY score DESC, finished, player LIMIT 100""")
            return [{'id':p[:1]+'***'+(p[-1:] if len(p)>3 else ''), 'score':s} for p,s in rows]
        if action == 'start':
            db.execute("BEGIN IMMEDIATE")
            event = _event(db,now)
            if not event["open"] or (not memory and event["end"] and now+60000>=event["end"]):
                raise ValueError
            player = data.get('id')
            if not isinstance(player, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,24}', player):
                raise ValueError
            ticket, seed = secrets.token_urlsafe(32), secrets.randbits(32)
            import hashlib, hmac, ipaddress
            browser = data.get("browser")
            if not isinstance(browser,str) or not re.fullmatch("[0-9a-f]{32}",browser):
                return {"limit":"browser"}
            now = int(time.time()*1000)
            day = _vn_day(now)
            if memory:
                db.execute("DELETE FROM rounds WHERE issued<?",(now-120000,))
                db.execute("""UPDATE official SET archived=1 WHERE finished IS NULL AND archived=0
                    AND NOT EXISTS (SELECT 1 FROM rounds r WHERE r.ticket=official.ticket)""")
                db.execute("DELETE FROM official WHERE finished IS NULL AND archived=1 AND started<?",(day,))
            else:
                db.execute("DELETE FROM official WHERE finished IS NULL AND started < ?", (min(day,now-900000),))
            db.execute("DELETE FROM noel_sources WHERE day<?",(day,))
            db.execute("DELETE FROM noel_daily_key WHERE day<?",(day,))
            db.execute("INSERT OR IGNORE INTO noel_daily_key VALUES (?,?)",(day,secrets.token_bytes(32)))
            secret = db.execute("SELECT secret FROM noel_daily_key WHERE day=?",(day,)).fetchone()[0]
            def tag(value):
                return hmac.new(secret,value.encode(),hashlib.sha256).hexdigest()
            browser = tag("browser/"+browser)
            try:
                network = tag("ip/"+str(ipaddress.ip_address(data.get("_client",""))))
            except ValueError:
                network = None
            ids = {v[0] for v in db.execute("SELECT DISTINCT player FROM noel_sources WHERE day=? AND browser=?",(day,browser))}
            if player.lower() not in ids and len(ids)>=2:
                return {"limit":"ids"}
            active = db.execute("""SELECT started FROM official WHERE player=? COLLATE NOCASE
                AND archived=0 AND finished IS NULL AND started>=? LIMIT 1""",(player,now-900000)).fetchone()
            if memory:
                active = db.execute("""SELECT issued FROM rounds JOIN official USING(ticket)
                    WHERE player=? COLLATE NOCASE AND archived=0 AND finished IS NULL LIMIT 1""",(player,)).fetchone()
                if active:
                    return {"limit":"active","seconds":max(1,(active[0]+121000-now)//1000)}
            if active:
                return {"limit":"active","seconds":max(1,(active[0]+901000-now)//1000)}
            used = db.execute("SELECT count(*) FROM official WHERE player=? COLLATE NOCASE AND started>=?",(player,day)).fetchone()[0]
            if used>=5:
                return {"limit":"daily"}
            if db.execute("SELECT count(*) FROM official WHERE archived=0 AND finished IS NULL AND started>=?",(now-900000,)).fetchone()[0] >= 3000:
                raise OverflowError
            db.execute("INSERT INTO official(ticket,player,seed,started) VALUES(?,?,?,?)",
                       (ticket, player, seed, now))
            db.execute("INSERT INTO noel_sources VALUES (?,?,?,?,?)",(ticket,day,browser,player.lower(),network))
            if memory:
                return dict(_memory_board(db,ticket,1,0,now),ticket=ticket,remaining=4-used)
            return {'seed':seed, 'ticket':ticket, 'remaining':4-used}
        ticket = data.get('ticket')
        if not isinstance(ticket, str) or len(ticket) != 43:
            raise ValueError
        if action == "abandon":
            db.execute("UPDATE official SET archived=1 WHERE ticket=? AND finished IS NULL",(ticket,))
            return {"ok":True}
        if action == "finish":
            db.execute("BEGIN IMMEDIATE")
            if memory:
                if not _event(db,now)["open"]:
                    raise ValueError
                return _memory_finish(db,data,ticket,now)
            if not _event(db,now)["open"]:
                raise ValueError
        row = db.execute("SELECT player,seed,started,finished FROM official WHERE archived=0 AND ticket=?", (ticket,)).fetchone()
        if not row:
            raise ValueError
        player, seed, started, finished = row
        if action == 'history' and finished is not None:
            # A self-entered ID is not proof of identity. Return only this receipt.
            score = db.execute("SELECT score FROM official WHERE ticket=?", (ticket,)).fetchone()[0]
            return {'score':score, 'at':finished}
        if action != 'finish' or finished is not None or not 60000 <= now-started <= 900000:
            raise ValueError
        score = _noel_score(seed, data.get('trail'))
        if db.execute("UPDATE official SET score=?,finished=? WHERE ticket=? AND finished IS NULL",
                      (score,now,ticket)).rowcount != 1:
            raise ValueError
        return {'score':score, 'at':now}


def _tls_preflight():
    import errno
    import ipaddress
    import shutil
    import socket
    import ssl
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as source:
        source.connect(("1.1.1.1", 443))
        ip = ipaddress.IPv4Address(source.getsockname()[0])
    if not ip.is_global or ip.is_multicast:
        return ["Chưa xác định được IPv4 công khai trực tiếp."], None, None
    host = str(ip)
    lines = [f"**Boom Việt • TLS v1** · {host}"]
    ready = False
    for port in (80, 443):
        try:
            # Check permission and availability without listening.
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as test:
                test.bind((host, port))
            status = "Có quyền gắn cổng, đã nhả"
            if port == 443:
                ready = True
        except PermissionError:
            status = "Thiếu quyền gắn cổng"
        except OSError as exc:
            status = "Cổng đang được dùng" if exc.errno == errno.EADDRINUSE else "Không gắn được"
        lines.append(f"TCP {port} · {status}")
    found = [name for name in ("certbot", "caddy", "nginx") if shutil.which(name)]
    lines.append("Có trong PATH · " + (", ".join(found) or "Chưa thấy Certbot, Caddy hay Nginx"))
    context = None
    for directory in (Path.home()/".boomviet-tls"/host, Path("/etc/letsencrypt/live")/host):
        try:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(directory/"fullchain.pem", directory/"privkey.pem", password=b"")
            context = ctx
            break
        except (OSError, ValueError):
            continue
    if context is None:
        lines.append("Chưa đọc được cặp chứng chỉ và khóa cho IP ở thư mục dự kiến.")
    return lines, host, context if ready else None


async def _tls_trial(bot):
    import aiohttp
    from aiohttp import web
    if getattr(bot, "tls_trial", None):
        return "Phiên thử HTTPS đang mở, chỉ có /health. Tự đóng sau tối đa 10 phút."
    lines, host, context = await asyncio.to_thread(_tls_preflight)
    if context is None or not getattr(bot, "noel_runner", None):
        return "\n".join(lines + ["Chưa mở HTTPS. Chưa xác minh từ Internet."])

    async def health(request):
        try:
            result = await asyncio.to_thread(_noel_query, "health", {})
        except sqlite3.Error:
            raise web.HTTPServiceUnavailable()
        response = web.json_response(result, headers={"Cache-Control":"no-store", "Vary":"Origin"})
        origin = request.headers.get("Origin")
        if origin in {"https://abcdzxx.vercel.app", "https://minigame.boomviet.com"}:
            response.headers["Access-Control-Allow-Origin"] = origin
        return response

    app = web.Application(client_max_size=1024)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
    await runner.setup()
    try:
        # Validate chain, expiry and IP SAN on loopback before binding externally.
        local = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=context)
        await local.start()
        port = runner.addresses[0][1]
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as client:
            async with client.get(f"https://127.0.0.1:{port}/health",
                                  server_hostname=host, allow_redirects=False) as r:
                if r.status != 200 or (await r.json()).get("service") != "bv-noel-v3":
                    raise RuntimeError
        await local.stop()
        await web.TCPSite(runner, host, 443, ssl_context=context).start()
    except Exception:
        await runner.cleanup()
        return "\n".join(lines + ["Không xác minh được TLS hoặc không khởi động được HTTPS."])

    async def expire():
        try:
            await asyncio.sleep(600)
        finally:
            await runner.cleanup()
            bot.tls_trial = None

    bot.tls_trial = asyncio.create_task(expire())
    return "\n".join(lines + [f"Đã mở https://{host}/health trong 10 phút. Cần thử từ Internet."])


async def _direct_status(bot):
    import ipaddress
    import socket
    import ssl

    lines = ["**Boom Việt • Kết nối trực tiếp v1**",
             "API trò chơi · " + ("Nội bộ 127.0.0.1:8787" if getattr(bot, "noel_runner", None)
                                  else "Chưa chạy")]
    for family, target, label in ((socket.AF_INET, "1.1.1.1", "IPv4"),
                                  (socket.AF_INET6, "2606:4700:4700::1111", "IPv6")):
        try:
            # UDP connect selects a local source address without sending a datagram.
            with socket.socket(family, socket.SOCK_DGRAM) as sock:
                sock.connect((target, 443))
                ip = ipaddress.ip_address(sock.getsockname()[0])
        except (OSError, ValueError):
            lines.append(label + " · Chưa xác định được tuyến mạng")
            continue
        if not ip.is_global or ip.is_multicast:
            lines.append(label + " · Địa chỉ nguồn không công khai, có thể qua NAT")
        else:
            lines.append(f"{label} · Địa chỉ nguồn công khai `{ip}`")
        # Test only the local source address. No arbitrary targets from chat.
        try:
            context = ssl.create_default_context()
            _, writer = await asyncio.wait_for(asyncio.open_connection(
                str(ip), 443, family=family, ssl=context, server_hostname=str(ip)), 3)
            writer.close()
            result = "TLS hợp lệ cho IP tại máy"
        except ssl.SSLCertVerificationError:
            result = "Có TLS, chứng chỉ chưa xác minh được theo IP"
        except ConnectionRefusedError:
            result = "Máy từ chối kết nối nội bộ"
        except (OSError, asyncio.TimeoutError):
            result = "Chưa xác minh được TLS tại máy"
        lines.append(f"{label} cổng 443 · {result}")
    lines.append("Chưa thử từ Internet. HTTPS theo tên miền có thể khác kết quả theo IP.")
    return "\n".join(lines)


async def _cf_binary():
    import hashlib
    import platform
    import tempfile
    import aiohttp
    builds = {
        "x86_64": ("amd64", "758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2"),
        "aarch64": ("arm64", "4dcab96c353485a9b7f3919c2762f2875560553469460c821a696b6f16e2d947"),
    }
    arch, digest = builds[platform.machine()]
    folder = Path.home()/".boomviet-quick"
    folder.mkdir(mode=0o700, exist_ok=True)
    binary = folder/"cloudflared-2026.12.2"
    def valid(path):
        with path.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest() == digest
    if binary.is_file() and await asyncio.to_thread(valid, binary):
        return binary
    url = "https://github.com/cloudflare/cloudflared/releases/download/2026.12.2/cloudflared-linux-" + arch
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        dest = Path(tmp)/"download"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=150)) as client:
            async with client.get(url, raise_for_status=True) as r:
                if r.url.scheme != "https":
                    raise ValueError
                with dest.open("wb") as f:
                    async for block in r.content.iter_chunked(131072):
                        if f.tell()+len(block) > 100*1024*1024:
                            raise ValueError
                        f.write(block)
        if not await asyncio.to_thread(valid, dest):
            raise ValueError
        dest.chmod(0o700)
        dest.replace(binary)
    return binary


async def _cf_read(proc, future):
    import re
    async for line in proc.stdout:
        match = re.search(rb"https://[a-z0-9-]+\.trycloudflare\.com(?=\s|$)", line)
        if match and not future.done():
            future.set_result(match[0].decode())
    if not future.done():
        future.set_result(None)


async def _cf_check(url):
    import aiohttp
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as client:
            async with client.get(url+"/health", allow_redirects=False) as r:
                return r.status == 200 and (await r.json()).get("service") == "bv-noel-v3"
    except Exception:
        return False


def _cf_state(value=None):
    with closing(sqlite3.connect(NOEL_DB, timeout=3)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS tunnel_state (id INTEGER PRIMARY KEY, mode TEXT, live INTEGER)")
        if value is not None:
            db.execute("INSERT OR REPLACE INTO tunnel_state VALUES (1,?,?)", value)
        row = db.execute("SELECT mode,live FROM tunnel_state WHERE id=1").fetchone()
        return row or ("off", 0)


def _cf_host():
    import re
    host = os.getenv("BV_TUNNEL_HOST", "").strip().lower()
    if (os.getenv("BV_TUNNEL_TOKEN") and len(host) <= 253 and
            re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)):
        return host
    return None


async def _cf_supervise(bot):
    delay = 10
    while True:
        start = asyncio.get_running_loop().time()
        await _cf_run(bot)
        if asyncio.get_running_loop().time() - start > 300:
            delay = 10
        bot.cf_info += f" Thử lại sau {delay} giây."
        await asyncio.sleep(delay)
        delay = min(300, delay * 2)


async def _cf_stop(bot):
    task = getattr(bot, "cf_task", None)
    if task and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _cf_restore(bot):
    try:
        mode, live = await asyncio.to_thread(_cf_state)
        if mode not in ("quick", "named"):
            return
        if mode == "named" and not _cf_host():
            bot.cf_info = "Thiếu BV_TUNNEL_HOST hoặc BV_TUNNEL_TOKEN. Named Tunnel chưa chạy."
            return
        bot.cf_mode, bot.cf_wanted = mode, bool(live)
        bot.cf_info = "Đang khôi phục Tunnel."
        bot.cf_task = asyncio.create_task(_cf_supervise(bot))
    except Exception:
        bot.cf_info = "Không đọc được trạng thái Tunnel."


async def _cf_run(bot):
    proc = reader = None
    bot.cf_live = False
    bot.cf_url = None
    bot.cf_runner = None
    try:
        bot.cf_info = "Đang tải và xác minh cloudflared."
        binary = await _cf_binary()
        bot.cf_info = "Đang tạo kết nối Cloudflare."
        await _noel_start(bot, tunnel=True)
        port = bot.cf_runner.addresses[0][1]
        named = bot.cf_mode == "named"
        env = {"HOME":str(binary.parent), "PATH":"/usr/bin:/bin"}
        args = ["--url", f"http://127.0.0.1:{port}"]
        if named:
            env["TUNNEL_TOKEN"] = os.environ["BV_TUNNEL_TOKEN"]
            args = ["run"]
        proc = await asyncio.create_subprocess_exec(
            str(binary), "tunnel", "--no-autoupdate", "--metrics", "127.0.0.1:0", *args,
            cwd=str(binary.parent), env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL if named else asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT)
        if named:
            url = "https://" + _cf_host()
        else:
            found = asyncio.get_running_loop().create_future()
            reader = asyncio.create_task(_cf_read(proc, found))
            url = await asyncio.wait_for(found, 60)
        if not url:
            bot.cf_info = "Cloudflare chưa cấp URL."
            return
        bot.cf_url = url
        bot.cf_info = "Đang kiểm tra HTTPS."
        while proc.returncode is None:
            if await _cf_check(url):
                bot.cf_live = bot.cf_wanted
                break
            try:
                await asyncio.wait_for(proc.wait(), 15)
            except asyncio.TimeoutError:
                pass
        await proc.wait()
        bot.cf_info = "Cloudflared đã dừng."
    except asyncio.TimeoutError:
        bot.cf_info = "Hết thời gian tải hoặc tạo Tunnel."
    except Exception as exc:
        bot.cf_info += f" Lỗi {type(exc).__name__}."
    finally:
        bot.cf_url = None
        bot.cf_live = False
        if bot.cf_runner:
            await bot.cf_runner.cleanup()
            bot.cf_runner = None
        if proc and proc.returncode is None:
            try:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
            except ProcessLookupError:
                pass
        if reader:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)


async def _cf_command(bot, action):
    task = getattr(bot, "cf_task", None)
    active = task and not task.done()
    if action == "off":
        await _cf_stop(bot)
        await asyncio.to_thread(_cf_state, ("off", 0))
        bot.cf_info = "Đã tắt Tunnel và tự khởi động."
        return bot.cf_info
    if action in ("on", "named"):
        mode = "named" if action == "named" or _cf_host() else "quick"
        if mode == "named" and not _cf_host():
            return "Cần cấu hình BV_TUNNEL_HOST và BV_TUNNEL_TOKEN trên VPS. Không gửi token qua Discord."
        if not getattr(bot, "noel_runner", None):
            return "Kiểm tra bv api trước khi bật Tunnel."
        if not active or bot.cf_mode != mode:
            await _cf_stop(bot)
            await asyncio.to_thread(_cf_state, (mode, 0))
            await _cf_restore(bot)
            return f"Đã lưu chế độ {mode}. Không giới hạn 60 phút. Nhắn bv tunnel để kiểm tra."
    if not active:
        return getattr(bot, "cf_info", "Tunnel đang tắt.") + " Dùng bv tunnel on để bật."
    url = getattr(bot, "cf_url", None)
    if not url:
        return bot.cf_info
    ok = await _cf_check(url)
    if task is not bot.cf_task or task.done() or bot.cf_url != url:
        return "Tunnel đã dừng."
    links = (
        f"Link Tunnel hiện tại\n```\n{url}\n```\n"
        f"Kiểm tra: <{url}/health>\n"
        "Sửa tunnel.txt: <https://github.com/riotriot89-png/bot-sac-nuoc/edit/bv-web-config/tunnel.txt>"
    )
    if not ok:
        return f"⚠️ Chưa xác minh được HTTPS. Khoan thay link, thử lại bv tunnel sau 15 giây.\n{links}"
    if action == "game":
        await asyncio.to_thread(_cf_state, (bot.cf_mode, 1))
        bot.cf_wanted = bot.cf_live = True
    mode = "API Minigame đã mở." if bot.cf_live else "Chỉ mở /health. Dùng bv tunnel game để mở API Minigame."
    return f"HTTPS hoạt động · {mode}\n{links}\nTắt bằng bv tunnel off."


async def _noel_start(bot, tunnel=False):
    from aiohttp import web
    await asyncio.to_thread(_noel_query, 'init', {})
    await asyncio.to_thread(_noel_query, 'init', {}, True)
    await asyncio.to_thread(duckrace.init)
    @web.middleware
    async def browser_origin(request, handler):
        origin = request.headers.get("Origin")
        if origin is None:
            return await handler(request)
        if origin not in {"https://abcdzxx.vercel.app", "https://minigame.boomviet.com"}:
            raise web.HTTPForbidden()
        if request.method == "OPTIONS":
            method = {"event":"GET", "admin":"POST", "health": "GET", "rank": "GET", "start": "POST",
                      "join":"POST", "abandon":"POST", "finish": "POST", "history": "POST"}.get(request.path.rsplit('/',1)[-1])
            if not method or request.headers.get("Access-Control-Request-Method") != method:
                raise web.HTTPForbidden()
            response = web.Response(status=204, headers={
                "Access-Control-Allow-Methods": method,
                "Access-Control-Allow-Headers": "Content-Type",
                "Cache-Control": "no-store",
            })
        else:
            try:
                response = await handler(request)
            except web.HTTPException as exc:
                exc.headers["Access-Control-Allow-Origin"] = origin
                exc.headers.add("Vary", "Origin")
                raise
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers.add("Vary", "Origin")
        return response

    app = web.Application(client_max_size=16384, middlewares=[browser_origin])
    slots = asyncio.Semaphore(4)

    budgets = {}
    async def handle(request):
        if tunnel:
            if request.path != "/health" and not bot.cf_live:
                raise web.HTTPNotFound()
            if request.path != "/health" and not request.headers.get("Origin"):
                raise web.HTTPForbidden()
            minute = int(asyncio.get_running_loop().time() // 60)
            if minute != budgets.get(None):
                budgets.clear()
                budgets[None] = minute
            key = (request.headers.get("CF-Connecting-IP", "unknown"), request.path)
            if len(budgets) > 5000 or budgets.get(key, 0) >= (12 if request.path.endswith(("/start","/join")) else 90):
                raise web.HTTPTooManyRequests()
            budgets[key] = budgets.get(key, 0) + 1
        lei = request.path.startswith("/lei/")
        duck = request.path.startswith("/duck/")
        memory = request.path.startswith("/memory/")
        action = request.path.rsplit("/",1)[-1]
        try:
            if slots.locked():
                raise web.HTTPTooManyRequests()
            async with slots:
                data = {}
                if request.method == 'POST':
                    if request.content_type != 'application/json':
                        raise web.HTTPUnsupportedMediaType()
                    data = await asyncio.wait_for(request.json(), 5)
                    if type(data) is not dict:
                        raise ValueError
                if duck and action=="video":
                    rid=int(request.query.get("race","0"))
                    if not 1<=rid<=100000000 or not duckrace.movie(rid).is_file():
                        raise web.HTTPNotFound()
                    return web.FileResponse(duckrace.movie(rid),headers={"Content-Type":"video/mp4","Cache-Control":"public,max-age=86400"})
                if lei and action!="admin":
                    if action=="event" and "rid" in request.query:
                        data["rid"]=int(request.query['rid'])
                    result=await asyncio.to_thread(_lei_query,action,data)
                elif duck and action!="admin":
                    if action=="event":
                        data["race"]=int(request.query.get("race","0"))
                    result=await asyncio.to_thread(duckrace.query,action,data)
                elif action=="admin":
                    result = await _admin_request(bot,data,request.headers.get("CF-Connecting-IP","unknown") if tunnel else "local",memory,duck,lei)
                else:
                    if action=="start":
                        data["_client"] = request.headers.get("CF-Connecting-IP","") if tunnel else ""
                    result = await asyncio.to_thread(_noel_query, action, data, memory)
                    if action=="start" and "limit" in result:
                        return web.json_response(result,status=409,headers={"Cache-Control":"no-store"})
                return web.json_response(result, headers={'Cache-Control':'no-store'})
        except (ValueError, RecursionError, LookupError):
            raise web.HTTPBadRequest()
        except OverflowError:
            raise web.HTTPTooManyRequests()
        except (sqlite3.Error, asyncio.TimeoutError):
            raise web.HTTPServiceUnavailable()

    app.router.add_get('/lei/event',handle)
    app.router.add_post('/lei/join',handle)
    app.router.add_post('/lei/admin',handle)
    app.router.add_get('/duck/event',handle)
    app.router.add_get('/duck/video',handle)
    app.router.add_post('/duck/join',handle)
    app.router.add_post('/duck/admin',handle)
    for action in ('health','rank','event'):
        app.router.add_get('/'+action, handle)
    for action in ('start','finish','history','admin','abandon'):
        app.router.add_post('/'+action, handle)
    for action in ('rank','event'):
        app.router.add_get('/memory/'+action, handle)
    for action in ('start','finish','history','admin','abandon'):
        app.router.add_post('/memory/'+action, handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, '127.0.0.1', (8788 if bot.cf_mode == "named" else 0) if tunnel else 8787).start()
    except Exception:
        await runner.cleanup()
        raise
    if tunnel:
        bot.cf_runner = runner
    else:
        bot.noel_runner = runner


async def _noel_status(bot):
    import aiohttp
    markers = getattr(bot, 'noel_markers', {})
    if not markers:
        return 'Minigame v3 · Lỗi mở SQLite riêng.'
    persistence = ('Đã đọc được dấu từ bản trước.' if 1 in markers else
                   'Chưa thấy dấu bản đầu. Có thể VPS đã bỏ qua bản đó.')
    status = 'API nội bộ chưa chạy.'
    if getattr(bot, 'noel_runner', None):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as client:
                async with client.get('http://127.0.0.1:8787/health', allow_redirects=False) as r:
                    if r.status == 200 and (await r.json()).get('service') == 'bv-noel-v3':
                        status = 'API nội bộ và bảng lượt chơi hoạt động.'
        except Exception:
            status = 'Không đọc được trạng thái API nội bộ.'
    return (f"**Boom Việt • Minigame v3**\nSQLite · Mốc {markers[2]}\n{persistence}\n{status}"
            "\nAPI nội bộ 127.0.0.1:8787. Xem kết nối Cloudflare bằng bv tunnel.")


def _minigame_check():
    """Run only disposable local checks. Never touch live tables or listen publicly."""
    import shutil
    import socket
    import sys
    from tempfile import TemporaryDirectory

    lines = ["**Boom Việt • Kiểm tra Minigame v1**",
             f"Python {sys.version.split()[0]} · SQLite {sqlite3.sqlite_version}"]
    try:
        from aiohttp import web
        web.Application()
        lines.append("Thư viện API aiohttp · Sẵn sàng")
    except Exception:
        lines.append("Thư viện API aiohttp · Không khởi tạo được")
    try:
        free = shutil.disk_usage(DATABASE.parent).free
        lines.append(f"Ổ chứa dữ liệu bot · Trống {free / 2**30:.2f} GiB")
    except OSError:
        lines.append("Dung lượng trống · Chưa xác định")
    try:
        with TemporaryDirectory(dir=DATABASE.parent, prefix=".bv-check-") as folder:
            path = Path(folder) / "check.db"
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE probe (n INTEGER)")
                db.execute("INSERT INTO probe VALUES (1)")
                db.commit()
            with closing(sqlite3.connect(path)) as db:
                if db.execute("SELECT n FROM probe").fetchone() != (1,):
                    raise sqlite3.DatabaseError()
        lines.append("SQLite tạm cạnh dữ liệu bot · Ghi và đọc lại được")
    except (OSError, sqlite3.Error):
        lines.append("SQLite tạm · Lỗi tạo, ghi, đọc hoặc dọn tệp")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
        lines.append("TCP nội bộ · Mở được cổng tạm, đã đóng")
    except OSError:
        lines.append("TCP nội bộ · Không mở được cổng tạm")
    lines.extend(["Chưa xác minh HTTPS từ ngoài vào VPS hoặc dữ liệu sau khi deploy.",
                  "Dùng bv vps sau 5 giây để xem CPU, RAM và mạng đi ra."])
    return "\n".join(lines)


def _vps_limits(proc=Path("/proc/self")):
    """Read accessible Linux cgroup ancestors, including systemd service limits."""
    def read(path):
        try:
            return path.read_text().strip()
        except (OSError, UnicodeError):
            return ""

    groups = {}
    for line in read(proc / "cgroup").splitlines():
        parts = line.split(":", 2)
        if len(parts) == 3:
            for controller in parts[1].split(","):
                groups[controller] = Path(parts[2])

    def levels(controller):
        for line in read(proc / "mountinfo").splitlines():
            left, _, right = line.partition(" - ")
            fields, fs = left.split(), right.split()
            if len(fields) < 5 or len(fs) < 3:
                continue
            version = fs[0]
            if version == "cgroup2":
                group = groups.get("")
            elif version == "cgroup" and controller in fs[2].split(","):
                group = groups.get(controller)
            else:
                continue
            if group is None or ".." in group.parts or not group.is_absolute():
                continue
            root, mount = (Path(x.replace(r"\040", " ")) for x in fields[3:5])
            try:
                relative = group.relative_to(root)
            except ValueError:
                # A namespace can report / even for a mounted subtree.
                relative = group.relative_to("/")
            current = mount / relative
            if not current.is_dir():
                continue
            while True:
                yield current, version == "cgroup2"
                if current == mount:
                    break
                current = current.parent

    def limit(values, unit):
        if not values:
            return "không đọc được"
        value = min(values)
        return "không thấy giới hạn" if value == float("inf") else unit(value)

    quotas, memory = [], []
    for folder, v2 in levels("cpu"):
        try:
            if v2:
                quota, period = read(folder / "cpu.max").split()
            else:
                quota = read(folder / "cpu.cfs_quota_us")
                period = read(folder / "cpu.cfs_period_us")
            quotas.append(float("inf") if quota in ("max", "-1") else int(quota) / int(period))
        except (ValueError, ZeroDivisionError):
            continue
    for folder, v2 in levels("memory"):
        raw = read(folder / ("memory.max" if v2 else "memory.limit_in_bytes"))
        if raw == "max" or (raw.isdigit() and int(raw) >= 2**60):
            memory.append(float("inf"))
        elif raw.isdigit():
            memory.append(int(raw))
    return [
        "Trần CPU · " + limit(quotas, lambda x: f"{x:.3g} vCPU"),
        "Trần RAM · " + limit(memory, lambda x: f"{x / 2**30:.2f} GiB"),
    ]


async def _vps_network():
    import aiohttp

    async def check(session, host):
        loop = asyncio.get_running_loop()
        start = loop.time()
        try:
            async with session.head("https://" + host + "/", allow_redirects=False) as response:
                ms = (loop.time() - start) * 1000
                return f"{host} · HTTP {response.status} · {ms:.0f} ms"
        except asyncio.TimeoutError:
            return f"{host} · quá 4 giây"
        except (aiohttp.ClientError, OSError):
            return f"{host} · lỗi kết nối HTTPS"

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
        return await asyncio.gather(check(session, "vercel.com"), check(session, "supabase.com"))


# Private, read-only Linux diagnostics. No user input is passed to the OS.
def _vps_snapshot():
    import shutil
    import time

    def cpu():
        fields = Path("/proc/stat").read_text().splitlines()[0].split()
        ticks = list(map(int, fields[1:9]))
        return sum(ticks), sum(ticks[3:5])

    def size(n):
        return f"{n / (1024 ** 3):.2f} GiB"

    lines = ["**Boom Việt • VPS v2 | Linux**"]
    try:
        allowed = len(os.sched_getaffinity(0))
    except (OSError, AttributeError):
        allowed = "?"
    lines.append(f"CPU logic · Linux thấy {os.cpu_count() or '?'} · bot được dùng {allowed} luồng")
    try:
        lines.append("Tải trung bình 1 / 5 / 15 phút · " + " / ".join(f"{n:.2f}" for n in os.getloadavg()))
    except (OSError, AttributeError):
        pass
    try:
        a, idle_a = cpu()
        time.sleep(1)
        b, idle_b = cpu()
        usage = 100 * (1 - (idle_b - idle_a) / (b - a))
        lines.append(f"CPU (1 giây) · {min(100, max(0, usage)):.1f}%")
    except (OSError, ValueError, IndexError, ZeroDivisionError):
        lines.append("CPU · Không đọc được")
    try:
        mem = {line.split(':')[0]: int(line.split()[1]) * 1024
               for line in Path("/proc/meminfo").read_text().splitlines()
               if line.startswith(("MemTotal:", "MemAvailable:"))}
        total, free = mem["MemTotal"], mem["MemAvailable"]
        lines.append(f"RAM · {size(total - free)} / {size(total)} · khả dụng {size(free)}")
    except (OSError, ValueError, IndexError, KeyError):
        lines.append("RAM · Không đọc được")
    try:
        disk = shutil.disk_usage(".")
        lines.append(f"Ổ chứa bot · {size(disk.used)} / {size(disk.total)} · trống {size(disk.free)}")
    except OSError:
        lines.append("Ổ chứa bot · Không đọc được")
    try:
        minutes = int(float(Path("/proc/uptime").read_text().split()[0])) // 60
        lines.append(f"Máy đã chạy · {minutes // 1440} ngày {minutes // 60 % 24} giờ {minutes % 60} phút")
    except (OSError, ValueError, IndexError):
        pass
    lines.append("**Hạn mức cgroup đọc được**")
    try:
        lines.extend(_vps_limits())
    except (OSError, ValueError, RuntimeError):
        lines.append("Không đọc được hạn mức.")
    lines.append("Linux có thể hiển thị tài nguyên của máy chủ chung.")
    return "\n".join(lines)


class Bot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        self.role_jobs = set()
        super().__init__(command_prefix=commands.when_mentioned, intents=intents)

    async def close(self):
        try:
            await _cf_stop(self)
            trial = getattr(self, "tls_trial", None)
            if trial:
                trial.cancel()
                await asyncio.gather(trial, return_exceptions=True)
            if getattr(self, "noel_runner", None):
                await self.noel_runner.cleanup()
                self.noel_runner = None
        finally:
            await super().close()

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

        try:
            self.noel_markers = await asyncio.to_thread(_noel_storage, 2)
        except Exception:
            self.noel_markers = {}
        if self.noel_markers:
            try:
                await _noel_start(self)
                self.duck_worker = asyncio.create_task(duckrace.worker())
                await _cf_restore(self)
            except Exception:
                self.noel_runner = None
        await self.load_extension("cogs.boomviet")
        await self.load_extension("cogs.khovatpham")
        await self.load_extension("cogs.ticket")
        await self.load_extension("cogs.giveaway")
        await self.load_extension("cogs.greetings")
        await self.load_extension("cogs.taokenh")
        self.add_view(GenderPanel())
        self.add_view(GenderReview())
        self.add_view(GenderClose())
        await self.tree.sync()

    async def on_ready(self):
        print(f"Bot online: {self.user}", flush=True)

        # Remove the retired level system's dedicated database only.
        try:
            for suffix in ("", "-wal", "-shm", "-journal"):
                (Path.home() / ("boomviet_levels.sqlite3" + suffix)).unlink(missing_ok=True)
            print("Retired level database cleanup complete", flush=True)
        except OSError as exc:
            print(f"Retired level database cleanup failed: {exc}", flush=True)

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

    async def _vps_dm(self, message):
        command = message.content.strip().split()
        tunnel = command[:2] == ["bv", "tunnel"] and command[2:] in ([], ["on"], ["off"], ["game"], ["named"])
        if not tunnel and command not in (["bv","admin"], ["bv","admin","setup"], ["bv", "vps"], ["bv", "check"], ["bv", "api"], ["bv", "https"], ["bv", "tls"]):
            return
        if message.webhook_id is not None or not isinstance(message.channel, discord.DMChannel):
            return
        loop = asyncio.get_running_loop()
        if loop.time() < getattr(self, "_vps_next", 0):
            return
        # Use the actual application owner, not a guild admin or all team developers.
        app = self.application
        if app is None:
            return
        owner_id = app.team.owner_id if app.team else app.owner.id
        role = "owner" if message.author.id==owner_id else "staff"
        if role=="staff":
            if command!=["bv","admin"] or not await asyncio.to_thread(_is_staff,message.author.id):
                return
            if loop.time()<getattr(self,"_staff_next",0):
                return
            self._staff_next=loop.time()+5
        else:
            self._vps_next = loop.time() + 5
        if command[1]=="admin":
            if len(command)==3:
                self.admin_setup = _AdminSetup(owner_id)
                await message.channel.send(f"Mã cấu hình (3 phút) · `{self.admin_setup.code}`\nChọn tài khoản cần đặt hoặc thay đổi. Mật khẩu hiển thị rõ khi nhập. Không gửi mật khẩu vào chat.",view=self.admin_setup,delete_after=180)
            else:
                await message.channel.send("Đăng nhập bằng tài khoản và mật khẩu tại https://abcdzxx.vercel.app/adminbvv/")
            return
        if tunnel:
            try:
                report = await _cf_command(self, command[2] if len(command) == 3 else "status")
            except sqlite3.Error:
                report = "Lỗi lưu trạng thái Tunnel. Kiểm tra bv api."
            await message.channel.send(report, allowed_mentions=discord.AllowedMentions.none())
            return
        if command[1] in ("https", "tls"):
            try:
                report = await (_tls_trial(self) if command[1] == "tls" else _direct_status(self))
            except Exception:
                report = "Chưa kiểm tra được HTTPS trên máy."
            await message.channel.send(report, allowed_mentions=discord.AllowedMentions.none())
            return
        if command[1] == "api":
            await message.channel.send(await _noel_status(self), allowed_mentions=discord.AllowedMentions.none())
            return
        if command[1] == "check":
            try:
                report = await asyncio.wait_for(
                    loop.run_in_executor(None, _minigame_check), timeout=8
                )
            except Exception:
                report = "Không hoàn tất kiểm tra Minigame. Hãy thử lại sau."
            await message.channel.send(report, allowed_mentions=discord.AllowedMentions.none())
            return
        snapshot, network = await asyncio.gather(
            loop.run_in_executor(None, _vps_snapshot), _vps_network(), return_exceptions=True
        )
        report = snapshot if isinstance(snapshot, str) else "VPS v2 · Không đọc được tài nguyên"
        report += "\n**HTTPS đi ra**\n"
        report += "\n".join(network) if isinstance(network, list) else "Không kiểm tra được"
        report += "\nChỉ kiểm tra trang chủ, chưa đo tải hay kết nối vào VPS."
        await message.channel.send(report, allowed_mentions=discord.AllowedMentions.none())

    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return
        if message.guild is None:
            await self._vps_dm(message)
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



# Gender roles: persistent buttons and private review queue.
gender_lock = asyncio.Lock()

def gender_db():
    db = sqlite3.connect(DATABASE)
    db.execute("CREATE TABLE IF NOT EXISTS gender_config (guild INTEGER PRIMARY KEY, male INTEGER, female INTEGER, review INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS gender_requests (guild INTEGER, member INTEGER, message INTEGER, PRIMARY KEY(guild,member))")
    db.execute("CREATE TABLE IF NOT EXISTS gender_dm (guild INTEGER PRIMARY KEY, male TEXT, approved TEXT, rejected TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS gender_panel (guild INTEGER PRIMARY KEY, channel INTEGER, message INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS gender_rooms (guild INTEGER, member INTEGER, channel INTEGER, PRIMARY KEY(guild,member))")
    return db

def gender_config(guild):
    with closing(gender_db()) as db:
        return db.execute("SELECT male,female,review FROM gender_config WHERE guild=?", (guild,)).fetchone()

async def send_gender_dm(member, kind):
    defaults = ("Boom Việt: Bạn đã nhận role Nam.", "Boom Việt: Yêu cầu role Nữ đã được chấp nhận.", "Boom Việt: Yêu cầu role Nữ chưa được chấp nhận.")
    with closing(gender_db()) as db:
        row = db.execute("SELECT male,approved,rejected FROM gender_dm WHERE guild=?", (member.guild.id,)).fetchone()
    message = (row[kind] if row else None) or defaults[kind]
    try:
        await member.send(message, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass

def safe_gender_role(role):
    return role and role.is_assignable() and role.permissions.value == 0

class GenderReview(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def decide(self, i, approve):
        if not i.guild or not i.permissions.manage_roles:
            return await i.response.send_message("Bạn không có quyền xét duyệt.", ephemeral=True)
        await i.response.defer(ephemeral=True)
        async with gender_lock:
            with closing(gender_db()) as db:
                row = db.execute("SELECT member FROM gender_requests WHERE guild=? AND message=?", (i.guild.id,i.message.id)).fetchone()
                cfg = gender_config(i.guild.id)
                room = db.execute("SELECT channel FROM gender_rooms WHERE guild=? AND member=?", (i.guild.id,row[0])).fetchone() if row else None
                if not row or not cfg or i.channel_id != (room[0] if room else cfg[2]):
                    return await i.followup.send("Yêu cầu không còn hiệu lực.", ephemeral=True)
                try:
                    member = await i.guild.fetch_member(row[0])
                except discord.NotFound:
                    member = None
                if approve and member:
                    male,female = [i.guild.get_role(x) for x in cfg[:2]]
                    if not all(map(safe_gender_role,(male,female))):
                        return await i.followup.send("Kiểm tra quyền và vị trí role Nam/Nữ.", ephemeral=True)
                    try:
                        await member.remove_roles(male, reason="Gender role approval")
                        await member.add_roles(female, reason=f"Approved by {i.user.id}")
                    except discord.HTTPException:
                        return await i.followup.send("Không thể cấp role. Kiểm tra quyền bot.", ephemeral=True)
                db.execute("DELETE FROM gender_requests WHERE guild=? AND member=?", (i.guild.id,row[0]))
                db.commit()
            status = "Đã chấp nhận" if approve and member else "Đã từ chối hoặc thành viên đã rời máy chủ"
            await i.message.edit(content=f"{status} — BQT: {i.user.id}", view=None)
            if member:
                await send_gender_dm(member, 1 if approve else 2)
            await i.followup.send(status, ephemeral=True)
            if room:
                await i.message.edit(view=GenderClose())

    @discord.ui.button(label="Chấp nhận", style=discord.ButtonStyle.success, custom_id="bv_gender_approve")
    async def approve(self,i:discord.Interaction,button:discord.ui.Button):
        await self.decide(i,True)

    @discord.ui.button(label="Đóng ticket",style=discord.ButtonStyle.secondary,custom_id="bv_gender_review_close")
    async def close(self,i:discord.Interaction,button:discord.ui.Button):
        await GenderClose().close.callback(i)

    @discord.ui.button(label="Từ chối", style=discord.ButtonStyle.danger, custom_id="bv_gender_reject")
    async def reject(self,i:discord.Interaction,button:discord.ui.Button):
        await self.decide(i,False)

class GenderClose(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Đóng ticket",style=discord.ButtonStyle.secondary,custom_id="bv_gender_close")
    async def close(self,i:discord.Interaction,button:discord.ui.Button):
        if not i.guild or not i.permissions.manage_roles:
            return await i.response.send_message("Chỉ BQT được đóng ticket.",ephemeral=True)
        await i.response.defer(ephemeral=True)
        async with gender_lock:
            with closing(gender_db()) as db:
                row = db.execute("SELECT member FROM gender_rooms WHERE guild=? AND channel=?",(i.guild_id,i.channel_id)).fetchone()
                if not row:
                    return await i.followup.send("Ticket không hợp lệ.",ephemeral=True)
                try:
                    await i.channel.delete(reason=f"Gender ticket closed by {i.user.id}")
                except discord.HTTPException:
                    return await i.followup.send("Không thể đóng ticket.",ephemeral=True)
                db.execute("DELETE FROM gender_requests WHERE guild=? AND member=?",(i.guild_id,row[0]))
                db.execute("DELETE FROM gender_rooms WHERE guild=? AND member=?",(i.guild_id,row[0]))
                db.commit()

class GenderPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def choose(self,i,female_choice):
        await i.response.defer(ephemeral=True)
        async with gender_lock:
            cfg = gender_config(i.guild_id)
            if not cfg:
                return await i.followup.send("Chưa cấu hình vai trò.", ephemeral=True)
            male,female = [i.guild.get_role(x) for x in cfg[:2]]
            if not all(map(safe_gender_role,(male,female))):
                return await i.followup.send("Role chưa hợp lệ, liên hệ BQT.", ephemeral=True)
            member = await i.guild.fetch_member(i.user.id)
            if female in member.roles:
                return await i.followup.send("Bạn đã có role Nữ. Liên hệ BQT nếu muốn đổi.", ephemeral=True)
            with closing(gender_db()) as db:
                room = db.execute("SELECT channel FROM gender_rooms WHERE guild=? AND member=?",(i.guild_id,i.user.id)).fetchone()
                if room:
                    existing = i.guild.get_channel(room[0])
                    if existing:
                        return await i.followup.send(f"Bạn đã có ticket: {existing.mention}",ephemeral=True)
                    db.execute("DELETE FROM gender_rooms WHERE guild=? AND member=?",(i.guild_id,i.user.id))
                    db.execute("DELETE FROM gender_requests WHERE guild=? AND member=?",(i.guild_id,i.user.id))
                    db.commit()
                if db.execute("SELECT 1 FROM gender_requests WHERE guild=? AND member=?", (i.guild_id,i.user.id)).fetchone():
                    return await i.followup.send("Bạn đang có yêu cầu chờ duyệt.", ephemeral=True)
                if not female_choice:
                    if male in member.roles:
                        return await i.followup.send("Bạn đã có role Nam.",ephemeral=True)
                    try:
                        await member.add_roles(male,reason="Self-selected male role")
                    except discord.HTTPException:
                        return await i.followup.send("Bot không thể cấp role.",ephemeral=True)
                    await send_gender_dm(member, 0)
                    return await i.followup.send("Đã cấp role Nam.",ephemeral=True)
                channel = i.guild.get_channel(cfg[2])
                if not isinstance(channel,discord.TextChannel) or channel.permissions_for(i.guild.default_role).view_channel:
                    return await i.followup.send("Kênh xét duyệt chưa được cấu hình riêng tư.",ephemeral=True)
                overwrites = {
                    i.guild.default_role: discord.PermissionOverwrite(view_channel=False),
                    member: discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True),
                    i.guild.me: discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,manage_channels=True)
                }
                for role in i.guild.roles:
                    if role != i.guild.default_role and role.permissions.manage_roles and channel.permissions_for(role).view_channel:
                        overwrites[role] = discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)
                ticket = None
                try:
                    ticket = await i.guild.create_text_channel(name=f"role-nu-{member.id}",category=channel.category,overwrites=overwrites,reason="Female role registration")
                    msg = await ticket.send(content=member.mention,embed=discord.Embed(title="Đăng ký role Nữ",description="Chào bạn! BQT sẽ trao đổi với bạn tại đây trước khi xét duyệt. Không cần gửi giấy tờ hoặc thông tin nhạy cảm.",color=0xe879b0),view=GenderReview(),allowed_mentions=discord.AllowedMentions(users=True,roles=False,everyone=False))
                    db.execute("INSERT INTO gender_requests VALUES (?,?,?)",(i.guild_id,i.user.id,msg.id))
                    db.execute("INSERT INTO gender_rooms VALUES (?,?,?)",(i.guild_id,i.user.id,ticket.id))
                    db.commit()
                except discord.HTTPException:
                    if ticket:
                        try:
                            await ticket.delete()
                        except discord.HTTPException:
                            pass
                    return await i.followup.send("Không tạo được ticket. Kiểm tra quyền Manage Channels của bot.",ephemeral=True)
                try:
                    await channel.send(f"Yêu cầu role Nữ mới: {ticket.mention}",allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    pass
            await i.followup.send(f"Đã mở ticket: {ticket.mention}",ephemeral=True)

    @discord.ui.button(label="Nam",style=discord.ButtonStyle.primary,custom_id="bv_gender_male")
    async def male(self,i:discord.Interaction,button:discord.ui.Button):
        await self.choose(i,False)

    @discord.ui.button(label="Đăng ký role Nữ",style=discord.ButtonStyle.secondary,custom_id="bv_gender_female")
    async def female(self,i:discord.Interaction,button:discord.ui.Button):
        await self.choose(i,True)

@bot.tree.command(name="setgioitinh",description="Thiết lập bảng nhận role Nam/Nữ")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def setgioitinh(i:discord.Interaction,nam:discord.Role=None,nu:discord.Role=None,kenh:discord.TextChannel=None,duyet:discord.TextChannel=None,banner:discord.Attachment=None,dm_nam:app_commands.Range[str,1,2000]=None,dm_chapnhan:app_commands.Range[str,1,2000]=None,dm_tuchoi:app_commands.Range[str,1,2000]=None):
    if banner and (banner.content_type not in ("image/png","image/jpeg","image/gif","image/webp") or banner.size > 8*1024*1024):
        return await i.response.send_message("Banner phải là PNG, JPG, GIF hoặc WEBP tối đa 8 MB.",ephemeral=True)
    await i.response.defer(ephemeral=True)
    async with gender_lock:
        with closing(gender_db()) as db:
            old = gender_config(i.guild_id)
            panel = db.execute("SELECT channel,message FROM gender_panel WHERE guild=?", (i.guild_id,)).fetchone()
            if old:
                nam = nam or i.guild.get_role(old[0])
                nu = nu or i.guild.get_role(old[1])
                duyet = duyet or i.guild.get_channel(old[2])
            if panel:
                kenh = kenh or i.guild.get_channel(panel[0])
            if not all((nam,nu,kenh,duyet)):
                return await i.followup.send("Lần đầu thiết lập cần chọn Nam, Nữ, kênh nhận và kênh duyệt. Nếu đã có bảng từ phiên bản cũ, chọn lại kênh nhận một lần.",ephemeral=True)
            if nam == nu or not all(map(safe_gender_role,(nam,nu))) or kenh == duyet or duyet.permissions_for(i.guild.default_role).view_channel:
                return await i.followup.send("Kiểm tra role và quyền riêng tư kênh duyệt.",ephemeral=True)
            member_role = db.execute("SELECT role_id FROM member_roles WHERE guild_id=?",(i.guild_id,)).fetchone()
            if member_role and member_role[0] in (nam.id,nu.id):
                return await i.followup.send("Không dùng role Member làm role giới tính.",ephemeral=True)
            if old and old != (nam.id,nu.id,duyet.id) and db.execute("SELECT 1 FROM gender_requests WHERE guild=?",(i.guild_id,)).fetchone():
                return await i.followup.send("Hãy xử lý hết yêu cầu đang chờ trước khi đổi cấu hình.",ephemeral=True)
        previous = None
        try:
            if panel:
                channel = i.guild.get_channel(panel[0])
                if channel:
                    try:
                        previous = await channel.fetch_message(panel[1])
                    except discord.NotFound:
                        pass
            elif old:
                # Adopt an existing panel created by the earlier version.
                async for msg in kenh.history(limit=100):
                    if msg.author.id == bot.user.id and any(getattr(c,"custom_id",None) == "bv_gender_male" for row in msg.components for c in row.children):
                        previous = msg
                        break
            if panel and previous is None and not banner:
                return await i.followup.send("Bảng cũ không còn truy cập được. Hãy gửi banner mới để tạo lại bảng.",ephemeral=True)
            embed = previous.embeds[0].copy() if previous and previous.embeds else discord.Embed(title="ĐĂNG KÝ VAI TRÒ",description="Nam: cấp tự động.\nNữ: cần BQT xét duyệt.\nViệc chọn vai trò là tự nguyện.",color=0x3498db).set_footer(text="BOOM VIỆT • COMMUNITY")
            if previous and previous.channel.id == kenh.id:
                kwargs = dict(embed=embed,view=GenderPanel())
                if banner:
                    file = await banner.to_file()
                    embed.set_image(url=f"attachment://{file.filename}")
                    kwargs["attachments"] = [file]
                msg = await previous.edit(**kwargs)
            else:
                file = await banner.to_file() if banner else (await previous.attachments[0].to_file() if previous and previous.attachments else None)
                if file:
                    embed.set_image(url=f"attachment://{file.filename}")
                    msg = await kenh.send(embed=embed,view=GenderPanel(),file=file)
                else:
                    msg = await kenh.send(embed=embed,view=GenderPanel())
                if previous:
                    try:
                        await previous.edit(view=None)
                    except discord.HTTPException:
                        await i.followup.send("Không tắt được nút trên bảng cũ; hãy xóa bảng cũ thủ công.",ephemeral=True)
        except discord.HTTPException:
            return await i.followup.send("Không cập nhật được bảng. Kiểm tra quyền bot và banner.",ephemeral=True)
        with closing(gender_db()) as db:
            db.execute("INSERT OR REPLACE INTO gender_config VALUES (?,?,?,?)",(i.guild_id,nam.id,nu.id,duyet.id))
            db.execute("INSERT OR REPLACE INTO gender_panel VALUES (?,?,?)",(i.guild_id,kenh.id,msg.id))
            db.execute("INSERT INTO gender_dm VALUES (?,?,?,?) ON CONFLICT(guild) DO UPDATE SET male=COALESCE(excluded.male,male), approved=COALESCE(excluded.approved,approved), rejected=COALESCE(excluded.rejected,rejected)",(i.guild_id,dm_nam,dm_chapnhan,dm_tuchoi))
            db.commit()
    await i.followup.send("Đã cập nhật bảng nhận vai trò. Các trường bỏ trống được giữ nguyên.",ephemeral=True)


@bot.tree.command(name="setgioitinhdm",description="Chỉnh tin nhắn riêng khi cấp hoặc duyệt role")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def setgioitinhdm(i:discord.Interaction,dm_nam:app_commands.Range[str,1,2000]=None,dm_chapnhan:app_commands.Range[str,1,2000]=None,dm_tuchoi:app_commands.Range[str,1,2000]=None):
    with closing(gender_db()) as db:
        db.execute("INSERT INTO gender_dm VALUES (?,?,?,?) ON CONFLICT(guild) DO UPDATE SET male=COALESCE(excluded.male,male), approved=COALESCE(excluded.approved,approved), rejected=COALESCE(excluded.rejected,rejected)",(i.guild_id,dm_nam,dm_chapnhan,dm_tuchoi))
        db.commit()
    await i.response.send_message("Đã lưu nội dung DM.",ephemeral=True)

bot.run(os.environ["DISCORD_TOKEN"])

