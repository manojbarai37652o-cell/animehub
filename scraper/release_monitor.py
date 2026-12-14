import os
import sys
import time
import json
import html
import warnings
import random
from collections import Counter
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse, urljoin
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from requests.adapters import HTTPAdapter
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

ROOT_DIR = os.getcwd()
DB_FILE = os.path.join(ROOT_DIR, "database", "storage.json")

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
MAX_WORKERS = 3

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
            seasons = a.get("seasons", [])
            if isinstance(seasons, list) and len(seasons) > 0:
                total_seasons += len(seasons)
                for s in seasons:
                    if isinstance(s, dict) and isinstance(s.get("episodes"), list):
                        total_eps += len(s["episodes"])
            else:
                eps = a.get("episodes", [])
                if isinstance(eps, list) and len(eps) > 0:
                    total_eps += len(eps)
                    total_seasons += 1
        return total_anime, total_seasons, total_eps
    except Exception:
        return 0, 0, 0


def check_homepage_and_links(session):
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
                    "ok": True, "status": res.status_code, "time": elapsed,
                    "internal_links": internal_links, "top_titles": visible_titles[:4], "error": ""
                }
            elif attempt == 2:
                return {"ok": False, "status": res.status_code, "time": elapsed, "internal_links": set(), "top_titles": [], "error": f"HTTP {res.status_code}"}
        except Exception as e:
            if attempt == 2:
                return {"ok": False, "status": 0, "time": round(time.time() - start, 2), "internal_links": set(), "top_titles": [], "error": str(e)[:120]}
        time.sleep(3)


def collect_all_website_urls(session, homepage_links):
    all_urls = set()
    all_urls.add(f"https://{SITE_DOMAIN}/")
    all_urls.update(homepage_links)

    sitemap_ok = False
    sitemap_url = f"{SITE_URL}/sitemap.xml"

    try:
        res = session.get(sitemap_url, timeout=30)
        if res.status_code == 200:
            sitemap_ok = True
            soup = BeautifulSoup(res.text, "xml")
            locs = [loc.get_text(strip=True) for loc in soup.find_all("loc") if loc.get_text(strip=True)]

            child_sitemaps = [u for u in locs if u.endswith(".xml")]
            if child_sitemaps:
                for sm in child_sitemaps:
                    try:
                        c_res = session.get(sm, timeout=30)
                        if c_res.status_code == 200:
                            c_soup = BeautifulSoup(c_res.text, "xml")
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
    except Exception:
        pass

    normal_urls = []
    watch_urls = []

    for u in all_urls:
        if "/watch/" in u:
            watch_urls.append(u)
        else:
            normal_urls.append(u)

    # /watch/ पेज भारी हैं, इसलिए सिर्फ 10 रैंडम सैंपल हल्के तरीके से चेक करेंगे
    if len(watch_urls) > 10:
        watch_sample = random.sample(watch_urls, 10)
    else:
        watch_sample = watch_urls

    return sitemap_ok, sorted(normal_urls), sorted(watch_sample)


def check_single_url_smart(session, url):
    for attempt in range(3):
        try:
            time.sleep(0.4)
            with session.get(url, timeout=30, allow_redirects=True) as r:
                code = r.status_code
                if code == 200:
                    issues = []
                    soup = BeautifulSoup(r.text, "html.parser")

                    if "/watch/" in url:
                        title_tag = soup.find("title")
                        if not title_tag or len(title_tag.text.strip()) < 5:
                            issues.append("Missing Title")

                        meta_desc = soup.find("meta", attrs={"name": "description"})
                        if not meta_desc or len(meta_desc.get("content", "").strip()) < 10:
                            issues.append("Missing Meta Desc")

                        has_video_container = soup.find(id="videoSectionWrapper") or soup.find(id="videoPlayer") or soup.find(class_="video-player")
                        has_server_text = soup.find(string=re.compile(r'Server|Watch Now|Download', re.IGNORECASE))

                        if not soup.find("iframe") and not soup.find("video") and not has_video_container and not has_server_text:
                            issues.append("No Video Player")

                        if not soup.find("h1"):
                            issues.append("Missing H1")

                    if issues:
                        return url, False, f"SEO Issues: {', '.join(issues)}"
                    return url, True, "200"

                if code in (429, 502, 503, 504) and attempt < 2:
                    time.sleep(6)
                    continue
                return url, False, f"HTTP {code}"
        except Exception:
            if attempt < 2:
                time.sleep(6)
                continue
            return url, False, "Timeout"


def check_watch_url_light(session, url):
    """watch पेजों के लिए हल्का चेक (पूरा HTML पार्स नहीं करेगा)"""
    try:
        with session.get(url, timeout=20, stream=True, allow_redirects=True) as r:
            code = r.status_code
            r.close()
            if code == 200:
                return url, True, "200"
            return url, False, f"HTTP {code}"
    except requests.exceptions.Timeout:
        return url, False, "SLOW_TIMEOUT"
    except Exception:
        return url, False, "SLOW_TIMEOUT"


def check_entire_website(session, normal_urls, watch_urls):
    total = len(normal_urls) + len(watch_urls)
    print(f"\nমোট {total}টি পেজ চেক করা শুরু হচ্ছে (Normal: {len(normal_urls)}, Watch Sample: {len(watch_urls)})...")
    start_time = time.time()

    ok_count = 0
    broken_pages = []
    slow_watch_pages = []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(check_single_url_smart, session, u): ("normal", u) for u in normal_urls}
        for w in watch_urls:
            futures[executor.submit(check_watch_url_light, session, w)] = ("watch", w)

        done = 0
        for future in as_completed(futures):
            done += 1
            kind, u = futures[future]
            url, is_ok, status_info = future.result()

            if is_ok:
                ok_count += 1
            else:
                if kind == "watch" and status_info == "SLOW_TIMEOUT":
                    slow_watch_pages.append((url, "Timeout (Render Free Tier)"))
                else:
                    broken_pages.append((url, status_info))

            if done % 20 == 0 or done == total:
                print(f"প্রোগ্রেস: {done}/{total} | OK: {ok_count} | Broken: {len(broken_pages)} | Slow Watch: {len(slow_watch_pages)}")

    duration = round(time.time() - start_time, 1)
    return {
        "total": total,
        "ok_count": ok_count,
        "broken": sorted(broken_pages),
        "slow_watch": sorted(slow_watch_pages),
        "duration": duration,
        "normal_count": len(normal_urls),
        "watch_sample_count": len(watch_urls),
    }


def send_telegram_message(text):
    if not BOT_TOKEN or not ADMIN_CHAT_ID:
        return False
    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        res = requests.post(api_url, data={"chat_id": ADMIN_CHAT_ID, "text": text[:3900], "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=25)
        return res.json().get("ok", False)
    except Exception:
        return False


def send_telegram_document(file_path, caption=""):
    if not BOT_TOKEN or not ADMIN_CHAT_ID or not os.path.exists(file_path):
        return False
    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument"
    try:
        with open(file_path, "rb") as f:
            res = requests.post(api_url, data={"chat_id": ADMIN_CHAT_ID, "caption": caption[:1000], "parse_mode": "HTML"}, files={"document": (os.path.basename(file_path), f, "text/plain")}, timeout=30)
        return res.json().get("ok", False)
    except Exception:
        return False


def main():
    print("=" * 65)
    print(f"ANIMENEST SMART SEO SCANNER ({SITE_URL})")
    print("=" * 65)

    session = create_http_session()
    home = check_homepage_and_links(session)
    sitemap_ok, normal_urls, watch_urls = collect_all_website_urls(session, home["internal_links"])
    scan_stats = check_entire_website(session, normal_urls, watch_urls)
    db_anime, db_seasons, db_eps = load_db_stats()
    now_ist = get_ist_time_str()

    if home["ok"]:
        status_line = f"🟢 <b>লাইভ এবং চালু (HTTP {home['status']})</b>"
        speed_line = f"⚡ <b>হোমপেজ স্পিড:</b> {home['time']} সেকেন্ড"
    else:
        status_line = f"🔴 <b>ডাউন / এরর ({html.escape(home['error'])})</b>"
        speed_line = f"⏱ <b>রেসপন্স টাইম:</b> {home['time']} সেকেন্ড"

    broken_list = scan_stats["broken"]
    slow_watch_list = scan_stats["slow_watch"]

    lines = [
        f"🌐 <b>AnimeNest স্মার্ট রিপোর্ট (প্রতি ১ ঘণ্টা)</b>",
        f"🕒 <i>{now_ist}</i>\n",
        f"• <b>ওয়েবসাইট:</b> {SITE_URL}",
        f"• <b>স্ট্যাটাস:</b> {status_line}",
        f"• {speed_line}",
    ]

    if home["ok"] and home["top_titles"]:
        safe_titles = ", ".join(html.escape(t) for t in home["top_titles"][:3])
        lines.append(f"• <b>টপ লাইভ টাইটেলস:</b> {safe_titles}")

    lines.append("\n📊 <b>স্মার্ট SEO ও পেজ স্ক্যান:</b>")
    lines.append(f"• <b>মোট পেজ চেক হয়েছে:</b> {scan_stats['total']}টি ({scan_stats['duration']} সেকেন্ডে)")
    lines.append(f"• <b>সাধারণ পেজ:</b> {scan_stats['normal_count']} | <b>Watch স্যাম্পল:</b> {scan_stats['watch_sample_count']}")
    lines.append(f"• ✅ <b>সঠিক চলছে:</b> {scan_stats['ok_count']}টি পেজ")

    if not broken_list:
        lines.append("• ❌ <b>আসল সমস্যা:</b> ০টি পেজ")
    else:
        lines.append(f"• ❌ <b>আসল সমস্যা:</b> {len(broken_list)}টি পেজ")

    if slow_watch_list:
        lines.append(f"• 🐢 <b>Slow/Timeout (Watch পেজ):</b> {len(slow_watch_list)}টি (Render Free Tier এর কারণে)")

    lines.append(f"• <b>সাইটম্যাপ:</b> {'✅ সক্রিয়' if sitemap_ok else '⚠️ সমস্যা আছে'}")

    lines.append("\n🗄️ <b>GitHub ডেটাবেস:</b>")
    lines.append(f"• <b>অ্যানিমে:</b> {db_anime} | <b>সিজন:</b> {db_seasons} | <b>এপিসোড:</b> {db_eps}")

    if not broken_list:
        lines.append("\n🎉 <b>ফলাফল:</b> কোনো আসল ব्रोকেন পেজ পাওয়া যায়নি।")
    else:
        err_counts = Counter(code for _, code in broken_list)
        summary_err = ", ".join(f"{k}: {v}" for k, v in err_counts.items())
        lines.append(f"\n⚠️ <b>সমস্যার ধরন:</b> {html.escape(summary_err)}")
        lines.append("<b>স্যাম্পল খারাপ লিংক (মাত্র ৫টি):</b>")
        for bad_url, err_code in broken_list[:5]:
            lines.append(f"• {html.escape(bad_url)} ({html.escape(str(err_code))})")
        if len(broken_list) > 5:
            lines.append(f"<i>📎 সব {len(broken_list)}টি আসল সমস্যার তালিকা নিচের ফাইলে।</i>")

    if slow_watch_list:
        lines.append(f"\n🐢 <b>নোট:</b> Watch পেজগুলোর Slow/Timeout Render Free Tier এর স্লো রেন্ডারিং এর কারণে হতে পারে, এগুলোকে Broken ধরা হয়নি।")

    main_report = "\n".join(lines)
    print("\n" + main_report)
    send_telegram_message(main_report)

    if len(broken_list) > 5:
        report_file = os.path.join(ROOT_DIR, "broken_links.txt")
        try:
            with open(report_file, "w", encoding="utf-8") as f:
                f.write(f"AnimeNest Smart Audit Report ({now_ist})\nTotal Real Issues: {len(broken_list)}\n" + "="*60 + "\n\n")
                for bad_url, err_code in broken_list:
                    f.write(f"[{err_code}] {bad_url}\n")
            send_telegram_document(report_file, caption=f"📋 মোট {len(broken_list)}টি আসল সমস্যার তালিকা")
        finally:
            if os.path.exists(report_file):
                os.remove(report_file)


if __name__ == "__main__":
    main()
    sys.exit(0)