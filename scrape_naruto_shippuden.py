import os
import json
import re
import hashlib
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

DB_FILE = "database/storage.json"
BASE_DOMAIN = "https://toonstream.us"
SERIES_URL = "https://toonstream.us/series/naruto-shippuden-hindi-dub"
TARGET_TITLE = "Naruto Shippuden"

# 🛠️ हर कितने एपिसोड बाद ब्राउज़र restart करना है
RESTART_AFTER_EPISODES = 15

# तेरे Cloudflare Worker / Artplayer द्वारा सपोर्टेड सर्वर (पहले इन्हीं को प्राथमिकता)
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
        page.wait_for_timeout(1200)
        if page.query_selector("#continueGo"):
            page.evaluate("document.getElementById('continueGo').click()")
            page.wait_for_timeout(3000)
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

def extract_metadata(page):
    soup = BeautifulSoup(page.content(), "html.parser")

    title = TARGET_TITLE
    h1 = soup.find("h1")
    if h1 and h1.get_text(strip=True):
        title = h1.get_text(strip=True)

    image = ""
    og_img = soup.find("meta", property="og:image")
    if og_img and og_img.get("content"):
        image = normalize_url(og_img["content"])
    else:
        img_tag = soup.find("img", class_="wp-post-image") or soup.find("img", src=re.compile(r'\.(jpg|jpeg|png|webp)', re.I))
        if img_tag and img_tag.get("src"):
            image = normalize_url(img_tag["src"])

    desc_tag = (
        soup.find("div", class_="description")
        or soup.find("div", class_="entry-content")
        or soup.find("div", class_="wp-content")
    )
    if desc_tag and desc_tag.get_text(strip=True):
        description = desc_tag.get_text(" ", strip=True)
    else:
        meta_desc = soup.find("meta", attrs={"name": "description"})
        description = meta_desc.get("content") if meta_desc and meta_desc.get("content") else "No description available."

    page_text = soup.get_text(separator=" ").lower()
    if "hindi dub" in page_text or "hindi" in page_text:
        language = "Hindi Dub"
    elif "multi audio" in page_text:
        language = "Multi Audio"
    else:
        language = "Unknown"

    return title, image, description, language

def extract_best_single_server(html):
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

    if not valid_srcs:
        return ""

    # 1. पहले player-supported (Ruby/Ravok)
    for u in valid_srcs:
        if PLAYER_PRIMARY_REGEX.search(u):
            return u
    # 2. वरना filesforever skip करके पहला
    for u in valid_srcs:
        if "filesforever.link" not in u.lower():
            return u
    return valid_srcs[0]

def get_raw_ep_num(ep_url, ep_title_text):
    for text in (ep_title_text, ep_url):
        m = re.search(r'(\d+)\s*x\s*(\d+)', str(text), re.IGNORECASE)
        if m:
            return int(m.group(2)), int(m.group(1))
    m = re.search(r'episode[\s-]*(\d+)', str(ep_title_text), re.IGNORECASE)
    if m:
        return int(m.group(1)), 0
    m = re.search(r'(\d+)\s*$', str(ep_title_text).strip())
    if m:
        return int(m.group(1)), 0
    return 0, 0

def parse_raw_episodes_from_current_page(page):
    episodes = []
    soup = BeautifulSoup(page.content(), "html.parser")
    ep_container = soup.find("ul", id="episode_by_temp")

    links = []
    if ep_container:
        for li in ep_container.find_all("li"):
            ep_link = li.find("a", class_="lnk-blk") or li.find("a", href=True)
            if ep_link and ep_link.get("href"):
                ep_title_el = li.find("h2", class_="entry-title") or li.find("span", class_="num-epi")
                ep_title_text = ep_title_el.get_text(" ", strip=True) if ep_title_el else ep_link.get_text(" ", strip=True)
                links.append((ep_link["href"], ep_title_text))
    else:
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "/episode/" in href.lower():
                ep_title_text = a.get_text(" ", strip=True) or href.rstrip("/").split("/")[-1]
                links.append((href, ep_title_text))

    seen_urls = set()
    for href, title_text in links:
        ep_url = normalize_url(href)
        if ep_url in seen_urls:
            continue
        seen_urls.add(ep_url)
        raw_num, parsed_season = get_raw_ep_num(ep_url, title_text)
        episodes.append({
            "raw_num": raw_num,
            "parsed_season": parsed_season,
            "raw_title": title_text,
            "url": ep_url
        })

    if any(e["raw_num"] > 0 for e in episodes):
        episodes.sort(key=lambda x: (x["raw_num"] if x["raw_num"] > 0 else 999999))

    return episodes

def try_select_season(page, season_num):
    season_selector = f'.season-btn[data-season="{season_num}"]'
    if page.locator(season_selector).count() > 0:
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
        except Exception:
            pass
    try:
        clicked = page.evaluate(f"""
            () => {{
                const candidates = Array.from(document.querySelectorAll('[data-season], button, a, option, li'));
                for (const el of candidates) {{
                    const ds = (el.getAttribute('data-season') || '').trim();
                    const txt = (el.textContent || '').trim().toLowerCase();
                    if (ds === "{season_num}" || txt === "season {season_num}" || txt.includes("season {season_num}")) {{
                        el.style.display = 'block';
                        el.scrollIntoView({{ behavior: 'instant', block: 'center' }});
                        el.click();
                        return true;
                    }}
                }}
                return false;
            }}
        """)
        return bool(clicked)
    except Exception:
        return False

def get_offset_for_season(anime, s_num):
    """पिछले सीज़न (s_num से छोटे) के max ep_num को base बनाता है"""
    max_ep = 0
    for s in anime.get("seasons", []):
        try:
            sn = int(str(s.get("season_number", 0)).strip())
        except Exception:
            continue
        if sn < s_num:
            for ep in s.get("episodes", []):
                try:
                    n = int(str(ep.get("ep_num", 0)).strip())
                    if n > max_ep:
                        max_ep = n
                except Exception:
                    pass
    return max_ep

def get_done_ep_nums_for_season(anime, s_num):
    done = set()
    for s in anime.get("seasons", []):
        if str(s.get("season_number", "")).strip() == str(s_num):
            for ep in s.get("episodes", []):
                if ep.get("video_url"):
                    try:
                        done.add(int(str(ep.get("ep_num", 0)).strip()))
                    except Exception:
                        pass
    return done

def compute_global_nums(raw_eps, offset):
    """raw_eps से global episode numbers बनाता है (लगातार, रीसेट नहीं)"""
    valid_nums = [e["raw_num"] for e in raw_eps if e["raw_num"] > 0]
    if not valid_nums or len(valid_nums) < len(raw_eps) * 0.8:
        return [offset + i + 1 for i in range(len(raw_eps))]

    max_raw = max(valid_nums)
    n = len(raw_eps)
    is_global = max_raw > n  # अगर raw numbers count से बड़े हैं तो खुद global हैं

    result = []
    for i, ep in enumerate(raw_eps):
        if ep["raw_num"] > 0:
            if is_global:
                result.append(ep["raw_num"])
            else:
                result.append(offset + ep["raw_num"])
        else:
            result.append(offset + i + 1)
    return result

def open_browser(p):
    browser = p.chromium.launch(
        headless=False,
        args=["--disable-ipv6", "--no-sandbox", "--disable-dev-shm-usage"]
    )
    context = browser.new_context(
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
        extra_http_headers={"Referer": BASE_DOMAIN + "/"}
    )
    page = context.new_page()
    page.set_default_timeout(60000)
    return browser, context, page

def ensure_anime_entry(anime_list, stable_id, title, image, description, language):
    for i, a in enumerate(anime_list):
        if str(a.get("id")) == stable_id or "naruto-shippuden" in str(a.get("url", "")).lower():
            a["title"] = title
            a["image"] = image
            a["description"] = description
            a["language"] = language
            a.setdefault("seasons", [])
            a.setdefault("episodes", [])
            return i
    new_anime = {
        "title": title,
        "url": SERIES_URL,
        "image": image,
        "id": stable_id,
        "language": language,
        "description": description,
        "seasons": [],
        "episodes": []
    }
    anime_list.append(new_anime)
    return len(anime_list) - 1

def get_or_create_season(anime, s_num):
    for s in anime.get("seasons", []):
        if str(s.get("season_number", "")).strip() == str(s_num):
            return s
    new_season = {"season_number": s_num, "episodes": []}
    anime.setdefault("seasons", []).append(new_season)
    return new_season

def save_episode_to_db(anime, s_num, global_num, raw_ep, best_server):
    season = get_or_create_season(anime, s_num)
    servers_list = [{
        "name": "Server 1",
        "server": "Server 1",
        "url": best_server
    }] if best_server else []

    ep_obj = {
        "title": f"{s_num}x{global_num}",
        "ep_num": str(global_num),
        "url": raw_ep["url"],
        "video_url": best_server or "",
        "servers": servers_list
    }

    # Season में update/insert
    updated = False
    for i, ep in enumerate(season.get("episodes", [])):
        if str(ep.get("ep_num", "")).strip() == str(global_num):
            season["episodes"][i] = ep_obj
            updated = True
            break
    if not updated:
        season.setdefault("episodes", []).append(ep_obj)

    season["episodes"].sort(key=lambda x: int(str(x.get("ep_num", 0)).strip()) if str(x.get("ep_num", "")).isdigit() else 0)

    # Flat episodes में भी
    updated_flat = False
    for i, ep in enumerate(anime.get("episodes", [])):
        if str(ep.get("ep_num", "")).strip() == str(global_num):
            anime["episodes"][i] = ep_obj
            updated_flat = True
            break
    if not updated_flat:
        anime.setdefault("episodes", []).append(ep_obj)
    anime["episodes"].sort(key=lambda x: int(str(x.get("ep_num", 0)).strip()) if str(x.get("ep_num", "")).isdigit() else 0)

def run_naruto_scraper():
    print("=" * 60)
    print(f"🔥 '{TARGET_TITLE}' FULL SCRAPE (19 सीज़न, auto-restart every {RESTART_AFTER_EPISODES} eps)")
    print("=" * 60)

    db = load_db()
    anime_list = db.get("anime_list", [])
    stable_id = hashlib.md5(SERIES_URL.encode("utf-8")).hexdigest()[:16]

    episode_counter = 0

    try:
        with sync_playwright() as p:
            browser, context, page = open_browser(p)

            # Metadata + season list (सिर्फ एक बार)
            print(f"🌐 सीरीज़ पेज खोल रहे हैं: {SERIES_URL}")
            page.goto(SERIES_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(2000)
            handle_access_gateway(page)
            remove_overlays(page)

            title, image, description, language = extract_metadata(page)
            print(f"✅ Title: {title}")
            print(f"🌐 Language: {language}")

            idx = ensure_anime_entry(anime_list, stable_id, title, image, description, language)
            anime = anime_list[idx]
            db["anime_list"] = anime_list
            save_db_atomic(db)

            season_nums = []
            for b in page.query_selector_all(".season-btn"):
                try:
                    sn = int(b.get_attribute("data-season"))
                    if sn not in season_nums:
                        season_nums.append(sn)
                except Exception:
                    pass

            if not season_nums:
                season_nums = list(range(1, 20))
                print("⚠️ .season-btn नहीं मिले, 1-19 मानकर चल रहे हैं।")
            else:
                season_nums.sort()
                print(f"📂 मिले सीज़न: {season_nums}")

            for s_num in season_nums:
                season_obj = get_or_create_season(anime, s_num)
                if season_obj.get("completed"):
                    print(f"\n⏭️ Season {s_num} पहले से complete है, स्किप।")
                    continue

                print(f"\n{'='*50}")
                print(f"📂 Season {s_num} प्रोसेस कर रहे हैं...")

                while True:  # ब्राउज़र restart के बाद दोबारा इसी सीज़न में आने के लिए
                    # सीरीज़ पेज खोलो + सीज़न सेलेक्ट करो
                    page.goto(SERIES_URL, wait_until="domcontentloaded")
                    page.wait_for_timeout(2500)
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    page.wait_for_timeout(1500)
                    handle_access_gateway(page)
                    remove_overlays(page)

                    if not try_select_season(page, s_num):
                        print(f"   ⚠️ Season {s_num} बटन नहीं मिला, स्किप।")
                        season_obj["completed"] = True
                        save_db_atomic(db)
                        break

                    page.wait_for_timeout(3500)
                    handle_access_gateway(page)
                    remove_overlays(page)

                    raw_eps = parse_raw_episodes_from_current_page(page)
                    if not raw_eps:
                        print(f"   ⚠️ Season {s_num} में कोई एपिसोड नहीं मिला, स्किप।")
                        season_obj["completed"] = True
                        save_db_atomic(db)
                        break

                    offset = get_offset_for_season(anime, s_num)
                    global_nums = compute_global_nums(raw_eps, offset)
                    done = get_done_ep_nums_for_season(anime, s_num)

                    print(f"   🔢 कुल {len(raw_eps)} एपिसोड | offset={offset} | पहले से done: {len(done)}")

                    restart_needed = False
                    for raw_ep, global_num in zip(raw_eps, global_nums):
                        if global_num in done:
                            continue

                        print(f"      🎬 [{s_num}x{global_num}] -> {raw_ep['url']}")
                        best_server = ""
                        try:
                            page.goto(raw_ep["url"], wait_until="domcontentloaded")
                            page.wait_for_timeout(1800)
                            handle_access_gateway(page)
                            remove_overlays(page)
                            best_server = extract_best_single_server(page.content())
                            if best_server:
                                print(f"         ✅ Server: {best_server[:70]}")
                            else:
                                print("         ⚠️ कोई सर्वर नहीं मिला")
                        except Exception as e:
                            print(f"         ❌ एपिसोड एरर: {e}")

                        save_episode_to_db(anime, s_num, global_num, raw_ep, best_server)
                        db["anime_list"] = anime_list
                        save_db_atomic(db)
                        done.add(global_num)

                        episode_counter += 1
                        if episode_counter % RESTART_AFTER_EPISODES == 0:
                            print(f"\n   🔄 {RESTART_AFTER_EPISODES} एपिसोड हो गए — ब्राउज़र restart कर रहे हैं (मेमोरी साफ)...")
                            try:
                                browser.close()
                            except Exception:
                                pass
                            browser, context, page = open_browser(p)
                            restart_needed = True
                            break

                    if restart_needed:
                        continue  # while के ऊपर जाकर सीरीज़ पेज दोबारा खोलेंगे

                    # इस सीज़न के सारे एपिसोड हो गए
                    season_obj["completed"] = True
                    save_db_atomic(db)
                    print(f"   ✅ Season {s_num} complete!")
                    break

            try:
                browser.close()
            except Exception:
                pass

            print("\n🎉 स्क्रैपिंग पूरी हो गई!")
            total_eps = sum(len(s.get("episodes", [])) for s in anime.get("seasons", []))
            print(f"📊 कुल सीज़न: {len(anime.get('seasons', []))} | कुल एपिसोड: {total_eps}")

    except KeyboardInterrupt:
        print("\n🛑 स्क्रैपिंग रोक दी गई! अब तक का डेटा DB में सेव है।")
    except Exception as e:
        print(f"❌ एरर आया भाई: {e}")

if __name__ == "__main__":
    run_naruto_scraper()