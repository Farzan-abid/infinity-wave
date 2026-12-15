import sqlite3
import json
import datetime as dt
from werkzeug.security import generate_password_hash
import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS doctors(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, speciality TEXT NOT NULL,
  days TEXT NOT NULL, open TEXT NOT NULL, close TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  password_hash TEXT NOT NULL, role TEXT NOT NULL, doctor_id INTEGER);
CREATE TABLE IF NOT EXISTS appointments(
  id INTEGER PRIMARY KEY, doctor_id INTEGER NOT NULL, patient_id INTEGER NOT NULL,
  start TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('BOOKED','CANCELLED')),
  reason TEXT, created_at TEXT);
-- a doctor can never hold two BOOKED rows at the same start time
CREATE UNIQUE INDEX IF NOT EXISTS uq_booked_slot ON appointments(doctor_id, start) WHERE status='BOOKED';
CREATE TABLE IF NOT EXISTS changelog(
  id INTEGER PRIMARY KEY, appointment_id INTEGER NOT NULL, action TEXT NOT NULL,
  old_start TEXT, new_start TEXT, by_name TEXT, by_role TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, role TEXT NOT NULL,
  text TEXT NOT NULL, payload TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS pending(
  token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, payload TEXT NOT NULL,
  status TEXT NOT NULL, created_at TEXT);
CREATE TABLE IF NOT EXISTS chat_state(user_id INTEGER PRIMARY KEY, state TEXT NOT NULL);
"""

PW = "Demo123!"
DOCTORS = [
    (1, "Dr. Nadia Rehman", "General Physician", "0,1,2,3,4", "10:00", "13:00"),
    (2, "Dr. Kashif Mir", "Dentist", "0,2,4", "15:00", "18:00"),
    (3, "Dr. Amna Farooq", "Paediatrician", "1,3", "11:00", "14:00"),
]
USERS = [  # id, email, name, role, doctor_id
    (1, "reception@shifacare.example", "Reception", "admin", None),
    (2, "bilal@shifacare.example", "Bilal Hassan", "patient", None),
    (3, "usama@shifacare.example", "Usama Tariq", "patient", None),
    (4, "rabia@shifacare.example", "Rabia Anwar", "patient", None),
    (5, "hira@shifacare.example", "Hira Siddiqui", "patient", None),
    (6, "nadia@shifacare.example", "Dr. Nadia Rehman", "doctor", 1),
    (7, "kashif@shifacare.example", "Dr. Kashif Mir", "doctor", 2),
    (8, "amna@shifacare.example", "Dr. Amna Farooq", "doctor", 3),
]
SEED_APPTS = [  # doctor, patient, start, reason
    (1, 2, "2026-12-17T11:00", "General check-up"),
    (2, 3, "2026-12-16T16:00", "Dental consultation"),
    (3, 4, "2026-12-17T11:00", "For her child"),
]


def connect():
    conn = sqlite3.connect(config.DB_PATH, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def now_iso():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=5))).strftime("%Y-%m-%dT%H:%M:%S")


def init(conn):
    conn.executescript(SCHEMA)
    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        seed_static(conn)
        seed_appointments(conn)


def seed_static(conn):
    h = generate_password_hash(PW)
    conn.executemany("INSERT OR REPLACE INTO doctors VALUES(?,?,?,?,?,?)", DOCTORS)
    for uid, email, name, role, did in USERS:
        conn.execute("INSERT OR REPLACE INTO users VALUES(?,?,?,?,?,?)", (uid, email, name, h, role, did))


def seed_appointments(conn):
    for did, pid, start, reason in SEED_APPTS:
        cur = conn.execute(
            "INSERT INTO appointments(doctor_id,patient_id,start,status,reason,created_at) VALUES(?,?,?,?,?,?)",
            (did, pid, start, "BOOKED", reason, now_iso()))
        conn.execute("INSERT INTO changelog(appointment_id,action,old_start,new_start,by_name,by_role,at) VALUES(?,?,?,?,?,?,?)",
                     (cur.lastrowid, "BOOKED", None, start, "System", "seed", now_iso()))


def reset_demo(conn):
    conn.execute("BEGIN IMMEDIATE")
    try:
        for t in ("changelog", "messages", "pending", "chat_state", "appointments"):
            conn.execute(f"DELETE FROM {t}")
        seed_static(conn)
        seed_appointments(conn)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


# ---------- small helpers ----------
def doctors(conn):
    out = {}
    for r in conn.execute("SELECT * FROM doctors ORDER BY id"):
        out[r["id"]] = {
            "id": r["id"], "name": r["name"], "speciality": r["speciality"],
            "days": [int(x) for x in r["days"].split(",")],
            "open": dt.time.fromisoformat(r["open"]), "close": dt.time.fromisoformat(r["close"]),
            "first": r["name"].replace("Dr. ", "").split()[0],
        }
    return out


def get_state(conn, uid):
    r = conn.execute("SELECT state FROM chat_state WHERE user_id=?", (uid,)).fetchone()
    return json.loads(r["state"]) if r else {}


def set_state(conn, uid, state):
    conn.execute("INSERT OR REPLACE INTO chat_state VALUES(?,?)", (uid, json.dumps(state)))


def log_change(conn, appt_id, action, old, new, by_name, by_role):
    conn.execute("INSERT INTO changelog(appointment_id,action,old_start,new_start,by_name,by_role,at) VALUES(?,?,?,?,?,?,?)",
                 (appt_id, action, old, new, by_name, by_role, now_iso()))
