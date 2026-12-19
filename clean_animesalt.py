import json
import os

def clean_local_database():
    # तेरे स्क्रीनशॉट के हिसाब से फाइल यहाँ है
    db_file = 'database/storage.json'

    # अगर ये पाथ नहीं मिलता, तो रूट फोल्डर में चेक करेगा
    if not os.path.exists(db_file):
        db_file = 'storage.json'

    if not os.path.exists(db_file):
        print(f"❌ भाई, '{db_file}' फाइल नहीं मिली! चेक कर कि तू सही फोल्डर में है या नहीं।")
        return

    print(f"✅ डेटाबेस फाइल मिल गई: {db_file}")
    print("⏳ अब इसमें से 'Classroom of the Elite' (सभी वर्ज़न) हटा रहा हूँ...")

    try:
        with open(db_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
            
        removed_count = 0
        
        # अगर डेटा एक सीधी लिस्ट (Array) है
        if isinstance(data, list):
            cleaned_data = []
            for item in data:
                title = str(item.get('title', '')).lower()
                # अगर टाइटल में classroom of the elite है, तो डिलीट कर दो
                if 'classroom of the elite' in title:
                    removed_count += 1
                else:
                    cleaned_data.append(item)
            data = cleaned_data
            
        # अगर डेटा डिक्शनरी के अंदर है (जैसे data['anime_list'])
        elif isinstance(data, dict):
            list_key = None
            for key, value in data.items():
                if isinstance(value, list):
                    list_key = key
                    break
            
            if list_key:
                cleaned_list = []
                for item in data[list_key]:
                    title = str(item.get('title', '')).lower()
                    if 'classroom of the elite' in title:
                        removed_count += 1
                    else:
                        cleaned_list.append(item)
                data[list_key] = cleaned_list

        # फाइल में वापस सेव करो
        if removed_count > 0:
            with open(db_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=4, ensure_ascii=False)
            print(f"✅ हो गया भाई! {removed_count} रिकॉर्ड (Classroom of the Elite) लोकल फाइल से उड़ा दिए गए।")
            print("👉 अब तू VS Code में देख, तेरी storage.json फाइल मॉडिफाइड (M) दिखेगी।")
            print("👉 अब तू अपना सिंक कमांड चला और फिर गिट पुश कर दे।")
        else:
            print("⚠️ भाई, लोकल फाइल में तो ये पहले से ही नहीं है।")

    except Exception as e:
        print(f"❌ एरर आया भाई: {str(e)}")

if __name__ == "__main__":
    clean_local_database()