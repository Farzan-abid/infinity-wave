"""Business rules. Everything that decides whether a slot is valid lives here, in code, never in AI text."""
import datetime as dt
import config

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


# ---------- formatting ----------
def day_long(d):          # Friday 18 December 2026
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]} {d.year}"


def day_short(d):         # Fri 18 Dec
    return f"{DAYS[d.weekday()][:3]} {d.day} {MONTHS[d.month - 1][:3]}"


def hhmm(t):
    return t.strftime("%H:%M")


def full(s):              # Friday 18 December 2026 at 11:00
    return f"{day_long(s.date())} at {hhmm(s.time())}"


def short(s):             # Fri 18 Dec 11:00
    return f"{day_short(s.date())} {hhmm(s.time())}"


def parse(s):
    return dt.datetime.fromisoformat(s)


def iso(s):
    return s.strftime("%Y-%m-%dT%H:%M")


def days_text(doc):
    return ", ".join(DAYS[i][:3] for i in doc["days"])


def hours_text(doc):
    return f"{hhmm(doc['open'])}-{hhmm(doc['close'])}"


# ---------- slots ----------
def day_slots(doc, d):
    """All slot starts a doctor offers on date d (empty if not a working day)."""
    if d.weekday() >= 5 or d.weekday() not in doc["days"]:
        return []
    out, cur = [], dt.datetime.combine(d, doc["open"])
    end = dt.datetime.combine(d, doc["close"])
    step = dt.timedelta(minutes=config.SLOT_MINUTES)
    while cur + step <= end:
        out.append(cur)
        cur += step
    return out


def booked_starts(conn, doc_id, d):
    rows = conn.execute("SELECT start FROM appointments WHERE doctor_id=? AND status='BOOKED' AND start LIKE ?",
                        (doc_id, d.isoformat() + "%"))
    return {parse(r["start"]) for r in rows}


def free_slots(conn, doc, d, ignore_start=None):
    taken = booked_starts(conn, doc["id"], d)
    return [s for s in day_slots(doc, d) if s > config.CLINIC_NOW and (s not in taken or s == ignore_start)]


def check_slot(conn, doc, start, ignore_id=None):
    """Return OK or a reason code. Used before every save."""
    if start <= config.CLINIC_NOW:
        return "PAST"
    if start.weekday() >= 5:
        return "CLOSED"
    if start.weekday() not in doc["days"]:
        return "NOT_DAY"
    mins = start.hour * 60 + start.minute
    o = doc["open"].hour * 60 + doc["open"].minute
    c = doc["close"].hour * 60 + doc["close"].minute
    if mins < o or mins + config.SLOT_MINUTES > c:
        return "HOURS"
    if (mins - o) % config.SLOT_MINUTES:
        return "ALIGN"
    row = conn.execute("SELECT id FROM appointments WHERE doctor_id=? AND start=? AND status='BOOKED' AND id IS NOT ?",
                       (doc["id"], iso(start), ignore_id)).fetchone()
    return "TAKEN" if row else "OK"


def patient_overlap(conn, patient_id, start, ignore_id=None):
    return conn.execute("SELECT id FROM appointments WHERE patient_id=? AND start=? AND status='BOOKED' AND id IS NOT ?",
                        (patient_id, iso(start), ignore_id)).fetchone() is not None


def nearest_free(conn, doc, target, n=3, exclude=None, ignore_id=None):
    """Free slots closest (in time) to the requested moment, same doctor, real data."""
    first = max(config.CLINIC_TODAY, target.date() - dt.timedelta(days=3))
    cands = []
    for off in range(0, 25):
        d = first + dt.timedelta(days=off)
        for s in free_slots(conn, doc, d):
            if s != exclude:
                cands.append(s)
    cands.sort(key=lambda s: (abs((s - target).total_seconds()), s))
    return sorted(cands[:n])


def upcoming_days(conn, doc, from_date, pref_time, n=3):
    """Next n working days of the doctor (from from_date), at the preferred time if free, else nearest that day."""
    out, d = [], from_date
    for _ in range(40):
        fs = free_slots(conn, doc, d)
        if fs:
            tgt = dt.datetime.combine(d, pref_time) if pref_time else fs[0]
            out.append(min(fs, key=lambda s: (abs((s - tgt).total_seconds()), s)))
            if len(out) == n:
                break
        d += dt.timedelta(days=1)
    return out


def next_working_day(d):
    d += dt.timedelta(days=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d
