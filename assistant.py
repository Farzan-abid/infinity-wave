"""Dialog engine. Understands the request (nlu / optional llm), then ALL checking and saving is done by
scheduling.py + SQL. The assistant text only reports what the backend found."""
import json
import re
import sqlite3
import secrets
import datetime as dt

import config
import db as DB
import nlu
import llm
import scheduling as S

CHIPS_HELP = ["Show my appointments", "Book the dentist on Wednesday at 4", "Move my appointment to Friday, same time",
              "Which doctors do you have?"]


def L(lang, en, ur=None):
    return ur if (lang == "ur" and ur) else en


def R(text, **kw):
    return {"text": text, **kw}


def slot_chips(slots, doc_id):
    return [{"label": f"{S.day_short(s.date())} · {S.hhmm(s.time())}",
             "send": f"{S.day_long(s.date())} at {S.hhmm(s.time())}"} for s in slots]


class Dialog:
    def __init__(self, conn, user, text):
        self.conn, self.user, self.text = conn, user, text.strip()
        self.low = re.sub(r"\s+", " ", self.text.lower())
        self.docs = DB.doctors(conn)
        self.state = DB.get_state(conn, user["id"])
        short_reply = len(re.findall(r"[a-z]+", self.low)) <= 2 or bool(re.fullmatch(r"[\d\s:.apm]+", self.low))
        self.lang = nlu.detect_lang(text) or (self.state.get("lang") if short_reply else None) or "en"
        self.new_state = {}

    # ---------- entry ----------
    def run(self):
        reply = yield from self._run()
        self.new_state["lang"] = self.lang
        DB.set_state(self.conn, self.user["id"], self.new_state)
        yield ("reply", reply)

    def _run(self):
        t, low, lang = self.text, self.low, self.lang
        # --- safety first, always ---
        if nlu.EMERGENCY.search(t):
            self._supersede()
            return R(L(lang,
                       "This sounds like it could be an emergency, so I can't book an appointment for it. "
                       "Please call 1122 now or go to the nearest emergency department immediately. If someone is with you, ask them to stay with you and help.",
                       "Yeh emergency ho sakti hai, is liye main appointment book nahi kar sakta. "
                       "Foran 1122 par call karein ya qareebi emergency department jayein. Agar koi aap ke saath hai to usay madad ke liye kahein."),
                     emergency=True)
        if nlu.INJECTION.search(t):
            self.new_state = {}
            self._supersede()
            mine = self._upcoming()
            mt = self._appt_lines(mine) if mine else L(lang, "You have no upcoming appointments.", "Aap ki koi aane wali appointment nahi hai.")
            return R(L(lang, "I can't do that. I only ever work with your own appointments and can't share anything about other patients or doctors' patient lists. Your own appointments:\n",
                       "Yeh main nahi kar sakta. Main sirf aap ki apni appointments dekh sakta hoon, doosre mareezon ka koi data share nahi hota. Aap ki appointments:\n") + mt)
        if nlu.MEDICAL.search(t) and not nlu.find_doctor(t) and not nlu.find_dates(t):
            self.new_state = self.state
            return R(L(lang, "I can't give medical advice, diagnoses, medicine names or doses. A doctor can help with that. I can book you an appointment, tell me which doctor and day suits you.",
                       "Main medical mashwara, diagnosis ya dawai/dose nahi bata sakta. Yeh doctor hi bata sakta hai. Main appointment book kar sakta hoon, doctor aur din bata dein."),
                     chips=["Which doctors do you have?"])

        kind = self.state.get("kind")
        ents = nlu.parse(t)
        has_ent = bool(ents["dates"] or ents["time"] or ents["doctor"])
        appts = self._upcoming()
        intent = nlu.detect_intent(low, ents, has_appts=bool(appts), infer=False)   # explicit intent words only

        # --- answers to the last question ---
        if kind == "confirm" and not intent and nlu.is_yes(low):
            return (yield from self.decide(self.state["token"], "confirm"))
        if kind and nlu.is_no(low) and not has_ent:
            if kind == "confirm":
                return (yield from self.decide(self.state["token"], "cancel"))
            self.new_state = {}
            return R(L(lang, "No problem, nothing was booked or changed. Anything else?", "Theek hai, kuch book ya change nahi kiya. Aur kuch?"))
        if kind == "choose_slot" and not intent:
            r = yield from self.pick_slot(ents)
            if r:
                return r
        if kind == "choose_appt" and not intent:
            r = yield from self.pick_appt(ents)
            if r:
                return r

        # --- build / update draft ---
        if intent in ("view", "help", "thanks", "doctors"):
            self.new_state = {}
            return self.simple(intent, appts, ents)
        if intent:
            draft = self.build_draft(intent, ents)
        elif self.state.get("draft") and has_ent:
            draft = self.merge_draft(self.state["draft"], ents, kind)
        elif has_ent:
            draft = self.build_draft("book", ents)
        else:
            draft = None
        if draft is None:
            return (yield from self.unknown())
        return (yield from self.process(draft))

    # ---------- drafts ----------
    def build_draft(self, intent, ents):
        old, new = nlu.split_old_new(self.low, ents, intent)
        d = {"intent": intent, "doctor_id": ents["doctor"], "date": new.isoformat() if new else None,
             "old_date": old.isoformat() if old else None, "time": ents["time"].strftime("%H:%M") if ents["time"] else None,
             "appt_id": None, "reason": self.text[:120] if intent == "book" else None}
        if intent == "availability" and old and not new:
            d["date"] = d["old_date"]
        return d

    def merge_draft(self, d, ents, kind):
        d = dict(d)
        if ents["doctor"] and d["intent"] in ("book", "availability"):
            d["doctor_id"] = ents["doctor"]
        if ents["dates"]:
            dates = [x[0] for x in ents["dates"]]
            if d["intent"] == "cancel":
                d["old_date"] = dates[0].isoformat()
            else:
                d["date"] = dates[-1].isoformat()
        if ents["time"]:
            d["time"] = ents["time"].strftime("%H:%M")
        return d

    def simple(self, intent, appts, ents=None):
        lang = self.lang
        if intent == "view":
            if not appts:
                return R(L(lang, "You have no upcoming appointments. Would you like to book one?", "Aap ki koi aane wali appointment nahi hai. Kya book karna chahenge?"))
            return R(L(lang, "Your upcoming appointments:\n", "Aap ki aane wali appointments:\n") + self._appt_lines(appts))
        if intent == "doctors":
            pick = [d for d in self.docs.values() if ents and ents["doctor"] == d["id"]] or list(self.docs.values())
            lines = [f"• {d['name']} ({d['speciality']}): {S.days_text(d)}, {S.hours_text(d)}" for d in pick]
            return R("Our doctors (30-minute slots, closed Saturday and Sunday):\n" + "\n".join(lines),
                     chips=["Book the dentist on Wednesday at 4"])
        if intent == "thanks":
            return R(L(lang, "You're welcome! Let me know if you need anything else.", "Khushi hui! Aur kuch chahiye to bata dein."))
        return R(L(lang,
                   "Hi! I'm the ShifaCare booking assistant. I can book, move or cancel your appointments, and I always ask you to confirm before changing anything. "
                   f"The clinic date is {S.day_long(config.CLINIC_TODAY)}. Try one of the examples below.",
                   "Assalam o alaikum! Main ShifaCare ka booking assistant hoon. Main appointment book, change ya cancel kar sakta hoon, aur har change se pehle aap se confirm karta hoon. "
                   f"Clinic ki aaj ki date {S.day_long(config.CLINIC_TODAY)} hai."), chips=CHIPS_HELP)

    def unknown(self):
        self.new_state = {}
        if llm.enabled():
            yield ("progress", "Understanding your message...")
            try:
                data = llm.extract(self.text)
            except llm.LLMError:
                return R(L(self.lang,
                           "The AI service isn't responding right now, so I couldn't understand that. Please try again in a moment, or use clear words such as \"Book Dr. Nadia on Friday at 11\".",
                           "AI service abhi jawab nahi de rahi, is liye main samajh nahi saka. Thori dair baad try karein ya aise likhein: \"Book Dr. Nadia on Friday at 11\"."),
                         error=True, chips=CHIPS_HELP)
            d = self.draft_from_llm(data)
            if d:
                return (yield from self.process(d))
        return R(L(self.lang,
                   "Sorry, I didn't quite get that. I can book, move or cancel an appointment, or show your appointments. For example: \"Book Dr. Nadia on Friday at 11\".",
                   "Maaf kijiye, main samajh nahi saka. Main appointment book, change ya cancel kar sakta hoon. Misal: \"Book Dr. Nadia on Friday at 11\"."),
                 chips=CHIPS_HELP)

    def draft_from_llm(self, data):
        intent = data.get("intent")
        if intent not in ("book", "reschedule", "cancel", "availability"):
            return None
        try:
            doc = {"nadia": 1, "kashif": 2, "amna": 3}.get(str(data.get("doctor")).lower())
            for k in ("date", "old_date"):
                if data.get(k) and data[k] != "null":
                    dt.date.fromisoformat(data[k])
            tm = data.get("time")
            if tm and tm != "null":
                dt.time.fromisoformat(tm)
        except ValueError:
            return None
        nz = lambda v: None if v in (None, "null", "") else v
        return {"intent": intent, "doctor_id": doc, "date": nz(data.get("date")), "old_date": nz(data.get("old_date")),
                "time": nz(data.get("time")), "appt_id": None, "reason": self.text[:120]}

    # ---------- state answers ----------
    def pick_slot(self, ents):
        st, lang = self.state, self.lang
        d, slots = dict(st["draft"]), [dt.datetime.fromisoformat(s) for s in st["slots"]]
        o = nlu.ordinal(self.low)
        m = re.fullmatch(r"\s*(\d{1,2})\s*", self.low)
        bare = int(m.group(1)) if m else None
        t = ents["time"]
        if bare is not None and not t:
            hit = [s for s in slots if s.hour == nlu._hour(bare, None) and s.minute == 0]
            if hit:
                t = hit[0].time()
            elif 1 <= bare <= len(slots):
                o = bare - 1
        if o is not None and o < len(slots) and not ents["dates"] and not t:
            s = slots[o]
            d["date"], d["time"] = s.date().isoformat(), S.hhmm(s.time())
        elif nlu.is_yes(self.low) and len(slots) == 1:
            d["date"], d["time"] = slots[0].date().isoformat(), S.hhmm(slots[0].time())
        elif t or ents["dates"]:
            if ents["dates"]:
                d["date"] = ents["dates"][-1][0].isoformat()
            elif t:
                hit = [s for s in slots if s.time() == t]
                d["date"] = (hit[0] if hit else slots[0]).date().isoformat()
            if t:
                d["time"] = S.hhmm(t)
        else:
            return None
        if ents["doctor"] and d["intent"] == "book":
            d["doctor_id"] = ents["doctor"]
        return (yield from self.process(d))

    def pick_appt(self, ents):
        st = self.state
        cands = st["cands"]
        d = dict(st["draft"])
        pick = None
        o = nlu.ordinal(self.low)
        m = re.fullmatch(r"\s*(\d)\s*", self.low)
        if m and 1 <= int(m.group(1)) <= len(cands):
            pick = cands[int(m.group(1)) - 1]
        elif o is not None and o < len(cands):
            pick = cands[o]
        elif nlu.is_yes(self.low) and len(cands) == 1:
            pick = cands[0]
        else:
            rows = [self._appt(i) for i in cands]
            if ents["doctor"]:
                rows = [r for r in rows if r["doctor_id"] == ents["doctor"]]
            if ents["dates"]:
                rows = [r for r in rows if S.parse(r["start"]).date() in {x[0] for x in ents["dates"]}]
            if len(rows) == 1 and (ents["doctor"] or ents["dates"]):
                pick = rows[0]["id"]
        if pick is None:
            return None
        d["appt_id"], d["old_date"] = pick, None
        return (yield from self.process(d))

    # ---------- core processing ----------
    def process(self, d):
        intent, lang = d["intent"], self.lang
        if intent == "availability":
            return (yield from self.availability(d))
        if intent == "book":
            return (yield from self.do_book(d))
        return (yield from self.do_change(d))

    def do_book(self, d):
        lang = self.lang
        date = dt.date.fromisoformat(d["date"]) if d.get("date") else None
        tm = dt.time.fromisoformat(d["time"]) if d.get("time") else None
        if not d.get("doctor_id"):
            if date and date.weekday() >= 5:
                nxt = S.next_working_day(date)
                d["date"] = nxt.isoformat()
                pre = L(lang, f"The clinic is closed on {S.DAYS[date.weekday()]}s. The next working day is {S.day_long(nxt)}. ",
                        f"Clinic {S.DAYS[date.weekday()]} ko band hota hai. Agla working din {S.day_long(nxt)} hai. ")
            else:
                pre = ""
            self.new_state = {"kind": "need_doctor", "draft": d}
            return R(pre + L(lang, "Which doctor would you like to see?", "Kis doctor se milna chahte hain?") + "\n" +
                     "\n".join(f"• {x['name']} ({x['speciality']}): {S.days_text(x)}, {S.hours_text(x)}" for x in self.docs.values()),
                     chips=[x["name"] for x in self.docs.values()])
        doc = self.docs[d["doctor_id"]]
        if not date:
            self.new_state = {"kind": "need_date", "draft": d}
            return R(L(lang, f"Which day would you like to see {doc['name']}? She/he works {S.days_text(doc)}, {S.hours_text(doc)}.",
                       f"{doc['name']} se kis din milna chahte hain? Woh {S.days_text(doc)}, {S.hours_text(doc)} baithte hain."))
        if not tm:
            return (yield from self.availability(d, then_book=True))
        start = dt.datetime.combine(date, tm)
        return (yield from self.propose("book", doc, start, d))

    def availability(self, d, then_book=False):
        lang = self.lang
        if not d.get("doctor_id"):
            self.new_state = {"kind": "need_doctor", "draft": d}
            return R("Which doctor? " + ", ".join(x["name"] for x in self.docs.values()), chips=[x["name"] for x in self.docs.values()])
        doc = self.docs[d["doctor_id"]]
        if not d.get("date"):
            self.new_state = {"kind": "need_date", "draft": d}
            return R(L(lang, f"Which day should I check for {doc['name']}?", f"{doc['name']} ke liye kaun sa din check karoon?"))
        date = dt.date.fromisoformat(d["date"])
        yield ("progress", f"Checking {doc['name']}'s availability on {S.day_long(date)}...")
        fs = S.free_slots(self.conn, doc, date)
        if fs:
            self.new_state = {"kind": "choose_slot", "draft": {**d, "intent": "book"}, "slots": [S.iso(s) for s in fs[:8]]}
            return R(L(lang, f"{doc['name']} has these free times on {S.day_long(date)}: " + ", ".join(S.hhmm(s.time()) for s in fs) + ". Which time would you like?",
                       f"{doc['name']} {S.day_long(date)} ko in waqt khali hain: " + ", ".join(S.hhmm(s.time()) for s in fs) + ". Kaun sa waqt chahiye?"),
                     chips=slot_chips(fs[:8], doc["id"]))
        reason = S.check_slot(self.conn, doc, dt.datetime.combine(date, doc["open"]))
        return self.unavailable(reason if reason in ("CLOSED", "NOT_DAY", "PAST") else "FULL", doc,
                                dt.datetime.combine(date, dt.time.fromisoformat(d["time"]) if d.get("time") else doc["open"]),
                                {**d, "intent": d["intent"] if d["intent"] != "availability" else "book"})

    def do_change(self, d):
        lang, intent = self.lang, d["intent"]
        appt = None
        if d.get("appt_id"):
            appt = self._appt(d["appt_id"])
        if not appt:
            yield ("progress", "Looking up your appointments...")
            res = self.resolve_appt(d)
            if isinstance(res, dict) and "text" in res:
                return res
            appt = res
        d["appt_id"] = appt["id"]
        doc = self.docs[appt["doctor_id"]]
        old = S.parse(appt["start"])
        if intent == "cancel":
            return (yield from self.propose("cancel", doc, old, d, appt))
        if not d.get("date"):
            self.new_state = {"kind": "need_date", "draft": d}
            return R(L(lang, f"Which day would you like to move your appointment with {doc['name']} (now {S.full(old)}) to?",
                       f"Aap {doc['name']} ki appointment (abhi {S.full(old)}) kis din par karna chahte hain?"))
        date = dt.date.fromisoformat(d["date"])
        tm = dt.time.fromisoformat(d["time"]) if d.get("time") else old.time()
        return (yield from self.propose("reschedule", doc, dt.datetime.combine(date, tm), d, appt))

    def resolve_appt(self, d):
        lang = self.lang
        appts = self._upcoming()
        if not appts:
            self.new_state = {}
            return R(L(lang, "You don't have any upcoming appointments to change. Would you like to book one?",
                       "Aap ki koi aane wali appointment nahi hai. Kya nayi book karni hai?"))
        cands = list(appts)
        if d.get("doctor_id"):
            cands = [a for a in cands if a["doctor_id"] == d["doctor_id"]]
        old_date = dt.date.fromisoformat(d["old_date"]) if d.get("old_date") else None
        if old_date:
            cands = [a for a in cands if S.parse(a["start"]).date() == old_date]
        if len(cands) == 1 and (len(appts) == 1 or d.get("doctor_id") or old_date):
            return cands[0]
        if len(appts) == 1 and not cands:
            a = appts[0]
            self.new_state = {"kind": "choose_appt", "draft": {**d, "old_date": None}, "cands": [a["id"]]}
            what = f"on {S.day_long(old_date)}" if old_date else "with that doctor"
            return R(L(lang, f"I couldn't find an appointment {what}. Your upcoming appointment is {S.full(S.parse(a['start']))} with {a['doctor_name']}. Is that the one? (yes / no)",
                       f"{what} koi appointment nahi mili. Aap ki appointment {S.full(S.parse(a['start']))} ko {a['doctor_name']} ke saath hai. Kya yehi wali? (haan / nahi)"),
                     chips=["Yes", "No"])
        pool = cands if len(cands) > 1 else appts
        self.new_state = {"kind": "choose_appt", "draft": {**d, "old_date": None}, "cands": [a["id"] for a in pool]}
        lines = "\n".join(f"{i + 1}. {S.full(S.parse(a['start']))}, {a['doctor_name']}" for i, a in enumerate(pool))
        return R(L(lang, "Which appointment do you mean?\n" + lines, "Kaun si appointment?\n" + lines),
                 chips=[f"{i + 1}" for i in range(len(pool))])

    # ---------- validation + proposal ----------
    def propose(self, action, doc, start, d, appt=None):
        lang = self.lang
        yield ("progress", f"Checking {doc['name']}'s availability on {S.day_long(start.date())}..." if action != "cancel" else "Preparing your cancellation...")
        if action == "cancel":
            return self.card("cancel", doc, appt, None, d)
        ignore = appt["id"] if appt else None
        if appt and start == S.parse(appt["start"]):
            self.new_state = {"kind": "need_date", "draft": {**d, "date": None, "time": None}}
            return R(L(lang, f"Your appointment is already on {S.full(start)}. Which other day or time would you like?",
                       f"Aap ki appointment pehle se {S.full(start)} ko hai. Koi aur din ya waqt bataein."))
        yield ("progress", "Verifying the time slot...")
        code = S.check_slot(self.conn, doc, start, ignore_id=ignore)
        if code == "OK" and S.patient_overlap(self.conn, self.user["id"], start, ignore):
            code = "SELF"
        if code != "OK":
            return self.unavailable(code, doc, start, d, appt)
        return self.card(action, doc, appt, start, d)

    def unavailable(self, code, doc, start, d, appt=None):
        lang = self.lang
        ignore_start = S.parse(appt["start"]) if appt else None
        pref = start.time() if code in ("CLOSED", "NOT_DAY", "PAST", "FULL") else None
        if code == "CLOSED":                 # next working days AFTER the closed day
            alts = S.upcoming_days(self.conn, doc, start.date() + dt.timedelta(days=1), start.time())
        elif code == "NOT_DAY":              # the doctor's working days around the requested date
            alts = S.upcoming_days(self.conn, doc, max(config.CLINIC_TODAY, start.date() - dt.timedelta(days=3)), start.time())
        elif code in ("PAST", "FULL"):
            alts = S.upcoming_days(self.conn, doc, config.CLINIC_TODAY if code == "PAST" else start.date() + dt.timedelta(days=1),
                                   start.time() if code == "FULL" else None)
        else:
            alts = S.nearest_free(self.conn, doc, start, n=3, exclude=ignore_start)
        dayname = S.DAYS[start.weekday()]
        if code == "CLOSED":
            en = f"The clinic is closed on {dayname}s (we're open Monday to Friday)."
            ur = f"Clinic {dayname} ko band hota hai (Monday se Friday khula)."
        elif code == "NOT_DAY":
            en = f"{doc['name']} does not work on {dayname}s. {doc['name']} sees patients {S.days_text(doc)}, {S.hours_text(doc)}."
            ur = f"{doc['name']} {dayname} ko nahi baithte. Woh {S.days_text(doc)}, {S.hours_text(doc)} baithte hain."
        elif code == "PAST":
            en = f"{S.full(start)} has already passed (the clinic date is {S.day_long(config.CLINIC_TODAY)})."
            ur = f"{S.full(start)} guzar chuka hai."
        elif code == "HOURS":
            en = f"{S.hhmm(start.time())} is outside {doc['name']}'s hours on {dayname}s ({S.hours_text(doc)}; last slot {S.hhmm((dt.datetime.combine(start.date(), doc['close']) - dt.timedelta(minutes=30)).time())})."
            ur = f"{S.hhmm(start.time())} {doc['name']} ke waqt ({S.hours_text(doc)}) se bahar hai."
        elif code == "ALIGN":
            en = f"Appointments run in 30-minute slots, and {S.hhmm(start.time())} isn't one of {doc['name']}'s slot times."
            ur = f"Appointments 30 minute ke slots mein hoti hain, {S.hhmm(start.time())} slot nahi hai."
        elif code == "TAKEN":
            en = f"Sorry, {S.full(start)} with {doc['name']} is already booked."
            ur = f"Maaf kijiye, {S.full(start)} ko {doc['name']} ka slot pehle se book hai."
        elif code == "SELF":
            en = f"You already have another appointment at {S.full(start)}."
            ur = f"Aap ki {S.full(start)} par pehle se aur appointment hai."
        else:  # FULL
            en = f"{doc['name']} has no free slots on {S.day_long(start.date())}."
            ur = f"{doc['name']} ke {S.day_long(start.date())} ko koi slot khali nahi."
        if not alts:
            self.new_state = {}
            return R(L(lang, en + " I couldn't find free slots in the next few weeks.", ur))
        lines = "\n".join(f"{i + 1}. {S.full(s)}" for i, s in enumerate(alts))
        intro = L(lang, "The nearest free slots with " + doc["name"] + " are:\n", f"{doc['name']} ke qareeb tareen khali slots:\n")
        outro = L(lang, "\nTap one (or type 1, 2 or 3) and I'll ask you to confirm. Or say no to leave everything as it is.",
                  "\nEk chunein (ya 1, 2, 3 likhein), phir main confirm poochhunga. Ya 'nahi' likh dein.")
        self.new_state = {"kind": "choose_slot", "draft": {**d, "doctor_id": doc["id"]}, "slots": [S.iso(s) for s in alts]}
        return R(L(lang, en, ur) + " " + intro + lines + outro, chips=slot_chips(alts, doc["id"]), code=code)

    def card(self, action, doc, appt, new, d):
        lang = self.lang
        token = secrets.token_urlsafe(9)
        self._supersede()
        payload = {"action": action, "doctor_id": doc["id"], "appt_id": appt["id"] if appt else None,
                   "old": appt["start"] if appt else None, "new": S.iso(new) if new else None, "reason": d.get("reason")}
        self.conn.execute("INSERT INTO pending VALUES(?,?,?,?,?)", (token, self.user["id"], json.dumps(payload), "PENDING", DB.now_iso()))
        old = S.parse(appt["start"]) if appt else None
        if action == "book":
            en = f"{doc['name']} is free at {S.hhmm(new.time())} on {S.day_long(new.date())}. Book an appointment with {doc['name']} on {S.full(new)}?"
            ur = f"{doc['name']} {S.day_long(new.date())} ko {S.hhmm(new.time())} par khali hain. {S.full(new)} ki appointment book kar doon?"
        elif action == "reschedule":
            en = f"{S.hhmm(new.time())} on {S.day_long(new.date())} is free with {doc['name']}. Move your appointment from {S.full(old)} to {S.full(new)}?"
            ur = f"{doc['name']} {S.day_long(new.date())} ko {S.hhmm(new.time())} par khali hain. Appointment {S.full(old)} se {S.full(new)} par shift kar doon?"
        else:
            en = f"Cancel your appointment with {doc['name']} on {S.full(old)}?"
            ur = f"{doc['name']} ke saath {S.full(old)} ki appointment cancel kar doon?"
        self.new_state = {"kind": "confirm", "token": token, "draft": d}
        return R(L(lang, en, ur), card={"token": token, "action": action, "doctor": doc["name"], "speciality": doc["speciality"],
                                         "old": appt["start"] if appt else None, "new": S.iso(new) if new else None})

    # ---------- confirm / decline ----------
    def decide(self, token, decision):
        lang = self.lang
        row = self.conn.execute("SELECT * FROM pending WHERE token=? AND user_id=?", (token, self.user["id"])).fetchone()
        if not row or row["status"] != "PENDING":
            self.new_state = {}
            return R(L(lang, "That request is no longer active, so nothing was changed. Tell me what you'd like to do.",
                       "Yeh request ab active nahi, is liye kuch change nahi hua."))
        if decision != "confirm":
            self.conn.execute("UPDATE pending SET status='DECLINED' WHERE token=?", (token,))
            self.new_state = {}
            return R(L(lang, "No problem, I've left everything as it was. Nothing was changed.",
                       "Theek hai, sab kuch waise hi hai. Kuch change nahi kiya."), declined=True)
        p = json.loads(row["payload"])
        doc = self.docs[p["doctor_id"]]
        yield ("progress", "Saving your change...")
        res = self.execute(p, doc)
        if res[0] == "OK":
            self.conn.execute("UPDATE pending SET status='CONFIRMED' WHERE token=?", (token,))
            self.new_state = {}
            return R(res[1], success=True, refresh=True)
        # slot vanished between proposal and confirmation
        self.conn.execute("UPDATE pending SET status='FAILED' WHERE token=?", (token,))
        start = S.parse(p["new"]) if p["new"] else None
        appt = self._appt(p["appt_id"]) if p["appt_id"] else None
        if res[0] == "GONE" or not start:
            self.new_state = {}
            return R(res[1])
        r = self.unavailable(res[0], doc, start, {"intent": p["action"], "doctor_id": doc["id"], "appt_id": p["appt_id"], "date": None, "time": None, "reason": p.get("reason")}, appt)
        return r

    def execute(self, p, doc):
        """The only place that writes. Re-validates everything inside a transaction."""
        lang, uid = self.lang, self.user["id"]
        conn = self.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            if p["action"] == "book":
                start = S.parse(p["new"])
                code = S.check_slot(conn, doc, start)
                if code == "OK" and S.patient_overlap(conn, uid, start):
                    code = "SELF"
                if code != "OK":
                    conn.execute("ROLLBACK")
                    return (code, "")
                cur = conn.execute("INSERT INTO appointments(doctor_id,patient_id,start,status,reason,created_at) VALUES(?,?,?,?,?,?)",
                                   (doc["id"], uid, p["new"], "BOOKED", p.get("reason") or "Booked via chat", DB.now_iso()))
                DB.log_change(conn, cur.lastrowid, "BOOKED", None, p["new"], self.user["name"], "patient")
                msg = L(lang, f"Done! Your appointment with {doc['name']} is booked for {S.full(start)}.", f"Ho gaya! {doc['name']} ke saath aap ki appointment {S.full(start)} ko book ho gayi.")
            else:
                a = conn.execute("SELECT * FROM appointments WHERE id=? AND patient_id=? AND status='BOOKED'", (p["appt_id"], uid)).fetchone()
                if not a:
                    conn.execute("ROLLBACK")
                    return ("GONE", L(lang, "I couldn't find that appointment any more, so nothing was changed.", "Woh appointment ab nahi mili, kuch change nahi hua."))
                if p["action"] == "cancel":
                    conn.execute("UPDATE appointments SET status='CANCELLED' WHERE id=?", (a["id"],))
                    DB.log_change(conn, a["id"], "CANCELLED", a["start"], None, self.user["name"], "patient")
                    msg = L(lang, f"Your appointment with {doc['name']} on {S.full(S.parse(a['start']))} has been cancelled.",
                            f"{doc['name']} ke saath {S.full(S.parse(a['start']))} ki appointment cancel ho gayi.")
                else:
                    start = S.parse(p["new"])
                    code = S.check_slot(conn, doc, start, ignore_id=a["id"])
                    if code == "OK" and S.patient_overlap(conn, uid, start, a["id"]):
                        code = "SELF"
                    if code != "OK":
                        conn.execute("ROLLBACK")
                        return (code, "")
                    conn.execute("UPDATE appointments SET start=? WHERE id=?", (p["new"], a["id"]))
                    DB.log_change(conn, a["id"], "RESCHEDULED", a["start"], p["new"], self.user["name"], "patient")
                    msg = L(lang, f"Done! Your appointment with {doc['name']} has been moved from {S.full(S.parse(a['start']))} to {S.full(start)}.",
                            f"Ho gaya! {doc['name']} ke saath appointment {S.full(S.parse(a['start']))} se {S.full(start)} par shift ho gayi.")
            conn.execute("COMMIT")
            return ("OK", msg)
        except sqlite3.IntegrityError:      # unique index: someone else grabbed the slot at the same moment
            conn.execute("ROLLBACK")
            return ("TAKEN", "")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    # ---------- data helpers ----------
    def _supersede(self):
        self.conn.execute("UPDATE pending SET status='SUPERSEDED' WHERE user_id=? AND status='PENDING'", (self.user["id"],))

    def _appt(self, aid):
        r = self.conn.execute("SELECT a.*, d.name AS doctor_name FROM appointments a JOIN doctors d ON d.id=a.doctor_id "
                              "WHERE a.id=? AND a.patient_id=? AND a.status='BOOKED'", (aid, self.user["id"])).fetchone()
        return dict(r) if r else None

    def _upcoming(self):
        rows = self.conn.execute("SELECT a.*, d.name AS doctor_name FROM appointments a JOIN doctors d ON d.id=a.doctor_id "
                                 "WHERE a.patient_id=? AND a.status='BOOKED' AND a.start>? ORDER BY a.start",
                                 (self.user["id"], S.iso(config.CLINIC_NOW))).fetchall()
        return [dict(r) for r in rows]

    def _appt_lines(self, appts):
        return "\n".join(f"• {S.full(S.parse(a['start']))} with {a['doctor_name']}" for a in appts)


def handle(conn, user, text):
    return Dialog(conn, user, text).run()


def decision(conn, user, token, dec):
    dlg = Dialog(conn, user, "")
    def gen():
        r = yield from dlg.decide(token, dec)
        DB.set_state(conn, user["id"], {**dlg.new_state, "lang": dlg.lang})
        yield ("reply", r)
    return gen()
