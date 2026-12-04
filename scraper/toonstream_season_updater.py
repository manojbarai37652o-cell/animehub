import sys
import os
import time
import json
import re
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

# 🛠️ पाथ फिक्स
current_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.dirname(current_dir)
sys.path.append(project_root)

DB_FILE = os.path.join(project_root, 'database', 'storage.json')
BASE_URL = "https://toonstream.us"

# 🚫 BLACKLIST: खराब सर्वर्स
BAD_SERVERS = ["ravok.buzz", "rubystm.com", "filesforever.link"]

def load_db():
    if os.path.exists(DB_FILE):
        with open(DB_FILE, 'r', encoding='utf-8') as f: 
            return json.load(f)
    return {"anime_list": []}

def save_db(data):
    with open(DB_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=4, ensure_ascii=False)

def handle_access_gateway(page):
    try:
        page.wait_for_timeout(1500)
        if page.query_selector('#continueGo'):
            print("            [Gateway] Bypassing access gateway...")
            page.evaluate("document.getElementById('continueGo').click()")
            page.wait_for_timeout(4000)
    except Exception:
        pass

def extract_language(soup):
    page_text = soup.get_text(separator=' ').lower()
    if "hindi dub" in page_text or "hindi" in page_text: return "Hindi Dub"
    elif "tamil dub" in page_text or "tamil" in page_text: return "Tamil Dub"
    elif "telugu dub" in page_text or "telugu" in page_text: return "Telugu Dub"
    elif "english dub" in page_text or "english" in page_text: return "English Dub"
    elif "multi audio" in page_text: return "Multi Audio"
    return "Unknown"

def parse_episodes_from_current_page(page):
    episodes = []
    detail_soup = BeautifulSoup(page.content(), 'html.parser')
    ep_container = detail_soup.find('ul', id='episode_by_temp')
    
    if ep_container:
        for li in ep_container.find_all('li'):
            ep_link = li.find('a', class_='lnk-blk') or li.find('a', href=True)
            if ep_link:
                ep_title = li.find('h2', class_='entry-title') or li.find('span', class_='num-epi')
                ep_title_text = ep_title.get_text(strip=True) if ep_title else "Episode"
                ep_url = BASE_URL + ep_link['href'] if not ep_link['href'].startswith('http') else ep_link['href']
                episodes.append({'title': ep_title_text, 'url': ep_url, 'video_url': '', 'servers': []})
                
    if len(episodes) == 0:
        for a_tag in detail_soup.find_all('a', href=True):
            if '/episode/' in a_tag['href']:
                ep_title = a_tag.get_text(strip=True) or a_tag['href'].split('/')[-2]
                ep_url = a_tag['href'] if a_tag['href'].startswith('http') else BASE_URL + a_tag['href']
                if not any(ep['url'] == ep_url for ep in episodes):
                    episodes.append({'title': ep_title, 'url': ep_url, 'video_url': '', 'servers': []})
    return episodes

def update_toonstream():
    print("=" * 70)
    print(" 🚀 TOONSTREAM SEASON & LANGUAGE UPDATER")
    print(" 🛑 रोकने के लिए Ctrl + C दबाओ")
    print("=" * 70)

    db_data = load_db()
    anime_list = db_data.get('anime_list', [])
    
    toon_anime_list = [a for a in anime_list if "toonstream" in a.get('url', '').lower()]
    
    if not toon_anime_list:
        print("❌ डेटाबेस में कोई ToonStream एनीमे नहीं मिला।")
        return

    total_anime = len(toon_anime_list)
    print(f"📊 कुल {total_anime} ToonStream एनीमे अपडेट के लिए चेक किए जाएंगे...\n")
    
    season_updates = 0
    language_updates = 0
    skipped_count = 0

    try:
        with sync_playwright() as p:
            # 🛠️ FIX: headless=False kar diya taaki browser window khule
            browser = p.chromium.launch(headless=False, args=["--disable-ipv6", "--no-sandbox"])
            context = browser.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
            page = context.new_page()
            page.set_default_timeout(60000)

            for index, anime in enumerate(toon_anime_list):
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

                    handle_access_gateway(page)

                    html = page.content()
                    soup = BeautifulSoup(html, 'html.parser')

                    new_language = extract_language(soup)
                    if new_language != "Unknown" and new_language != old_language:
                        print(f"   🌐 [UPDATE] भाषा बदली: {old_language} -> {new_language}")
                        anime['language'] = new_language
                        language_updates += 1
                        save_db(db_data)
                    
                    season_btns = page.query_selector_all('.season-btn')
                    new_season_found = False
                    
                    if season_btns:
                        season_nums = sorted(list(set([int(btn.get_attribute('data-season')) for btn in season_btns if btn.get_attribute('data-season')])))
                        
                        for season_num in season_nums:
                            if season_num not in old_season_nums:
                                new_season_found = True
                                print(f"   🆕 [NEW SEASON] नया सीजन मिला: Season {season_num}!")
                                
                                page.evaluate("() => { const overlay = document.getElementById('dontfoid'); if (overlay) overlay.remove(); }")

                                btn = page.query_selector(f'.season-btn[data-season="{season_num}"]')
                                if btn:
                                    btn.click()
                                    page.wait_for_timeout(3000)
                                    episodes = parse_episodes_from_current_page(page)
                                    
                                    if episodes:
                                        print(f"      📺 Season {season_num}: कुल {len(episodes)} एपिसोड्स मिले।")
                                        
                                        for ep_idx, ep in enumerate(episodes):
                                            print(f"         [{ep_idx+1}/{len(episodes)}] वीडियो लिंक चेक: {ep['title']}")
                                            try:
                                                page.goto(ep['url'], wait_until="domcontentloaded", timeout=60000)
                                                page.wait_for_timeout(2000)
                                                
                                                handle_access_gateway(page)
                                                ep_soup = BeautifulSoup(page.content(), 'html.parser')
                                                valid_srcs = []
                                                player_area = ep_soup.find('aside', id='aa-options') or ep_soup
                                                
                                                for iframe in player_area.find_all('iframe'):
                                                    src = iframe.get('data-src') or iframe.get('src')
                                                    if src and not src.startswith('javascript:'):
                                                        if src.startswith('//'): src = 'https:' + src
                                                        elif src.startswith('/'): src = BASE_URL + src
                                                        
                                                        if any(bad in src for bad in BAD_SERVERS):
                                                            continue
                                                        if src not in valid_srcs:
                                                            valid_srcs.append(src)
                                                        if len(valid_srcs) >= 2: break
                                                
                                                if valid_srcs:
                                                    ep['video_url'] = valid_srcs[0] 
                                                    ep['servers'] = [{"server": f"Server {j+1}", "url": u} for j, u in enumerate(valid_srcs)]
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
            print("=" * 70)

    except KeyboardInterrupt:
        print("\n🛑 अपडेट यूजर द्वारा रोक दिया गया!")
    finally:
        save_db(db_data)
        print("💾 डेटाबेस सेव कर दिया गया है।")
        print("⚠️ अब 'python sync_turso.py' रन करना मत भूलना!")

if __name__ == '__main__':
    update_toonstream()