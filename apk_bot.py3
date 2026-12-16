import os
import re
import html
import time
import shutil
import hashlib
import sqlite3
import logging
import subprocess
from datetime import datetime
from urllib.parse import quote

import requests
import xmltodict
import yaml
import telebot
from bs4 import BeautifulSoup
from fpdf import FPDF

# ==========================================
# 🔑 تنظیمات (فقط این بخش را ویرایش کنید)
# ==========================================
TOKEN = '9122793196:AAFDzyp_AFqOaKSj8YDa7ruB2PRjYTBcIdA'
VT_API_KEY = ''          # اختیاری (خالی بگذارید اگر ندارید)
GEMINI_API_KEY = ''      # اختیاری (خالی بگذارید اگر ندارید)
TARGET_GROUP_ID = -1004451998148  # آیدی گروه شما

# ==========================================
# ⚙️ تنظیمات اولیه
# ==========================================
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

bot = telebot.TeleBot(TOKEN, parse_mode=None)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, 'bot_history.db')

# اتصال اختیاری به Gemini
ai_client = None
if GEMINI_API_KEY and not GEMINI_API_KEY.startswith('کلید_API') and len(GEMINI_API_KEY) > 15:
    try:
        from google import genai
        ai_client = genai.Client(api_key=GEMINI_API_KEY)
    except Exception as e:
        logging.warning(f"Gemini غیرفعال شد: {e}")

# الگوهای کلیدهای پنهان
SECRET_PATTERNS = {
    "Google API": r"AIzaSy[A-Za-z0-9_-]{33}",
    "AWS Access Key": r"AKIA[0-9A-Z]{16}",
    "Telegram Bot Token": r"\d{8,10}:[a-zA-Z0-9_-]{35}",
    "Stripe API": r"sk_live_[0-9a-zA-Z]{24}",
    "Firebase URL": r"https://[a-z0-9.-]+\.firebaseio\.com",
    "Generic Password": r"password[\"']?\s*[:=]\s*[\"']([^\"']+)[\"']",
}

# ==========================================
# 🗄️ دیتابیس
# ==========================================
def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS files
                 (sha256 TEXT PRIMARY KEY, filename TEXT, date TEXT)''')
    conn.commit()
    conn.close()

def check_db(sha256):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT filename, date FROM files WHERE sha256 = ?", (sha256,))
    row = c.fetchone()
    conn.close()
    return row

def save_to_db(sha256, filename):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO files (sha256, filename, date) VALUES (?, ?, ?)",
              (sha256, filename, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    conn.commit()
    conn.close()

init_db()

# ==========================================
# 📄 ساخت PDF (با پشتیبانی از فونت فارسی/یونیکد)
# ==========================================
def get_pdf_font():
    candidates = [
        os.path.join(BASE_DIR, 'Vazirmatn-Regular.ttf'),
        '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
        '/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf',
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    # تلاش برای دانلود فونت وزیرمتن
    try:
        font_url = "https://github.com/google/fonts/raw/main/ofl/vazirmatn/Vazirmatn-Regular.ttf"
        r = requests.get(font_url, timeout=15)
        if r.status_code == 200 and len(r.content) > 10000:
            out = os.path.join(BASE_DIR, 'Vazirmatn-Regular.ttf')
            with open(out, 'wb') as f:
                f.write(r.content)
            return out
    except Exception:
        pass
    return None

def create_pdf(filename, content):
    pdf = FPDF()
    pdf.add_page()
    font_path = get_pdf_font()
    if font_path:
        pdf.add_font("CustomFont", fname=font_path)
        pdf.set_font("CustomFont", size=10)
    else:
        pdf.set_font("helvetica", size=10)
        # جلوگیری از کرش فونت内置 برای کاراکترهای غیرلاتین
        content = content.encode('latin-1', 'replace').decode('latin-1')

    pdf.cell(0, 10, text=f"Security Report: {filename}", ln=True, align='C')
    pdf.ln(5)
    pdf.multi_cell(0, 7, text=content)
    pdf_path = os.path.join(BASE_DIR, f"report_{int(time.time())}.pdf")
    pdf.output(pdf_path)
    return pdf_path

# ==========================================
# 🧠 توابع هوش مصنوعی
# ==========================================
def ask_ai_free(prompt):
    """سرویس رایگان Pollinations (بدون کلید)"""
    encoded = quote(prompt)
    r = requests.get(f"https://text.pollinations.ai/{encoded}", timeout=35)
    r.raise_for_status()
    return r.text

def ask_ai_best(prompt):
    """اگر Gemini فعال بود از Gemini، وگرنه Pollinations"""
    if ai_client:
        try:
            res = ai_client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
            if res and res.text:
                return res.text
        except Exception as e:
            logging.warning(f"Gemini error: {e}")
    try:
        return ask_ai_free(prompt)
    except Exception as e:
        return f"خطا در دریافت پاسخ AI: {e}"

# ==========================================
# 📦 تحلیل‌گر APK
# ==========================================
class APKParse:
    def __init__(self, apk_path, output_path):
        self.apk_path = apk_path
        self.output_path = output_path
        self.bundle_id = "?"
        self.version_string = "?"
        self.version_code = "?"
        self.checksum_sha1 = None
        self.checksum_sha256 = None
        self.permissions = []
        self.urls = set()
        self.secrets = set()
        self.vt_result = "بررسی نشده"
        self.is_spyware = False
        self.spy_flags = []

    def read_yaml(self):
        path = os.path.join(self.output_path, 'apktool.yml')
        with open(path, 'r', encoding='utf-8', errors='ignore') as file:
            lines = [ln for ln in file.readlines() if not ln.startswith('!!')]
        return yaml.safe_load('\n'.join(lines)) or {}

    def read_xml(self):
        path = os.path.join(self.output_path, 'AndroidManifest.xml')
        with open(path, 'r', encoding='utf-8', errors='ignore') as file:
            return xmltodict.parse(file.read())

    def extract_information(self):
        try:
            yaml_data = self.read_yaml()
            version_info = yaml_data.get('versionInfo', {}) or {}
            self.version_code = version_info.get('versionCode', '?')
            self.version_string = version_info.get('versionName', '?')

            xml_data = self.read_xml()
            manifest = xml_data.get('manifest', {}) if isinstance(xml_data, dict) else {}
            self.bundle_id = manifest.get('@package', '?')

            perms = manifest.get('uses-permission', [])
            if isinstance(perms, dict):
                perms = [perms]
            if not isinstance(perms, list):
                perms = []
            for p in perms:
                if isinstance(p, dict):
                    name = p.get('@android:name', '')
                    if name:
                        self.permissions.append(name.replace('android.permission.', ''))
        except Exception as e:
            logging.warning(f"Extract info warning: {e}")

        perm_names = [p.split('.')[-1] for p in self.permissions]
        if 'CAMERA' in perm_names:
            self.spy_flags.append("دسترسی دوربین")
        if 'RECORD_AUDIO' in perm_names:
            self.spy_flags.append("دسترسی میکروفون")
        if 'SYSTEM_ALERT_WINDOW' in perm_names:
            self.spy_flags.append("نمایش پنجره روی برنامه‌ها (Overlay)")
        if 'READ_SMS' in perm_names or 'RECEIVE_SMS' in perm_names:
            self.spy_flags.append("دسترسی پیامک‌ها")
        if 'ACCESS_FINE_LOCATION' in perm_names:
            self.spy_flags.append("موقعیت مکانی دقیق")
        if 'INTERNET' in perm_names and len(self.spy_flags) >= 2:
            self.is_spyware = True

    def find_urls_and_secrets(self):
        url_pattern = re.compile(r'https?://[^\s"\'<>\\]+')
        for root, _, files in os.walk(self.output_path):
            for file in files:
                if file.endswith(('.xml', '.html', '.smali', '.json', '.txt', '.properties')):
                    try:
                        with open(os.path.join(root, file), 'r', errors='ignore') as f:
                            content = f.read()
                        for m in url_pattern.findall(content):
                            self.urls.add(m)
                        for name, pattern in SECRET_PATTERNS.items():
                            for match in re.findall(pattern, content):
                                val = match if isinstance(match, str) else str(match)
                                self.secrets.add(f"{name}: {val}")
                    except Exception:
                        pass

    def check_virustotal(self):
        if not VT_API_KEY or len(VT_API_KEY) < 20:
            self.vt_result = "کلید VirusTotal تنظیم نشده"
            return
        url = f"https://www.virustotal.com/api/v3/files/{self.checksum_sha256}"
        try:
            r = requests.get(url, headers={"x-apikey": VT_API_KEY}, timeout=15)
            if r.status_code == 200:
                stats = r.json()['data']['attributes']['last_analysis_stats']
                malicious = stats.get('malicious', 0)
                total = sum(stats.values())
                if malicious > 0:
                    self.vt_result = f"⚠️ خطر! {malicious} از {total} موتور آن را مخرب دانسته‌اند"
                else:
                    self.vt_result = f"✅ پاک ({total} موتور بررسی شد)"
            elif r.status_code == 404:
                self.vt_result = "در دیتابیس VirusTotal یافت نشد (هش ناشناس)"
            else:
                self.vt_result = f"خطا در VirusTotal (کد {r.status_code})"
        except Exception:
            self.vt_result = "خطای شبکه در ارتباط با VirusTotal"

    def generate_checksums(self):
        sha1 = hashlib.sha1()
        sha256 = hashlib.sha256()
        with open(self.apk_path, 'rb') as f:
            for chunk in iter(lambda: f.read(65536), b''):
                sha1.update(chunk)
                sha256.update(chunk)
        self.checksum_sha1 = sha1.hexdigest()
        self.checksum_sha256 = sha256.hexdigest()

    def work(self):
        res = subprocess.run(
            ['apktool', 'd', self.apk_path, '-o', self.output_path, '-f'],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180
        )
        if res.returncode != 0:
            err = res.stderr.decode('utf-8', errors='ignore')[:300]
            raise Exception(f"apktool ناموفق بود: {err}")
        self.generate_checksums()
        self.extract_information()
        self.find_urls_and_secrets()
        self.check_virustotal()

# ==========================================
# 📄 تحلیل‌گر TXT
# ==========================================
class TXTParse:
    def __init__(self, path):
        self.path = path
        self.content = ""
        self.urls = set()
        self.secrets = set()
        self.suspicious = set()

    def analyze(self):
        try:
            with open(self.path, 'r', encoding='utf-8', errors='ignore') as f:
                self.content = f.read()
        except Exception:
            pass
        url_pattern = re.compile(r'https?://[^\s"\'<>]+')
        for m in url_pattern.findall(self.content):
            self.urls.add(m)
        for name, pattern in SECRET_PATTERNS.items():
            for match in re.findall(pattern, self.content):
                self.secrets.add(f"{name}: {match}")
        patterns = [
            r'powershell\s+-e', r'Invoke-WebRequest', r'wget\s+http',
            r'curl\s+http', r'bash\s+-i', r'nc\s+-e', r'/bin/sh',
            r'eval\(', r'base64_decode'
        ]
        for pat in patterns:
            if re.search(pat, self.content, re.IGNORECASE):
                self.suspicious.add(pat)

# ==========================================
# 🤖 هندلرهای تلگرام
# ==========================================
@bot.message_handler(commands=['start', 'help'])
def cmd_start(msg):
    text = (
        "👋 سلام! ربات تحلیل‌گر امنیتی فعال است.\n\n"
        "📱 ارسال فایل APK یا TXT → تحلیل استاتیک + جستجوی کلید + VirusTotal + گزارش PDF\n"
        "🔗 ارسال لینک (http...) → بررسی سایت\n"
        "🧠 دستور /ai <سوال> → پرسش از هوش مصنوعی\n"
    )
    try:
        bot.reply_to(msg, text)
    except Exception as e:
        logging.error(f"Reply error: {e}")

@bot.message_handler(commands=['ai', 'story'])
def cmd_ai(message):
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        bot.reply_to(message, "مثال:\n/ai یک داستان کوتاه بگو")
        return
    query = parts[1].strip()
    bot.send_chat_action(message.chat.id, 'typing')
    answer = ask_ai_best(query)
    if len(answer) > 4000:
        answer = answer[:4000] + "\n...(کوتاه شد)"
    bot.reply_to(message, answer)

@bot.message_handler(func=lambda m: m.text and m.text.strip().startswith('http'))
def handle_url(msg):
    url = msg.text.strip().split()[0]
    bot.reply_to(msg, "🌐 در حال بررسی لینک...")
    try:
        r = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=12)
        soup = BeautifulSoup(r.text, 'html.parser')
        title = soup.title.string.strip() if soup.title and soup.title.string else "بدون عنوان"
        proto = "HTTPS (امن)" if url.lower().startswith("https") else "HTTP (ناامن)"
        result = (
            f"🔗 لینک: {url}\n"
            f"📑 عنوان: {title}\n"
            f"🔒 پروتکل: {proto}\n"
            f"📡 کد وضعیت: {r.status_code}\n"
        )
        bot.reply_to(msg, result)
    except Exception as e:
        bot.reply_to(msg, f"❌ خطا در بررسی لینک: {e}")

@bot.message_handler(content_types=['document'])
def handle_document(msg):
    filename = msg.document.file_name or "file"
    low = filename.lower()

    if not (low.endswith('.apk') or low.endswith('.txt')):
        bot.reply_to(msg, "❌ فقط فایل‌های .apk یا .txt پشتیبانی می‌شوند.")
        return

    if (msg.document.file_size or 0) > 20 * 1024 * 1024:
        bot.reply_to(msg, "❌ حجم فایل بیشتر از ۲۰ مگابایت است (محدودیت API تلگرام).")
        return

    bot.reply_to(msg, "⏳ در حال دانلود فایل از تلگرام...")
    try:
        file_info = bot.get_file(msg.document.file_id)
        downloaded = bot.download_file(file_info.file_path)
    except Exception as e:
        bot.reply_to(msg, f"❌ خطا در دانلود فایل (فیلترشکن/دسترسی): {e}")
        return

    user_dir = os.path.join(BASE_DIR, f"work_{msg.from_user.id}_{int(time.time())}")
    os.makedirs(user_dir, exist_ok=True)
    file_path = os.path.join(user_dir, os.path.basename(filename))

    with open(file_path, 'wb') as f:
        f.write(downloaded)

    try:
        if low.endswith('.apk'):
            bot.reply_to(msg, "🔍 در حال دیکامپایل و تحلیل APK...")
            out_dir = os.path.join(user_dir, "parsed")
            parser = APKParse(file_path, out_dir)
            parser.work()

            db_row = check_db(parser.checksum_sha256)
            if db_row:
                db_note = f"\n📂 قبلاً در {db_row[1]} با نام {db_row[0]} تحلیل شده بود."
            else:
                save_to_db(parser.checksum_sha256, filename)
                db_note = "\n💾 نتیجه در دیتابیس ذخیره شد."

            lines = [
                f"📦 Package: {parser.bundle_id}",
                f"🔢 Version: {parser.version_string} (code {parser.version_code})",
                f"🔑 SHA-256: {parser.checksum_sha256}",
                f"🛡 VirusTotal: {parser.vt_result}",
                f"🔐 تعداد مجوزها: {len(parser.permissions)}",
                db_note,
            ]
            if parser.is_spyware:
                lines.insert(0, "🚨 هشدار: الگوهای مشکوک به جاسوس‌افزار یافت شد!")
                lines.append("پرچم‌های مشکوک: " + "، ".join(parser.spy_flags))

            if parser.permissions:
                lines.append("\n📋 مجوزها:\n" + "، ".join(parser.permissions[:25]))
            if parser.secrets:
                lines.append(f"\n🚨 کلیدهای پنهان ({len(parser.secrets)}):")
                for s in list(parser.secrets)[:8]:
                    lines.append("• " + s)
            if parser.urls:
                lines.append(f"\n🌐 لینک‌های یافت شده ({len(parser.urls)}):")
                for u in list(parser.urls)[:8]:
                    lines.append("• " + u[:80])

            report = "\n".join(str(x) for x in lines)
            bot.send_message(msg.chat.id, report[:4000])

            bot.reply_to(msg, "📄 در حال ساخت PDF...")
            pdf_path = create_pdf(filename, report)
            with open(pdf_path, 'rb') as pdf_file:
                bot.send_document(msg.chat.id, pdf_file)
            os.remove(pdf_path)

            bot.reply_to(msg, "🧠 در حال تحلیل نهایی با هوش مصنوعی...")
            prompt = (
                f"این یک گزارش تحلیل امنیتی APK است:\n"
                f"Package: {parser.bundle_id}\n"
                f"Permissions: {', '.join(parser.permissions[:30])}\n"
                f"Secrets found: {len(parser.secrets)}\n"
                f"VirusTotal: {parser.vt_result}\n"
                f"لطفاً در ۳-۴ خط به فارسی بگو این اپ چقدر خطرناک است و نکته مهم چیست."
            )
            ai_reply = ask_ai_best(prompt)
            bot.reply_to(msg, f"🤖 نظر هوش مصنوعی:\n{ai_reply[:3500]}")

        elif low.endswith('.txt'):
            bot.reply_to(msg, "📄 در حال تحلیل فایل متنی...")
            parser = TXTParse(file_path)
            parser.analyze()

            lines = [f"📄 گزارش فایل: {filename}"]
            if parser.suspicious:
                lines.append("\n🚨 الگوهای مشکوک/مخرب:")
                for c in parser.suspicious:
                    lines.append("• " + c)
            if parser.secrets:
                lines.append(f"\n🚨 کلیدهای پنهان ({len(parser.secrets)}):")
                for s in list(parser.secrets)[:8]:
                    lines.append("• " + s)
            if parser.urls:
                lines.append(f"\n🌐 لینک‌ها ({len(parser.urls)}):")
                for u in list(parser.urls)[:10]:
                    lines.append("• " + u[:80])

            report = "\n".join(lines)
            bot.send_message(msg.chat.id, report[:4000])

            pdf_path = create_pdf(filename, report)
            with open(pdf_path, 'rb') as pdf_file:
                bot.send_document(msg.chat.id, pdf_file)
            os.remove(pdf_path)

    except Exception as e:
        logging.exception("Analyze failed")
        bot.reply_to(msg, f"❌ خطا در تحلیل: {e}")
    finally:
        shutil.rmtree(user_dir, ignore_errors=True)

# ==========================================
# 🚀 اجرا
# ==========================================
if __name__ == '__main__':
    if not TOKEN or TOKEN.startswith('توکن_'):
        raise SystemExit("❌ ابتدا TOKEN را در کد قرار دهید.")
    try:
        bot.remove_webhook()
    except Exception as e:
        logging.warning(f"remove_webhook warning: {e}")
    print("🤖 ربات تمیز ۳.۰ روشن شد...")
    bot.infinity_polling(timeout=30, long_polling_timeout=25)
