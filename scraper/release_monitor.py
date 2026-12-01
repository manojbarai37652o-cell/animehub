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

# Local PC par chalane ke liye .env load karo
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
TOTAL_DAILY_ANIME_LIMIT = 100  # Har roz kul 100 latest anime check honge


def normalize_title_variants(title):
    """Title ke saare roop (full aur colon/bracket se pehle ka main naam) nikalta hai"""
    if not title:
        return set()
    # Brackets aur season tags hatao
    cleaned = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", title.lower())
    cleaned = re.sub(r"\b(season|part|hindi|dub|sub|dual audio|multi audio)\b.*", "", cleaned).strip()

    variants = set()
    full_alpha = re.sub(r"[^a-z0-9]", "", cleaned)
    if len(full_alpha) >= 3:
        variants.add(full_alpha)

    # Colon (:) ya hyphen (-) se pehle ka main naam (e.g. "Mushoku Tensei: Jobless..." -> "mushokutensei")
    primary = re.split(r"[:\-–|]", cleaned)[0].strip()
    primary_alpha = re.sub(r"[^a-z0-9]", "", primary)
    if len(primary_alpha) >= 4:
        variants.add(primary_alpha)

    return variants


def extract_slug_key(url):
    """URL se domain hata kar sirf anime/episode ka slug nikalta hai"""
    if not url:
        return ""
    path = urlparse(url.strip()).path.rstrip("/").lower()
    parts = [p for p in path.split("/") if p]
    if not parts:
        return ""
    return re.sub(r"[^a-z0-9]", "", parts[-1])


def extract_url_path(url):
    if not url:
        return ""
    return urlparse(url.strip()).path.rstrip("/").lower()


def is_anime_already_in_db(raw_title, href, existing_title_keys, existing_slug_keys, existing_paths):
    """Check karta hai ki anime kisi bhi naam ya kisi bhi site se pehle se database mein hai ya nahi"""
    path = extract_url_path(href)
    if path and path in existing_paths:
        return True

    slug = extract_slug_key(href)
    if len(slug) >= 5 and slug in existing_slug_keys:
        return True

    variants = normalize_title_variants(raw_title)
    for v in variants:
        if v in existing_title_keys:
            return True
        if len(v) >= 7:
            for db_t in existing_title_keys:
                if len(db_t) >= 7 and (db_t.startswith(v) or v.startswith(db_t)):
                    return True
    return False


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
    """database/storage.json se AnimeSalt ka chalu domain nikalta hai"""
    for anime in reversed(anime_list):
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
            res = requests.post(api_url, data=payload, timeout=25)
            data = res.json()
            if data.get("ok"):
                return True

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


def send_source_alerts(alerts, source_name):
    if not alerts:
        print(f"[{source_name}] Koi naya update nahi mila.")
        return 0

    print(f"\n[{source_name}] ke {len(alerts)} naye updates Telegram par bhej rahe hain...")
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


def check_catalog_pages(page, source_name, urls_to_scan, existing_title_keys, existing_slug_keys, existing_paths, notified_keys, alerts_out):
    """Sirf bilkul naye anime/movie check karta hai jo database mein kisi bhi naam se nahi hain"""
    print(f"\n[{source_name}] Naye anime aur movies ke liye catalog pages scan ho rahe hain...")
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

                if is_anime_already_in_db(raw_title, href, existing_title_keys, existing_slug_keys, existing_paths):
                    continue

                variants = normalize_title_variants(raw_title)
                main_key = sorted(variants, key=len)[0] if variants else extract_slug_key(href)
                if not main_key:
                    continue

                unique_key = f"new_title::{main_key}"
                if unique_key in notified_keys:
                    continue

                notified_keys.add(unique_key)
                msg = (
                    f"🆕 <b>Naya Anime / Movie aaya hai!</b>\n\n"
                    f"• <b>Source:</b> {source_name}\n"
                    f"• <b>Naam:</b> {raw_title}\n"
                    f"• <b>Link:</b> {href}"
                )
                alerts_out.append(msg)
                print(f"   Naya mila ({source_name}): {raw_title}")
        except Exception as e:
            print(f"   {source_name} page note ({url}): {e}")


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


def collect_db_episode_info(anime):
    """Database mein pehle se save episodes ke paths aur season-wise ginti nikalta hai"""
    ep_paths = set()
    season_ep_counts = {}
    total_db_eps = 0

    def get_ep_link(ep_obj):
        if not isinstance(ep_obj, dict):
            return ""
        for k in ("url", "link", "episode_url", "watch_url"):
            val = ep_obj.get(k, "")
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""

    top_eps = anime.get("episodes", [])
    if isinstance(top_eps, list):
        for ep in top_eps:
            total_db_eps += 1
            p = extract_url_path(get_ep_link(ep))
            if p:
                ep_paths.add(p)

    seasons = anime.get("seasons", [])
    if isinstance(seasons, list):
        for s in seasons:
            if not isinstance(s, dict):
                continue
            sn = s.get("season_number") or s.get("season")
            s_eps = s.get("episodes", [])
            if isinstance(s_eps, list):
                if sn is not None:
                    try:
                        season_ep_counts[int(sn)] = len(s_eps)
                    except Exception:
                        pass
                for ep in s_eps:
                    total_db_eps += 1
                    p = extract_url_path(get_ep_link(ep))
                    if p:
                        ep_paths.add(p)

    return ep_paths, season_ep_counts, total_db_eps


def check_series_list_updates(page, source_name, series_list, notified_keys, alerts_out):
    """Sirf sach-much naye season ya naye episode check karta hai aur 1 anime ka 1 clean message banata hai"""
    total = len(series_list)
    print(f"\n[{source_name}] ki {total} latest series mein naye seasons aur episodes check ho rahe hain...")

    for idx, anime in enumerate(series_list):
        title = anime.get("title", "Unknown")
        url = anime.get("url", "").strip()
        if not url or "/movies/" in url or "/movie/" in url:
            continue

        parsed = urlparse(url)
        base_url = f"{parsed.scheme}://{parsed.netloc}"

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=25000)
            page.wait_for_timeout(800)
            bypass_gateway_if_needed(page)

            existing_seasons = anime.get("seasons", [])
            existing_season_nums = {
                int(s.get("season_number") or s.get("season"))
                for s in existing_seasons
                if isinstance(s, dict) and (s.get("season_number") or s.get("season")) is not None
            }
            existing_ep_paths, season_ep_counts, total_db_eps = collect_db_episode_info(anime)

            new_seasons_found = []
            new_episodes_found = []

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
                    # 1. Naya season check karo
                    if existing_season_nums and sn not in existing_season_nums:
                        s_key = f"season::{source_name}::{extract_slug_key(url)}::S{sn}"
                        if s_key not in notified_keys:
                            notified_keys.add(s_key)
                            new_seasons_found.append(f"Season {sn}")

                    # Season button click karke episodes load karo
                    try:
                        page.evaluate("""() => {
                            const ov = document.getElementById('dontfoid');
                            if (ov) ov.remove();
                        }""")
                        btn = page.query_selector(f'.season-btn[data-season="{sn}"]')
                        if btn:
                            btn.click()
                            page.wait_for_timeout(1100)
                    except Exception:
                        pass

                    soup = BeautifulSoup(page.content(), "html.parser")
                    live_eps = parse_episodes_list(soup, base_url)
                    if not live_eps:
                        continue

                    # Agar database mein is season ke poore episodes pehle se hain toh false alert roko
                    db_count = season_ep_counts.get(sn)
                    if db_count is not None and len(live_eps) <= db_count:
                        continue

                    # Unmatched episodes nikalo
                    unmatched = [
                        ep for ep in live_eps
                        if extract_url_path(ep["url"]) not in existing_ep_paths
                    ]

                    # Agar domain/slug format badalne se saare unmatched dikh rahe hon, toh sirf extra count wale lo
                    if db_count is not None and len(unmatched) == len(live_eps) and db_count > 0:
                        unmatched = live_eps[db_count:]

                    for ep in unmatched:
                        ep_path = extract_url_path(ep["url"])
                        ep_key = f"ep::{ep_path}"
                        if ep_key not in notified_keys:
                            notified_keys.add(ep_key)
                            new_episodes_found.append(f"S{sn} - {ep['title']}")
            else:
                soup = BeautifulSoup(page.content(), "html.parser")
                live_eps = parse_episodes_list(soup, base_url)
                if live_eps and (total_db_eps == 0 or len(live_eps) > total_db_eps):
                    unmatched = [
                        ep for ep in live_eps
                        if extract_url_path(ep["url"]) not in existing_ep_paths
                    ]
                    if total_db_eps > 0 and len(unmatched) == len(live_eps):
                        unmatched = live_eps[total_db_eps:]

                    for ep in unmatched:
                        ep_path = extract_url_path(ep["url"])
                        ep_key = f"ep::{ep_path}"
                        if ep_key not in notified_keys:
                            notified_keys.add(ep_key)
                            new_episodes_found.append(ep["title"])

            # Ek anime ka sirf 1 clean summary message banao
            if new_seasons_found or new_episodes_found:
                lines = [
                    f"⚡ <b>Naya Update aaya hai!</b>\n",
                    f"• <b>Source:</b> {source_name}",
                    f"• <b>Anime:</b> {title}"
                ]
                if new_seasons_found:
                    lines.append(f"• <b>Naya Season:</b> {', '.join(new_seasons_found)}")
                if new_episodes_found:
                    ep_preview = ", ".join(new_episodes_found[:10])
                    if len(new_episodes_found) > 10:
                        ep_preview += f" (+{len(new_episodes_found) - 10} aur)"
                    lines.append(f"• <b>Naye Episodes ({len(new_episodes_found)}):</b> {ep_preview}")
                lines.append(f"• <b>Link:</b> {url}")

                alerts_out.append("\n".join(lines))
                print(f"   Update mila: {title} ({len(new_episodes_found)} naye ep)")

        except Exception as e:
            print(f"   [{idx+1}/{total}] Skip ({title}): {e}")

        if (idx + 1) % 10 == 0:
            print(f"   Progress [{source_name}]: {idx+1}/{total} series check ho gayin...")
            gc.collect()


def main():
    print("=" * 65)
    print("ANIMENEST SMART RELEASE MONITOR (NO FALSE DUPLICATES)")
    print("=" * 65)

    db_data = load_json(DB_FILE, {"anime_list": []})
    anime_list = db_data.get("anime_list", [])

    state_data = load_json(STATE_FILE, {"notified": []})
    notified_keys = set(state_data.get("notified", []))

    existing_title_keys = set()
    existing_slug_keys = set()
    existing_paths = set()

    for a in anime_list:
        for v in normalize_title_variants(a.get("title", "")):
            existing_title_keys.add(v)
        u = a.get("url", "").strip()
        if u:
            p = extract_url_path(u)
            if p:
                existing_paths.add(p)
            s = extract_slug_key(u)
            if s:
                existing_slug_keys.add(s)

    animesalt_base = detect_animesalt_base(anime_list)

    all_ts = list(reversed([a for a in anime_list if "toonstream" in a.get("url", "").lower()]))
    all_as = list(reversed([a for a in anime_list if a.get("url", "").startswith("http") and "toonstream" not in a.get("url", "").lower()]))

    half = TOTAL_DAILY_ANIME_LIMIT // 2
    toonstream_series = all_ts[:half]
    animesalt_series = all_as[:half]

    if len(toonstream_series) < half:
        animesalt_series = all_as[:half + (half - len(toonstream_series))]
    elif len(animesalt_series) < half:
        toonstream_series = all_ts[:half + (half - len(animesalt_series))]

    print(f"Database mein kul {len(anime_list)} anime load hue.")
    print(f"Aaj check hone wale anime: {len(toonstream_series) + len(animesalt_series)}")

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

            # 1. ToonStream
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
                existing_title_keys, existing_slug_keys, existing_paths, notified_keys, ts_alerts
            )
            check_series_list_updates(page, "ToonStream", toonstream_series, notified_keys, ts_alerts)
            total_sent += send_source_alerts(ts_alerts, "ToonStream")

            # 2. AnimeSalt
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
                    existing_title_keys, existing_slug_keys, existing_paths, notified_keys, as_alerts
                )
                check_series_list_updates(page, "AnimeSalt", animesalt_series, notified_keys, as_alerts)
                total_sent += send_source_alerts(as_alerts, "AnimeSalt")

            browser.close()
    except Exception as e:
        print(f"Browser run note: {e}")

    if total_sent == 0:
        print("\nAaj koi naya update nahi mila.")
        send_telegram_alert(
            f"✅ <b>Daily Cheking Poori Hui</b>\n\n"
            f"• <b>ToonStream check hue:</b> {len(toonstream_series)} anime\n"
            f"• <b>AnimeSalt check hue:</b> {len(animesalt_series)} anime\n"
            f"• <b>Naya Update:</b> Aaj koi naya anime ya episode nahi mila."
        )

    save_json(STATE_FILE, {"notified": list(notified_keys)[-5000:]})
    print("notified_releases.json save ho gayi.")


if __name__ == "__main__":
    main()
    sys.exit(0)