"""Boom Việt – races, public replay data and off-thread MP4 rendering."""
import asyncio, json, math, os, random, re, secrets, shutil, sqlite3, subprocess, sys, time
from pathlib import Path
from contextlib import closing

ROOT = Path.home() / "boomviet_ducks"
DB = ROOT / "events.sqlite3"
def init():
    ROOT.mkdir(mode=0o700,exist_ok=True)
    with closing(sqlite3.connect(DB)) as db, db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS races(id INTEGER PRIMARY KEY,enabled INTEGER,opening INTEGER,
            start INTEGER,duration INTEGER,prizes TEXT,draw TEXT,video TEXT DEFAULT 'waiting');
        CREATE TABLE IF NOT EXISTS ducks(race INTEGER,num INTEGER,player TEXT COLLATE NOCASE,
            skin INTEGER,PRIMARY KEY(race,num),UNIQUE(race,player));
        CREATE TABLE IF NOT EXISTS audit(at INTEGER,actor TEXT,details TEXT);
        """)
        db.execute("INSERT OR IGNORE INTO races(id,enabled,opening,start,duration,prizes) VALUES(1,0,0,0,60,'[0,0,0,0,0]')")


def movie(rid):
    return ROOT / ('race-%d.mp4'%rid)


def query(action,data):
    now=int(time.time()*1000)
    with closing(sqlite3.connect(DB,timeout=4)) as db, db:
        db.row_factory=sqlite3.Row
        write=action!='event'
        if write: db.execute('BEGIN IMMEDIATE')
        latest=db.execute('SELECT max(id) FROM races').fetchone()[0]
        rid=data.get('race') or latest
        if type(rid)!=int or not 1<=rid<=latest: raise ValueError
        def read():
            return dict(db.execute('SELECT * FROM races WHERE id=?',(rid,)).fetchone())
        r=read()
        def due():
            return bool(r['start'] and now>=r['start'])
        def count():
            return db.execute('SELECT count(*) FROM ducks WHERE race=?',(rid,)).fetchone()[0]
        def roster():
            return [list(x) for x in db.execute('SELECT num,skin FROM ducks WHERE race=? ORDER BY num',(rid,))]
        if due() and r['draw'] is None:
            if not write:
                db.execute('BEGIN IMMEDIATE')
                r=read()
            if due() and r['draw'] is None:
                field=roster()
                secrets.SystemRandom().shuffle(field)
                for row in field: row.append(secrets.randbelow(100000))
                db.execute('UPDATE races SET draw=?,enabled=0 WHERE id=?',(json.dumps(field),rid))
                r=read()
        finished=bool(due() and now>=r['start']+r['duration']*1000)
        if action=='tick':
            job=db.execute("""SELECT id,duration,draw FROM races WHERE draw IS NOT NULL AND draw!='[]'
                AND start+duration*1000<=? AND video='waiting' ORDER BY id LIMIT 1""",(now,)).fetchone()
            return tuple(job) if job else None
        if action=='admin':
            op=data.get('op')
            if op=='new':
                if rid!=latest or not finished: raise ValueError
                db.execute("INSERT INTO races(enabled,opening,start,duration,prizes) VALUES(0,0,0,60,'[0,0,0,0,0]')")
                rid=latest=latest+1
                r=read()
                finished=False
            elif op=='settings':
                if rid!=latest or due(): raise ValueError
                enabled,opening,start,duration,prizes=[data.get(k) for k in ('enabled','opening','start','duration','prizes')]
                if (type(enabled)!=bool or any(type(v)!=int for v in [opening,start,duration])
                    or not 30<=duration<=120 or not 0<=opening<4102444800000
                    or not 0<=start<4102444800000 or (start and start<=max(now,opening))
                    or (not start and (enabled or count())) or type(prizes)!=list or len(prizes)!=5
                    or any(type(p)!=int or not 0<=p<=100000 for p in prizes)): raise ValueError
                db.execute("UPDATE races SET enabled=?,opening=?,start=?,duration=?,prizes=? WHERE id=?",
                    (enabled,opening,start,duration,json.dumps(prizes),rid))
                r=read()
            elif op=='retry':
                if r['video']!='error': raise ValueError
                db.execute("UPDATE races SET video='waiting' WHERE id=?",(rid,))
                r=read()
            elif op!='view': raise ValueError
            if op!='view':
                db.execute('INSERT INTO audit VALUES(?,?,?)',(now,data['_role'],json.dumps([rid,op,r['enabled'],r['start'],r['duration'],r['prizes']])))
        n=count()
        opened=bool(r['enabled'] and r['opening']<=now<r['start'] and n<1000)
        if action=='join':
            player=data.get('id')
            skin=data.get('skin')
            if not isinstance(player,str) or not re.fullmatch('[A-Za-z0-9_.-]{1,24}',player) or type(skin)!=int or not 0<=skin<8:
                raise ValueError
            if not opened or rid!=latest or data.get('race')!=rid:return {'error':'closed'}
            try: db.execute('INSERT INTO ducks VALUES(?,?,?,?)',(rid,n+1,player,skin))
            except sqlite3.IntegrityError:return {'error':'duplicate'}
            return {'num':n+1,'race':rid}
        draw=json.loads(r.pop('draw') or '[]')
        r.update(now=now,latest=latest,count=n,open=opened,finished=finished,prizes=json.loads(r['prizes']))
        if action=='event':
            r['field']=draw if due() else roster()
        if action=='admin':
            r['winners']=[]
            if finished:
                for num,skin,_ in draw[:5]:
                    player=db.execute('SELECT player FROM ducks WHERE race=? AND num=?',(rid,num)).fetchone()[0]
                    r['winners'].append([num,player])
        return r


def status(rid,value):
    with closing(sqlite3.connect(DB)) as db,db:
        db.execute("UPDATE races SET video=? WHERE id=?",(value,rid))


async def worker():
    while True:
        try:
            job=await asyncio.to_thread(query,'tick',{})
            if job:
                rid,seconds,draw=job
                try:
                    proc=await asyncio.create_subprocess_exec(sys.executable,str(Path(__file__).resolve()),str(rid))
                    try:code=await asyncio.wait_for(proc.wait(),900)
                    except (asyncio.TimeoutError,asyncio.CancelledError):
                        proc.kill()
                        await proc.wait()
                        raise
                    if code or not movie(rid).is_file():raise RuntimeError()
                    await asyncio.to_thread(status,rid,'ready')
                except Exception:
                    await asyncio.to_thread(status,rid,'error')
        except Exception as exc:
            print('DuckRace',type(exc).__name__,flush=True)
        await asyncio.sleep(3)


def duck(i):
    from PIL import Image,ImageDraw
    im=Image.new('RGBA',(64,60))
    d=ImageDraw.Draw(im)
    ink='#45223c'
    c,shade=['#ffdb38 #ef8521','#ff8bae #df4486','#69dcff #3181e2','#ffffff #94bddc','#ffc339 #e46a1c','#b6f65a #41b46a','#cc9cff #8860dd','#ffec86 #edab24'][i].split()
    def oval(x,y,X,Y,color,line=ink,w=2):d.ellipse((x,y,X,Y),color,line,w)
    def poly(p,color):
        d.polygon(p,color);d.line(p+[p[0]],ink,2,joint='curve')
    poly([(19,37),(3,28),(7,46),(15,51)],c)
    oval(7,29,51,55,shade)
    d.ellipse((9,30,49,50),c)
    oval(22,9,54,41,c)
    d.ellipse((25,12,41,23),'#fff3ad' if i in (0,4,7) else c)
    d.arc((26,13,44,31),195,275,'white',3)
    oval(45,27,62,35,'#ff8120')
    d.line((51,31,60,31),'#bd4615',2)
    oval(40,20,46,28,ink)
    d.ellipse((41,21,43,23),'white')
    d.ellipse((32,29,39,32),'#ff9265')
    d.arc((13,33,32,47),8,166,ink,2)
    d.line((15,37,23,39),'white',2)
    if i==1:
        for x in [20,33]:oval(x,5,x+12,16,'#ff376c')
        oval(28,8,36,15,'#fff280')
    if i==2:
        d.rounded_rectangle((30,19,54,29),4,'#102454')
        d.line((33,25,38,21),'#bcfaff',2)
    if i==3:
        poly([(13,16),(36,2),(59,16)],'#e4963f')
        d.line((36,5,26,14),'#ffe47a',3)
    if i==4:poly([(23,14),(19,3),(30,8),(36,1),(42,8),(51,3),(48,14)],'#ffe752')
    if i==5:
        oval(23,4,50,17,'#166c69')
        d.rounded_rectangle((24,12,57,17),3,'#1a9856',ink,2)
    if i==6:
        oval(20,1,50,9,'#ffca28')
        d.ellipse((25,4,45,6),(0,0,0,0))
    if i==7:
        poly([(20,15),(23,6),(45,4),(52,15)],'#f34b3a')
        d.ellipse((32,7,38,13),'#fff153')
    return im


def river():
    from PIL import Image,ImageDraw
    im=Image.new('RGB',(960,480),'#20cbd9')
    d=ImageDraw.Draw(im);rng=random.Random(23)
    for y in range(480):
        a=abs(y-240)/240
        d.line((0,y,960,y),(int(23+47*a),int(162+55*a),int(219+13*a)))
    for _ in range(480):
        x,y=rng.randrange(960),rng.randrange(480)
        d.line((x,y,x+rng.randrange(3,26),y),rng.choice(['#5adee9','#29bbe0','#13a5d4']),2)
    for k in range(2):
        d=ImageDraw.Draw(im)
        for x in range(-8,970,16):
            y=18+rng.randrange(8)
            for add,color in [(14,'#92f6ee'),(10,'#2f8582'),(7,'#b27743'),(4,'#ffcb6d'),(0,'#52ad52'),(-5,'#a4de46')]:
                d.rectangle((x,0,x+16,y+add),color)
            if rng.random()<.48:
                d.ellipse((x-5,1,x+12,17),'#197e59')
                d.ellipse((x-4,-2,x+11,12),'#58bf4f')
                d.line((x+1,1,x+6,1),'#caed45',3)
            if rng.random()<.28:
                d.ellipse((x,11,x+7,18),'#fffdf2');d.rectangle((x+3,13,x+5,16),'#ff9868')
        im=im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    return im

def position(row,k,n,t):
    num,skin,s=row
    limit=.9+.01*min(k,5)+.05*max(0,k-5)/max(1,n-6)
    u=t/limit
    if u>=1: return 850+min(75,(u-1)*950),True
    shift=math.sin(math.pi*u)
    x=55+795*u+(s%305)*(1-u)**5+shift*(170*math.sin(s+u*10)+55*math.sin(s*.73+u*18))
    return x,False


def render(path,field,duration,rid):
    from PIL import Image,ImageDraw,ImageFont
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        ff=get_ffmpeg_exe()
    except Exception:ff=shutil.which('ffmpeg')
    if not ff: raise RuntimeError("FFmpeg missing")
    def font(size):
        try:return ImageFont.truetype('DejaVuSans-Bold.ttf',size)
        except OSError:
            try:return ImageFont.load_default(size=size)
            except TypeError:return ImageFont.load_default()
    big,small=font(22),font(17)
    fps=15
    tmp=path.with_suffix('.tmp.mp4')
    cmd=[ff,'-v','error','-y','-f','rawvideo','-pix_fmt','rgb24','-s','960x540','-r',str(fps),'-i','-',
         '-an','-vcodec','libx264','-threads','1','-preset','veryfast','-crf','24','-pix_fmt','yuv420p',
         '-movflags','+faststart',str(tmp)]
    bg=river()
    n=len(field)
    size=48 if n<=40 else 29 if n<=150 else 19 if n<=350 else 10
    sprites=[duck(i).resize((size,size),Image.Resampling.LANCZOS) for i in range(8)]
    with subprocess.Popen(cmd,stdin=subprocess.PIPE) as encoder:
        for frame in range((duration+5)*fps):
            t=min(1,frame/(duration*fps))
            screen=Image.new('RGB',(960,540),'#072655')
            offset=int(t*2160)%960
            screen.paste(bg,(-offset,60));screen.paste(bg,(960-offset,60))
            d=ImageDraw.Draw(screen)
            for y in range(100,500,10):
                for j in range(2):
                    d.rectangle((850+j*10,y,859+j*10,y+9),'white' if (y//10+j)%2 else '#222849')
            flock=[]
            for k,row in enumerate(field):
                x,done=position(row,k,n,t)
                y=121+((row[0]*.61803399)%1)*354+math.sin(row[0]+t*55)*4
                flock.append((x,-k,int(y),row))
            flock.sort()
            top=sorted(flock,key=lambda a:(a[0]<850,-a[1] if a[0]>=850 else -a[0]))[:5]
            d.text((15,15),'BOOM VIỆT   /   ĐUA VỊT   #%d'%rid,font=big,fill='#ffdc4e')
            d.text((403,20),'TOP 5    '+'    '.join('#%03d'%p[3][0] for p in top),font=small,fill='white')
            d.rectangle((0,55,int(960*t),59),'#ffd334')
            for x,_,y,row in flock:
                sprite=sprites[row[1]]
                if size>15:d.line((x-size,y+size*.37,x,y+size*.37),'#adffff',2)
                screen.paste(sprite,(int(x)-size//2,y-size//2),sprite)
            for x,_,y,row in top[:1]:
                d.rounded_rectangle((x-34,y-39,x+34,y-16),7,'#0a305b')
                d.text((x-27,y-39),'#%03d'%row[0],font=small,fill='#ffe55f')
            if t==1:
                d.rounded_rectangle((260,112,700,474),20,'#09265c','#ffdd44',4)
                d.text((300,140),'KẾT QUẢ  /  TOP 5',font=big,fill='#ffdd44')
                for k,row in enumerate(field[:5]):
                    y=198+50*k
                    d.text((320,y),str(k+1),font=big,fill='#ffdd44')
                    icon=duck(row[1]).resize((47,44))
                    screen.paste(icon,(405,y-10),icon)
                    d.text((505,y),'#%03d'%row[0],font=big,fill='white')
            encoder.stdin.write(screen.tobytes())
        encoder.stdin.close()
        if encoder.wait():raise RuntimeError('video error')
    tmp.replace(path)


if __name__=='__main__':
    if hasattr(os,'nice'):os.nice(10)
    rid=int(sys.argv[1])
    with closing(sqlite3.connect(DB)) as db:
        seconds,field=db.execute('SELECT duration,draw FROM races WHERE id=?',(rid,)).fetchone()
    render(movie(rid),json.loads(field),seconds,rid)
