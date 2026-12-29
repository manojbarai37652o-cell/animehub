import os
import json
import re
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

DB_FILE = "database/storage.json"
SERIES_URL = "https://toonstream.us/series/naruto-shippuden-hindi-dub"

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

def handle_access_gateway(page):
    try:
        page.wait_for_timeout(1500)
        if page.query_selector("#continueGo"):
            page.evaluate("document.getElementById('continueGo').click()")
            page.wait_for_timeout(4000)
    except Exception:
        pass

def pick_real_poster(html):
    soup = BeautifulSoup(html, "html.parser")
    # 1. WordPress featured image
    img = soup.find("img", class_="wp-post-image")
    if img and img.get("src"):
        return img["src"].strip()

    # 2. Poster inside main series box / thumb / article
    candidates = []
    for area_selector in [
        lambda: soup.find("div", class_="thumb"),
        lambda: soup.find("div", class_="poster"),
        lambda: soup.find("article"),
        lambda: soup.find("div", class_="entry-content"),
    ]:
        area = area_selector()
        if area:
            for i in area.find_all("img"):
                src = i.get("data-src") or i.get("src") or ""
                if src and not any(bad in src.lower() for bad in ["logo", "toonstream", "banner", "ads", "icon", "avatar"]):
                    candidates.append(src.strip())

    # 3. Any img whose alt/src mentions naruto or tmdb/uploads
    for i in soup.find_all("img"):
        src = i.get("data-src") or i.get("src") or ""
        alt = (i.get("alt") or "").lower()
        low = src.lower()
        if not src:
            continue
        if any(bad in low for bad in ["logo", "toonstream", "banner", "ads", "icon"]):
            continue
        if "naruto" in alt or "naruto" in low or "image.tmdb.org" in low or "wp-content/uploads" in low:
            candidates.append(src.strip())

    # 4. og:image (only if not toonstream brand)
    og = soup.find("meta", property="og:image")
    if og and og.get("content"):
        c = og["content"].strip()
        if "toonstream" not in c.lower() and "logo" not in c.lower():
            candidates.append(c)

    if candidates:
        return candidates[0]
    return ""

def main():
    db = load_db()
    anime_list = db.get("anime_list", [])

    target_idx = None
    for i, a in enumerate(anime_list):
        title = str(a.get("title", "")).lower()
        url = str(a.get("url", "")).lower()
        if "naruto shippuden" in title or "naruto-shippuden" in url:
            target_idx = i
            break

    if target_idx is None:
        print("❌ DB में Naruto Shippuden नहीं मिला!")
        return

    anime = anime_list[target_idx]
    print(f"✅ मिला: {anime.get('title')}")
    print(f"🔍 पुराना image: {anime.get('image')}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, args=["--disable-ipv6", "--no-sandbox"])
        page = browser.new_page()
        page.goto(SERIES_URL, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        handle_access_gateway(page)

        new_image = pick_real_poster(page.content())
        browser.close()

    if not new_image:
        print("❌ असली पोस्टर नहीं मिला!")
        return

    print(f"✅ नया image मिला: {new_image}")
    anime["image"] = new_image
    anime_list[target_idx] = anime
    db["anime_list"] = anime_list
    save_db_atomic(db)
    print("💾 DB में नारुतो का असली पोस्टर सेव हो गया!")

if __name__ == "__main__":
    main()