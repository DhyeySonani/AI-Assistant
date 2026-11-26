import sqlite3
import sys
import time
from pathlib import Path
from config import DATABASE_PATH

def init_db() -> None:
    """Initialize the SQLite database with strictly ONLY the device_credentials table."""
    try:
        conn = sqlite3.connect(str(DATABASE_PATH))
        cursor = conn.cursor()
        
        # Strictly ensure no conversation or interaction logs exist
        cursor.execute("DROP TABLE IF EXISTS conversation_history")
        cursor.execute("DROP TABLE IF EXISTS settings")
        
        # Dedicated device credentials table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS device_credentials (
                device_id TEXT PRIMARY KEY,
                cred_type TEXT NOT NULL,
                secret_encrypted BLOB NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        
        conn.commit()
        conn.close()
    except Exception:
        pass

def log_to_db(input_text: str = "", detected_lang: str = "", confidence: float = 1.0, intent: str = "", output_text: str = "", status: str = "success") -> None:
    """Disabled by user privacy configuration. Strictly no conversations or interactions are stored in assistant.db."""
    return

def save_setting(key: str, value: str) -> None:
    """Save or update a setting in the settings table."""
    try:
        conn = sqlite3.connect(str(DATABASE_PATH))
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO settings (key, value)
            VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, (key, value))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[Database Error] Failed to save setting: {e}", file=sys.stderr)

def get_setting(key: str, default: str = None) -> str:
    """Retrieve a setting from the settings table."""
    try:
        conn = sqlite3.connect(str(DATABASE_PATH))
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = cursor.fetchone()
        conn.close()
        if row:
            return row[0]
        return default
    except Exception:
        return default
