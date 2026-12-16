# ============================================================
#  ربات مدیریت پورت — نسخه کامل:
#  ثبت، حذف، تمدید دستی، تمدید خودکار، پورت دائمی
# ============================================================

BOT_TOKEN = "8888900886:AAFhLuKR2gSXOifbJQ6XUqR2rYHdBP40qXE"

ADMIN_IDS = {8933484035}
NOTIFY_CHAT_ID = -1004484718285

DB_PATH = "ports.db"
PURGE_INTERVAL = 10         # هر چند ثانیه چک انقضا/تمدید انجام شود
TTL_UNIT_SECONDS = 1        # 1=ثانیه، 60=دقیقه

# ============================================================

import asyncio
import logging
import re
import time
from contextlib import suppress
from datetime import datetime, timezone
from functools import wraps

import aiosqlite
from telegram.ext import ApplicationBuilder, CommandHandler

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("port-bot")

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def fmt_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )


def fmt_ttl(seconds: int) -> str:
    if seconds < 0:
        return "منقضی"
    if seconds < 60:
        return f"{seconds} ثانیه"
    if seconds < 3600:
        return f"{seconds // 60} دقیقه"
    if seconds < 86400:
        return f"{seconds // 3600} ساعت"
    return f"{seconds // 86400} روز"


class PortManager:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._lock = asyncio.Lock()

    async def init(self) -> None:
        async with self._lock:
            async with aiosqlite.connect(self.db_path) as db:
                await db.execute("PRAGMA journal_mode=WAL")
                await db.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ports (
                        name TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        expires_at REAL NOT NULL,
                        created_at REAL NOT NULL,
                        created_by INTEGER,
                        auto_renew INTEGER DEFAULT 0,
                        auto_ttl INTEGER DEFAULT 0,
                        permanent INTEGER DEFAULT 0
                    )
                    """
                )
                # ارتقای جدول قدیمی (اگر ستون‌های جدید نبودن)
                cols = {
                    row[1]
                    for row in await (
                        await db.execute("PRAGMA table_info(ports)")
                    ).fetchall()
                }
                if "auto_renew" not in cols:
                    await db.execute(
                        "ALTER TABLE ports ADD COLUMN auto_renew INTEGER DEFAULT 0"
                    )
                if "auto_ttl" not in cols:
                    await db.execute(
                        "ALTER TABLE ports ADD COLUMN auto_ttl INTEGER DEFAULT 0"
                    )
                if "permanent" not in cols:
                    await db.execute(
                        "ALTER TABLE ports ADD COLUMN permanent INTEGER DEFAULT 0"
                    )

                await db.execute(
                    "CREATE INDEX IF NOT EXISTS idx_ports_expires "
                    "ON ports(expires_at)"
                )
                await db.commit()

    async def set_port(
        self,
        name,
        value,
        ttl_seconds,
        created_by=None,
        auto_renew=False,
        auto_ttl=0,
        permanent=False,
    ):
        if not NAME_RE.fullmatch(name):
            raise ValueError(
                "نام پورت نامعتبر است. فقط حروف انگلیسی، عدد، _ و - مجاز است."
            )
        if not permanent and ttl_seconds <= 0:
            raise ValueError("زمان انقضا باید بزرگ‌تر از صفر باشد.")

        now = time.time()
        if permanent:
            expires_at = now + 10**10
        else:
            expires_at = now + ttl_seconds

        async with self._lock:
            async with aiosqlite.connect(self.db_path) as db:
                cur = await db.execute(
                    "SELECT 1 FROM ports WHERE name = ?", (name,)
                )
                is_new = (await cur.fetchone()) is None

                await db.execute(
                    """
                    INSERT INTO ports(
                        name, value, expires_at, created_at, created_by,
                        auto_renew, auto_ttl, permanent
                    )
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                        value = excluded.value,
                        expires_at = excluded.expires_at,
                        created_at = excluded.created_at,
                        created_by = excluded.created_by,
                        auto_renew = excluded.auto_renew,
                        auto_ttl = excluded.auto_ttl,
                        permanent = excluded.permanent
                    """,
                    (
                        name,
                        str(value),
                        expires_at,
                        now,
                        created_by,
                        1 if auto_renew else 0,
                        int(auto_ttl),
                        1 if permanent else 0,
                    ),
                )
                await db.commit()
        return expires_at, is_new

    async def extend_port(self, name, ttl_seconds):
        if ttl_seconds <= 0:
            raise ValueError("زمان تمدید باید بزرگ‌تر از صفر باشد.")

        now = time.time()
        async with self._lock:
            async with aiosqlite.connect(self.db_path) as db:
                cur = await db.execute(
                    "SELECT value, expires_at, permanent "
                    "FROM ports WHERE name = ?",
                    (name,),
                )
                row = await cur.fetchone()
                if not row:
                    return None

                value, old_expires_at, permanent = row

                if permanent:
                    return value, old_expires_at, old_expires_at

                if old_expires_at <= now:
                    await db.execute(
                        "DELETE FROM ports WHERE name = ?", (name,)
                    )
                    await db.commit()
                    return None

                new_expires_at = old_expires_at + ttl_seconds
                await db.execute(
                    "UPDATE ports SET expires_at = ? WHERE name = ?",
                    (new_expires_at, name),
                )
                await db.commit()

        return value, new_expires_at, old_expires_at

    async def set_auto(self, name, ttl_seconds_or_none):
        """
        فعال/غیرفعال کردن auto-renew.
        اگر ttl_seconds_or_none=None باشد، auto خاموش می‌شود.
        """
        async with self._lock:
            async with aiosqlite.connect(self.db_path) as db:
                cur = await db.execute(
                    "SELECT 1 FROM ports WHERE name = ?", (name,)
                )
                if not (await cur.fetchone()):
                    return None

                if ttl_seconds_or_none is None:
                    await db.execute(
                        "UPDATE ports SET auto_renew = 0, auto_ttl = 0 "
                        "WHERE name = ?",
                        (name,),
                    )
                else:
                    if ttl_seconds_or_none <= 0:
                        raise ValueError("زمان auto-renew باید > 0 باشد.")
                    await db.execute(
                        "UPDATE ports SET auto_renew = 1, auto_ttl = ? "
                        "WHERE name = ?",
                        (int(ttl_seconds_or_none), name),
                    )
                await db.commit()
        return True

    async def get_port(self, name):
        async with self._lock:
            async with aiosqlite.connect(self.db_path) as db:
                cur = await db.execute(
                    "SELECT name, value, expires_at, created_at, created_by, "
                    "auto_renew, auto_ttl, permanent "
                    "FROM ports WHERE name = ?",
                    (name,),
                )
                row = await cur.fetchone()
                if not row:
                    return None
                if not row[7] and row[2] <= time.time():
                    await db.execute(
                        "DELETE FROM ports WHERE name = ?", (name,)
                    )
                    await db.commit()
                    return None
                return row

    async def delete_port(self, name) -> bool:
        async with self._lock:
            async with aiosqlite.connect(self.db_path) as db:
                cur = await db.execute(
                    "DELETE FROM ports WHERE name = ?", (name,)
                )
                await db.commit()
                return cur.rowcount > 0

    async def list_ports(self, limit=50):
        now = time.time()
        async with self._lock:
            async with aiosqlite.connect(self.db_path) as db:
                cur = await db.execute(
                    """
                    SELECT name, value, expires_at, created_at, created_by,
                           auto_renew, auto_ttl, permanent
                    FROM ports
                    WHERE permanent = 1 OR expires_at > ?
                    ORDER BY permanent DESC, expires_at ASC
                    LIMIT ?
                    """,
                    (now, limit),
                )
                return await cur.fetchall()

    async def process_expirations(self):
        """
        - پورت‌های منقضی که auto_renew دارن: خودکار تمدید می‌شن
        - پورت‌های منقضی بدون auto_renew: حذف می‌شن و برگردونده می‌شن
        برمی‌گرداند: (expired_rows, renewed_rows)
        """
        now = time.time()
        expired_rows = []
        renewed_rows = []

        async with self._lock:
            async with aiosqlite.connect(self.db_path) as db:
                cur = await db.execute(
                    "SELECT name, value, expires_at, auto_renew, auto_ttl "
                    "FROM ports WHERE permanent = 0 AND expires_at <= ?",
                    (now,),
                )
                rows = await cur.fetchall()

                for name, value, expires_at, auto_renew, auto_ttl in rows:
                    if auto_renew and auto_ttl and auto_ttl > 0:
                        new_exp = now + int(auto_ttl)
                        await db.execute(
                            "UPDATE ports SET expires_at = ? WHERE name = ?",
                            (new_exp, name),
                        )
                        renewed_rows.append((name, value, new_exp))
                    else:
                        await db.execute(
                            "DELETE FROM ports WHERE name = ?", (name,)
                        )
                        expired_rows.append((name, value, expires_at))

                await db.commit()

        return expired_rows, renewed_rows

    async def stats(self):
        now = time.time()
        async with self._lock:
            async with aiosqlite.connect(self.db_path) as db:
                cur = await db.execute("SELECT COUNT(*) FROM ports")
                total = (await cur.fetchone())[0]

                cur = await db.execute(
                    "SELECT COUNT(*) FROM ports "
                    "WHERE permanent = 1 OR expires_at > ?",
                    (now,),
                )
                active = (await cur.fetchone())[0]

                cur = await db.execute(
                    "SELECT COUNT(*) FROM ports "
                    "WHERE permanent = 0 AND expires_at <= ?",
                    (now,),
                )
                expired = (await cur.fetchone())[0]

        return {"total": total, "active": active, "expired": expired}


async def notify(app, text: str) -> None:
    try:
        await app.bot.send_message(
            chat_id=NOTIFY_CHAT_ID,
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as e:
        logger.warning("ارسال اعلان به %s ناموفق بود: %s", NOTIFY_CHAT_ID, e)


async def expiration_worker(manager, app, interval):
    while True:
        try:
            expired_rows, renewed_rows = await manager.process_expirations()

            if renewed_rows:
                logger.info("%s پورت خودکار تمدید شد.", len(renewed_rows))
                lines = ["♻️ <b>تمدید خودکار</b>:"]
                for name, value, new_exp in renewed_rows:
                    lines.append(
                        f"• <code>{name}</code> = {value} → "
                        f"{fmt_ts(new_exp)}"
                    )
                await notify(app, "\n".join(lines))

            if expired_rows:
                logger.info(
                    "%s پورت منقضی حذف شد.", len(expired_rows)
                )
                lines = ["⏰ <b>پورت‌های منقضی‌شده</b>:"]
                for name, value, _ in expired_rows:
                    lines.append(f"• <code>{name}</code> = {value}")
                await notify(app, "\n".join(lines))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("خطا در worker")
        await asyncio.sleep(interval)


def admin_only(func):
    @wraps(func)
    async def wrapper(update, context):
        user = update.effective_user
        admins = context.bot_data.get("admin_ids", set())
        if not user or user.id not in admins:
            if update.effective_message:
                await update.effective_message.reply_text("⛔️ دسترسی ندارید.")
            return
        return await func(update, context)

    return wrapper


HELP_TEXT = """🤖 <b>مدیریت پورت‌ها</b>

/add &lt;name&gt; &lt;value&gt; &lt;ttl&gt;
مثال: <code>/add q17avl 1122334455 60</code>

/perm &lt;name&gt; &lt;value&gt;
پورت دائمی (بدون انقضا)

/extend &lt;name&gt; &lt;ttl&gt;
تمدید دستی

/auto &lt;name&gt; &lt;ttl&gt;
فعال‌سازی تمدید خودکار
مثال: <code>/auto q17avl 60</code>

/unauto &lt;name&gt;
خاموش کردن تمدید خودکار

/get &lt;name&gt; — مشاهدهٔ پورت
/del &lt;name&gt; — حذف پورت
/list — لیست پورت‌های فعال
/stats — آمار
/purge — حذف دستی منقضی‌ها
/help — همین راهنما
"""


def flags_str(auto_renew, auto_ttl, permanent):
    flags = []
    if permanent:
        flags.append("♾ دائمی")
    if auto_renew and auto_ttl:
        flags.append(f"♻️ auto/{fmt_ttl(auto_ttl)}")
    return " ".join(flags) if flags else "—"


async def cmd_start(update, context):
    await update.effective_message.reply_text(HELP_TEXT, parse_mode="HTML")


@admin_only
async def cmd_add(update, context):
    args = context.args
    if len(args) < 3:
        await update.effective_message.reply_text(
            "فرمت درست: /add <name> <value> <ttl>"
        )
        return

    name = args[0]
    try:
        ttl_raw = int(args[-1])
    except ValueError:
        await update.effective_message.reply_text(
            "زمان انقضا باید عدد صحیح باشد."
        )
        return

    ttl = ttl_raw * TTL_UNIT_SECONDS
    value = " ".join(args[1:-1])
    manager = context.bot_data["manager"]

    try:
        expires_at, is_new = await manager.set_port(
            name=name,
            value=value,
            ttl_seconds=ttl,
            created_by=update.effective_user.id,
        )
    except ValueError as e:
        await update.effective_message.reply_text(f"❌ {e}")
        return

    status = "ایجاد شد" if is_new else "به‌روزرسانی شد"
    await update.effective_message.reply_text(
        f"✅ پورت <code>{name}</code> {status}.\n"
        f"مقدار: <code>{value}</code>\n"
        f"انقضا: {fmt_ts(expires_at)} ({fmt_ttl(ttl)} دیگر)",
        parse_mode="HTML",
    )

    icon = "🆕" if is_new else "♻️"
    await notify(
        context.application,
        f"{icon} <b>پورت {status}</b>\n"
        f"نام: <code>{name}</code>\n"
        f"مقدار: <code>{value}</code>\n"
        f"انقضا: {fmt_ts(expires_at)}",
    )


@admin_only
async def cmd_perm(update, context):
    args = context.args
    if len(args) < 2:
        await update.effective_message.reply_text(
            "فرمت درست: /perm <name> <value>"
        )
        return

    name = args[0]
    value = " ".join(args[1:])
    manager = context.bot_data["manager"]

    try:
        expires_at, is_new = await manager.set_port(
            name=name,
            value=value,
            ttl_seconds=0,
            created_by=update.effective_user.id,
            permanent=True,
        )
    except ValueError as e:
        await update.effective_message.reply_text(f"❌ {e}")
        return

    status = "ایجاد شد" if is_new else "به‌روزرسانی شد"
    await update.effective_message.reply_text(
        f"♾ پورت دائمی <code>{name}</code> {status}.\n"
        f"مقدار: <code>{value}</code>",
        parse_mode="HTML",
    )

    await notify(
        context.application,
        f"♾ <b>پورت دائمی {status}</b>\n"
        f"نام: <code>{name}</code>\n"
        f"مقدار: <code>{value}</code>",
    )


@admin_only
async def cmd_extend(update, context):
    if len(context.args) != 2:
        await update.effective_message.reply_text(
            "فرمت درست: /extend <name> <ttl>"
        )
        return

    name = context.args[0]
    try:
        ttl_raw = int(context.args[1])
    except ValueError:
        await update.effective_message.reply_text(
            "زمان تمدید باید عدد صحیح باشد."
        )
        return

    ttl = ttl_raw * TTL_UNIT_SECONDS
    manager = context.bot_data["manager"]

    try:
        result = await manager.extend_port(name, ttl)
    except ValueError as e:
        await update.effective_message.reply_text(f"❌ {e}")
        return

    if not result:
        await update.effective_message.reply_text(
            "❌ پورت پیدا نشد یا منقضی شده است."
        )
        return

    value, new_expires_at, _ = result
    await update.effective_message.reply_text(
        f"♻️ پورت <code>{name}</code> تمدید شد.\n"
        f"مقدار: <code>{value}</code>\n"
        f"انقضای جدید: {fmt_ts(new_expires_at)} "
        f"({fmt_ttl(int(new_expires_at - time.time()))} دیگر)",
        parse_mode="HTML",
    )

    await notify(
        context.application,
        f"♻️ <b>پورت تمدید شد</b>\n"
        f"نام: <code>{name}</code>\n"
        f"مقدار: <code>{value}</code>\n"
        f"انقضای جدید: {fmt_ts(new_expires_at)}",
    )


@admin_only
async def cmd_auto(update, context):
    if len(context.args) != 2:
        await update.effective_message.reply_text(
            "فرمت درست: /auto <name> <ttl>"
        )
        return

    name = context.args[0]
    try:
        ttl_raw = int(context.args[1])
    except ValueError:
        await update.effective_message.reply_text(
            "زمان auto-renew باید عدد صحیح باشد."
        )
        return

    ttl = ttl_raw * TTL_UNIT_SECONDS
    manager = context.bot_data["manager"]

    try:
        ok = await manager.set_auto(name, ttl)
    except ValueError as e:
        await update.effective_message.reply_text(f"❌ {e}")
        return

    if not ok:
        await update.effective_message.reply_text("❌ پورت پیدا نشد.")
        return

    await update.effective_message.reply_text(
        f"♻️ تمدید خودکار برای <code>{name}</code> فعال شد.\n"
        f"هر بار که منقضی بشه، {fmt_ttl(ttl)} دیگه تمدید می‌شه.",
        parse_mode="HTML",
    )
    await notify(
        context.application,
        f"♻️ <b>auto-renew فعال شد</b>\n"
        f"نام: <code>{name}</code>\n"
        f"بازه: {fmt_ttl(ttl)}",
    )


@admin_only
async def cmd_unauto(update, context):
    if len(context.args) != 1:
        await update.effective_message.reply_text("فرمت: /unauto <name>")
        return

    name = context.args[0]
    manager = context.bot_data["manager"]

    ok = await manager.set_auto(name, None)
    if not ok:
        await update.effective_message.reply_text("❌ پورت پیدا ن
