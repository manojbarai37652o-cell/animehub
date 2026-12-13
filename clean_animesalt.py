import os
import libsql_client

TURSO_URL = os.getenv("TURSO_DATABASE_URL", "libsql://your-db-url.turso.io")
TURSO_TOKEN = os.getenv("TURSO_AUTH_TOKEN", "your-auth-token")

if TURSO_URL and TURSO_URL.startswith("libsql://"):
    TURSO_URL = TURSO_URL.replace("libsql://", "https://", 1)

def clean_animesalt():
    print("🚀 भाई, डेटाबेस से 'Classroom of the Elite' (AnimeSalt) को उड़ा रहा हूँ...")
    
    try:
        client = libsql_client.create_client_sync(url=TURSO_URL, auth_token=TURSO_TOKEN)
        
        # 'anime_list' की जगह अपने टेबल का असली नाम डालना अगर अलग है
        query = """
            DELETE FROM anime_list 
            WHERE LOWER(title) LIKE '%classroom of the elite%' 
              AND (LOWER(source) LIKE '%animesalt%' OR LOWER(source) LIKE '%anime salt%' OR LOWER(id) LIKE '%animesalt%');
        """
        
        result = client.execute(query)
        print(f"✅ हो गया भाई! {result.rows_affected} रिकॉर्ड्स डेटाबेस से हमेशा के लिए उड़ा दिए गए।")
        client.close()
        
    except Exception as e:
        print(f"❌ एरर आया भाई: {str(e)}")

if __name__ == "__main__":
    clean_animesalt()