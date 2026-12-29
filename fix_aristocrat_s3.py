import os
import json
import re
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

DB_FILE = "database/storage.json"
BASE_DOMAIN = "https://toonstream.us"

TARGET_ANIME_ID = "1479"
TARGET_TITLE_KEY = "as a reincarnated aristocrat"
TARGET_URL_KEY = "as-a-reincarnated-aristocrat"
TARGET_SERIES_URL = f"{BASE_DOMAIN}/series/{TARGET_URL_KEY}"
TARGET_SEASON = 3

# Priority order: jo tere Cloudflare Worker / Artplayer me chal sake
PLAYER_PRIMARY_REGEX = re.compile(
    r'(rubystm\.com|streamruby\.com|rubyvid\.com|nuvorel\.top|ravok\.buzz|/video/)',
    re.IGNORECASE
)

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

def extract_all_iframes(html):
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
    return valid_srcs

def pick_one_best_server(srcs):
    """SIRF EK best server chuno: pehle player-supported (Ruby/Ravok), warna pehla iframe"""
    for u in srcs:
        if PLAYER_PRIMARY_REGEX.search(u):
            return u
    return srcs[0] if srcs else ""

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

def extract_ep_num_safe(ep):
    raw = str(ep.get("ep_num", "")).strip()
    if raw.isdigit():
        return int(raw)
    title = str(ep.get("title", ""))
    url = str(ep.get("url", ""))
    for text in (title, url):
        m = re.search(r'(\d+)\s*x\s*(\d+)', text, re.IGNORECASE)
        if m:
            return int(m.group(2))
    m = re.search(r'episode[\s-]*(\d+)', title, re.IGNORECASE)
    if m:
        return int(m.group(1))
    m = re.search(r'(\d+)\s*$', title.strip())
    if m:
        return int(m.group(1))
    return 0

def parse_episodes_from_page(page):
    episodes = []
    soup = BeautifulSoup(page.content(), "html.parser")
    ep_container = soup.find("ul", id="episode_by_temp")

    if ep_container:
        links = []
        for li in ep_container.find_all("li"):
            ep_link = li.find("a", class_="lnk-blk") or li.find("a", href=True)
            if ep_link and ep_link.get("href"):
                ep_title_el = li.find("h2", class_="entry-title") or li.find("span", class_="num-epi")
                ep_title_text = ep_title_el.get_text(" ", strip=True) if ep_title_el else ep_link.get_text(" ", strip=True)
                links.append((ep_link["href"], ep_title_text))
    else:
        links = []
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "/episode/" in href.lower():
                ep_title_text = a.get_text(" ", strip=True) or href.rstrip("/").split("/")[-1]
                links.append((href, ep_title_text))

    seen_urls = set()
    for href, ep_title_text in links:
        ep_url = normalize_url(href)
        if ep_url in seen_urls:
            continue
        seen_urls.add(ep_url)

        ep_num, season = get_ep_num_from_obj({"url": ep_url, "title": ep_title_text})
        if ep_num == 0:
            continue
        if str(season).strip() != str(TARGET_SEASON):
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

def try_select_season(page, target_season):
    season_selector = f'.season-btn[data-season="{target_season}"]'
    season_btn = page.locator(season_selector).first
    btn_count = season_btn.count()
    print(f"   📌 मिले सीज़न {target_season} बटन: {btn_count}")

    if btn_count > 0:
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
            return True
        except Exception as e:
            print(f"⚠️ बटन क्लिक में दिक्कत: {e}")
            return False

    try:
        clicked = page.evaluate(f"""
            () => {{
                const candidates = Array.from(document.querySelectorAll('[data-season], button, a, option, li'));
                for (const el of candidates) {{
                    const ds = (el.getAttribute('data-season') || '').trim();
                    const txt = (el.textContent || '').trim().toLowerCase();
                    if (ds === "{target_season}" || txt === "season {target_season}" || txt.includes("season {target_season}")) {{
                        el.style.display = 'block';
                        el.scrollIntoView({{ behavior: 'instant', block: 'center' }});
                        el.click();
                        return true;
                    }}
                }}
                return false;
            }}
        """)
        if clicked:
            print(f"   🔄 Fallback से Season {target_season} सेलेक्ट कर दिया।")
            return True
    except Exception:
        pass

    return False

def find_target_anime(anime_list):
    for i, a in enumerate(anime_list):
        if str(a.get("id", "")).strip() == TARGET_ANIME_ID:
            return i
    for i, a in enumerate(anime_list):
        combined = (str(a.get("url", "")) + " " + str(a.get("id", ""))).lower()
        if TARGET_URL_KEY in combined:
            return i
    for i, a in enumerate(anime_list):
        if TARGET_TITLE_KEY in str(a.get("title", "")).lower():
            return i
    return None

def run_server_updater():
    print("=" * 60)
    print(f"🛠️ '{TARGET_TITLE_KEY}' Season {TARGET_SEASON} ke single best servers update kar rahe hain...")
    print("=" * 60)

    db = load_db()
    anime_list = db.get("anime_list", [])

    target_idx = find_target_anime(anime_list)
    if target_idx is None:
        print("❌ DB me ye anime nahi mila (ID 1479 / title / url)!")
        return

    anime = anime_list[target_idx]
    print(f"✅ DB me mila: {anime.get('title')} (ID: {anime.get('id')})")
    print(f"🔗 ToonStream URL: {TARGET_SERIES_URL}")

    season_obj = None
    for s in anime.get("seasons", []):
        if str(s.get("season_number", "")).strip() == str(TARGET_SEASON):
            season_obj = s
            break

    if not season_obj:
        print(f"❌ DB me is anime ka Season {TARGET_SEASON} maujood nahi hai!")
        return

    db_eps_by_num = {}
    old_s3_urls = set()
    for ep in season_obj.get("episodes", []):
        n = extract_ep_num_safe(ep)
        if n > 0:
            db_eps_by_num[str(n)] = ep
        if ep.get("url"):
            old_s3_urls.add(ep["url"])

    print(f"📊 DB me Season {TARGET_SEASON} ke kul episodes: {len(season_obj.get('episodes', []))}")

    updated_count = 0
    added_count = 0
    old_to_new = {}

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=False, args=["--disable-ipv6", "--no-sandbox"])
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
            )
            page = context.new_page()
            page.set_default_timeout(60000)

            page.goto(TARGET_SERIES_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(2000)
            handle_access_gateway(page)
            remove_overlays(page)

            print(f"🔍 Season {TARGET_SEASON} select karne ki koshish...")
            selected = try_select_season(page, TARGET_SEASON)
            if selected:
                page.wait_for_timeout(4500)
                handle_access_gateway(page)
                remove_overlays(page)

            live_eps = parse_episodes_from_page(page)
            print(f"🌐 ToonStream par Season {TARGET_SEASON} me kul {len(live_eps)} episodes mile: {[e['title'] for e in live_eps]}")

            if not live_eps:
                print("❌ ToonStream se Season 3 ke episodes nahi mile!")
                browser.close()
                return

            for live_ep in live_eps:
                num_str = str(live_ep["ep_num"])
                db_ep = db_eps_by_num.get(num_str)

                print(f"\n   🎬 Check: {live_ep['title']} -> {live_ep['url']}")
                page.goto(live_ep["url"], wait_until="domcontentloaded")
                page.wait_for_timeout(2000)
                handle_access_gateway(page)
                remove_overlays(page)

                all_srcs = extract_all_iframes(page.content())
                best_url = pick_one_best_server(all_srcs)

                if not best_url:
                    print("      ⚠️ Koi iframe nahi mila — purana data waisa hi rahega.")
                    continue

                # 🎯 SIRF EK SERVER (Server 1)
                single_server = [{
                    "name": "Server 1",
                    "server": "Server 1",
                    "url": best_url
                }]

                print(f"      ✅ Sirf 1 best server chuna: {best_url[:75]}")

                if db_ep:
                    old_url = db_ep.get("url")
                    db_ep["servers"] = single_server
                    db_ep["video_url"] = best_url
                    db_ep["url"] = live_ep["url"]  # ToonStream episode URL (Worker fallback ke liye)
                    if old_url:
                        old_to_new[old_url] = db_ep
                    updated_count += 1
                else:
                    new_ep = {
                        "title": live_ep["title"],
                        "ep_num": num_str,
                        "url": live_ep["url"],
                        "video_url": best_url,
                        "servers": single_server
                    }
                    season_obj["episodes"].append(new_ep)
                    db_eps_by_num[num_str] = new_ep
                    added_count += 1
                    print("      🆕 Naya episode add kiya DB me (Season 3).")

            browser.close()

            def sort_key(x):
                if str(x.get("ep_num", "")).isdigit():
                    return int(x["ep_num"])
                return extract_ep_num_safe(x)

            season_obj["episodes"].sort(key=sort_key)
            anime["seasons"] = anime.get("seasons", [])

            # Flat episodes[] me bhi update karo (matching old S3 URLs / 3xN)
            if isinstance(anime.get("episodes"), list):
                for ep in anime["episodes"]:
                    updated = False
                    old_u = ep.get("url")
                    if old_u and old_u in old_to_new:
                        src = old_to_new[old_u]
                        ep["servers"] = src.get("servers", [])
                        ep["video_url"] = src.get("video_url", "")
                        ep["url"] = src.get("url", ep.get("url", ""))
                        updated = True
                    if not updated:
                        title_str = str(ep.get("title", ""))
                        url_str = str(ep.get("url", ""))
                        is_explicit_s3 = (
                            str(ep.get("season", "")).strip() == "3"
                            or str(ep.get("season_number", "")).strip() == "3"
                            or bool(re.search(r'\b3\s*x\s*\d+\b', title_str, re.I))
                            or bool(re.search(r'\b3\s*x\s*\d+\b', url_str, re.I))
                        )
                        if is_explicit_s3:
                            n = extract_ep_num_safe(ep)
                            src = db_eps_by_num.get(str(n))
                            if src:
                                ep["servers"] = src.get("servers", [])
                                ep["video_url"] = src.get("video_url", "")
                                ep["url"] = src.get("url", ep.get("url", ""))
                anime["episodes"].sort(key=sort_key)

            anime_list[target_idx] = anime
            db["anime_list"] = anime_list
            save_db_atomic(db)

            print(f"\n💾 DB update ho gayi! {updated_count} episodes ke single server badle, {added_count} naye add hue.")

    except KeyboardInterrupt:
        print("\n🛑 Rok diya gaya!")
    except Exception as e:
        print(f"❌ Error aaya bhai: {e}")

if __name__ == "__main__":
    run_server_updater()