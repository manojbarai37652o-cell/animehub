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

# Local PC par test karne ke liye .env load karo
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
MAX_SERIES_CHECK_PER_SOURCE = 30  # Har 24 ghante mein top 30 series check hongi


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
    """database/storage.json mein save purane link se AnimeSalt ka domain nikalo"""
    for anime in anime_list:
        url = anime.get("url", "").strip()
        if url.startswith("http") and "toonstream" not in url.lower():
            parsed = urlparse(url)
            if parsed.scheme and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}"
    return ""


def send_telegram_alert(message_text):
    if not BOT_TOKEN or not ADMIN_CHAT_ID:
        print("TELEGRAM_BOT_TOKEN ya TELEGRAM_CHAT_ID set nahi hai!")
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
            res = requests.post(api_url, data=payload, timeout=20)
            data = res.json()
            if data.get("ok"):
                print("   Telegram par alert bhej diya gaya!")
                return True

            # Agar Telegram zyada messages ki wajah se rukne bole toh utne second ruk kar bhejo
            retry_after = data.get("parameters", {}).get("retry_after")
            if retry_after:
                print(f"   Telegram limit! {retry_after + 2} second ruk rahe hain...")
                time.sleep(retry_after + 2)
                continue

            print(f"   Telegram error: {data.get('description')}")
            return False
        except Exception as e:
            print(f"   Telegram request fail: {e}")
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
    """Homepage se bilkul naye aaye anime ya movie check karta hai"""
    print(f"\n[{source_name}] Homepage par naye releases check ho rahe hain...")
    for url in home_urls:
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(2500)
            bypass_gateway_if_needed(page)

            soup = BeautifulSoup(page.content(), "html.parser")
            cards = soup.find_all("article", class_="post") or soup.find_all("li", id=re.compile(r"^post-\d+"))

            for card in cards[:25]:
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
                    f"🆕 <b>Naya Anime / Movie aaya hai!</b>\n\n"
                    f"• <b>Source:</b> {source_name}\n"
                    f"• <b>Naam:</b> {raw_title}\n"
                    f"• <b>Page Link:</b> {href}\n\n"
                    f"💡 Ise site par jodne ke liye ye link scraper mein dalen."
                )
                new_alerts.append(msg)
                print(f"   Naya mila ({source_name}): {raw_title}")
        except Exception as e:
            print(f"   {source_name} homepage check note ({url}): {e}")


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
    """Pehle se save series mein naya season ya naya episode check karta hai"""
    print(f"\n[{source_name}] ki {len(series_list)} series mein naye episodes/seasons check ho rahe hain...")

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

            # 1. Naya season check karo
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
                            f"🔥 <b>Naya Season release hua hai!</b>\n\n"
                            f"• <b>Source:</b> {source_name}\n"
                            f"• <b>Anime:</b> {title}\n"
                            f"• <b>Update:</b> Season {sn} aa gaya hai!\n"
                            f"• <b>Link:</b> {url}"
                        )
                        new_alerts.append(msg)
                        print(f"   Naya season mila: {title} - Season {sn}")

            # 2. Latest season mein naya episode check karo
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
                            f"⚡ <b>Naya Episode aaya hai!</b>\n\n"
                            f"• <b>Source:</b> {source_name}\n"
                            f"• <b>Anime:</b> {title}\n"
                            f"• <b>Episode:</b> {ep['title']}\n"
                            f"• <b>Series Link:</b> {url}"
                        )
                        new_alerts.append(msg)
                        print(f"   Naya episode mila: {title} -> {ep['title']}")

        except Exception as e:
            print(f"   Skip ({title}): {e}")

        if (idx + 1) % 8 == 0:
            gc.collect()


def main():
    print("=" * 60)
    print("ANIMENEST RELEASE MONITOR (TOONSTREAM + ANIMESALT - NO LIMIT)")
    print("=" * 60)

    db_data = load_json(DB_FILE, {"anime_list": []})
    anime_list = db_data.get("anime_list", [])

    state_data = load_json(STATE_FILE, {"notified": []})
    notified_keys = set(state_data.get("notified", []))

    existing_titles = {clean_title(a.get("title", "")) for a in anime_list if a.get("title")}
    existing_urls = {a.get("url", "").rstrip("/").lower() for a in anime_list if a.get("url")}

    animesalt_base = detect_animesalt_base(anime_list)
    print(f"Database mein kul {len(anime_list)} anime load hue.")
    print(f"ToonStream: {TOONSTREAM_BASE}")
    print(f"AnimeSalt: {animesalt_base if animesalt_base else 'Database mein koi link nahi mila'}")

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

            # 1. ToonStream check karo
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

            # 2. AnimeSalt check karo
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
        print(f"Browser run note: {e}")

    # Telegram par SAARE naye alerts bhejo (koi limit nahi)
    if new_alerts:
        print(f"\nKul {len(new_alerts)} naye updates mile! Saare Telegram par bhej rahe hain...")
        for alert in new_alerts:
            send_telegram_alert(alert)
            time.sleep(1.5)
    else:
        print("\nIs 24 ghante mein koi naya anime ya episode nahi mila.")

    # Memory save karo taaki agli baar wahi alert dobara na aaye
    save_json(STATE_FILE, {"notified": list(notified_keys)[-3000:]})
    print("notified_releases.json save ho gayi.")


if __name__ == "__main__":
    main()
    sys.exit(0)