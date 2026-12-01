import os
import sys
import json
import re
import gc
from urllib.parse import urlparse
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

ROOT_DIR = os.getcwd()
DB_FILE = os.path.join(ROOT_DIR, "database", "storage.json")
STATE_FILE = os.path.join(ROOT_DIR, "database", "notified_releases.json")

# लोकल पीसी पर टेस्ट करने के लिए .env लोड करो (GitHub Actions पर Secrets अपने आप लोड होंगे)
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

TOONSTREAM_BASE = "https://toonstream.us"
MAX_SERIES_CHECK_PER_SOURCE = 25  # हर घंटे टॉप 25 सीरीज़ चेक होंगी ताकि GitHub पर टाइमआउट न हो


def clean_title(title):
    if not title:
        return ""
    return re.sub(r"[^a-z0-9]", "", title.lower()).strip()


def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)


def detect_animesalt_base(anime_list):
    """database/storage.json में सेव पुराने लिंक से AnimeSalt का असली चालू डोमेन निकालो"""
    for anime in anime_list:
        url = anime.get("url", "").strip()
        if url.startswith("http") and "toonstream" not in url.lower():
            parsed = urlparse(url)
            if parsed.scheme and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}"
    return ""


def send_telegram_alert(message_text):
    if not BOT_TOKEN or not ADMIN_CHAT_ID:
        print("⚠️ TELEGRAM_BOT_TOKEN या TELEGRAM_CHAT_ID सेट नहीं है!")
        print(message_text)
        return False

    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": ADMIN_CHAT_ID,
        "text": message_text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False
    }
    try:
        res = requests.post(api_url, data=payload, timeout=20)
        data = res.json()
        if data.get("ok"):
            print("   📩 Telegram पर अलर्ट भेज दिया गया!")
            return True
        else:
            print(f"   ❌ Telegram एरर: {data.get('description')}")
            return False
    except Exception as e:
        print(f"   ❌ Telegram रिक्वेस्ट फेल: {e}")
        return False


def bypass_gateway_if_needed(page):
    try:
        page.wait_for_timeout(1200)
        if page.query_selector("#continueGo"):
            page.evaluate("document.getElementById('continueGo').click()")
            page.wait_for_timeout(3500)
    except Exception:
        pass


def check_homepage_new_releases(page, source_name, home_urls, existing_titles, existing_urls, notified_keys, new_alerts):
    """होमपेज से बिल्कुल नए आए एनीमे या मूवी चेक करता है"""
    print(f"\n🔍 [{source_name}] होमपेज पर नए रिलीज़ चेक हो रहे हैं...")
    for url in home_urls:
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(2500)
            bypass_gateway_if_needed(page)

            soup = BeautifulSoup(page.content(), "html.parser")
            cards = soup.find_all("article", class_="post") or soup.find_all("li", id=re.compile(r"^post-\d+"))

            for card in cards[:20]:
                title_tag = card.find("h2", class_="entry-title") or card.find("h2") or card.find("h3")
                link_tag = card.find("a", class_="lnk-blk") or card.find("a", href=True)
                if not title_tag or not link_tag:
                    continue

                raw_title = title_tag.get_text(strip=True)
                href = link_tag["href"].strip()
                if not href.startswith("http"):
                    base = urlparse(url)
                    href = f"{base.scheme}://{base.netloc}{href if href.startswith('/') else '/' + href}"

                c_title = clean_title(raw_title)
                c_url = href.rstrip("/").lower()
                unique_key = f"new::{source_name}::{c_title}"

                if not c_title or len(c_title) < 2:
                    continue
                if c_title in existing_titles or c_url in existing_urls or unique_key in notified_keys:
                    continue

                notified_keys.add(unique_key)
                msg = (
                    f"🆕 <b>नया एनीमे / मूवी आया है!</b>\n\n"
                    f"• <b>सोर्स:</b> {source_name}\n"
                    f"• <b>नाम:</b> {raw_title}\n"
                    f"• <b>पेज लिंक:</b> {href}\n\n"
                    f"💡 इसे साइट पर जोड़ने के लिए यह लिंक स्क्रैपर में डालें।"
                )
                new_alerts.append(msg)
                print(f"   ✨ नया मिला ({source_name}): {raw_title}")
        except Exception as e:
            print(f"   ⚠️ {source_name} होमपेज चेक नोट ({url}): {e}")


def parse_episodes_list(soup, base_url):
    episodes = []
    ep_container = soup.find("ul", id="episode_by_temp")
    if ep_container:
        for li in ep_container.find_all("li"):
            a_tag = li.find("a", class_="lnk-blk") or li.find("a", href=True)
            if a_tag:
                t_tag = li.find("h2", class_="entry-title") or li.find("span", class_="num-epi")
                ep_title = t_tag.get_text(strip=True) if t_tag else "Episode"
                ep_url = a_tag["href"] if a_tag["href"].startswith("http") else base_url + a_tag["href"]
                episodes.append({"title": ep_title, "url": ep_url.rstrip("/")})

    if not episodes:
        for a_tag in soup.find_all("a", href=True):
            if "/episode/" in a_tag["href"]:
                ep_title = a_tag.get_text(strip=True) or a_tag["href"].split("/")[-2]
                ep_url = a_tag["href"] if a_tag["href"].startswith("http") else base_url + a_tag["href"]
                clean_u = ep_url.rstrip("/")
                if not any(e["url"] == clean_u for e in episodes):
                    episodes.append({"title": ep_title, "url": clean_u})
    return episodes


def check_series_updates(page, source_name, series_list, notified_keys, new_alerts):
    """पहले से सेव सीरीज़ में नया सीज़न या नया एपिसोड चेक करता है"""
    print(f"\n📺 [{source_name}] की {len(series_list)} सीरीज़ में नए एपिसोड/सीज़न चेक हो रहे हैं...")

    for idx, anime in enumerate(series_list):
        title = anime.get("title", "Unknown")
        url = anime.get("url", "").strip()
        if not url or "/movies/" in url or "/movie/" in url:
            continue

        parsed = urlparse(url)
        base_url = f"{parsed.scheme}://{parsed.netloc}"

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(1800)
            bypass_gateway_if_needed(page)

            html = page.content()
            soup = BeautifulSoup(html, "html.parser")

            existing_seasons = anime.get("seasons", [])
            existing_season_nums = {s.get("season_number") for s in existing_seasons}
            existing_ep_urls = {
                ep.get("url", "").rstrip("/").lower()
                for ep in anime.get("episodes", [])
                if ep.get("url")
            }

            # 1. नया सीज़न चेक करो
            season_btns = page.query_selector_all(".season-btn")
            website_seasons = []
            for btn in season_btns:
                try:
                    sn = int(btn.get_attribute("data-season"))
                    if sn not in website_seasons:
                        website_seasons.append(sn)
                except Exception:
                    pass

            for sn in sorted(website_seasons):
                if existing_season_nums and sn not in existing_season_nums:
                    s_key = f"season::{source_name}::{clean_title(title)}::S{sn}"
                    if s_key not in notified_keys:
                        notified_keys.add(s_key)
                        msg = (
                            f"🔥 <b>नया सीज़न रिलीज़ हुआ है!</b>\n\n"
                            f"• <b>सोर्स:</b> {source_name}\n"
                            f"• <b>एनीमे:</b> {title}\n"
                            f"• <b>अपडेट:</b> Season {sn} आ गया है!\n"
                            f"• <b>लिंक:</b> {url}"
                        )
                        new_alerts.append(msg)
                        print(f"   🔥 नया सीज़न मिला: {title} - Season {sn}")

            # 2. लेटेस्ट सीज़न में नया एपिसोड चेक करो
            if website_seasons:
                latest_sn = max(website_seasons)
                try:
                    page.evaluate("""() => {
                        const ov = document.getElementById('dontfoid');
                        if (ov) ov.remove();
                    }""")
                    btn = page.query_selector(f'.season-btn[data-season="{latest_sn}"]')
                    if btn:
                        btn.click()
                        page.wait_for_timeout(1800)
                        soup = BeautifulSoup(page.content(), "html.parser")
                except Exception:
                    pass

            live_eps = parse_episodes_list(soup, base_url)
            for ep in live_eps:
                ep_clean_u = ep["url"].rstrip("/").lower()
                if ep_clean_u and ep_clean_u not in existing_ep_urls:
                    ep_key = f"ep::{source_name}::{ep_clean_u}"
                    if ep_key not in notified_keys:
                        notified_keys.add(ep_key)
                        msg = (
                            f"⚡ <b>नया एपिसोड आया है!</b>\n\n"
                            f"• <b>सोर्स:</b> {source_name}\n"
                            f"• <b>एनीमे:</b> {title}\n"
                            f"• <b>एपिसोड:</b> {ep['title']}\n"
                            f"• <b>सीरीज़ लिंक:</b> {url}"
                        )
                        new_alerts.append(msg)
                        print(f"   ⚡ नया एपिसोड मिला: {title} -> {ep['title']}")

        except Exception as e:
            print(f"   ⚠️ स्किप ({title}): {e}")

        if (idx + 1) % 8 == 0:
            gc.collect()


def main():
    print("=" * 60)
    print("🤖 ANIMENEST RELEASE MONITOR (TOONSTREAM + ANIMESALT)")
    print("=" * 60)

    db_data = load_json(DB_FILE, {"anime_list": []})
    anime_list = db_data.get("anime_list", [])

    state_data = load_json(STATE_FILE, {"notified": []})
    notified_keys = set(state_data.get("notified", []))

    existing_titles = {clean_title(a.get("title", "")) for a in anime_list if a.get("title")}
    existing_urls = {a.get("url", "").rstrip("/").lower() for a in anime_list if a.get("url")}

    animesalt_base = detect_animesalt_base(anime_list)
    print(f"📊 डेटाबेस में कुल {len(anime_list)} एनीमे लोड हुए।")
    print(f"🌐 ToonStream: {TOONSTREAM_BASE}")
    print(f"🌐 AnimeSalt: {animesalt_base if animesalt_base else 'डेटाबेस में कोई लिंक नहीं मिला'}")

    toonstream_series = [a for a in anime_list if "toonstream" in a.get("url", "").lower()][:MAX_SERIES_CHECK_PER_SOURCE]
    animesalt_series = [a for a in anime_list if a.get("url", "").startswith("http") and "toonstream" not in a.get("url", "").lower()][:MAX_SERIES_CHECK_PER_SOURCE]

    new_alerts = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--disable-ipv6", "--no-sandbox", "--disable-dev-shm-usage"])
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
            )
            page = context.new_page()
            page.set_default_timeout(45000)

            # 1. ToonStream चेक करो
            check_homepage_new_releases(
                page,
                "ToonStream",
                [f"{TOONSTREAM_BASE}/home", TOONSTREAM_BASE],
                existing_titles,
                existing_urls,
                notified_keys,
                new_alerts
            )
            check_series_updates(page, "ToonStream", toonstream_series, notified_keys, new_alerts)

            # 2. AnimeSalt चेक करो
            if animesalt_base:
                check_homepage_new_releases(
                    page,
                    "AnimeSalt",
                    [animesalt_base, f"{animesalt_base}/series/"],
                    existing_titles,
                    existing_urls,
                    notified_keys,
                    new_alerts
                )
                check_series_updates(page, "AnimeSalt", animesalt_series, notified_keys, new_alerts)

            browser.close()
    except Exception as e:
        print(f"⚠️ ब्राउज़र रन नोट: {e}")

    # Telegram पर सारे नए अलर्ट भेजो
    if new_alerts:
        print(f"\n📨 कुल {len(new_alerts)} नए अपडेट मिले! Telegram पर भेज रहे हैं...")
        for alert in new_alerts[:15]:  # एक बार में अधिकतम 15 अलर्ट ताकि स्पैम न हो
            send_telegram_alert(alert)
    else:
        print("\n✅ इस घंटे कोई नया एनीमे या एपिसोड नहीं मिला।")

    # मेमोरी सेव करो ताकि अगली बार वही अलर्ट दोबारा न आए
    save_json(STATE_FILE, {"notified": list(notified_keys)[-2000:]})
    print("💾 notified_releases.json सेव हो गई।")


if __name__ == "__main__":
    main()
    sys.exit(0)