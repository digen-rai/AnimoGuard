import sqlite3
import os
import json
from datetime import datetime, timedelta

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'animoguard.db')

def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()
    
    # 1. Events table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            event_type TEXT NOT NULL,
            dominant_emotion TEXT NOT NULL,
            stress_score REAL NOT NULL,
            description TEXT
        )
    ''')
    
    # 2. Webhooks table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS webhooks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT UNIQUE NOT NULL
        )
    ''')
    
    # 3. Settings table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    ''')
    
    # 4. Registrations (consent log) table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS registrations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            consent_given INTEGER NOT NULL DEFAULT 0,
            timestamp TEXT NOT NULL
        )
    ''')
    
    # 5. Webhook Errors table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS webhook_errors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            webhook_url TEXT NOT NULL,
            event_json TEXT NOT NULL,
            error_msg TEXT NOT NULL,
            timestamp TEXT NOT NULL
        )
    ''')

    # 6. Cameras table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS cameras (
            camera_id TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            source TEXT NOT NULL,
            enabled INTEGER DEFAULT 1
        )
    ''')
    cursor.execute('INSERT OR IGNORE INTO cameras (camera_id, label, source, enabled) VALUES (?, ?, ?, ?)', ('cam_0', 'Default Camera', '0', 1))
    
    # 7. Recordings table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS recordings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            camera_id TEXT NOT NULL,
            file_path TEXT NOT NULL,
            start_ts TEXT NOT NULL,
            end_ts TEXT NOT NULL,
            file_size_bytes INTEGER NOT NULL
        )
    ''')
    
    # Idempotent column additions for backward compatibility
    try:
        cursor.execute('ALTER TABLE events ADD COLUMN camera_id TEXT DEFAULT "cam_0"')
    except sqlite3.OperationalError:
        pass
        
    try:
        cursor.execute('ALTER TABLE events ADD COLUMN clip_path TEXT')
    except sqlite3.OperationalError:
        pass

    # Insert default settings if not exists
    default_settings = {
        'camera_index': '0',
        'retention_days': '7',
        'stress_threshold': '70.0',
        'stress_cooldown_seconds': '30',
        'intruder_cooldown_seconds': '60',
        'recording_enabled': '0',
        'recording_quality': '80',
        'storage_limit_gb': '20',
        'smtp_host': '',
        'smtp_port': '587',
        'smtp_user': '',
        'smtp_password': '',
        'smtp_from': '',
        'alert_recipients': '',
        'email_alerts_enabled': '0',
        'twilio_account_sid': '',
        'twilio_auth_token': '',
        'twilio_from_number': '',
        'sms_recipients': '',
        'sms_alerts_enabled': '0'
    }
    for key, val in default_settings.items():
        cursor.execute('INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)', (key, val))
        
    conn.commit()
    conn.close()


def get_setting(key, default=None):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('SELECT value FROM settings WHERE key = ?', (key,))
    row = cursor.fetchone()
    conn.close()
    if row:
        return row['value']
    return default

def set_setting(key, value):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)', (key, str(value)))
    conn.commit()
    conn.close()

def log_event(name, event_type, dominant_emotion, stress_score, description=None, camera_id="cam_0"):
    conn = get_db_connection()
    cursor = conn.cursor()
    timestamp = datetime.now().isoformat()
    cursor.execute('''
        INSERT INTO events (name, timestamp, event_type, dominant_emotion, stress_score, description, camera_id)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    ''', (name, timestamp, event_type, dominant_emotion, stress_score, description, camera_id))
    event_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return {
        'id': event_id,
        'name': name,
        'timestamp': timestamp,
        'event_type': event_type,
        'dominant_emotion': dominant_emotion,
        'stress_score': stress_score,
        'description': description,
        'camera_id': camera_id
    }

def get_events(limit=100):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM events ORDER BY timestamp DESC LIMIT ?', (limit,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def purge_old_events():
    """Purge events older than configured retention_days"""
    retention_days_val = get_setting('retention_days', '7')
    try:
        retention_days = int(retention_days_val) if retention_days_val is not None else 7
    except (ValueError, TypeError):
        retention_days = 7
        
    cutoff_date = datetime.now() - timedelta(days=retention_days)
    cutoff_iso = cutoff_date.isoformat()
    
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM events WHERE timestamp < ?', (cutoff_iso,))
    deleted = cursor.rowcount
    conn.commit()
    conn.close()
    print(f"[DB] Purged {deleted} old events older than {retention_days} days (cutoff: {cutoff_iso})")
    return deleted

def add_webhook(url):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute('INSERT INTO webhooks (url) VALUES (?)', (url,))
        conn.commit()
        success = True
    except sqlite3.IntegrityError:
        success = False
    conn.close()
    return success

def remove_webhook(url):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM webhooks WHERE url = ?', (url,))
    conn.commit()
    conn.close()

def get_webhooks():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('SELECT url FROM webhooks')
    rows = cursor.fetchall()
    conn.close()
    return [row['url'] for row in rows]

def log_registration(name, consent_given=1):
    conn = get_db_connection()
    cursor = conn.cursor()
    timestamp = datetime.now().isoformat()
    cursor.execute('''
        INSERT INTO registrations (name, consent_given, timestamp)
        VALUES (?, ?, ?)
    ''', (name, int(consent_given), timestamp))
    conn.commit()
    conn.close()

def get_registrations():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM registrations ORDER BY timestamp DESC')
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def log_webhook_error(webhook_url, event, error_msg):
    conn = get_db_connection()
    cursor = conn.cursor()
    timestamp = datetime.now().isoformat()
    event_json = json.dumps(event)
    cursor.execute('''
        INSERT INTO webhook_errors (webhook_url, event_json, error_msg, timestamp)
        VALUES (?, ?, ?, ?)
    ''', (webhook_url, event_json, error_msg, timestamp))
    conn.commit()
    conn.close()

def get_webhook_errors(limit=100):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM webhook_errors ORDER BY timestamp DESC LIMIT ?', (limit,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def get_events_filtered(name=None, event_type=None, from_ts=None, to_ts=None, limit=500):
    conn = get_db_connection()
    cursor = conn.cursor()
    
    query = 'SELECT * FROM events'
    conditions = []
    params = []
    
    if name:
        conditions.append('name = ?')
        params.append(name)
    if event_type:
        conditions.append('event_type = ?')
        params.append(event_type)
    if from_ts:
        conditions.append('timestamp >= ?')
        params.append(from_ts)
    if to_ts:
        conditions.append('timestamp <= ?')
        params.append(to_ts)
        
    if conditions:
        query += ' WHERE ' + ' AND '.join(conditions)
        
    query += ' ORDER BY timestamp DESC LIMIT ?'
    params.append(limit)
    
    cursor.execute(query, params)
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

# Camera Management Helpers
def add_camera(camera_id, label, source, enabled=1):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute('INSERT OR REPLACE INTO cameras (camera_id, label, source, enabled) VALUES (?, ?, ?, ?)', (camera_id, label, str(source), int(enabled)))
        conn.commit()
        success = True
    except sqlite3.Error as e:
        print(f"[DB] Error adding camera: {e}")
        success = False
    conn.close()
    return success

def remove_camera(camera_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM cameras WHERE camera_id = ?', (camera_id,))
    conn.commit()
    conn.close()

def get_cameras():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM cameras')
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def get_camera_by_id(camera_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM cameras WHERE camera_id = ?', (camera_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        return dict(row)
    return None

def log_recording_segment(camera_id, file_path, start_ts, end_ts, file_size_bytes):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO recordings (camera_id, file_path, start_ts, end_ts, file_size_bytes)
        VALUES (?, ?, ?, ?, ?)
    ''', (camera_id, file_path, start_ts, end_ts, int(file_size_bytes)))
    conn.commit()
    conn.close()

def get_recordings(camera_id=None, limit=100):
    conn = get_db_connection()
    cursor = conn.cursor()
    if camera_id:
        cursor.execute('SELECT * FROM recordings WHERE camera_id = ? ORDER BY start_ts DESC LIMIT ?', (camera_id, limit))
    else:
        cursor.execute('SELECT * FROM recordings ORDER BY start_ts DESC LIMIT ?', (limit,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def update_event_clip_path(event_id, clip_path):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('UPDATE events SET clip_path = ? WHERE id = ?', (clip_path, event_id))
    conn.commit()
    conn.close()

def get_event_by_id(event_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM events WHERE id = ?', (event_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        return dict(row)
    return None

# Initialize on import so DB is ready
init_db()

