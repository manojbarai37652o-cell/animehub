from flask import Flask, render_template, abort, request, redirect, jsonify, send_from_directory, Response
import random
import os
import re
import json
import time
import requests
import math
import urllib.parse
from datetime import datetime
import threading
from config import Config
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
import libsql_client

try:
    from curl_cffi import requests as cffi_requests
except ImportError:
    cffi_requests = None

from .services.db_manager import (get_all_anime, get_anime_by_id, search_anime,
                                   get_random_anime, get_featured_anime,
                                   get_anime_by_genre, get_single_random_anime,
                                   get_top_anime, get_hero_anime_list,
                                   get_cached_stream, save_cached_stream)

TURSO_URL = os.environ.get('TURSO_DATABASE_URL')
TURSO_TOKEN = os.environ.get('TURSO_AUTH_TOKEN')

if TURSO_URL and TURSO_URL.startswith("libsql://"):
    TURSO_URL = TURSO_URL.replace("libsql://", "https://", 1)

COMMENTS_FILE = os.path.join(os.getcwd(), 'database', 'comments.json')
_CACHED_SITEMAP = None

_STREAM_LOCKS = {}
_STREAM_LOCKS_GUARD = threading.Lock()

# ==========================================
# 🚨 BLACKLIST: यहाँ तू बैन करने वाले एनीमे जोड़ सकता है
# ==========================================
BLACKLISTED_ANIME = [
    {"title": "classroom of the elite", "source": "animesalt"}
]

def filter_blacklisted(items):
    """यह फंक्शन ब्लैकलिस्ट वाले एनीमे को रिजल्ट से हटा देगा"""
    if not items:
        return []
    
    filtered_items = []
    for item in items:
        title = str(item.get('title', '')).lower()
        source = str(item.get('source', '')).lower()
        anime_id = str(item.get('id', '')).lower()
        url = str(item.get('url', '')).lower() # 🚨 यहाँ हमने URL चेक करना जोड़ दिया है
        
        is_banned = False
        for ban in BLACKLISTED_ANIME:
            # अगर टाइटल मैच हो गया और (source, id, या url) में से किसी में animesalt है
            if ban["title"] in title and (ban["source"] in source or ban["source"] in anime_id or ban["source"] in url):
                is_banned = True
                break
                
        if not is_banned:
            filtered_items.append(item)
            
    return filtered_items

# ==========================================

def get_video_lock(video_id):
    with _STREAM_LOCKS_GUARD:
        if video_id not in _STREAM_LOCKS:
            _STREAM_LOCKS[video_id] = threading.Lock()
        return _STREAM_LOCKS[video_id]


def get_turso_client():
    if not TURSO_URL or not TURSO_TOKEN:
        return None
    try:
        return libsql_client.create_client_sync(url=TURSO_URL, auth_token=TURSO_TOKEN)
    except Exception as e:
        print(f"Turso Client Error: {e}")
        return None

def init_chat_db():
    client = get_turso_client()
    if client:
        try:
            client.execute("""
                CREATE TABLE IF NOT EXISTS community_chat (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT,
                    text TEXT,
                    timestamp TEXT,
                    avatar_color TEXT
                )
            """)
        except Exception as e:
            print(f"Chat DB Init Error: {e}")
        finally:
            client.close()


def contains_link(text):
    pattern = r'(https?://|www\.|\.com|\.in|\.net|\.org|t\.me|wa\.me)'
    return bool(re.search(pattern, text, re.IGNORECASE))

def get_comments_data(anime_id):
    anime_id_str = str(anime_id)
    client = get_turso_client()
    if client:
        try:
            client.execute("CREATE TABLE IF NOT EXISTS comments (anime_id TEXT PRIMARY KEY, data TEXT)")
            res = client.execute("SELECT data FROM comments WHERE anime_id = ?", [anime_id_str])
            if res.rows and len(res.rows) > 0:
                return json.loads(res.rows[0][0])
        except Exception as e:
            print(f"Turso Comments Fetch Error: {e}")
        finally:
            client.close()

    if not os.path.exists(COMMENTS_FILE):
        return []
    try:
        with open(COMMENTS_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
            return data.get(anime_id_str, [])
    except Exception:
        return []


def save_comment_data(anime_id, new_comment):
    anime_id_str = str(anime_id)
    comments = get_comments_data(anime_id)
    if 'anime_id' in new_comment:
        del new_comment['anime_id']
    comments.insert(0, new_comment)
    comments = comments[:500]

    client = get_turso_client()
    turso_success = False
    if client:
        try:
            client.execute("CREATE TABLE IF NOT EXISTS comments (anime_id TEXT PRIMARY KEY, data TEXT)")
            client.execute("INSERT OR REPLACE INTO comments (anime_id, data) VALUES (?, ?)", [anime_id_str, json.dumps(comments, ensure_ascii=False)])
            turso_success = True
        except Exception as e:
            print(f"Turso Comments Save Error: {e}")
        finally:
            client.close()

    data = {}
    if os.path.exists(COMMENTS_FILE):
        try:
            with open(COMMENTS_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            pass
    data[anime_id_str] = comments
    try:
        os.makedirs(os.path.dirname(COMMENTS_FILE), exist_ok=True)
        with open(COMMENTS_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
    except Exception:
        pass

    return True if (turso_success or data) else False


def generate_smart_rating(title):
    if not title:
        return "8.0"
    total = sum(ord(c) for c in title)
    rating = 7.5 + (total % 24) / 10.0
    return f"{rating:.1f}"


def send_telegram_bg(bot_token, admin_chat_id, text):
    try:
        tg_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        requests.post(
            tg_url,
            json={'chat_id': admin_chat_id, 'text': text, 'parse_mode': 'HTML', 'disable_web_page_preview': True},
            timeout=10
        )
    except Exception as e:
        print(f"Background Telegram Error: {e}")


def extract_ravok_stream(embed_url):
    if not cffi_requests:
        raise RuntimeError("curl_cffi library install nahi hai (requirements.txt check karein)")

    parsed_u = urllib.parse.urlparse(embed_url)
    base_origin = f"{parsed_u.scheme}://{parsed_u.netloc}"
    video_id = parsed_u.path.rstrip('/').split('/')[-1]

    if not video_id:
        raise ValueError("Invalid video ID")

    cached = get_cached_stream(video_id)
    if cached:
        return cached

    lock = get_video_lock(video_id)
    with lock:
        cached = get_cached_stream(video_id)
        if cached:
            return cached

        session = cffi_requests.Session(impersonate="chrome")
        doc_headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en-GB;q=0.9,en-US;q=0.8,en;q=0.7,hi;q=0.6,bn;q=0.5",
            "Referer": "https://animesalt.cc/",
        }
        res1 = session.get(embed_url, headers=doc_headers, timeout=15)
        if res1.status_code != 200:
            raise RuntimeError(f"Embed page blocked ({res1.status_code})")

        xhr_headers = {
            "Referer": embed_url,
            "Origin": base_origin,
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        }
        api_endpoints = [
            f"{base_origin}/player/index.php?data={video_id}&do=getVideo",
            f"{base_origin}/index.php?data={video_id}&do=getVideo",
        ]
        payload = {"hash": video_id, "r": "https://animesalt.cc/"}

        m3u8_url = None
        for api_url in api_endpoints:
            res2 = session.post(api_url, headers=xhr_headers, data=payload, timeout=15)
            if res2.status_code == 200:
                try:
                    data = res2.json()
                    m3u8_url = data.get("videoSource") or data.get("securedLink") or data.get("file")
                except Exception:
                    pass
                if not m3u8_url:
                    match = re.search(r'https?://[^\s"\']+\.m3u8[^\s"\']*', res2.text.replace("\\/", "/"))
                    if match:
                        m3u8_url = match.group(0)
                if m3u8_url:
                    break

        if not m3u8_url:
            raise RuntimeError("Stream source (.m3u8) nahi mila")

        timestamps = {}
        try:
            ts_url = f"{base_origin}/player/timestamp-overrides/{video_id}.json?_={int(time.time() * 1000)}"
            ts_res = session.get(ts_url, headers=xhr_headers, timeout=5)
            if ts_res.status_code == 200:
                timestamps = ts_res.json() or {}
        except Exception:
            pass

        cookies = session.cookies.get_dict()
        cookie_str = "; ".join([f"{k}={v}" for k, v in cookies.items()])

        save_cached_stream(video_id, m3u8_url, cookie_str, timestamps=timestamps, ttl_seconds=5400)
        return {
            "m3u8_url": m3u8_url,
            "cookie_str": cookie_str,
            "timestamps": timestamps,
        }


def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)
    app.secret_key = app.config['SECRET_KEY']

    init_chat_db()

    limiter = Limiter(
        get_remote_address,
        app=app,
        default_limits=[app.config.get("RATELIMIT_DEFAULT", "200 per minute")],
        storage_uri=app.config.get("RATELIMIT_STORAGE_URI", "memory://")
    )

    @app.after_request
    def add_security_headers(response):
        response.headers['X-XSS-Protection'] = '1; mode=block'
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        return response

    @app.route('/robots.txt')
    def robots_txt():
        lines = [
            "User-agent: *", "Allow: /", "Disallow: /api/", "Disallow: /watchlist", "Disallow: /history",
            "Sitemap: https://animenest.co.in/sitemap.xml"
        ]
        return Response("\n".join(lines), mimetype="text/plain")

    @app.route('/sitemap.xml', methods=['GET'])
    def sitemap():
        global _CACHED_SITEMAP
        if _CACHED_SITEMAP is None:
            try:
                all_anime = get_all_anime()
                base_url = 'https://animenest.co.in'
                xml = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                static_pages = ['/', '/trending', '/movies', '/cartoons', '/top-rated', '/popular', '/categories', '/about', '/contact', '/privacy', '/dmca']

                for page in static_pages:
                    xml += f'  <url>\n    <loc>{base_url}{page}</loc>\n    <changefreq>daily</changefreq>\n    <priority>1.0</priority>\n  </url>\n'

                for anime in all_anime:
                    anime_id = anime.get('id')
                    if not anime_id:
                        continue
                    safe_id = urllib.parse.quote(str(anime_id))
                    xml += f'  <url>\n    <loc>{base_url}/watch/{safe_id}</loc>\n    <changefreq>weekly</changefreq>\n    <priority>0.8</priority>\n  </url>\n'
                xml += '</urlset>'
                _CACHED_SITEMAP = xml
            except Exception:
                return Response("Error generating sitemap", status=500)
        return Response(_CACHED_SITEMAP, mimetype='application/xml')

    @app.route('/api/stream', methods=['POST'])
    @limiter.limit("60 per minute")
    def api_stream():
        data = request.get_json(silent=True) or {}
        urls = data.get('urls', [])
        if isinstance(urls, str):
            urls = [urls]

        target_embed = None
        for u in urls:
            if u and ('ravok.buzz' in u or '/video/' in u):
                target_embed = u.strip()
                break

        if not target_embed:
            return jsonify({
                'ok': False,
                'error': 'इस एपिसोड के लिए Server 3 उपलब्ध नहीं है। कृपया Server 1 या 2 चुनें।'
            }), 404

        try:
            stream_info = extract_ravok_stream(target_embed)
            return jsonify({
                'ok': True,
                'm3u8_url': stream_info['m3u8_url'],
                'cookie_str': stream_info['cookie_str'],
                'timestamps': stream_info.get('timestamps', {})
            })
        except Exception as e:
            print(f"❌ Server 3 Extract Error: {e}")
            return jsonify({
                'ok': False,
                'error': f'Server 3 त्रुटि: {str(e)}'
            }), 500

    @app.route('/api/chat/messages', methods=['GET'])
    def get_chat_messages():
        client = get_turso_client()
        messages = []
        if client:
            try:
                res = client.execute("SELECT username, text, timestamp, avatar_color FROM community_chat ORDER BY id ASC LIMIT 100")
                for row in res.rows:
                    messages.append({
                        'username': row[0], 'text': row[1],
                        'timestamp': row[2], 'avatar_color': row[3]
                    })
            except Exception as e:
                print(f"Chat Fetch Error: {e}")
            finally:
                client.close()
        return jsonify(messages)

    @app.route('/api/chat/send', methods=['POST'])
    @limiter.limit("1 per 3 seconds")
    def send_chat_message():
        data = request.get_json()
        text = data.get('text', '').strip()
        username = data.get('username', 'Guest').strip()[:20]

        if not text or len(text) > 200:
            return jsonify({'error': 'Message is empty or too long'}), 400

        if contains_link(text):
            return jsonify({'error': 'Links are not allowed in chat!'}), 400

        colors = ['a855f7', 'ef4444', '3b82f6', '22c55e', 'eab308', 'f97316']
        avatar_color = random.choice(colors)
        timestamp = datetime.now().strftime("%I:%M %p")

        client = get_turso_client()
        if client:
            try:
                client.execute(
                    "INSERT INTO community_chat (username, text, timestamp, avatar_color) VALUES (?, ?, ?, ?)",
                    [username, text, timestamp, avatar_color]
                )
                client.execute("""
                    DELETE FROM community_chat 
                    WHERE id NOT IN (
                        SELECT id FROM community_chat ORDER BY id DESC LIMIT 100
                    )
                """)
                return jsonify({'ok': True})
            except Exception as e:
                print(f"Chat Send Error: {e}")
                return jsonify({'error': 'Database error'}), 500
            finally:
                client.close()
        return jsonify({'error': 'Database connection failed'}), 500

    @app.route('/api/comments/<anime_id>', methods=['GET', 'POST'])
    def handle_comments(anime_id):
        if request.method == 'GET':
            return jsonify(get_comments_data(anime_id))

        elif request.method == 'POST':
            req_data = request.get_json()
            text = req_data.get('text', '').strip()
            username = req_data.get('username', 'Guest')
            avatar_color = req_data.get('avatar_color', 'a855f7')

            if not text:
                return jsonify({'error': 'Comment cannot be empty'}), 400

            new_comment = {
                'id': str(datetime.now().timestamp()),
                'username': username,
                'text': text,
                'timestamp': datetime.now().strftime("%d/%m/%Y, %I:%M %p"),
                'timestamp_raw': datetime.now().timestamp(),
                'likes': 0,
                'avatar_color': avatar_color
            }

            if save_comment_data(anime_id, new_comment):
                return jsonify(new_comment), 201
            return jsonify({'error': 'Failed to save comment'}), 500

    @app.route('/google284a1cf6abd21b7d.html')
    def google_verification():
        return send_from_directory(app.static_folder, 'google284a1cf6abd21b7d.html')

    @app.route('/llms.txt')
    def serve_llms_txt():
        return send_from_directory(os.getcwd(), 'llms.txt', mimetype='text/plain')

    @app.route('/api/live_search')
    def live_search():
        query = request.args.get('q', '').strip()
        if not query or len(query) < 2:
            return jsonify([])

        try:
            results = search_anime(query)
            # 🚨 यहाँ हमने ब्लैकलिस्ट फिल्टर लगा दिया है
            results = filter_blacklisted(results)
            
            formatted_results = []
            for a in results[:8]:
                formatted_results.append({
                    'id': a.get('id'),
                    'title': a.get('title'),
                    'image': a.get('image'),
                    'rating': a.get('rating', '8.0')
                })
            return jsonify(formatted_results)
        except Exception as e:
            print(f"Live Search Error: {e}")
            return jsonify([])

    @app.route('/api/telegram-alert', methods=['POST'])
    @limiter.limit("10 per minute")
    def telegram_alert():
        bot_token = os.environ.get('TELEGRAM_BOT_TOKEN')
        admin_chat_id = os.environ.get('ADMIN_CHAT_ID')

        if not bot_token or not admin_chat_id:
            return jsonify({'ok': False, 'error': 'Telegram config missing'}), 500

        data = request.get_json(silent=True) or {}
        alert_type = data.get('type', 'general')

        def esc(val):
            return str(val or '').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')

        if alert_type == 'broken_video':
            title = esc(data.get('title', 'Unknown'))
            season = esc(data.get('season', '1'))
            episode = esc(data.get('episode', '1'))
            page_url = esc(data.get('url', ''))
            text = (
                f"⚠️ <b>Broken Video Report</b>\n\n"
                f"🎬 <b>Anime:</b> {title}\n"
                f"📺 <b>Season:</b> {season} | <b>Episode:</b> {episode}\n"
                f"🔗 <b>Link:</b> {page_url}"
            )
        elif alert_type == 'anime_request':
            anime_name = esc(data.get('anime_name', '')).strip()
            if not anime_name or len(anime_name) < 2:
                return jsonify({'ok': False, 'error': 'Invalid anime name'}), 400
            text = (
                f"📩 <b>New Anime Request</b>\n\n"
                f"✨ <b>Requested Anime:</b> {anime_name}"
            )
        else:
            return jsonify({'ok': False, 'error': 'Invalid request type'}), 400

        threading.Thread(target=send_telegram_bg, args=(bot_token, admin_chat_id, text)).start()
        return jsonify({'ok': True})

    _cached_filtered_data = None
    _cached_inject_data = None

    def get_filtered_anime():
        nonlocal _cached_filtered_data
        if _cached_filtered_data is not None:
            return _cached_filtered_data

        all_anime = get_all_anime()
        for anime in all_anime:
            if 'rating' not in anime or anime['rating'] == '8.0' or not anime['rating']:
                anime['rating'] = generate_smart_rating(anime.get('title', ''))

        cartoon_keywords = ['ben 10', 'tom and jerry', 'tom & jerry', 'scooby', 'looney tunes', 'popeye', 'pink panther', 'mr bean', 'oggy', 'zig & sharko', 'grizzy', 'ed edd', 'ed, edd n eddy', 'johnny test', 'powerpuff', 'dexter', 'courage', 'cow and chicken', 'adventure time', 'regular show', 'gumball', 'rick and morty', 'simpsons', 'family guy', 'spongebob', 'avatar', 'teen titans', 'justice league', 'x-men', 'ninja turtles', 'transformers', 'my little pony', 'care bears', 'johnny bravo', 'fosters home', 'chowder', 'steven universe', 'gravity falls', 'phineas and ferb', 'kim possible', 'danny phantom', 'fairly oddparents', 'jimmy neutron', 'rugrats', 'hey arnold', 'catdog', 'rockos modern life', 'ren and stimpy', 'animaniacs', 'tale spin', 'duck tales', 'darkwing duck', 'chip n dale', 'aladdin', 'hercules', 'tarzan', 'lilo and stitch', 'doraemon', 'shinchan', 'shin chan', 'kiteretsu', 'perman', 'ninja hattori', 'chhota bheem', 'motu patlu', 'pokemon', 'pokémon', 'beyblade', 'bakugan', 'digimon', 'yugioh', 'cardcaptor', 'roll no 21', 'keymon', 'vir the robot boy', 'rudra', 'gaju bhai', 'barbie', 'chikame', 'kochikame', 'sgt. frog', 'sgt frog', 'kiteretsu', 'ninja hattori', 'perman', 'tensai bakabon', 'chibi maruko', 'spiderman', 'spider-man', 'batman', 'superman', 'marvel', 'avengers', 'iron man', 'hulk', 'captain america', 'thor', 'doctor strange', 'flash', 'green lantern', 'aquaman', 'wonder woman', 'toy story', 'finding nemo', 'frozen', 'shrek', 'madagascar', 'kung fu panda', 'how to train your dragon', 'princess and the frog', '1001 nights', 'hotel transylvania', 'despicable me', 'minions', 'ice age', 'cars', 'moana', 'coco', 'up', 'wall-e', 'ratatouille', 'the incredibles', 'zootopia', 'big hero 6', 'encanto', 'brave', 'tangled', 'wreck-it ralph', 'mulan', 'pocahontas', 'beauty and the beast', 'the lion king', 'the little mermaid', 'peter pan', 'pinocchio', 'bambi', 'dumbo']
        anime_blacklist = ['cuckoos', 'kamen rider', 'tokusatsu', 'anime', 'senpai']

        cartoon_regex = re.compile(r'\b(' + '|'.join(map(re.escape, cartoon_keywords)) + r')\b', re.IGNORECASE)
        blacklist_regex = re.compile(r'\b(' + '|'.join(map(re.escape, anime_blacklist)) + r')\b', re.IGNORECASE)

        cartoons_list = []
        movies_list = []
        series_list = []

        for a in all_anime:
            title = a['title']

            is_cartoon = bool(cartoon_regex.search(title))
            if is_cartoon and blacklist_regex.search(title):
                is_cartoon = False

            is_movie = False
            if a.get('episodes') and len(a['episodes']) > 0:
                first_ep_title = a['episodes'][0].get('title', '').lower()
                if 'full movie' in first_ep_title or 'movie' in first_ep_title:
                    is_movie = True

            if is_movie:
                movies_list.append(a)
            elif is_cartoon:
                cartoons_list.append(a)
            else:
                series_list.append(a)

        trending_full = sorted(series_list, key=lambda x: float(x.get('rating', 0) or 0), reverse=True)
        popular_full = sorted(series_list, key=lambda x: len(x.get('episodes', [])), reverse=True)

        _cached_filtered_data = (all_anime, trending_full, popular_full, movies_list, series_list, cartoons_list)
        return _cached_filtered_data

    @app.context_processor
    def inject_search_data():
        nonlocal _cached_inject_data
        if _cached_inject_data is not None:
            return _cached_inject_data

        try:
            all_anime = get_all_anime()
            for anime in all_anime:
                if 'rating' not in anime or anime['rating'] == '8.0' or not anime['rating']:
                    anime['rating'] = generate_smart_rating(anime.get('title', ''))

            popular = sorted(all_anime, key=lambda x: len(x.get('episodes', [])), reverse=True)[:10]
            top_rated = sorted(all_anime, key=lambda x: float(x.get('rating', 0) or 0), reverse=True)[:10]
            trending_searches = [a['title'] for a in popular[:6]]

            _cached_inject_data = dict(popular_anime_overlay=popular, top_rated_anime_overlay=top_rated, trending_searches=trending_searches)
            return _cached_inject_data
        except Exception:
            return dict(popular_anime_overlay=[], top_rated_anime_overlay=[], trending_searches=[])

    @app.route('/api/recommend')
    @limiter.limit("60 per minute")
    def api_recommend():
        genres_param = request.args.get('genres', 'Action')
        user_genres = [g.strip().lower() for g in genres_param.split(',') if g.strip()]
        all_anime = get_all_anime()

        recommended = []
        genre_keywords = {
            'action': ['slayer', 'jujutsu', 'naruto', 'piece', 'leveling', 'titan', 'fight', 'battle', 'action', 'hero', 'hunter'],
            'romance': ['love', 'romance', 'couple', 'girlfriend', 'kaguya', 'wedding', 'darling', 'horimiya'],
            'fantasy': ['reincarnated', 'isekai', 'magic', 'dungeon', 'king', 'sword', 'fantasy', 'witch', 'demon'],
            'comedy': ['comedy', 'life', 'school', 'family', 'spy', 'funny', 'slice', 'club']
        }
        for anime in all_anime:
            title_lower = anime['title'].lower()
            for g in user_genres:
                if g in genre_keywords:
                    if any(k in title_lower for k in genre_keywords[g]):
                        recommended.append(anime)
                        break
        if not recommended:
            recommended = random.sample(all_anime, min(12, len(all_anime)))
        else:
            random.shuffle(recommended)
        return jsonify(recommended[:12])

    @app.route('/home')
    def home_redirect():
        return redirect('/', code=301)

    @app.route('/')
    def home():
        all_anime, trending_full, popular_full, movies_full, series_full, cartoons_full = get_filtered_anime()
        trending = random.sample(trending_full[:50], min(len(trending_full[:50]), 12)) if trending_full else []
        popular = random.sample(popular_full[:50], min(len(popular_full[:50]), 12)) if popular_full else []
        movies = movies_full[:12]
        cartoons = cartoons_full[:12]
        hero_anime_list = get_hero_anime_list(5)
        random_series = random.sample(series_full, min(len(series_full), 10)) if series_full else []
        random_movies = random.sample(movies_full, min(len(movies_full), 10)) if movies_full else []

        return render_template('index.html', trending=trending, popular=popular, movies=movies, cartoons=cartoons,
                               hero_anime_list=hero_anime_list, random_series=random_series, random_movies=random_movies, page_title='Home')

    @app.route('/trending')
    def trending_page():
        _, trending_full, _, _, _, _ = get_filtered_anime()
        return render_template('index.html', anime_list=trending_full, page_title="Trending Anime")

    @app.route('/movies')
    def movies_page():
        _, _, _, movies_full, _, _ = get_filtered_anime()
        return render_template('index.html', anime_list=movies_full, page_title="Anime Movies")

    @app.route('/cartoons')
    def cartoons_page():
        _, _, _, _, _, cartoons_full = get_filtered_anime()
        return render_template('index.html', anime_list=cartoons_full, page_title="Cartoons")

    @app.route('/categories')
    def categories_page():
        all_anime, _, _, _, _, _ = get_filtered_anime()
        return render_template('index.html', anime_list=all_anime, page_title="All Categories")

    @app.route('/top-rated')
    def top_rated_page():
        all_anime, _, _, _, _, _ = get_filtered_anime()
        return render_template('index.html', anime_list=all_anime, page_title="Top Rated")

    @app.route('/popular')
    def popular_page():
        _, _, popular_full, _, _, _ = get_filtered_anime()
        return render_template('index.html', anime_list=popular_full, page_title="Popular Anime")

    @app.route('/az')
    def az_redirect():
        return redirect('/categories')

    @app.route('/az/<letter>')
    def az_page(letter):
        letter = letter.upper()
        page = request.args.get('page', 1, type=int)
        per_page = 30

        all_anime, _, _, _, _, _ = get_filtered_anime()

        if letter == '#':
            filtered = [a for a in all_anime if not a['title'][0].isalpha()]
        else:
            filtered = [a for a in all_anime if a['title'].upper().startswith(letter)]

        filtered.sort(key=lambda x: x['title'].lower())
        total_items = len(filtered)
        total_pages = math.ceil(total_items / per_page) if total_items > 0 else 1
        start = (page - 1) * per_page
        end = start + per_page
        paginated_anime = filtered[start:end]

        return render_template('index.html',
                               anime_list=paginated_anime,
                               page_title=f"Anime starting with '{letter}'",
                               current_page=page,
                               total_pages=total_pages,
                               current_letter=letter)

    @app.route('/search')
    def search():
        query = request.args.get('q', '')
        anime_list = search_anime(query) if query else get_all_anime()
        
        # 🚨 यहाँ हमने ब्लैकलिस्ट फिल्टर लगा दिया है
        anime_list = filter_blacklisted(anime_list)
        
        return render_template('search.html', anime_list=anime_list, search_query=query, page_title="Search Results")

    @app.route('/random')
    def random_anime():
        anime = get_single_random_anime()
        if anime:
            return redirect(f"/watch/{anime['id']}")
        return redirect('/')

    @app.route('/history')
    def history():
        return render_template('history.html', page_title='History')

    @app.route('/watchlist')
    def watchlist():
        return render_template('watchlist.html', page_title='Watchlist')

    @app.route('/about')
    def about_page():
        return render_template('about.html', page_title='About Us')

    @app.route('/contact')
    def contact_page():
        return render_template('contact.html', page_title='Contact Us')

    @app.route('/privacy')
    def privacy_page():
        return render_template('privacy.html', page_title='Privacy Policy')

    @app.route('/dmca')
    def dmca_page():
        return render_template('dmca.html', page_title='DMCA / Disclaimer')

    @app.route('/watch/<path:anime_id>')
    @app.route('/watch/<path:anime_id>/<int:season_number>')
    @app.route('/watch/<path:anime_id>/<int:season_number>/<path:ep_number>')
    def watch(anime_id, season_number=1, ep_number=None):
        decoded_anime_id = urllib.parse.unquote(anime_id)

        anime = get_anime_by_id(decoded_anime_id)
        if not anime and decoded_anime_id != anime_id:
            anime = get_anime_by_id(anime_id)

        if not anime:
            abort(404)

        if 'rating' not in anime or anime['rating'] == '8.0' or not anime['rating']:
            anime['rating'] = generate_smart_rating(anime.get('title', ''))

        is_canonical_watch_page = (request.path.rstrip('/') == f'/watch/{anime_id}')

        seasons = anime.get('seasons', [])
        if not seasons:
            episodes = anime.get('episodes', [])
            if episodes:
                seasons = [{"season_number": 1, "episodes": episodes}]

        season_number_str = str(season_number)
        current_season = next((s for s in seasons if str(s.get('season_number')) == season_number_str), None)

        if not current_season and seasons:
            current_season = seasons[0]
            season_number = current_season.get('season_number', 1)

        episodes = current_season.get('episodes', []) if current_season else []

        def _extract_ep_num_from_ep(ep_obj, fallback_idx):
            raw_ep_num = str(ep_obj.get('ep_num') or '').strip()
            if raw_ep_num.isdigit():
                return int(raw_ep_num)
            raw_title = str(ep_obj.get('title') or '').strip().lower()
            m_x = re.search(r'^\d+\s*x\s*(\d+)$', raw_title)
            if m_x:
                return int(m_x.group(1))
            m_ep = re.search(r'\bepisode\s*(\d+)\b', raw_title)
            if m_ep:
                return int(m_ep.group(1))
            if raw_title.isdigit():
                return int(raw_title)
            return fallback_idx + 1

        current_ep, current_index = None, 0
        if episodes and ep_number is not None:
            ep_number_str = str(ep_number).strip()
            for i, ep in enumerate(episodes):
                if not isinstance(ep, dict):
                    continue
                ep_num_db = str(ep.get('ep_num') or '').strip()
                ep_title = str(ep.get('title') or '').strip().lower()
                parsed_num = str(_extract_ep_num_from_ep(ep, i))

                if (
                    (ep_num_db and ep_num_db == ep_number_str)
                    or parsed_num == ep_number_str
                    or f"episode {ep_number_str}" in ep_title
                    or ep_title == ep_number_str
                ):
                    current_ep = ep
                    current_index = i
                    break

            if not current_ep:
                current_ep = episodes[0]
                current_index = 0
                ep_number = _extract_ep_num_from_ep(current_ep, 0)
        elif episodes and ep_number is None:
            ep_number = _extract_ep_num_from_ep(episodes[0], 0)

        prev_ep_num, next_ep_num = None, None
        if episodes and current_ep is not None:
            if current_index > 0:
                prev_ep_num = _extract_ep_num_from_ep(episodes[current_index - 1], current_index - 1)
            if current_index < len(episodes) - 1:
                next_ep_num = _extract_ep_num_from_ep(episodes[current_index + 1], current_index + 1)

        title_lower = anime['title'].lower()
        if any(k in title_lower for k in ['slayer', 'jujutsu', 'naruto', 'piece', 'leveling', 'titan']):
            genres_text = "Action • Adventure • Fantasy"
        elif any(k in title_lower for k in ['love', 'romance', 'couple', 'girlfriend', 'kaguya']):
            genres_text = "Romance • Comedy • Drama"
        elif any(k in title_lower for k in ['reincarnated', 'isekai', 'magic', 'dungeon', 'king']):
            genres_text = "Fantasy • Isekai • Adventure"
        elif any(k in title_lower for k in ['comedy', 'life', 'school', 'family', 'spy']):
            genres_text = "Comedy • Slice of Life • Drama"
        else:
            genres_text = "Action • Adventure • Drama"

        real_desc = anime.get('description', '')
        if real_desc and len(real_desc) > 20 and real_desc != "No description available.":
            description = real_desc
        else:
            description = f"Watch {anime['title']} online in Hindi Dub and English Sub. Stream all episodes of {anime['title']} for free in HD quality on AnimeNest."

        related_anime = get_random_anime(anime_id, count=4)

        return render_template('watch.html', anime=anime, seasons=seasons, current_season=current_season,
                               episodes=episodes, current_ep=current_ep, prev_ep=prev_ep_num, next_ep=next_ep_num,
                               related_anime=related_anime, genres_text=genres_text, description=description,
                               ep_number=ep_number, is_canonical_watch_page=is_canonical_watch_page)

    @app.errorhandler(404)
    def page_not_found(e):
        return render_template('404.html'), 404

    return app