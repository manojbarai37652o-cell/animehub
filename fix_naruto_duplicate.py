import json
import os

DB_FILE = "database/storage.json"

def fix_duplicate():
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

    for anime in anime_list:
        title = anime.get('title', '').lower()
        url = anime.get('url', '').lower()
        
        # 🛑 शर्त: अगर नाम में 'naruto shippuden' है और URL में 'toonstream' है, तो इसे डिलीट कर दो
        # (क्योंकि AnimeSalt वाला चल रहा है, ToonStream वाला खराब है)
        if "naruto shippuden" in title and "toonstream" in url:
            print(f"🗑️ डिलीट किया (टूटा हुआ लिंक): {anime.get('title')} | URL: {url}")
            deleted_count += 1
        else:
            # बाकी सारे एनीमे (जैसे AnimeSalt वाला Naruto) सेफ रहेंगे
            cleaned_list.append(anime)

    if deleted_count > 0:
        data['anime_list'] = cleaned_list
        with open(DB_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
            
        print("\n" + "="*50)
        print(f"✅ सफलतापूर्वक {deleted_count} टूटे हुए ToonStream वाले 'Naruto Shippuden' डिलीट हो गए!")
        print(f"📈 अब डेटाबेस में कुल एनीमे: {len(cleaned_list)}")
        print("="*50)
        print("\n⚠️ IMPORTANT: अब लाइव साइट पर अपडेट करने के लिए 'python sync_turso.py' ज़रूर रन करना!")
    else:
        print("\n⚠️ डेटाबेस में ToonStream वाला 'Naruto Shippuden' नहीं मिला।")

if __name__ == "__main__":
    fix_duplicate() 