import json
import os
import re

DB_FILE = "database/storage.json"

def clean_title(title):
    """एनीमे के नाम को साफ करके सिर्फ अक्षर और नंबर रखता है (ताकि 'Naruto' और 'Naruto (Hindi)' एक माने जाएं)"""
    if not title: return ""
    return re.sub(r'[^a-z0-9]', '', title.lower()).strip()

def clean_all_duplicates():
    print("🔄 डेटाबेस पढ़ा जा रहा है...")
    if not os.path.exists(DB_FILE):
        print(f"❌ डेटाबेस फाइल नहीं मिली: {DB_FILE}")
        return

    with open(DB_FILE, 'r', encoding='utf-8') as f:
        data = json.load(f)

    anime_list = data.get('anime_list', [])
    original_count = len(anime_list)

    if original_count == 0:
        print("❌ डेटाबेस खाली है।")
        return

    print(f"📊 कुल एनीमे: {original_count}")
    print("🕵️ डुप्लीकेट्स (ToonStream + AnimeSalt) ढूंढे जा रहे हैं...\n")

    unique_anime = {}
    deleted_count = 0

    for anime in anime_list:
        title = anime.get('title', '')
        url = anime.get('url', '').lower()
        clean_t = clean_title(title)

        if not clean_t:
            continue

        # अगर यह नाम पहले नहीं मिला है
        if clean_t not in unique_anime:
            unique_anime[clean_t] = anime
        else:
            # 🚨 डुप्लीकेट मिला!
            existing_anime = unique_anime[clean_t]
            existing_url = existing_anime.get('url', '').lower()

            # 🛠️ स्मार्ट चेक: अगर पहले वाला ToonStream है और नया वाला AnimeSalt है
            if "toonstream" in existing_url and "animesalt" in url:
                print(f"🗑️ हटाया (ToonStream): {title}")
                print(f"✅ रखा (AnimeSalt): {title}")
                unique_anime[clean_t] = anime # ToonStream को हटाकर AnimeSalt वाला रख लो
                deleted_count += 1
            
            # अगर पहले वाला AnimeSalt है और नया वाला ToonStream है
            elif "animesalt" in existing_url and "toonstream" in url:
                print(f"🗑️ हटाया (ToonStream): {title} (क्योंकि AnimeSalt वाला पहले से है)")
                deleted_count += 1
            
            # अगर दोनों एक ही साइट से हैं, तो जिसमें एपिसोड ज़्यादा हैं उसे रखो
            else:
                existing_eps = len(existing_anime.get('episodes', []))
                current_eps = len(anime.get('episodes', []))
                if current_eps > existing_eps:
                    unique_anime[clean_t] = anime
                deleted_count += 1

    # डेटा सेव करो
    cleaned_list = list(unique_anime.values())
    data['anime_list'] = cleaned_list

    with open(DB_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=4, ensure_ascii=False)

    print("\n" + "="*50)
    print(f"✅ सफाई पूरी हो गई!")
    print(f"📉 हटाए गए डुप्लीकेट्स: {deleted_count}")
    print(f"📈 अब डेटाबेस में कुल एनीमे: {len(cleaned_list)}")
    print("="*50)
    print("\n⚠️ IMPORTANT: अब लाइव साइट पर अपडेट करने के लिए 'python sync_turso.py' ज़रूर रन करना!")

if __name__ == '__main__':
    clean_all_duplicates()