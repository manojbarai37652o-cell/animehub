import sys
import os
import time
import json
import re
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

# 🛠️ पाथ फिक्स (क्योंकि यह फाइल scraper फोल्डर के अंदर है)
current_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.dirname(current_dir)
sys.path.append(project_root)

try:
    from scraper.parser import (parse_post_id, parse_season_episodes, parse_video_servers, extract_language_from_detail)
except ImportError:
    print("❌ Error: scraper/parser.py नहीं मिली।")
    sys.exit(1)

DB_FILE = os.path.join(project_root, 'database', 'storage.json')

def load_db():
    if os.path.exists(DB_FILE):
        with open(DB_FILE, 'r', encoding='utf-8') as f: 
            return json.load(f)
    return {"anime_list": []}

def save_db(data):
    with open(DB_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=4, ensure_ascii=False)

def update_animesalt():
    print("=" * 70)
    print(" 🚀 ANIMESALT SEASON & LANGUAGE UPDATER")
    print(" 🛑 रोकने के लिए Ctrl + C दबाओ")
    print("=" * 70)

    db_data = load_db()
    anime_list = db_data.get('anime_list', [])
    
    # सिर्फ AnimeSalt वाले एनीमे को फिल्टर करो
    salt_anime_list = [a for a in anime_list if "animesalt" in a.get('url', '').lower()]
    
    if not salt_anime_list:
        print("❌ डेटाबेस में कोई AnimeSalt एनीमे नहीं मिला।")
        return

    total_anime = len(salt_anime_list)
    print(f"📊 कुल {total_anime} AnimeSalt एनीमे अपडेट के लिए चेक किए जाएंगे...\n")
    
    season_updates = 0
    language_updates = 0
    skipped_count = 0

    try:
        with sync_playwright() as p:
            # 🛠️ headless=False ताकि तुम्हें ब्राउज़र दिखे
            browser = p.chromium.launch(headless=False, args=["--disable-ipv6", "--no-sandbox"])
            context = browser.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
            page = context.new_page()
            page.set_default_timeout(60000)

            for index, anime in enumerate(salt_anime_list):
                title = anime.get('title', 'Unknown')
                url = anime.get('url', '')
                old_language = anime.get('language', 'Unknown')
                old_seasons = anime.get('seasons', [])
                old_season_nums = [s.get('season_number') for s in old_seasons]
                
                print(f"--------------------------------------------------")
                print(f"[{index + 1}/{total_anime}] 🔍 चेकिंग: {title}")
                print(f"   ↳ वर्तमान भाषा: {old_language} | कुल सीजन: {len(old_seasons)}")
                
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(3000)
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    page.wait_for_timeout(2000)

                    html = page.content()

                    # 🛠️ 1. भाषा चेक करो
                    new_language = extract_language_from_detail(html)
                    if new_language != "Unknown" and new_language != old_language:
                        print(f"   🌐 [UPDATE] भाषा बदली: {old_language} -> {new_language}")
                        anime['language'] = new_language
                        language_updates += 1
                        save_db(db_data)
                    
                    # 🛠️ 2. सीजन चेक करो
                    season_btns = page.query_selector_all('.season-btn')
                    new_season_found = False
                    
                    if season_btns:
                        season_nums = sorted(list(set([int(btn.get_attribute('data-season')) for btn in season_btns if btn.get_attribute('data-season')])))
                        
                        for season_num in season_nums:
                            if season_num not in old_season_nums:
                                new_season_found = True
                                print(f"   🆕 [NEW SEASON] नया सीजन मिला: Season {season_num}!")
                                
                                btn = page.query_selector(f'.season-btn[data-season="{season_num}"]')
                                if btn:
                                    btn.click()
                                    page.wait_for_timeout(3000)
                                    season_html = page.content()
                                    episodes = parse_season_episodes(season_html, url)
                                    
                                    if episodes:
                                        print(f"      📺 Season {season_num}: कुल {len(episodes)} एपिसोड्स मिले।")
                                        
                                        for ep_idx, ep in enumerate(episodes):
                                            print(f"         [{ep_idx+1}/{len(episodes)}] वीडियो लिंक चेक: {ep['title']}")
                                            try:
                                                page.goto(ep['url'], wait_until="domcontentloaded", timeout=60000)
                                                page.wait_for_timeout(2000)
                                                
                                                try:
                                                    server2_btn = page.query_selector("div[onclick='changeServer(1)']")
                                                    if server2_btn:
                                                        server2_btn.click(force=True)
                                                        page.wait_for_timeout(3000)
                                                except: pass
                                                
                                                video_url = ""
                                                iframe = page.query_selector("iframe[src*='ravok.buzz']")
                                                if iframe:
                                                    video_url = iframe.get_attribute('src')
                                                else:
                                                    match = re.search(r'(https?://ravok\.buzz/video/[a-zA-Z0-9]+)', page.content())
                                                    if match: video_url = match.group(1)
                                                    
                                                if video_url:
                                                    ep['servers'] = [{"name": "Server 1", "url": video_url}, {"name": "Server 2", "url": video_url}]
                                                    ep['video_url'] = video_url
                                                else:
                                                    ep['servers'] = parse_video_servers(page.content(), ep['url'])
                                                    ep['video_url'] = ep['servers'][0]['url'] if ep['servers'] else ""
                                            except Exception as e:
                                                print(f"            ❌ एपिसोड एरर: {e}")
                                                ep['video_url'] = ""
                                                
                                        anime['seasons'].append({
                                            "season_number": season_num,
                                            "episodes": episodes
                                        })
                                        season_updates += 1
                                        save_db(db_data)
                    if not new_season_found:
                        skipped_count += 1
                        
                except Exception as e:
                    print(f"   ❌ एरर आया: {e}")
                    
                time.sleep(2) 

            browser.close()
            
            print("\n" + "=" * 70)
            print("🎉 अपडेट प्रोसेस पूरा हुआ!")
            print(f"   • कुल नए सीजन जुड़े: {season_updates}")
            print(f"   • कुल भाषा अपडेट हुई: {language_updates}")
            print(f"   • कुल एनीमे स्किप हुए (कोई अपडेट नहीं): {skipped_count}")
            print("=" * 70)

    except KeyboardInterrupt:
        print("\n🛑 अपडेट यूजर द्वारा रोक दिया गया!")
    finally:
        save_db(db_data)
        print("💾 डेटाबेस सेव कर दिया गया है।")
        print("⚠️ अब 'python sync_turso.py' रन करना मत भूलना!")

if __name__ == '__main__':
    update_animesalt()