import os
import sys
import time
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

# लोकल पीसी पर चलाने के लिए .env लोड करो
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
TOTAL_DAILY_ANIME_LIMIT = 100  # हर रोज़ कुल १०० एनीमे चेक होंगे (५० ToonStream + ५० AnimeSalt)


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
    """database/storage.json से AnimeSalt का चालू डोमेन निकालता है"""
    for anime in reversed(anime_list):
        url = anime.get("url", "").strip()
        if url.startswith("http") and "toonstream" not in url.lower():
            parsed = urlparse(url)
            if parsed.scheme and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}"
    return ""


def send_telegram_alert(message_text):
    if not BOT_TOKEN or not ADMIN_CHAT_ID:
        print("TELEGRAM_BOT_TOKEN या TELEGRAM_CHAT_ID सेट नहीं है!")
        print(message_text)
        return False

    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": ADMIN_CHAT_ID,
        "text": message_text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False
    }

    while True:
        try:
            res = requests.post(api_url, data=payload, timeout=25)
            data = res.json()
            if data.get("ok"):
                return True

            retry_after = data.get("parameters", {}).get("retry_after")
            if retry_after:
                print(f"   Telegram limit! {retry_after + 2} सेकंड रुक रहे हैं...")
                time.sleep(retry_after + 2)
                continue

            print(f"   Telegram error: {data.get('description')}")
            return False
        except Exception as e:
            print(f"   Telegram request fail: {e}")
            return False


def send_source_alerts(alerts, source_name):
    """एक सोर्स के सारे नए अलर्ट तुरंत Telegram पर भेजता है (बिना किसी सीमा के)"""
    if not alerts:
        print(f"[{source_name}] कोई नया अपडेट नहीं मिला।")
        return 0

    print(f"\n[{source_name}] के {len(alerts)} नए अपडेट Telegram पर भेज रहे हैं...")
    sent = 0
    for msg in alerts:
        if send_telegram_alert(msg):
            sent += 1
        time.sleep(1.3)
    return sent


def bypass_gateway_if_needed(page):
    try:
        page.wait_for_timeout(600)
        if page.query_selector("#continueGo"):
            page.evaluate("document.getElementById('continueGo').click()")
            page.wait_for_timeout(2000)
    except Exception:
        pass


def check_catalog_pages(page, source_name, urls_to_scan, existing_titles, existing_urls, notified_keys, alerts_out):
    """होमपेज, सीरीज़ और मूवीज़ के पेज स्कैन करता है ताकि नया एनीमे न छूटे"""
    print(f"\n[{source_name}] नए एनीमे और मूवीज़ के लिए कैटलॉग पेज स्कैन हो रहे हैं...")
    for url in urls_to_scan:
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1100)
            bypass_gateway_if_needed(page)

            soup = BeautifulSoup(page.content(), "html.parser")
            cards = soup.find_all("article", class_="post") or soup.find_all("li", id=re.compile(r"^post-\d+"))

            for card in cards:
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
                alerts_out.append(msg)
                print(f"   नया मिला ({source_name}): {raw_title}")
        except Exception as e:
            print(f"   {source_name} पेज नोट ({url}): {e}")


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
                clean_u = ep_url.rstrip("/")
                if not any(e["url"] == clean_u for e in episodes):
                    episodes.append({"title": ep_title, "url": clean_u})

    if not episodes:
        for a_tag in soup.find_all("a", href=True):
            if "/episode/" in a_tag["href"]:
                ep_title = a_tag.get_text(strip=True) or a_tag["href"].split("/")[-2]
                ep_url = a_tag["href"] if a_tag["href"].startswith("http") else base_url + a_tag["href"]
                clean_u = ep_url.rstrip("/")
                if not any(e["url"] == clean_u for e in episodes):
                    episodes.append({"title": ep_title, "url": clean_u})
    return episodes


def check_series_list_updates(page, source_name, series_list, notified_keys, alerts_out):
    """चुनी हुई सीरीज़ के हर एक सीज़न और हर एक एपिसोड को चेक करता है"""
    total = len(series_list)
    print(f"\n[{source_name}] की {total} लेटेस्ट सीरीज़ में हर सीज़न और एपिसोड चेक हो रहे हैं...")

    for idx, anime in enumerate(series_list):
        title = anime.get("title", "Unknown")
        url = anime.get("url", "").strip()
        if not url or "/movies/" in url or "/movie/" in url:
            continue

        parsed = urlparse(url)
        base_url = f"{parsed.scheme}://{parsed.netloc}"

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=25000)
            page.wait_for_timeout(750)
            bypass_gateway_if_needed(page)

            existing_seasons = anime.get("seasons", [])
            existing_season_nums = {s.get("season_number") for s in existing_seasons}
            existing_ep_urls = {
                ep.get("url", "").rstrip("/").lower()
                for ep in anime.get("episodes", [])
                if ep.get("url")
            }
            for s in existing_seasons:
                for ep in s.get("episodes", []):
                    if ep.get("url"):
                        existing_ep_urls.add(ep["url"].rstrip("/").lower())

            season_btns = page.query_selector_all(".season-btn")
            website_seasons = []
            for btn in season_btns:
                try:
                    sn = int(btn.get_attribute("data-season"))
                    if sn not in website_seasons:
                        website_seasons.append(sn)
                except Exception:
                    pass

            if website_seasons:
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
                            alerts_out.append(msg)
                            print(f"   नया सीज़न मिला: {title} - Season {sn}")

                    try:
                        page.evaluate("""() => {
                            const ov = document.getElementById('dontfoid');
                            if (ov) ov.remove();
                        }""")
                        btn = page.query_selector(f'.season-btn[data-season="{sn}"]')
                        if btn:
                            btn.click()
                            page.wait_for_timeout(850)
                    except Exception:
                        pass

                    soup = BeautifulSoup(page.content(), "html.parser")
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
                                    f"• <b>एनीमे:</b> {title} (Season {sn})\n"
                                    f"• <b>एपिसोड:</b> {ep['title']}\n"
                                    f"• <b>सीरीज़ लिंक:</b> {url}"
                                )
                                alerts_out.append(msg)
                                print(f"   नया एपिसोड मिला: {title} S{sn} -> {ep['title']}")
            else:
                soup = BeautifulSoup(page.content(), "html.parser")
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
                            alerts_out.append(msg)
                            print(f"   नया एपिसोड मिला: {title} -> {ep['title']}")

        except Exception as e:
            print(f"   [{idx+1}/{total}] स्किप ({title}): {e}")

        if (idx + 1) % 10 == 0:
            print(f"   प्रोग्रेस [{source_name}]: {idx+1}/{total} सीरीज़ चेक हो गईं...")
            gc.collect()


def main():
    print("=" * 65)
    print("ANIMENEST DAILY 100-ANIME RELEASE MONITOR (FAST & NO LIMIT)")
    print("=" * 65)

    db_data = load_json(DB_FILE, {"anime_list": []})
    anime_list = db_data.get("anime_list", [])

    state_data = load_json(STATE_FILE, {"notified": []})
    notified_keys = set(state_data.get("notified", []))

    existing_titles = {clean_title(a.get("title", "")) for a in anime_list if a.get("title")}
    existing_urls = {a.get("url", "").rstrip("/").lower() for a in anime_list if a.get("url")}

    animesalt_base = detect_animesalt_base(anime_list)

    # सबसे नए एनीमे पहले लेने के लिए reversed करो
    all_ts = list(reversed([a for a in anime_list if "toonstream" in a.get("url", "").lower()]))
    all_as = list(reversed([a for a in anime_list if a.get("url", "").startswith("http") and "toonstream" not in a.get("url", "").lower()]))

    half = TOTAL_DAILY_ANIME_LIMIT // 2  # 50
    toonstream_series = all_ts[:half]
    animesalt_series = all_as[:half]

    # अगर किसी एक सोर्स में ५० से कम एनीमे हैं, तो दूसरी साइट से मिलाकर कुल १०० पूरे करो
    if len(toonstream_series) < half:
        animesalt_series = all_as[:half + (half - len(toonstream_series))]
    elif len(animesalt_series) < half:
        toonstream_series = all_ts[:half + (half - len(animesalt_series))]

    print(f"डेटाबेस में कुल {len(anime_list)} एनीमे लोड हुए।")
    print(f"आज चेक होने वाले कुल एनीमे: {len(toonstream_series) + len(animesalt_series)} (ToonStream: {len(toonstream_series)}, AnimeSalt: {len(animesalt_series)})")

    total_sent = 0

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--disable-ipv6", "--no-sandbox", "--disable-dev-shm-usage"]
            )
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
            )

            def block_heavy_assets(route):
                if route.request.resource_type in ["image", "stylesheet", "font", "media"]:
                    route.abort()
                else:
                    route.continue_()

            context.route("**/*", block_heavy_assets)
            page = context.new_page()
            page.set_default_timeout(25000)

            # 1. ToonStream चेक करो और तुरंत Telegram पर भेजो
            ts_alerts = []
            toonstream_catalog_urls = [
                f"{TOONSTREAM_BASE}/home",
                TOONSTREAM_BASE,
                f"{TOONSTREAM_BASE}/series/",
                f"{TOONSTREAM_BASE}/series/page/2/",
                f"{TOONSTREAM_BASE}/movies/",
            ]
            check_catalog_pages(
                page, "ToonStream", toonstream_catalog_urls,
                existing_titles, existing_urls, notified_keys, ts_alerts
            )
            check_series_list_updates(page, "ToonStream", toonstream_series, notified_keys, ts_alerts)
            total_sent += send_source_alerts(ts_alerts, "ToonStream")

            # 2. AnimeSalt चेक करो और तुरंत Telegram पर भेजो
            if animesalt_base:
                as_alerts = []
                animesalt_catalog_urls = [
                    animesalt_base,
                    f"{animesalt_base}/series/",
                    f"{animesalt_base}/series/page/2/",
                    f"{animesalt_base}/movies/",
                ]
                check_catalog_pages(
                    page, "AnimeSalt", animesalt_catalog_urls,
                    existing_titles, existing_urls, notified_keys, as_alerts
                )
                check_series_list_updates(page, "AnimeSalt", animesalt_series, notified_keys, as_alerts)
                total_sent += send_source_alerts(as_alerts, "AnimeSalt")

            browser.close()
    except Exception as e:
        print(f"Browser run note: {e}")

    if total_sent == 0:
        print("\nआज की १०० एनीमे चेकिंग में कोई नया अपडेट नहीं मिला।")
        send_telegram_alert(
            f"✅ <b>डेली १००-एनीमे चेकिंग पूरी हुई</b>\n\n"
            f"• <b>ToonStream चेक हुए:</b> {len(toonstream_series)} एनीमे\n"
            f"• <b>AnimeSalt चेक हुए:</b> {len(animesalt_series)} एनीमे\n"
            f"• <b>नया अपडेट:</b> आज कोई नया एनीमे या एपिसोड नहीं मिला।"
        )

    save_json(STATE_FILE, {"notified": list(notified_keys)[-5000:]})
    print("notified_releases.json सेव हो गई।")


if __name__ == "__main__":
    main()
    sys.exit(0)