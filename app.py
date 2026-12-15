import json
import time
import logging
from functools import wraps

from flask import Flask, request, session, jsonify, Response, stream_with_context, send_from_directory
from werkzeug.security import check_password_hash

import config
import db as DB
import assistant
import scheduling as S

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.secret_key = config.SECRET_KEY
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 7)
log = logging.getLogger("clinic")

with DB.connect() as _c:
    DB.init(_c)


def current_user(conn):
    uid = session.get("uid")
    if not uid:
        return None
    r = conn.execute("SELECT id,email,name,role,doctor_id FROM users WHERE id=?", (uid,)).fetchone()
    return dict(r) if r else None


def need(*roles):
    def deco(fn):
        @wraps(fn)
        def inner(*a, **kw):
            conn = DB.connect()
            try:
                u = current_user(conn)
                if not u:
                    return jsonify(error="Please log in."), 401
                if roles and u["role"] not in roles:
                    return jsonify(error="Not allowed."), 403
                return fn(conn, u, *a, **kw)
            finally:
                conn.close()
        return inner
    return deco


def clinic_info():
    return {"today": config.CLINIC_TODAY.isoformat(), "today_label": "Clinic date: " + S.day_short(config.CLINIC_TODAY) + f" {config.CLINIC_TODAY.year}",
            "now": config.CLINIC_NOW_TIME.strftime("%H:%M")}


@app.get("/")
def index():
    return send_from_directory("static", "index.html")


@app.get("/favicon.ico")
def favicon():
    return ("", 204)


@app.get("/healthz")
def health():
    return "ok"


@app.post("/api/login")
def login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    conn = DB.connect()
    try:
        r = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if not r or not check_password_hash(r["password_hash"], str(data.get("password", ""))):
            return jsonify(error="Wrong email or password."), 401
        session.clear()
        session["uid"] = r["id"]
        session.permanent = True
        return jsonify(user={"name": r["name"], "role": r["role"], "email": r["email"]}, clinic=clinic_info())
    finally:
        conn.close()


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@app.get("/api/me")
def me():
    conn = DB.connect()
    try:
        u = current_user(conn)
        if not u:
            return jsonify(user=None, clinic=clinic_info())
        return jsonify(user={"name": u["name"], "role": u["role"], "email": u["email"]}, clinic=clinic_info())
    finally:
        conn.close()


def appt_rows(conn, where="", args=()):
    rows = conn.execute(
        "SELECT a.id,a.start,a.status,a.reason,a.doctor_id,d.name AS doctor,d.speciality,p.name AS patient "
        "FROM appointments a JOIN doctors d ON d.id=a.doctor_id JOIN users p ON p.id=a.patient_id " + where + " ORDER BY a.start", args).fetchall()
    return [dict(r) for r in rows]


def label(s):
    return S.full(S.parse(s)) if s else ""


def history(conn, ids):
    out = {i: [] for i in ids}
    if not ids:
        return out
    q = ",".join("?" * len(ids))
    for r in conn.execute(f"SELECT * FROM changelog WHERE appointment_id IN ({q}) ORDER BY id", list(ids)):
        a, o, n = r["action"], r["old_start"], r["new_start"]
        if a == "RESCHEDULED":
            txt = f"Rescheduled from {S.short(S.parse(o))} to {S.short(S.parse(n))} by {r['by_role']}"
        elif a == "CANCELLED":
            txt = f"Cancelled ({S.short(S.parse(o))}) by {r['by_role']}"
        else:
            txt = f"Booked for {S.short(S.parse(n))}" + ("" if r["by_role"] == "seed" else f" by {r['by_role']}")
        out[r["appointment_id"]].append({"action": a, "text": txt, "at": r["at"]})
    return out


@app.get("/api/appointments")
@need()
def appointments(conn, u):
    if u["role"] == "patient":
        rows = appt_rows(conn, "WHERE a.patient_id=?", (u["id"],))
    else:
        w, args = [], []
        if u["role"] == "doctor":
            w.append("a.doctor_id=?"); args.append(u["doctor_id"])
        elif request.args.get("doctor"):
            w.append("a.doctor_id=?"); args.append(int(request.args["doctor"]))
        if request.args.get("date"):
            w.append("a.start LIKE ?"); args.append(request.args["date"] + "%")
        if request.args.get("status"):
            w.append("a.status=?"); args.append(request.args["status"])
        rows = appt_rows(conn, ("WHERE " + " AND ".join(w)) if w else "", tuple(args))
    hist = history(conn, [r["id"] for r in rows])
    for r in rows:
        s = S.parse(r["start"])
        r["label"], r["day"], r["time"] = S.full(s), S.day_long(s.date()), S.hhmm(s.time())
        r["history"] = hist[r["id"]]
        r["upcoming"] = r["status"] == "BOOKED" and s > config.CLINIC_NOW
        if u["role"] == "patient":
            del r["patient"]
    resp = {"appointments": rows}
    if u["role"] != "patient":
        resp["doctors"] = [{"id": d["id"], "name": d["name"]} for d in DB.doctors(conn).values()]
        recent = conn.execute("SELECT c.*, a.doctor_id FROM changelog c JOIN appointments a ON a.id=c.appointment_id ORDER BY c.id DESC LIMIT 12").fetchall()
        resp["recent_changes"] = [{"text": history_line(r), "at": r["at"]} for r in recent if u["role"] == "admin" or r["doctor_id"] == u["doctor_id"]]
    return jsonify(resp)


def history_line(r):
    who = r["by_role"]
    a = r["action"]
    pat = ""
    if a == "RESCHEDULED":
        return f"Rescheduled from {S.short(S.parse(r['old_start']))} to {S.short(S.parse(r['new_start']))} by {who}"
    if a == "CANCELLED":
        return f"Cancelled {S.short(S.parse(r['old_start']))} by {who}"
    return f"Booked {S.short(S.parse(r['new_start']))}" + ("" if who == "seed" else f" by {who}")


@app.get("/api/doctors")
@need()
def doctors(conn, u):
    return jsonify(doctors=[{"id": d["id"], "name": d["name"], "speciality": d["speciality"], "days": S.days_text(d), "hours": S.hours_text(d)}
                            for d in DB.doctors(conn).values()])


# ---------- chat ----------
def save_msg(conn, uid, role, text, payload=None):
    cur = conn.execute("INSERT INTO messages(user_id,role,text,payload,created_at) VALUES(?,?,?,?,?)",
                       (uid, role, text, json.dumps(payload) if payload else None, DB.now_iso()))
    return cur.lastrowid


@app.get("/api/chat/history")
@need("patient")
def chat_history(conn, u):
    out = []
    for r in conn.execute("SELECT * FROM messages WHERE user_id=? ORDER BY id", (u["id"],)):
        p = json.loads(r["payload"]) if r["payload"] else {}
        m = {"role": r["role"], "text": r["text"], **{k: v for k, v in p.items() if k in ("card", "chips", "success", "error", "emergency", "declined")}}
        if m.get("card"):
            st = conn.execute("SELECT status FROM pending WHERE token=?", (m["card"]["token"],)).fetchone()
            m["card"]["status"] = st["status"] if st else "SUPERSEDED"
        out.append(m)
    return jsonify(messages=out)


def ndjson(o):
    return json.dumps(o) + "\n"


def finish(conn, u, reply):
    save_msg(conn, u["id"], "assistant", reply["text"], {k: v for k, v in reply.items() if k != "text"})
    return {"type": "reply", "message": {"role": "assistant", **reply}}


@app.post("/api/chat")
@need("patient")
def chat(conn_, u):
    text = str((request.get_json(silent=True) or {}).get("message", "")).strip()[:500]
    if not text:
        return jsonify(error="Please type a message."), 400
    uid = u["id"]

    def gen():
        conn = DB.connect()
        try:
            save_msg(conn, uid, "user", text)
            reply = None
            try:
                for kind, val in assistant.handle(conn, u, text):
                    if kind == "progress":
                        yield ndjson({"type": "progress", "text": val})
                        time.sleep(config.PROGRESS_DELAY)
                    else:
                        reply = val
            except Exception:
                log.exception("assistant failed")
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                reply = {"text": "Something went wrong on our side, and nothing was changed. Please try again.", "error": True}
            yield ndjson(finish(conn, u, reply))
        finally:
            conn.close()
    return Response(stream_with_context(gen()), mimetype="application/x-ndjson", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/chat/decision")
@need("patient")
def chat_decision(conn, u):
    data = request.get_json(silent=True) or {}
    dec = "confirm" if data.get("decision") == "confirm" else "cancel"
    save_msg(conn, u["id"], "user", "✔ Confirm" if dec == "confirm" else "✖ Cancel")
    reply = None
    try:
        for kind, val in assistant.decision(conn, u, str(data.get("token", "")), dec):
            if kind == "reply":
                reply = val
    except Exception:
        log.exception("decision failed")
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        reply = {"text": "Something went wrong on our side, and nothing was changed. Please try again.", "error": True}
    return jsonify(finish(conn, u, reply))


# ---------- reception ----------
@app.post("/api/admin/reset")
@need("admin")
def reset(conn, u):
    DB.reset_demo(conn)
    return jsonify(ok=True, message="Demo data reset to the 3 seeded appointments.")


if __name__ == "__main__":
    import os
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), threaded=True)
