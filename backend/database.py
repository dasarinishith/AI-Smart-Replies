import sqlite3
import os
from contextlib import contextmanager

DB_PATH = os.path.join(os.path.dirname(__file__), "smart_replies.db")

def get_connection():
    conn = sqlite3.connect(DB_PATH, timeout=60.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=60000;")
    return conn

@contextmanager
def get_db():
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        
        # Datasets table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS datasets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL,
            uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            sheet_name TEXT NOT NULL DEFAULT 'Smart Replies',
            total_conversations INTEGER DEFAULT 0,
            status TEXT DEFAULT 'uploaded',
            source_file_path TEXT
        )
        """)
        
        # Safe migration for existing DBs missing source_file_path
        cursor.execute("PRAGMA table_info(datasets)")
        cols = [row["name"] for row in cursor.fetchall()]
        if "source_file_path" not in cols:
            cursor.execute("ALTER TABLE datasets ADD COLUMN source_file_path TEXT")
        if "has_header" not in cols:
            cursor.execute("ALTER TABLE datasets ADD COLUMN has_header INTEGER DEFAULT 1")
        
        # Conversations table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dataset_id INTEGER NOT NULL,
            row_index INTEGER NOT NULL,
            original_id TEXT,
            original_chat TEXT NOT NULL,
            original_response_raw TEXT,
            original_intent_raw TEXT,
            original_valid_raw TEXT,
            status TEXT DEFAULT 'pending',
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (dataset_id) REFERENCES datasets(id) ON DELETE CASCADE
        )
        """)
        
        # Replies table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS replies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL,
            reply_index INTEGER NOT NULL,
            original_reply_text TEXT NOT NULL,
            original_intent TEXT NOT NULL,
            current_reply_text TEXT NOT NULL,
            current_intent TEXT NOT NULL,
            is_modified INTEGER DEFAULT 0,
            suggested_reply_text TEXT,
            suggested_intent TEXT,
            suggestion_reason TEXT,
            status TEXT DEFAULT 'pending',
            word_count INTEGER DEFAULT 0,
            FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
        )
        """)
        
        cursor.execute("PRAGMA table_info(replies)")
        r_cols = [row["name"] for row in cursor.fetchall()]
        if "suggestion_reason" not in r_cols:
            cursor.execute("ALTER TABLE replies ADD COLUMN suggestion_reason TEXT")
        
        # Validation results table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS validation_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL,
            reply_id INTEGER,
            reply_index INTEGER,
            rule_id INTEGER NOT NULL,
            rule_name TEXT NOT NULL,
            passed INTEGER NOT NULL,
            status TEXT NOT NULL,
            details TEXT,
            evaluated_by TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE,
            FOREIGN KEY (reply_id) REFERENCES replies(id) ON DELETE CASCADE
        )
        """)
        
        # Audit logs table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER,
            action TEXT NOT NULL,
            details TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        
        # Settings table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """)
        
        cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('model_name', 'gemini-3.5-flash-lite')")
        cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('auto_correction_enabled', '1')")

        # Indexes for fast lookups across large/multi-sheet workbooks
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_conversations_dataset_row ON conversations(dataset_id, row_index)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_conversations_dataset_status ON conversations(dataset_id, status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_replies_conv_idx ON replies(conversation_id, reply_index)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_vr_conv ON validation_results(conversation_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_vr_reply ON validation_results(reply_id)")

if __name__ == "__main__":
    init_db()
    print("Database initialized and migrated successfully at", DB_PATH)
