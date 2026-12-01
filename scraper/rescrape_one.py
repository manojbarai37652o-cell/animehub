import os
import sys
import json
import re
import gc
import subprocess
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

try:
    import libsql_client
except ImportError:
    libsql_client = None

ROOT_DIR = os.getcwd()

# .env file se Turso keys load karo
env_path = os.path.join(ROOT_DIR, ".env")
if os.path.exists(env_path):
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

# 🎯 Jis anime ya movie ko rescrape karna hai uska ToonStream link:
DEFAULT_TARGET_URL = "https://toonstream.us/movies/solo-leveling-reawakening"

BASE_URL = "https://toonstream.us"
LIVE_DB_FILE = os.path.join(ROOT_DIR, "database", "storage.json")
BACKUP_DB_FILE = os.path.join(ROOT_DIR, "toonstream_data.json")

# Sirf truly broken/redirect domains block rakho (rubystm aur filesforever allow hain)
BAD_SERVERS = [
    "ravok.buzz"
]


def clean_title(title):
    if not title:
        return ""
    return re.sub(r'[^a-z0-9]', '', title.lower()).strip()


def extract_language(soup):
    page_text = soup.get_text(separator=' ').lower()
    if "hindi dub" in page_text or "hindi" in page_text:
        return "Hindi Dub"
    elif "tamil dub" in page_text or "tamil" in page_text:
        return "Tamil Dub"
    elif "telugu dub" in page_text or "telugu" in page_text:
        return "Telugu Dub"
    elif "english dub" in page_text or "english" in page_text:
        return "English Dub"
    elif "multi audio" in page_text:
        return "Multi Audio"
    return "Unknown"


def extract_description(soup):
    desc_tag = (
        soup.find('div', class_='description')
        or soup.find('div', class_='entry-content')
        or soup.find('div', class_='wp-content')
    )
    if desc_tag:
        return desc_tag.get_text(strip=True)
    meta_desc = soup.find('meta', attrs={'name': 'description'})
    if meta_desc:
        return meta_desc.get('content')
    return "No description available."


def handle_access_gateway(page):
    try:
        page.wait_for_timeout(1500)
        if page.query_selector('#continueGo'):
            print("   🔓 Access Gateway mila! 'Continue' par click kar rahe hain...")
            page.evaluate("document.getElementById('continueGo').click()")
            page.wait_for_timeout(4500)
            print("   ✅ Gateway bypass ho gaya!")
    except Exception as e:
        print(f"   ⚠️ Gateway bypass error: {e}")


def extract_clean_servers(soup):
    valid_srcs = []
    player_area = soup.find('aside', id='aa-options') or soup
    for iframe in player_area.find_all('iframe'):
        src = iframe.get('data-src') or iframe.get('src')
        if src and not src.startswith('javascript:'):
            if src.startswith('//'):
                src = 'https:' + src
            elif src.startswith('/'):
                src = BASE_URL + src

            if any(bad in src for bad in BAD_SERVERS):
                print(f"      ❌ Bad server skip: {src[:45]}...")
                continue

            if src not in valid_srcs:
                valid_srcs.append(src)
            if len(valid_srcs) >= 3:
                break

    return [{"server": f"Server {i+1}", "url": u} for i, u in enumerate(valid_srcs)]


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


def scrape_single_url(target_url):
    target_url = target_url.strip().rstrip('/')
    print(f"\n🎯 Target link: {target_url}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, args=["--disable-ipv6", "--no-sandbox"])
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
        )
        page = context.new_page()
        page.set_default_timeout(60000)

        page.goto(target_url, wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        handle_access_gateway(page)
        page.wait_for_timeout(2500)

        soup = BeautifulSoup(page.content(), 'html.parser')

        title_tag = soup.find('h1', class_='entry-title') or soup.find('h1')
        title = title_tag.get_text(strip=True) if title_tag else target_url.split('/')[-1].replace('-', ' ').title()
        language = extract_language(soup)
        description = extract_description(soup)

        img_tag = soup.find('div', class_='post-thumbnail')
        img_el = img_tag.find('img') if img_tag else soup.find('meta', property='og:image')
        image = ""
        if img_el:
            image = img_el.get('src') or img_el.get('content') or ""
            if image.startswith('//'):
                image = 'https:' + image
            elif image.startswith('/'):
                image = BASE_URL + image

        # 🎬 Movie case
        if '/movies/' in target_url or '/movie/' in target_url:
            print(f"🎬 Movie scrape ho rahi hai: {title}")
            servers = extract_clean_servers(soup)
            if not servers:
                browser.close()
                print("❌ Koi video server nahi mila!")
                return None

            for s in servers:
                print(f"   ✅ {s['server']}: {s['url']}")

            movie_episode = {
                'title': 'Full Movie',
                'url': target_url,
                'video_url': servers[0]['url'],
                'servers': servers
            }

            browser.close()
            return {
                'title': title,
                'url': target_url,
                'image': image,
                'id': str(abs(hash(target_url))),
                'language': language,
                'description': description,
                'seasons': [{"season_number": 1, "episodes": [movie_episode]}],
                'episodes': [movie_episode]
            }

        # 📺 Series case
        print(f"📺 Series scrape ho rahi hai: {title}")
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(2000)

        seasons_dict = {}
        season_btns = page.query_selector_all('.season-btn')
        if season_btns:
            season_nums = []
            for btn in season_btns:
                try:
                    sn = int(btn.get_attribute('data-season'))
                    if sn not in season_nums:
                        season_nums.append(sn)
                except:
                    pass

            for sn in season_nums:
                page.evaluate("""() => {
                    const overlay = document.getElementById('dontfoid');
                    if (overlay) overlay.remove();
                }""")
                btn_to_click = page.query_selector(f'.season-btn[data-season="{sn}"]')
                if btn_to_click:
                    btn_to_click.click()
                    page.wait_for_timeout(2500)
                season_eps = parse_episodes_from_current_page(page)
                if season_eps:
                    seasons_dict[sn] = season_eps
        else:
            season_eps = parse_episodes_from_current_page(page)
            if season_eps:
                seasons_dict[1] = season_eps

        final_seasons = []
        all_episodes_flat = []

        for s_num in sorted(seasons_dict.keys()):
            eps = seasons_dict[s_num]
            for ep in eps:
                print(f"   🎬 Episode: {ep['title']}")
                page.goto(ep['url'], wait_until="domcontentloaded")
                page.wait_for_timeout(2000)
                handle_access_gateway(page)
                page.wait_for_timeout(2000)

                ep_soup = BeautifulSoup(page.content(), 'html.parser')
                servers = extract_clean_servers(ep_soup)
                if servers:
                    ep['video_url'] = servers[0]['url']
                    ep['servers'] = servers
                    print(f"      ✅ {len(servers)} server mile")
            final_seasons.append({"season_number": s_num, "episodes": eps})
            all_episodes_flat.extend(eps)

        browser.close()
        return {
            'title': title,
            'url': target_url,
            'image': image,
            'id': str(abs(hash(target_url))),
            'language': language,
            'description': description,
            'seasons': final_seasons,
            'episodes': all_episodes_flat
        }


def save_to_turso(json_string):
    turso_url = os.environ.get("TURSO_DATABASE_URL")
    turso_token = os.environ.get("TURSO_AUTH_TOKEN")

    if turso_url and turso_token and libsql_client is not None:
        if turso_url.startswith("libsql://"):
            turso_url = turso_url.replace("libsql://", "https://", 1)
        try:
            client = libsql_client.create_client_sync(url=turso_url, auth_token=turso_token)
            client.execute("CREATE TABLE IF NOT EXISTS animenest_db (id INTEGER PRIMARY KEY, json_data TEXT)")
            client.execute("INSERT OR REPLACE INTO animenest_db (id, json_data) VALUES (1, ?)", [json_string])
            print("✅ Turso Cloud database directly update ho gaya!")
            return
        except Exception as e:
            print(f"⚠️ Direct Turso error: {e}")

    # Fallback: agar local PC par sync_turso.py maujood hai toh usse chala do
    sync_script = os.path.join(ROOT_DIR, "sync_turso.py")
    if os.path.exists(sync_script):
        print("🔄 sync_turso.py chala kar Turso update kar rahe hain...")
        subprocess.run([sys.executable, sync_script], check=False)
    else:
        print("⚠️ Turso sync ke liye 'python sync_turso.py' chala dena.")


def update_databases(scraped_item):
    if not os.path.exists(LIVE_DB_FILE):
        print("❌ database/storage.json nahi mili!")
        return

    with open(LIVE_DB_FILE, 'r', encoding='utf-8') as f:
        live_data = json.load(f)

    anime_list = live_data.get('anime_list', [])
    target_url_clean = scraped_item['url'].rstrip('/').lower()
    target_title_clean = clean_title(scraped_item['title'])

    updated = False
    for existing in anime_list:
        ex_url = existing.get('url', '').rstrip('/').lower()
        ex_title = clean_title(existing.get('title', ''))

        if ex_url == target_url_clean or (target_title_clean and ex_title == target_title_clean):
            existing['seasons'] = scraped_item['seasons']
            existing['episodes'] = scraped_item['episodes']
            if scraped_item['language'] != "Unknown":
                existing['language'] = scraped_item['language']
            if not existing.get('image') and scraped_item.get('image'):
                existing['image'] = scraped_item['image']
            updated = True
            print(f"\n🔄 Database mein maujooda anime update ho gaya: {existing['title']} (ID: {existing['id']})")
            break

    if not updated:
        anime_list.insert(0, scraped_item)
        print(f"\n🆕 Naya anime database mein joda gaya: {scraped_item['title']}")

    final_data = {"anime_list": anime_list}
    with open(LIVE_DB_FILE, 'w', encoding='utf-8') as f:
        json.dump(final_data, f, indent=4, ensure_ascii=False)
    print("💾 database/storage.json save ho gayi!")

    # Turso Cloud mein save karo
    save_to_turso(json.dumps(final_data, ensure_ascii=False))

    # Backup toonstream_data.json ko bhi update rakho
    if os.path.exists(BACKUP_DB_FILE):
        try:
            with open(BACKUP_DB_FILE, 'r', encoding='utf-8') as f:
                backup_data = json.load(f)
            b_list = backup_data.get('anime_list', [])
            for b_item in b_list:
                if b_item.get('url', '').rstrip('/').lower() == target_url_clean or clean_title(b_item.get('title', '')) == target_title_clean:
                    b_item['seasons'] = scraped_item['seasons']
                    b_item['episodes'] = scraped_item['episodes']
                    break
            with open(BACKUP_DB_FILE, 'w', encoding='utf-8') as f:
                json.dump({"anime_list": b_list}, f, indent=4, ensure_ascii=False)
        except Exception as e:
            print(f"⚠️ Backup file update note: {e}")


if __name__ == '__main__':
    print("=" * 60)
    print("🎯 SINGLE ANIME / MOVIE RE-SCRAPER (STANDALONE)")
    print("=" * 60)

    user_url = input(f"ToonStream link dalo (ya seedha Enter dabao [{DEFAULT_TARGET_URL}]): ").strip()
    if not user_url:
        user_url = DEFAULT_TARGET_URL

    item = scrape_single_url(user_url)
    if item:
        update_databases(item)
        gc.collect()
        print("\n🎉 Poora kaam safal!")
    else:
        print("\n❌ Scraping poori nahi ho payi.")