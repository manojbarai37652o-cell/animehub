import os
import sys
import time
import json
import html
from collections import Counter
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse, urljoin
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from requests.adapters import HTTPAdapter
from bs4 import BeautifulSoup

ROOT_DIR = os.getcwd()
DB_FILE = os.path.join(ROOT_DIR, "database", "storage.json")

# लोकल पीसी पर टेस्ट करने के लिए .env लोड करो
env_path = os.path.join(ROOT_DIR, ".env")
if os.path.exists(env_path):
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

SITE_URL = "https://animenest.co.in"
SITE_DOMAIN = urlparse(SITE_URL).netloc.lower()
MAX_WORKERS = 3  # Render सर्वर पर लोड और झूठे 429 एरर से बचने के लिए सुरक्षित स्पीड

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
}


def get_ist_time_str():
    ist = timezone(timedelta(hours=5, minutes=30))
    return datetime.now(ist).strftime("%d %b %Y, %I:%M %p IST")


def create_http_session():
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=MAX_WORKERS + 3, pool_maxsize=MAX_WORKERS + 3)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update(HEADERS)
    return session


def normalize_internal_url(href, base_url=SITE_URL):
    if not href:
        return ""
    href = href.strip()
    if href.startswith(("#", "mailto:", "tel:", "javascript:")):
        return ""
    full = urljoin(base_url, href)
    parsed = urlparse(full)
    if parsed.scheme not in ("http", "https"):
        return ""
    if parsed.netloc.lower() != SITE_DOMAIN:
        return ""
    clean = f"https://{SITE_DOMAIN}{parsed.path}"
    if parsed.query:
        clean += f"?{parsed.query}"
    return clean.rstrip("/") if parsed.path != "/" else f"https://{SITE_DOMAIN}/"


def load_db_stats():
    """database/storage.json से कुल एनीमे, सीज़न और एपिसोड्स गिनता है"""
    if not os.path.exists(DB_FILE):
        return 0, 0, 0
    try:
        with open(DB_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        anime_list = data.get("anime_list", [])
        total_anime = len(anime_list)
        total_seasons = 0
        total_eps = 0

        for a in anime_list:
            eps = a.get("episodes", [])
            if isinstance(eps, list):
                total_eps += len(eps)
            seasons = a.get("seasons", [])
            if isinstance(seasons, list):
                total_seasons += len(seasons)
                for s in seasons:
                    if isinstance(s, dict) and isinstance(s.get("episodes"), list):
                        total_eps += len(s["episodes"])

        return total_anime, total_seasons, total_eps
    except Exception:
        return 0, 0, 0


def check_homepage_and_links(session):
    """होमपेज की स्पीड, स्टेटस और होमपेज पर मौजूद सभी अंदरूनी लिंक्स निकालता है"""
    for attempt in range(3):
        start = time.time()
        try:
            res = session.get(SITE_URL, timeout=35)
            elapsed = round(time.time() - start, 2)
            if res.status_code == 200:
                soup = BeautifulSoup(res.text, "html.parser")
                internal_links = set()
                visible_titles = []

                for a in soup.find_all("a", href=True):
                    norm = normalize_internal_url(a["href"], SITE_URL)
                    if norm and not norm.endswith((".jpg", ".png", ".webp", ".css", ".js", ".xml")):
                        internal_links.add(norm)
                        if any(k in norm.lower() for k in ["/anime/", "/series/", "/watch/", "/movie/"]):
                            t = a.get_text(" ", strip=True)
                            if t and 2 < len(t) < 85 and t not in visible_titles:
                                visible_titles.append(t)

                return {
                    "ok": True,
                    "status": res.status_code,
                    "time": elapsed,
                    "internal_links": internal_links,
                    "top_titles": visible_titles[:4],
                    "error": ""
                }
            elif attempt == 2:
                return {
                    "ok": False,
                    "status": res.status_code,
                    "time": elapsed,
                    "internal_links": set(),
                    "top_titles": [],
                    "error": f"HTTP {res.status_code}"
                }
        except Exception as e:
            if attempt == 2:
                return {
                    "ok": False,
                    "status": 0,
                    "time": round(time.time() - start, 2),
                    "internal_links": set(),
                    "top_titles": [],
                    "error": str(e)[:120]
                }
        time.sleep(3)


def collect_all_website_urls(session, homepage_links):
    """sitemap.xml और अंदरूनी लिंक्स से वेबसाइट के १००% URL इकट्ठा करता है"""
    all_urls = set()
    all_urls.add(f"https://{SITE_DOMAIN}/")
    all_urls.update(homepage_links)

    sitemap_ok = False
    sitemap_url = f"{SITE_URL}/sitemap.xml"

    try:
        res = session.get(sitemap_url, timeout=30)
        if res.status_code == 200:
            sitemap_ok = True
            soup = BeautifulSoup(res.text, "html.parser")
            locs = [loc.get_text(strip=True) for loc in soup.find_all("loc") if loc.get_text(strip=True)]

            child_sitemaps = [u for u in locs if u.endswith(".xml")]
            if child_sitemaps:
                for sm in child_sitemaps:
                    try:
                        c_res = session.get(sm, timeout=25)
                        if c_res.status_code == 200:
                            c_soup = BeautifulSoup(c_res.text, "html.parser")
                            for l in c_soup.find_all("loc"):
                                norm = normalize_internal_url(l.get_text(strip=True), SITE_URL)
                                if norm:
                                    all_urls.add(norm)
                    except Exception:
                        pass
            else:
                for u in locs:
                    norm = normalize_internal_url(u, SITE_URL)
                    if norm:
                        all_urls.add(norm)
    except Exception as e:
        print(f"Sitemap लोड नोट: {e}")

    return sitemap_ok, sorted(all_urls)


def check_single_url(session, url):
    """एक पेज का लाइव स्टेटस चेक करता है (429 या सर्वर व्यस्त होने पर स्मार्ट री-ट्राई के साथ)"""
    for attempt in range(3):
        try:
            time.sleep(0.15)
            with session.get(url, timeout=25, allow_redirects=True, stream=True) as r:
                code = r.status_code
                if code == 200:
                    return url, True, "200"
                if code in (429, 502, 503, 504) and attempt < 2:
                    time.sleep(2.5 * (attempt + 1))
                    continue
                return url, False, f"HTTP {code}"
        except Exception:
            if attempt < 2:
                time.sleep(2.5 * (attempt + 1))
                continue
            return url, False, "Timeout"


def check_entire_website(session, all_urls):
    """वेबसाइट के १००% सभी पेजों को सुरक्षित गति से चेक करता है"""
    total = len(all_urls)
    print(f"\nपूरी वेबसाइट के सभी {total} पेजों की चेकिंग शुरू हो रही है...")
    start_time = time.time()

    ok_count = 0
    broken_pages = []
    anime_pages = 0
    episode_pages = 0

    for u in all_urls:
        low = u.lower()
        if "/episode" in low or "/watch" in low:
            episode_pages += 1
        else:
            anime_pages += 1

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(check_single_url, session, u): u for u in all_urls}
        done = 0
        for future in as_completed(futures):
            done += 1
            url, is_ok, status_info = future.result()
            if is_ok:
                ok_count += 1
            else:
                broken_pages.append((url, status_info))

            if done % 250 == 0 or done == total:
                print(f"   प्रोग्रेस: {done}/{total} पेज चेक हुए (सही: {ok_count}, एरर: {len(broken_pages)})")

    duration = round(time.time() - start_time, 1)
    return {
        "total": total,
        "ok_count": ok_count,
        "broken": sorted(broken_pages),
        "anime_pages": anime_pages,
        "episode_pages": episode_pages,
        "duration": duration
    }


def send_telegram_message(text):
    if not BOT_TOKEN or not ADMIN_CHAT_ID:
        print("TELEGRAM_BOT_TOKEN या TELEGRAM_CHAT_ID सेट नहीं है!")
        print(text)
        return False

    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": ADMIN_CHAT_ID,
        "text": text[:3900],
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    try:
        res = requests.post(api_url, data=payload, timeout=25)
        return res.json().get("ok", False)
    except Exception as e:
        print(f"Telegram request failed: {e}")
        return False


def send_telegram_document(file_path, caption=""):
    if not BOT_TOKEN or not ADMIN_CHAT_ID or not os.path.exists(file_path):
        return False

    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument"
    try:
        with open(file_path, "rb") as f:
            res = requests.post(
                api_url,
                data={"chat_id": ADMIN_CHAT_ID, "caption": caption[:1000], "parse_mode": "HTML"},
                files={"document": (os.path.basename(file_path), f, "text/plain")},
                timeout=30
            )
        return res.json().get("ok", False)
    except Exception as e:
        print(f"Telegram document failed: {e}")
        return False


def main():
    print("=" * 65)
    print(f"ANIMENEST CLEAN FULL WEBSITE SCANNER ({SITE_URL})")
    print("=" * 65)

    session = create_http_session()
    home = check_homepage_and_links(session)
    sitemap_ok, all_urls = collect_all_website_urls(session, home["internal_links"])
    scan_stats = check_entire_website(session, all_urls)
    db_anime, db_seasons, db_eps = load_db_stats()
    now_ist = get_ist_time_str()

    if home["ok"]:
        status_line = f"🟢 <b>लाइव और चालू (HTTP {home['status']})</b>"
        speed_line = f"⚡ <b>होमपेज स्पीड:</b> {home['time']} सेकंड"
    else:
        status_line = f"🔴 <b>डाउन / एरर ({html.escape(home['error'])})</b>"
        speed_line = f"⏱ <b>रिस्पॉन्स टाइम:</b> {home['time']} सेकंड"

    broken_list = scan_stats["broken"]

    lines = [
        f"🌐 <b>AnimeNest वेबसाइट रिपोर्ट (हर १ घंटा)</b>",
        f"🕒 <i>{now_ist}</i>\n",
        f"• <b>वेबसाइट:</b> {SITE_URL}",
        f"• <b>स्टेटस:</b> {status_line}",
        f"• {speed_line}",
    ]

    if home["ok"] and home["top_titles"]:
        safe_titles = ", ".join(html.escape(t) for t in home["top_titles"][:3])
        lines.append(f"• <b>टॉप लाइव टाइटल्स:</b> {safe_titles}")

    lines.append("\n📊 <b>१००% फुल वेबसाइट स्कैन:</b>")
    lines.append(f"• <b>कुल पेज चेक हुए:</b> {scan_stats['total']} ({scan_stats['duration']} सेकंड में)")
    lines.append(f"• ✅ <b>सही चल रहे पेज:</b> {scan_stats['ok_count']} पेज")
    lines.append(f"• ❌ <b>एरर वाले पेज:</b> {len(broken_list)} पेज")
    lines.append(f"• <b>एनीमे पेज:</b> {scan_stats['anime_pages']} | <b>एपिसोड पेज:</b> {scan_stats['episode_pages']}")
    lines.append(f"• <b>साइटमैप:</b> {'✅ सक्रिय' if sitemap_ok else '⚠️ त्रुटि'}")

    lines.append("\n🗄️ <b>GitHub डेटाबेस:</b>")
    lines.append(f"• <b>एनीमे:</b> {db_anime} | <b>सीज़न:</b> {db_seasons} | <b>एपिसोड:</b> {db_eps}")

    if not broken_list:
        lines.append("\n🎉 <b>निष्कर्ष:</b> पूरी वेबसाइट के १००% सभी पेज बिना किसी एरर के सही काम कर रहे हैं!")
    else:
        err_counts = Counter(code for _, code in broken_list)
        summary_err = ", ".join(f"{k}: {v}" for k, v in err_counts.items())
        lines.append(f"\n⚠️ <b>एरर विवरण:</b> {html.escape(summary_err)}")
        lines.append("<b>सैंपल खराब लिंक्स (सिर्फ़ ५):</b>")
        for bad_url, err_code in broken_list[:5]:
            lines.append(f"• {html.escape(bad_url)} ({html.escape(str(err_code))})")
        if len(broken_list) > 5:
            lines.append(f"<i>📎 सभी {len(broken_list)} खराब लिंक्स की पूरी लिस्ट नीचे फाइल में भेजी गई है।</i>")

    # चैट में सिर्फ़ १ साफ़ मैसेज भेजो
    main_report = "\n".join(lines)
    print("\n" + main_report)
    send_telegram_message(main_report)

    # ५ से ज़्यादा खराब लिंक होने पर चैट भरने की बजाय एक छोटी .txt फाइल भेजो
    if len(broken_list) > 5:
        report_file = os.path.join(ROOT_DIR, "broken_links.txt")
        try:
            with open(report_file, "w", encoding="utf-8") as f:
                f.write(f"AnimeNest Broken Links Report ({now_ist})\n")
                f.write(f"Total Broken Pages: {len(broken_list)}\n")
                f.write("=" * 60 + "\n\n")
                for bad_url, err_code in broken_list:
                    f.write(f"[{err_code}] {bad_url}\n")
            send_telegram_document(report_file, caption=f"📋 कुल {len(broken_list)} खराब पेजों की पूरी लिस्ट")
        finally:
            if os.path.exists(report_file):
                os.remove(report_file)


if __name__ == "__main__":
    main()
    sys.exit(0)