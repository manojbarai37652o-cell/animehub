import json
import os

def clean_local_database():
    # तेरे स्क्रीनशॉट के हिसाब से फाइल यहाँ है
    db_file = 'database/storage.json'

    if not os.path.exists(db_file):
        print(f"❌ भाई, '{db_file}' फाइल नहीं मिली! चेक कर कि तू सही फोल्डर में है या नहीं।")
        return

    print(f"✅ डेटाबेस फाइल मिल गई: {db_file}")
    print("⏳ अब इसमें से AnimeSalt वाला 'Classroom of the Elite' हटा रहा हूँ...")

    try:
        with open(db_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
            
        removed_count = 0
        
        # अगर डेटा एक सीधी लिस्ट (Array) है
        if isinstance(data, list):
            original_count = len(data)
            
            cleaned_data = []
            for item in data:
                title = str(item.get('title', '')).lower()
                url = str(item.get('url', '')).lower()  # 🚨 यहाँ हम URL चेक कर रहे हैं
                
                # अगर टाइटल 'Classroom of the Elite' है और URL में 'animesalt' है, तो इसे स्किप कर दो
                if 'classroom of the elite' in title and 'animesalt' in url:
                    removed_count += 1
                    continue # इसे डिलीट कर दो (नई लिस्ट में मत डालो)
                
                cleaned_data.append(item)
                
            data = cleaned_data
            
        # अगर डेटा डिक्शनरी के अंदर है
        elif isinstance(data, dict):
            list_key = None
            for key, value in data.items():
                if isinstance(value, list) and len(value) > 0 and isinstance(value[0], dict):
                    list_key = key
                    break
            
            if list_key:
                cleaned_list = []
                for item in data[list_key]:
                    title = str(item.get('title', '')).lower()
                    url = str(item.get('url', '')).lower()
                    
                    if 'classroom of the elite' in title and 'animesalt' in url:
                        removed_count += 1
                        continue
                        
                    cleaned_list.append(item)
                    
                data[list_key] = cleaned_list

        # फाइल में वापस सेव करो
        if removed_count > 0:
            with open(db_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=4, ensure_ascii=False)
            print(f"✅ हो गया भाई! {removed_count} रिकॉर्ड (AnimeSalt वाला) लोकल फाइल से उड़ा दिए गए।")
            print("👉 अब तू VS Code में देख, तेरी storage.json फाइल मॉडिफाइड (M) दिखेगी।")
            print("👉 अब तू अपना सिंक कमांड चला और फिर गिट पुश कर दे।")
        else:
            print("⚠️ भाई, लोकल फाइल में तो वो पहले से ही नहीं है (या डेटा मैच नहीं हुआ)।")

    except Exception as e:
        print(f"❌ एरर आया भाई: {str(e)}")

if __name__ == "__main__":
    clean_local_database()