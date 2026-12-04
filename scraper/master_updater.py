import subprocess
import sys
import time
import os

# 🛠️ पाथ फिक्स (क्योंकि यह फाइल scraper फोल्डर के अंदर है)
current_dir = os.path.dirname(os.path.abspath(__file__)) # scraper folder
project_root = os.path.dirname(current_dir) # main AnimeHub folder

def run_script(script_path, script_name):
    """किसी भी स्क्रिप्ट को एक अलग प्रोसेस में रन करता है ताकि RAM क्लियर हो जाए"""
    print(f"\n=======================================================")
    print(f"▶️ शुरू कर रहे हैं: {script_name}")
    print(f"=======================================================")
    
    start_time = time.time()
    
    try:
        # sys.executable का इस्तेमाल करने से वही पायथन वर्ज़न चलेगा जो सिस्टम में है
        subprocess.run([sys.executable, script_path], check=True)
        
        end_time = time.time()
        minutes = (end_time - start_time) / 60
        
        print(f"\n✅ {script_name} सफलतापूर्वक पूरा हुआ! (समय: {minutes:.2f} मिनट)")
        
    except subprocess.CalledProcessError as e:
        print(f"\n❌ {script_name} में एरर आया! (Error Code: {e.returncode})")
    except FileNotFoundError:
        print(f"\n❌ स्क्रिप्ट नहीं मिली: {script_path}। कृपया पाथ चेक करें।")
    except Exception as e:
        print(f"\n❌ {script_name} चलाते समय अज्ञात एरर: {e}")

    print("🧹 RAM और मेमोरी क्लियर की जा रही है...")
    time.sleep(3) # सिस्टम को 3 सेकंड का ब्रेक

def main():
    print("=" * 70)
    print(" 🚀 THE BOSS FILE: MASTER UPDATER शुरू हो रहा है...")
    print("=" * 70)
    
    # 1. ToonStream अपडेटर चलाओ (scraper फोल्डर के अंदर से)
    toon_path = os.path.join(current_dir, "toonstream_season_updater.py")
    run_script(toon_path, "ToonStream Season & Language Updater")
    
    # 2. AnimeSalt अपडेटर चलाओ (scraper फोल्डर के अंदर से)
    salt_path = os.path.join(current_dir, "animesalt_season_updater.py")
    run_script(salt_path, "AnimeSalt Season & Language Updater")
    
    # 3. Turso पर डेटा सिंक करो (मेन फोल्डर से)
    print("\n" + "=" * 70)
    print(" 📤 अब डेटा Turso डेटाबेस पर सिंक किया जा रहा है...")
    print("=" * 70)
    sync_path = os.path.join(project_root, "sync_turso.py")
    run_script(sync_path, "Turso Database Sync")
    
    print("\n" + "=" * 70)
    print(" 🎉 ALL DONE! सारे अपडेट्स पूरे हो चुके हैं और डेटा लाइव साइट पर सिंक हो गया है।")
    print("=" * 70)

if __name__ == "__main__":
    main()