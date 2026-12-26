import os
import json
import re
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

DB_FILE = "database/storage.json"
BASE_DOMAIN = "https://toonstream.us"
TARGET_URL_KEY = "firefly-wedding"
TARGET_TITLE = "Firefly Wedding"
TARGET_SEASON = 1

def load_db():
    if os.path.exists(DB_FILE):
        with open(DB_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {"anime_list": []}

def save_db_atomic(data):
    tmp_file = f"{DB_FILE}.tmp"
    with open(tmp_file, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
    os.replace(tmp_file, DB_FILE)

def normalize_url(raw_url):
    if not raw_url:
        return ""
    u = raw_url.strip()
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("/"):
        return BASE_DOMAIN + u
    if not u.startswith("http"):
        return BASE_DOMAIN + "/" + u
    return u

def handle_access_gateway(page):
    try:
        page.wait_for_timeout(1500)
        if page.query_selector("#continueGo"):
            print("   🔓 Access Gateway bypass...")
            page.evaluate("document.getElementById('continueGo').click()")
            page.wait_for_timeout(4000)
    except Exception:
        pass

def remove_overlays(page):
    try:
        page.evaluate("""
            () => {
                ['dontfoid', 'dontfoid2', 'popup-overlay'].forEach(id => {
                    const el = document.getElementById(id);
                    if (el) el.remove();
                });
                document.querySelectorAll('.modal-backdrop, .overlay, [id*="ad-"], [class*="ad-overlay"]').forEach(el => {
                    const st = window.getComputedStyle(el);
                    if (st.position === 'fixed' || st.position === 'absolute') {
                        if (parseInt(st.zIndex || 0) > 10) el.style.display = 'none';
                    }
                });
            }
        """)
    except Exception:
        pass

def extract_clean_iframes(html):
    soup = BeautifulSoup(html, "html.parser")
    valid_srcs = []
    player_area = soup.find("aside", id="aa-options") or soup

    for iframe in player_area.find_all("iframe"):
        src = iframe.get("data-src") or iframe.get("src")
        if not src or src.strip().lower().startswith("javascript:"):
            continue
        full_src = normalize_url(src)
        if full_src not in valid_srcs:
            valid_srcs.append(full_src)
        if len(valid_srcs) >= 2:
            break
    return valid_srcs

def get_ep_num_from_obj(ep_obj):
    title = str(ep_obj.get("title", ""))
    url = str(ep_obj.get("url", ""))

    for text in (title, url):
        m = re.search(r'(\d+)\s*x\s*(\d+)', text, re.IGNORECASE)
        if m:
            return int(m.group(2)), int(m.group(1))

    m = re.search(r'episode[\s-]*(\d+)', title, re.IGNORECASE)
    if m:
        return int(m.group(1)), TARGET_SEASON

    m = re.search(r'(\d+)\s*$', title.strip())
    if m:
        return int(m.group(1)), TARGET_SEASON

    return 0, TARGET_SEASON

def get_db_episode_nums(anime):
    existing = set()
    existing_urls = set()

    for s in anime.get("seasons", []):
        if s.get("season_number") == TARGET_SEASON:
            for ep in s.get("episodes", []):
                if ep.get("url"):
                    existing_urls.add(ep["url"])
                if str(ep.get("ep_num", "")).isdigit():
                    existing.add(int(ep["ep_num"]))
                else:
                    num, _ = get_ep_num_from_obj(ep)
                    if num > 0:
                        existing.add(num)

    for ep in anime.get("episodes", []):
        num, season = get_ep_num_from_obj(ep)
        if season == TARGET_SEASON and num > 0:
            existing.add(num)
            if ep.get("url"):
                existing_urls.add(ep["url"])

    return existing, existing_urls

def parse_episodes_from_page(page):
    episodes = []
    soup = BeautifulSoup(page.content(), "html.parser")
    ep_container = soup.find("ul", id="episode_by_temp")
    if not ep_container:
        return episodes

    for li in ep_container.find_all("li"):
        ep_link = li.find("a", class_="lnk-blk") or li.find("a", href=True)
        if not ep_link or not ep_link.get("href"):
            continue

        ep_url = normalize_url(ep_link["href"])
        ep_title_el = li.find("h2", class_="entry-title") or li.find("span", class_="num-epi")
        ep_title_text = ep_title_el.get_text(" ", strip=True) if ep_title_el else ep_link.get_text(" ", strip=True)

        ep_num, season = get_ep_num_from_obj({"url": ep_url, "title": ep_title_text})
        if ep_num == 0:
            continue

        episodes.append({
            "title": f"{season}x{ep_num}",
            "ep_num": ep_num,
            "season": season,
            "url": ep_url,
            "video_url": "",
            "servers": []
        })

    episodes.sort(key=lambda x: x["ep_num"])
    return episodes

def run_cote_scraper():
    print(f"🚀 '{TARGET_TITLE}' Season {TARGET_SEASON} के बचे हुए एपिसोड्स स्क्रैप कर रहे हैं...")

    db = load_db()
    anime_list = db.get("anime_list", [])

    target_idx = None
    for i, anime in enumerate(anime_list):
        if TARGET_URL_KEY in str(anime.get("url", "")).lower():
            target_idx = i
            break

    if target_idx is None:
        print(f"❌ डेटाबेस में '{TARGET_TITLE}' (ToonStream) नहीं मिला!")
        return

    anime = anime_list[target_idx]
    series_url = f"{BASE_DOMAIN}/series/{TARGET_URL_KEY}"
    print(f"✅ डेटाबेस में मिल गया: {anime.get('title')}")
    print(f"🔗 URL: {series_url}")

    db_nums, db_urls = get_db_episode_nums(anime)
    print(f"📊 डेटाबेस में सीजन {TARGET_SEASON} के मौजूदा एपिसोड: {sorted(db_nums)}")

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=False, args=["--disable-ipv6", "--no-sandbox"])
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
            )
            page = context.new_page()
            page.set_default_timeout(60000)

            page.goto(series_url, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(2000)
            handle_access_gateway(page)
            remove_overlays(page)

            print(f"🔍 सीजन {TARGET_SEASON} का बटन ढूंढ रहे हैं...")
            season_selector = f'.season-btn[data-season="{TARGET_SEASON}"]'
            season_btn = page.locator(season_selector).first
            btn_count = season_btn.count()
            print(f"   📌 मिले बटन: {btn_count}")

            if btn_count == 0:
                if TARGET_SEASON == 1:
                    print("ℹ️ सीजन 1 का बटन नहीं मिला (सिंगल सीजन एनीमे है)। डिफ़ॉल्ट लिस्ट पढ़ रहे हैं...")
                else:
                    print(f"❌ सीजन {TARGET_SEASON} का बटन नहीं मिला!")
                    browser.close()
                    return
            else:
                try:
                    page.evaluate(f"""
                        () => {{
                            const el = document.querySelector('{season_selector}');
                            if (el) {{
                                el.style.display = 'block';
                                el.scrollIntoView({{ behavior: 'instant', block: 'center' }});
                                el.click();
                            }}
                        }}
                    """)
                    print(f"⏳ सीजन {TARGET_SEASON} के एपिसोड लोड हो रहे हैं...")
                    page.wait_for_timeout(4500)
                    handle_access_gateway(page)
                    remove_overlays(page)
                except Exception as e:
                    print(f"⚠️ बटन क्लिक में दिक्कत: {e}")
                    browser.close()
                    return

            live_eps = parse_episodes_from_page(page)
            print(f"🌐 ToonStream पर सीजन {TARGET_SEASON} में कुल {len(live_eps)} एपिसोड मिले।")

            if not live_eps:
                page.goto(series_url, wait_until="domcontentloaded")
                page.wait_for_timeout(2500)
                live_eps = parse_episodes_from_page(page)
                print(f"🔁 दोबारा चेक: {len(live_eps)} एपिसोड मिले।")

            new_eps = [ep for ep in live_eps if ep["ep_num"] not in db_nums and ep["url"] not in db_urls]
            if not new_eps:
                print("✅ कोई नया एपिसोड नहीं मिला! सब अप टू डेट है।")
                browser.close()
                return

            print(f"🆕 {len(new_eps)} नए एपिसोड मिले: {[e['title'] for e in new_eps]}")

            scraped_eps = []
            for ep in new_eps:
                print(f"\n   🎬 चेक: {ep['title']} -> {ep['url']}")
                page.goto(ep["url"], wait_until="domcontentloaded")
                page.wait_for_timeout(2000)
                handle_access_gateway(page)
                remove_overlays(page)

                srcs = extract_clean_iframes(page.content())
                servers = [{"server": f"Server {j+1}", "url": u} for j, u in enumerate(srcs)]

                if servers:
                    print(f"      ✅ {len(servers)} सर्वर मिले")
                else:
                    print("      ⚠️ कोई सर्वर नहीं मिला")

                scraped_eps.append({
                    "title": ep["title"],
                    "url": ep["url"],
                    "video_url": servers[0]["url"] if servers else "",
                    "servers": servers
                })

            browser.close()

            seasons = anime.get("seasons", [])
            season_obj = next((s for s in seasons if s.get("season_number") == TARGET_SEASON), None)
            if not season_obj:
                season_obj = {"season_number": TARGET_SEASON, "episodes": []}
                seasons.append(season_obj)
            if "episodes" not in season_obj:
                season_obj["episodes"] = []

            existing_s_urls = {e.get("url") for e in season_obj["episodes"]}
            for ep in scraped_eps:
                if ep["url"] not in existing_s_urls:
                    season_obj["episodes"].append(ep)
                    existing_s_urls.add(ep["url"])

            def sort_key(x):
                n, _ = get_ep_num_from_obj(x)
                return n
            season_obj["episodes"].sort(key=sort_key)
            anime["seasons"] = seasons

            if "episodes" in anime and isinstance(anime["episodes"], list):
                existing_flat_urls = {e.get("url") for e in anime["episodes"]}
                for ep in scraped_eps:
                    if ep["url"] not in existing_flat_urls:
                        anime["episodes"].append(ep)
                        existing_flat_urls.add(ep["url"])
                anime["episodes"].sort(key=sort_key)

            anime_list[target_idx] = anime
            save_db_atomic({"anime_list": anime_list})
            print(f"\n💾 डेटाबेस अपडेट हो गया! सीजन {TARGET_SEASON} में अब कुल {len(season_obj['episodes'])} एपिसोड हैं।")

    except KeyboardInterrupt:
        print("\n🛑 स्क्रैपिंग रोक दी गई!")
    except Exception as e:
        print(f"❌ एरर आया भाई: {e}")

if __name__ == "__main__":
    run_cote_scraper()