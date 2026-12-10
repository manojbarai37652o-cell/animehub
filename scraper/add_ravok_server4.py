import json
import os
import re
import signal
import time
from pathlib import Path
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

BASE_URL = "https://toonstream.us"
SOURCE_DB_FILE = Path("database/storage.json")
RAVOK_ONLY_DB_FILE = Path("database/toonstream_ravok_only.json")
CHECKPOINT_FILE = Path("database/toonstream_ravok_checkpoint.json")

SAVE_EVERY = 10
HEADLESS = False

RAVOK_URL_RE = re.compile(r"https?://(?:www\.)?ravok\.buzz/[^\s\"'<>\\]+", re.IGNORECASE)

stop_requested = False


def handle_sigint(signum, frame):
    global stop_requested
    print("\n[!] Rukne ka signal mila... current batch save karke band hoga.")
    stop_requested = True


signal.signal(signal.SIGINT, handle_sigint)


def load_json(path: Path, default):
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json_atomic(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def normalize_url(raw_url: str, base: str = BASE_URL) -> str:
    if not raw_url:
        return ""
    u = raw_url.strip()
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("/"):
        return urljoin(base, u)
    if not u.startswith("http"):
        return urljoin(base, "/" + u)
    return u


def get_ep_url(ep: dict) -> str:
    for key in ("url", "ep_url", "link", "watch_url", "episode_url"):
        val = ep.get(key)
        if isinstance(val, str) and val.strip():
            return normalize_url(val.strip())
    return ""


def is_strict_toonstream_ep(ep: dict, anime_obj: dict) -> bool:
    ep_src = str(ep.get("source") or ep.get("provider") or "").lower()
    anime_src = str(anime_obj.get("source") or anime_obj.get("provider") or "").lower()
    ep_url = get_ep_url(ep).lower()
    anime_url = str(anime_obj.get("url") or "").lower()

    combo = f"{ep_src} {anime_src} {ep_url} {anime_url}"
    if "animesalt" in combo:
        return False
    return "toonstream" in combo


def handle_access_gateway(page):
    try:
        page.wait_for_timeout(1500)
        if page.query_selector("#continueGo"):
            print("   🔓 Access Gateway mila! 'Continue' click kar rahe hain...")
            page.evaluate("document.getElementById('continueGo').click()")
            page.wait_for_timeout(4000)
    except Exception as e:
        print(f"   ⚠️ Gateway error: {e}")


def extract_ravok_from_html(html: str, base_url: str):
    soup = BeautifulSoup(html, "html.parser")
    player_area = soup.find("aside", id="aa-options") or soup

    for container in (player_area, soup):
        for iframe in container.find_all("iframe"):
            src = iframe.get("data-src") or iframe.get("src")
            if not src or src.strip().lower().startswith("javascript:"):
                continue
            full_url = normalize_url(src, base_url)
            if "ravok.buzz" in full_url.lower():
                return full_url

    m = RAVOK_URL_RE.search(html)
    if m:
        return m.group(0).strip()

    return None


def upsert_ravok_record(ravok_db: dict, anime_obj: dict, anime_title: str, s_no: str, e_idx: int, ep: dict, ep_url: str, ravok_url: str):
    items = ravok_db.setdefault("items", [])
    anime_key = str(anime_obj.get("slug") or anime_obj.get("id") or anime_title).strip()

    existing_anime = None
    for entry in items:
        if entry.get("anime_key") == anime_key:
            existing_anime = entry
            break

    if existing_anime is None:
        existing_anime = {
            "anime_key": anime_key,
            "title": anime_title,
            "source": "toonstream",
            "anime_url": anime_obj.get("url", ""),
            "episodes": [],
        }
        items.append(existing_anime)

    ep_title = ep.get("title") or f"S{s_no} E{e_idx + 1}"
    server_entry = {
        "name": "Server 4 (Ravok)",
        "url": ravok_url,
        "type": "iframe",
    }

    for existing_ep in existing_anime["episodes"]:
        if existing_ep.get("ep_url") == ep_url or (
            str(existing_ep.get("season")) == str(s_no) and int(existing_ep.get("episode_index", -1)) == e_idx
        ):
            existing_ep["ravok_server"] = server_entry
            return

    existing_anime["episodes"].append({
        "season": str(s_no),
        "episode_index": e_idx,
        "title": ep_title,
        "ep_url": ep_url,
        "ravok_server": server_entry,
    })


def iter_toonstream_episodes(data, done_set):
    for a_idx, anime_obj in enumerate(data.get("anime_list", [])):
        if not isinstance(anime_obj, dict):
            continue
        anime_title = str(
            anime_obj.get("title")
            or anime_obj.get("name")
            or anime_obj.get("slug")
            or f"Anime-{a_idx}"
        )

        seasons = anime_obj.get("seasons")
        if isinstance(seasons, list):
            for s_idx, s_obj in enumerate(seasons):
                if not isinstance(s_obj, dict):
                    continue
                s_no = str(s_obj.get("season_number") or s_obj.get("season") or (s_idx + 1))
                eps = s_obj.get("episodes") or []
                if isinstance(eps, list):
                    for e_idx, ep in enumerate(eps):
                        if isinstance(ep, dict) and is_strict_toonstream_ep(ep, anime_obj):
                            ep_url = get_ep_url(ep)
                            key = f"toonstream|{anime_title}|s{s_no}|e{e_idx}|{ep_url}"
                            if key in done_set:
                                continue
                            if ep_url:
                                yield anime_obj, anime_title, s_no, e_idx, ep, ep_url, key
                            else:
                                done_set.add(key)
        elif isinstance(seasons, dict):
            for s_no, eps in seasons.items():
                if isinstance(eps, list):
                    for e_idx, ep in enumerate(eps):
                        if isinstance(ep, dict) and is_strict_toonstream_ep(ep, anime_obj):
                            ep_url = get_ep_url(ep)
                            key = f"toonstream|{anime_title}|s{s_no}|e{e_idx}|{ep_url}"
                            if key in done_set:
                                continue
                            if ep_url:
                                yield anime_obj, anime_title, str(s_no), e_idx, ep, ep_url, key
                            else:
                                done_set.add(key)

        direct_eps = anime_obj.get("episodes")
        if isinstance(direct_eps, list):
            for e_idx, ep in enumerate(direct_eps):
                if isinstance(ep, dict) and is_strict_toonstream_ep(ep, anime_obj):
                    ep_url = get_ep_url(ep)
                    key = f"toonstream|{anime_title}|s0|e{e_idx}|{ep_url}"
                    if key in done_set:
                        continue
                    if ep_url:
                        yield anime_obj, anime_title, "0", e_idx, ep, ep_url, key
                    else:
                        done_set.add(key)


def main():
    t0 = time.time()
    source_data = load_json(SOURCE_DB_FILE, {"anime_list": []})
    ravok_db = load_json(RAVOK_ONLY_DB_FILE, {"source": "toonstream", "items": []})
    ckpt = load_json(CHECKPOINT_FILE, {"done_keys": []})
    done_set = set(ckpt.get("done_keys", []))

    tasks = list(iter_toonstream_episodes(source_data, done_set))
    print(f"[i] ToonStream episodes to check: {len(tasks)} | Already done: {len(done_set)}")
    print(f"[i] Separate output file: {RAVOK_ONLY_DB_FILE}")

    added = 0
    skipped = 0
    dirty = 0

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=HEADLESS,
                args=["--disable-ipv6", "--no-sandbox"],
            )
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )
            page = context.new_page()
            page.set_default_timeout(45000)

            for anime_obj, anime_title, s_no, e_idx, ep, ep_url, key in tasks:
                if stop_requested:
                    break

                ep_label = ep.get("title") or f"S{s_no} E{e_idx + 1}"
                print(f"🔍 [{anime_title}] {ep_label} -> {ep_url}")

                ravok_url = None
                try:
                    page.goto(ep_url, wait_until="domcontentloaded")
                    page.wait_for_timeout(2000)
                    handle_access_gateway(page)

                    ravok_url = extract_ravok_from_html(page.content(), page.url or ep_url)

                    if not ravok_url:
                        for frame in page.frames:
                            f_url = frame.url or ""
                            if "ravok.buzz" in f_url.lower():
                                ravok_url = f_url
                                break

                except Exception as e:
                    print(f"   ❌ Episode error: {e}")

                if ravok_url:
                    upsert_ravok_record(ravok_db, anime_obj, anime_title, s_no, e_idx, ep, ep_url, ravok_url)
                    added += 1
                    dirty += 1
                    print(f"   ✅ [+] Captured in {RAVOK_ONLY_DB_FILE.name}: {ravok_url}")
                else:
                    skipped += 1
                    print("   ⚠️ Ravok iframe nahi mila")

                done_set.add(key)
                dirty += 1

                if dirty >= SAVE_EVERY:
                    save_json_atomic(RAVOK_ONLY_DB_FILE, ravok_db)
                    save_json_atomic(CHECKPOINT_FILE, {"done_keys": sorted(done_set)})
                    print(f"   💾 Saved separate DB ({added} captured so far)")
                    dirty = 0

            browser.close()
    except KeyboardInterrupt:
        print("\n🛑 रोक दिया गया!")
    finally:
        save_json_atomic(RAVOK_ONLY_DB_FILE, ravok_db)
        save_json_atomic(CHECKPOINT_FILE, {"done_keys": sorted(done_set)})

    elapsed = round(time.time() - t0, 1)
    print(f"\n🎉 Done ({elapsed}s) | Captured: {added} | Skipped: {skipped}")


if __name__ == "__main__":
    main()