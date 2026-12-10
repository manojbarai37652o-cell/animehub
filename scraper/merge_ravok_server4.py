import json
import os
from pathlib import Path

MAIN_DB = Path("database/storage.json")
RAVOK_DB = Path("database/toonstream_ravok_only.json")


def save_json_atomic(path: Path, data):
    tmp = path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def main():
    main_data = json.loads(MAIN_DB.read_text(encoding="utf-8"))
    ravok_data = json.loads(RAVOK_DB.read_text(encoding="utf-8"))

    lookup = {}
    for item in ravok_data.get("items", []):
        akey = item.get("anime_key")
        for ep in item.get("episodes", []):
            srv = ep.get("ravok_server")
            if srv and ep.get("ep_url"):
                lookup[(akey, ep["ep_url"])] = srv

    merged = 0
    for anime in main_data.get("anime_list", []):
        akey = str(anime.get("slug") or anime.get("id") or anime.get("title") or "").strip()

        def attach_if_match(ep_obj):
            nonlocal merged
            if not isinstance(ep_obj, dict):
                return
            ep_url = ep_obj.get("url") or ep_obj.get("ep_url") or ""
            srv = lookup.get((akey, ep_url))
            if not srv:
                return
            servers = ep_obj.setdefault("servers", [])
            if isinstance(servers, list) and not any(
                isinstance(s, dict) and s.get("url") == srv["url"] for s in servers
            ):
                servers.append(srv)
                merged += 1

        seasons = anime.get("seasons")
        if isinstance(seasons, list):
            for s in seasons:
                if isinstance(s, dict):
                    for ep in s.get("episodes", []):
                        attach_if_match(ep)
        elif isinstance(seasons, dict):
            for eps in seasons.values():
                if isinstance(eps, list):
                    for ep in eps:
                        attach_if_match(ep)

        for ep in anime.get("episodes", []) or []:
            attach_if_match(ep)

    save_json_atomic(MAIN_DB, main_data)
    print(f"[✓] Merged {merged} Ravok Server 4 entries into {MAIN_DB}")


if __name__ == "__main__":
    main()