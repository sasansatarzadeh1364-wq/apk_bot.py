import asyncio, logging, re, time, os
from contextlib import suppress
from datetime import datetime, timezone
from functools import wraps
import aiosqlite
from telegram.ext import ApplicationBuilder, CommandHandler

BOT_TOKEN = "8888900886:AAFhLuKR2gSXOifbJQ6XUqR2rYHdBP40qXE"
ADMIN_IDS = {8933484035}
NOTIFY_CHAT_ID = -1004484718285
DB_PATH = "ports.db"
PURGE_INTERVAL = 10
TTL_UNIT = 1

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("bot")
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

def ts(x): return datetime.fromtimestamp(x, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
def ttl_s(s):
    if s < 0: return "منقضی"
    if s < 60: return f"{s} ثانیه"
    if s < 3600: return f"{s//60} دقیقه"
    if s < 86400: return f"{s//3600} ساعت"
    return f"{s//86400} روز"

class DB:
    def __init__(self, p): self.p = p; self.lk = asyncio.Lock()
    async def init(self):
        async with self.lk, aiosqlite.connect(self.p) as d:
            await d.execute("PRAGMA journal_mode=WAL")
            await d.execute("""CREATE TABLE IF NOT EXISTS ports(
                name TEXT PRIMARY KEY, value TEXT, expires_at REAL,
                created_at REAL, created_by INTEGER,
                auto_renew INTEGER DEFAULT 0, auto_ttl INTEGER DEFAULT 0,
                permanent INTEGER DEFAULT 0)""")
            await d.commit()
    async def set(self, name, val, ttl, uid=None, auto=False, attl=0, perm=False):
        if not NAME_RE.fullmatch(name): raise ValueError("نام نامعتبر است")
        if not perm and ttl <= 0: raise ValueError("زمان باید > 0 باشد")
        now = time.time(); exp = now + (10**10 if perm else ttl)
        async with self.lk, aiosqlite.connect(self.p) as d:
            c = await d.execute("SELECT 1 FROM ports WHERE name=?", (name,))
            new = (await c.fetchone()) is None
            await d.execute("""INSERT INTO ports(name,value,expires_at,created_at,created_by,auto_renew,auto_ttl,permanent)
                VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(name) DO UPDATE SET value=excluded.value,expires_at=excluded.expires_at,
                created_at=excluded.created_at,created_by=excluded.created_by,
                auto_renew=excluded.auto_renew,auto_ttl=excluded.auto_ttl,permanent=excluded.permanent""",
                (name, str(val), exp, now, uid, int(auto), int(attl), int(perm)))
            await d.commit()
        return exp, new
    async def extend(self, name, ttl):
        if ttl <= 0: raise ValueError("زمان باید > 0 باشد")
        now = time.time()
        async with self.lk, aiosqlite.connect(self.p) as d:
            c = await d.execute("SELECT value,expires_at,permanent FROM ports WHERE name=?", (name,))
            r = await c.fetchone()
            if not r: return None
            val, old, perm = r
            if perm: return val, old
            if old <= now:
                await d.execute("DELETE FROM ports WHERE name=?", (name,))
                await d.commit(); return None
            new = old + ttl
            await d.execute("UPDATE ports SET expires_at=? WHERE name=?", (new, name))
            await d.commit()
        return val, new
    async def set_auto(self, name, ttl):
        async with self.lk, aiosqlite.connect(self.p) as d:
            c = await d.execute("SELECT 1 FROM ports WHERE name=?", (name,))
            if not await c.fetchone(): return False
            if ttl is None:
                await d.execute("UPDATE ports SET auto_renew=0,auto_ttl=0 WHERE name=?", (name,))
            else:
                if ttl <= 0: raise ValueError("زمان باید > 0 باشد")
                await d.execute("UPDATE ports SET auto_renew=1,auto_ttl=? WHERE name=?", (int(ttl), name))
            await d.commit()
        return True
    async def get(self, name):
        async with self.lk, aiosqlite.connect(self.p) as d:
            c = await d.execute("SELECT name,value,expires_at,created_at,created_by,auto_renew,auto_ttl,permanent FROM ports WHERE name=?", (name,))
            r = await c.fetchone()
            if not r: return None
            if not r[7] and r[2] <= time.time():
                await d.execute("DELETE FROM ports WHERE name=?", (name,))
                await d.commit(); return None
            return r
    async def delete(self, name):
        async with self.lk, aiosqlite.connect(self.p) as d:
            c = await d.execute("DELETE FROM ports WHERE name=?", (name,))
            await d.commit()
            return c.rowcount > 0
    async def list(self):
        now = time.time()
        async with self.lk, aiosqlite.connect(self.p) as d:
            c = await d.execute("SELECT name,value,expires_at,auto_renew,auto_ttl,permanent FROM ports WHERE permanent=1 OR expires_at>? ORDER BY permanent DESC, expires_at ASC LIMIT 50", (now,))
            return await c.fetchall()
    async def process(self):
        now = time.time(); exp=[]; ren=[]
        async with self.lk, aiosqlite.connect(self.p) as d:
            c = await d.execute("SELECT name,value,expires_at,auto_renew,auto_ttl FROM ports WHERE permanent=0 AND expires_at<=?", (now,))
            for n,v,e,a,at in await c.fetchall():
                if a and at > 0:
                    ne = now + int(at)
                    await d.execute("UPDATE ports SET expires_at=? WHERE name=?", (ne,n))
                    ren.append((n,v,ne))
                else:
                    await d.execute("DELETE FROM ports WHERE name=?", (n,))
                    exp.append((n,v,e))
            await d.commit()
        return exp, ren
    async def stats(self):
        now = time.time()
        async with self.lk, aiosqlite.connect(self.p) as d:
            t=(await (await d.execute("SELECT COUNT(*) FROM ports")).fetchone())[0]
            a=(await (await d.execute("SELECT COUNT(*) FROM ports WHERE permanent=1 OR expires_at>?", (now,))).fetchone())[0]
            e=(await (await d.execute("SELECT COUNT(*) FROM ports WHERE permanent=0 AND expires_at<=?", (now,))).fetchone())[0]
        return t,a,e

async def notify(app, text):
    with suppress(Exception):
        await app.bot.send_message(chat_id=NOTIFY_CHAT_ID, text=text, parse_mode="HTML")

async def worker(db, app, iv):
    while True:
        try:
            exp, ren = await db.process()
            if ren:
                txt = "♻️ <b>تمدید خودکار</b>:\n" + "\n".join(f"• <code>{n}</code> = {v}" for n,v,_ in ren)
                await notify(app, txt)
            if exp:
                txt = "⏰ <b>پورت‌های منقضی‌شده</b>:\n" + "\n".join(f"• <code>{n}</code> = {v}" for n,v,_ in exp)
                await notify(app, txt)
        except asyncio.CancelledError: raise
        except Exception: log.exception("worker")
        await asyncio.sleep(iv)

def admin(f):
    @wraps(f)
    async def w(u, c):
        if not u.effective_user or u.effective_user.id not in c.bot_data["admins"]:
            await u.effective_message.reply_text("⛔️ دسترسی ندارید")
            return
        return await f(u, c)
    return w

HELP = """<b>مدیریت پورت</b>
/add name value ttl
/perm name value (دائمی)
/extend name ttl (تمدید دستی)
/auto name ttl (تمدید خودکار)
/unauto name
/get name /del name /list /stats /purge"""

async def start(u,c): await u.effective_message.reply_text(HELP, parse_mode="HTML")

@admin
async def add(u,c):
    a=c.args
    if len(a)<3: return await u.effective_message.reply_text("فرمت: /add name value ttl")
    try: t=int(a[-1])*TTL_UNIT
    except: return await u.effective_message.reply_text("ttl باید عدد باشد")
    n=a[0]; v=" ".join(a[1:-1])
    try: exp,new=await c.bot_data["db"].set(n,v,t,u.effective_user.id)
    except Exception as e: return await u.effective_message.reply_text(f"❌ {e}")
    st="ایجاد شد" if new else "به‌روزرسانی شد"
    await u.effective_message.reply_text(f"✅ <code>{n}</code> {st}\nمقدار: <code>{v}</code>\nانقضا: {ts(exp)} ({ttl_s(t)})", parse_mode="HTML")
    await notify(c.application, f"🆕 <b>پورت {st}</b>\nنام: <code>{n}</code>\nمقدار: <code>{v}</code>\nانقضا: {ts(exp)}")

@admin
async def perm(u,c):
    a=c.args
    if len(a)<2: return await u.effective_message.reply_text("فرمت: /perm name value")
    n=a[0]; v=" ".join(a[1:])
    try: _,new=await c.bot_data["db"].set(n,v,0,u.effective_user.id,perm=True)
    except Exception as e: return await u.effective_message.reply_text(f"❌ {e}")
    st="ایجاد شد" if new else "به‌روزرسانی شد"
    await u.effective_message.reply_text(f"♾ <code>{n}</code> دائمی {st}\nمقدار: <code>{v}</code>", parse_mode="HTML")
    await notify(c.application, f"♾ <b>پورت دائمی {st}</b>\nنام: <code>{n}</code>\nمقدار: <code>{v}</code>")

@admin
async def extend(u,c):
    if len(c.args)!=2: return await u.effective_message.reply_text("فرمت: /extend name ttl")
    n=c.args[0]
    try: t=int(c.args[1])*TTL_UNIT
    except: return await u.effective_message.reply_text("ttl باید عدد باشد")
    try: r=await c.bot_data["db"].extend(n,t)
    except Exception as e: return await u.effective_message.reply_text(f"❌ {e}")
    if not r: return await u.effective_message.reply_text("❌ پورت پیدا نشد یا منقضی شده")
    v,exp=r
    await u.effective_message.reply_text(f"♻️ <code>{n}</code> تمدید شد\nانقضای جدید: {ts(exp)}", parse_mode="HTML")
    await notify(c.application, f"♻️ <b>تمدید دستی</b>\nنام: <code>{n}</code>\nمقدار: <code>{v}</code>\nانقضا: {ts(exp)}")

@admin
async def auto(u,c):
    if len(c.args)!=2: return await u.effective_message.reply_text("فرمت: /auto name ttl")
    n=c.args[0]
    try: t=int(c.args[1])*TTL_UNIT
    except: return await u.effective_message.reply_text("ttl باید عدد باشد")
    try: ok=await c.bot_data["db"].set_auto(n,t)
    except Exception as e: return await u.effective_message.reply_text(f"❌ {e}")
    if not ok: return await u.effective_message.reply_text("❌ پورت پیدا نشد")
    await u.effective_message.reply_text(f"♻️ تمدید خودکار <code>{n}</code> فعال شد ({ttl_s(t)})", parse_mode="HTML")

@admin
async def unauto(u,c):
    if len(c.args)!=1: return await u.effective_message.reply_text("فرمت: /unauto name")
    ok=await c.bot_data["db"].set_auto(c.args[0], None)
    await u.effective_message.reply_text("✅ خاموش شد" if ok else "❌ پیدا نشد")

@admin
async def get(u,c):
    if len(c.args)!=1: return await u.effective_message.reply_text("فرمت: /get name")
    r=await c.bot_data["db"].get(c.args[0])
    if not r: return await u.effective_message.reply_text("❌ پیدا نشد یا منقضی شده")
    n,v,exp,cr,by,ar,at,pm=r
    ex="♾ دائمی" if pm else f"{ts(exp)} ({ttl_s(int(exp-time.time()))})"
    fl=[]
    if pm: fl.append("دائمی")
    if ar and at: fl.append(f"auto/{ttl_s(at)}")
    await u.effective_message.reply_text(f"نام: <code>{n}</code>\nمقدار: <code>{v}</code>\nانقضا: {ex}\nوضعیت: {' '.join(fl) or '-'}", parse_mode="HTML")

@admin
async def dele(u,c):
    if len(c.args)!=1: return await u.effective_message.reply_text("فرمت: /del name")
    n=c.args[0]
    if await c.bot_data["db"].delete(n):
        await u.effective_message.reply_text(f"🗑 <code>{n}</code> حذف شد", parse_mode="HTML")
        await notify(c.application, f"🗑 <b>حذف شد</b>\n<code>{n}</code>")
    else: await u.effective_message.reply_text("❌ پیدا نشد")

@admin
async def lst(u,c):
    rows=await c.bot_data["db"].list()
    if not rows: return await u.effective_message.reply_text("هیچ پورت فعالی نیست")
    out=["📋 <b>پورت‌های فعال</b>:"]
    for n,v,exp,ar,at,pm in rows:
        t="♾" if pm else ttl_s(int(exp-time.time()))
        out.append(f"• <code>{n}</code> = {v} | {t}")
    await u.effective_message.reply_text("\n".join(out), parse_mode="HTML")

@admin
async def stats(u,c):
    t,a,e=await c.bot_data["db"].stats()
    await u.effective_message.reply_text(f"📊 کل:{t} فعال:{a} منقضی:{e}")

@admin
async def purge(u,c):
    exp,ren=await c.bot_data["db"].process()
    await u.effective_message.reply_text(f"🧹 {len(exp)} حذف، ♻️ {len(ren)} تمدید")

async def main():
    if "توکن" in BOT_TOKEN: raise RuntimeError("BOT_TOKEN را عوض کن")
    db=DB(DB_PATH); await db.init()
    app=ApplicationBuilder().token(BOT_TOKEN).build()
    app.bot_data["db"]=db; app.bot_data["admins"]=ADMIN_IDS
    for cmd,fn in [("start",start),("help",start),("add",add),("perm",perm),("extend",extend),("auto",auto),("unauto",unauto),("get",get),("del",dele),("list",lst),("stats",stats),("purge",purge)]:
        app.add_handler(CommandHandler(cmd, fn))
    await app.initialize(); await app.start(); await app.updater.start_polling()
    log.info("ONLINE")
    task=asyncio.create_task(worker(db,app,PURGE_INTERVAL))
    try:
        await notify(app, "✅ ربات فعال شد")
        await asyncio.Event().wait()
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError): await task
        await app.updater.stop(); await app.stop(); await app.shutdown()

if __name__=="__main__":
    try: asyncio.run(main())
    except KeyboardInterrupt: print("Stop")
