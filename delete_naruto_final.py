import json
import os

DB_FILE = "database/storage.json"

def delete_naruto_toonstream():
    print("🔄 डेटाबेस पढ़ा जा रहा है...")
    if not os.path.exists(DB_FILE):
        print(f"❌ डेटाबेस फाइल नहीं मिली: {DB_FILE}")
        return

    with open(DB_FILE, 'r', encoding='utf-8') as f:
        data = json.load(f)

    anime_list = data.get('anime_list', [])
    original_count = len(anime_list)
    
    cleaned_list = []
    deleted_count = 0

    print("\n🕵️ डेटाबेस में मौजूद सारे 'Naruto' एनीमे:")
    print("-" * 50)

    for anime in anime_list:
        title = anime.get('title', '')
        title_lower = title.lower()
        url = anime.get('url', '').lower()
        anime_type = anime.get('type', 'Unknown')
        
        # सिर्फ डिबगिंग के लिए सारे नारुतो प्रिंट करो
        if "naruto" in title_lower:
            print(f"👉 नाम: {title} | टाइप: {anime_type} | URL: {url}")

        # 🛑 डिलीट करने की शर्त: अगर नाम में 'naruto shipp' है AND URL में 'toonstream' है
        if "naruto shipp" in title_lower and "toonstream" in url:
            print(f"   ❌ डिलीट किया गया: {title}")
            deleted_count += 1
        else:
            cleaned_list.append(anime)

    print("-" * 50)

    if deleted_count > 0:
        data['anime_list'] = cleaned_list
        with open(DB_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
            
        print("\n" + "="*50)
        print(f"✅ सफलतापूर्वक {deleted_count} ToonStream वाले 'Naruto Shippuden' डिलीट हो गए!")
        print(f"📈 अब डेटाबेस में कुल एनीमे: {len(cleaned_list)}")
        print("="*50)
        
    else:
        print("\n⚠️ डिलीट करने के लिए कोई ToonStream वाला 'Naruto Shippuden' नहीं मिला।")
        print("(हो सकता है कि यह पहले ही डिलीट हो चुका हो, या इसका URL toonstream का न हो)")

if __name__ == "__main__":
    delete_naruto_toonstream()