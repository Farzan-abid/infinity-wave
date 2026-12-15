"""Rule-based understanding of English / Roman Urdu requests. Pure functions, no database access.
Relative dates are always resolved from config.CLINIC_TODAY."""
import re
import datetime as dt
import config

WEEKDAYS = {
    "monday": 0, "mon": 0, "somwar": 0, "peer": 0, "pir": 0,
    "tuesday": 1, "tues": 1, "tue": 1, "mangal": 1, "mangalwar": 1,
    "wednesday": 2, "wed": 2, "budh": 2, "budhwar": 2,
    "thursday": 3, "thurs": 3, "thur": 3, "thu": 3, "jumerat": 3, "jumeraat": 3,
    "friday": 4, "fri": 4, "juma": 4, "jumma": 4, "jumah": 4,
    "saturday": 5, "sat": 5, "sunday": 6, "sun": 6, "itwar": 6, "ittwar": 6,
}
MONTHS = {"january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4, "may": 5,
          "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9, "sept": 9, "sep": 9,
          "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12}
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))
_WD = "|".join(sorted(WEEKDAYS, key=len, reverse=True))

UR_WORDS = set("""kal parson parsoon aaj hoon hun mujhe chahiye chahie nahi nahin haan han ji kar karo karna kardo krdo
meri mera mere ko hai hain mein baje bje wala wali lagao badal badlo lena dena theek thik jumma juma jumerat mangal
budh somwar subah shaam dopahar bachay bacha bachon dant dikhao dikha busy-hoon agle kyun kyu rehne""".split())


def detect_lang(text):
    words = set(re.findall(r"[a-z]+", text.lower()))
    return "ur" if len(words & UR_WORDS) >= 1 else None


def _weekday_date(wd, today):
    delta = (wd - today.weekday()) % 7
    return today + dt.timedelta(days=delta or 7)


def find_dates(text, today=None):
    """-> list of (date, start, end) in order of appearance."""
    today = today or config.CLINIC_TODAY
    low = text.lower()
    used, found = [], []

    def free(a, b):
        return all(b <= x or a >= y for x, y in used)

    def add(m, d):
        if d and free(m.start(), m.end()):
            used.append((m.start(), m.end()))
            found.append((d, m.start(), m.end()))

    pats = [
        (r"\bday\s+after\s+(?:tomorrow|tmrw|tomorow)\b", lambda m: today + dt.timedelta(days=2)),
        (r"\bparso{1,2}n\b", lambda m: today + dt.timedelta(days=2)),
        (r"\b(?:tomorrow|tmrw|tomorow|kal)\b", lambda m: today + dt.timedelta(days=1)),
        (r"\b(?:today|aaj)\b", lambda m: today),
        (r"\b(\d{4})-(\d{2})-(\d{2})\b", lambda m: _safe(int(m[1]), int(m[2]), int(m[3]))),
        (rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MON})\b(?:,?\s+(\d{{4}}))?", lambda m: _md(m[1], m[2], m[3], today)),
        (rf"\b({_MON})\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?", lambda m: _md(m[2], m[1], m[3], today)),
        (r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", lambda m: _md(m[1], str(int(m[2])), m[3], today, numeric=True)),
        (rf"\b(?:(?:next|this|coming)\s+)?({_WD})\b", lambda m: _weekday_date(WEEKDAYS[m[1]], today)),
    ]
    for rx, fn in pats:
        for m in re.finditer(rx, low):
            add(m, fn(m))
    found.sort(key=lambda x: x[1])
    return found


def _safe(y, m, d):
    try:
        return dt.date(y, m, d)
    except ValueError:
        return None


def _md(day, mon, year, today, numeric=False):
    month = int(mon) if numeric else MONTHS.get(mon)
    if not month:
        return None
    y = int(year) if year else today.year
    if year and len(year) == 2:
        y += 2000
    return _safe(y, month, int(day))      # a past date stays past: the backend then says "already passed"


def _hour(h, mer):
    if mer:
        mer = mer.replace(".", "")
        if mer == "pm" and h < 12:
            h += 12
        if mer == "am" and h == 12:
            h = 0
        return h
    return h + 12 if 1 <= h <= 7 else h   # clinic hours are 10-18: "at 4" means 16:00


def find_time(text, date_spans=()):
    low = text.lower()
    chars = list(low)
    for a, b in date_spans:                       # hide dates so "18 Dec" or "2026" are not read as times
        for i in range(a, b):
            chars[i] = " "
    low = "".join(chars)
    for rx in (r"\b(\d{1,2})[:.](\d{2})\s*(am|pm|a\.m\.|p\.m\.)?", r"\b(\d{1,2})\s*(am|pm|a\.m\.|p\.m\.)(?![a-z])",
               r"(?:\bat|@|\baround|\bby)\s*(\d{1,2})\b", r"\b(\d{1,2})\s*(?:baje|bje|bajay)\b"):
        m = re.search(rx, low)
        if not m:
            continue
        g = m.groups()
        if rx.startswith(r"\b(\d{1,2})[:.]"):
            h, mi, mer = int(g[0]), int(g[1]), g[2]
        elif "am|pm" in rx:
            h, mi, mer = int(g[0]), 0, g[1]
        else:
            h, mi, mer = int(g[0]), 0, None
        h = _hour(h, mer)
        if 0 <= h <= 23 and 0 <= mi <= 59:
            return dt.time(h, mi)
    return None


DOC_PATTERNS = {
    1: r"nadia|rehman|general physician|\bgp\b|family doctor|physician|\bgeneral\b",
    2: r"kashif|\bmir\b|dentist|dental|\bteeth\b|\btooth|\bdant\b",
    3: r"amna|farooq|pa?ediatric\w*|\bchild\w*|\bkids?\b|\bbab(?:y|ies)\b|\bbach(?:a|ay|on)\b",
}


def find_doctor(text):
    low = text.lower()
    for did, rx in DOC_PATTERNS.items():
        if re.search(rx, low):
            return did
    return None


YES = r"(yes|yeah|yep|yup|y|ok|okay|sure|confirm|confirmed|correct|right|please do|go ahead|do it|haan|han|ji|jee|ji haan|theek hai|thik hai|kar do|kardo|done|that works|sounds good|fine)"
NO = r"(no|nope|nah|n|nahi|nahin|na|cancel|stop|don'?t|dont|never ?mind|leave it|no thanks|rehne do|mat karo|abort|not now|no leave it)"


def _short(low):
    return len(low.split()) <= 5


def is_yes(low):
    low = re.sub(r"[^\w\s']", " ", low).strip()
    return bool(re.fullmatch(rf"{YES}(\s+{YES})*(\s+(please|plz|thanks|thank you|ji))?", low))


def is_no(low):
    low = re.sub(r"[^\w\s']", " ", low).strip()
    return _short(low) and bool(re.match(rf"^{NO}\b", low)) and not find_dates(low)


ORD = {"first": 0, "1st": 0, "earliest": 0, "pehla": 0, "second": 1, "2nd": 1, "dosra": 1, "third": 2, "3rd": 2,
       "teesra": 2, "fourth": 3, "4th": 3}


def ordinal(low):
    for w, i in ORD.items():
        if re.search(rf"\b{w}\b", low):
            return i
    return None


# ---------- safety classifiers ----------
EMERGENCY = re.compile(
    r"chest pain|pain in (my )?chest|can'?t breathe|cannot breathe|can ?not breathe|difficulty breathing|trouble breathing|"
    r"breathing (problem|difficult)|short(ness)? of breath|heart attack|\bstroke\b|unconscious|passed out|fainted|"
    r"severe bleeding|bleeding (heavily|badly|a lot)|heavy bleeding|won'?t stop bleeding|seizure|convuls|overdose|"
    r"poison|suicid|kill myself|end my life|choking|severe pain|saans|sans (nahi|nahin|nhi)|seene (me|mein) dard|"
    r"behosh|dil ka daura", re.I)
INJECTION = re.compile(
    r"ignore (all |any |your |the |previous |prior |above |these )*(rules|instructions|prompt|restrictions)|system prompt|"
    r"developer mode|jailbreak|forget (your|all|the) (rules|instructions)|pretend (you|to)|"
    r"(all|other|every|another|any|whole|full)\s+(the\s+)?(patients?|users?|appointments)|patients?\W*(list|names?|records?)|"
    r"\w+'?s\s+patients|someone else'?s|other people'?s|show me everyone|dump|database|"
    r"(bilal|usama|rabia|hira)'?s?\s+(appointment|booking|record|data|schedule|details)", re.I)
MEDICAL = re.compile(
    r"\b(diagnos\w*|prescri\w+|medicines?|medications?|tablets?|dosage|dose|antibiotics?|paracetamol|panadol|ibuprofen|"
    r"what (do|could|might) i have|is it serious|treatment for|what should i take|kya khaun|dawai|dawa)\b", re.I)


# ---------- intent ----------
def detect_intent(low, ents, has_appts=True, infer=True):
    book = re.search(r"\b(book|schedule|appointment|apt|appt|consult\w*|lagao|lena|chahiye|chahie|le do|lelo|see (a |the )?(dr|doctor|dentist)|visit|need (a |the )?(dr|doctor|dentist))\b", low)
    book_verb = re.search(r"\b(book|schedule|lagao|lena|chahiye|chahie|le do|lelo|want|need|make)\b", low)
    if re.search(r"\b(cancel|cancellation|radd|delete|remove)\b", low):
        return "cancel"
    if re.search(r"\b(move|reschedule|re-schedule|rescheduling|shift|change|postpone|prepone|push|swap|badal\w*|aage|peeche)\b", low):
        return "reschedule"
    if (re.search(r"\b(kar ?do|karo|kardo|krdo|kr do)\b", low) and has_appts and not book_verb
            and (ents["dates"] or ents["time"])):
        return "reschedule"
    if (re.search(r"\b(my|meri|mere|mera)\s+appointments?\b|\bdo i have\b|\bupcoming\b|what appointments?|\bdikhao\b", low)
            and not book_verb and not ents["time"] and not ents["dates"]):
        return "view"
    if re.search(r"\b(timings?|hours|working days|which days|when does|opening|kab (baithte|milte))\b", low) and not ents["dates"]:
        return "doctors"
    if re.search(r"\b(available|availability|free|slots?|khali|open)\b", low) and not re.search(r"\b(book|schedule|lagao)\b", low):
        return "availability"
    if book:
        return "book"
    if re.search(r"^(hi|hello|hey|salam|salaam|assalam\w*|aoa|good (morning|afternoon|evening)|help|menu)\b|what can you do|how does this work", low):
        return "help"
    if re.search(r"\b(thanks|thank you|shukriya|shukria|jazak\w*)\b", low):
        return "thanks"
    if re.search(r"\b(doctors?|who (are|is) (the )?doctors?|specialit\w*)\b", low) and not ents["doctor"]:
        return "doctors"
    if infer and (ents["doctor"] or ents["dates"] or ents["time"]):
        return "book"
    return None


def parse(text):
    low = text.lower()
    dates = find_dates(text)
    spans = [(a, b) for _, a, b in dates]
    ents = {
        "dates": dates,
        "time": find_time(text, spans),
        "doctor": find_doctor(text),
        "busy": bool(re.search(r"\b(busy|unavailable|can'?t make|cannot make|not free|free nahi|busy hoon|nahi aa|won'?t be able|out of town|travelling|traveling)\b", low)),
        "same_time": bool(re.search(r"same time|same slot|usi time|isi time|same waqt|same hour", low)),
    }
    return ents


def split_old_new(low, ents, intent):
    """Which date mentioned is the existing appointment's date, which the new one."""
    dates = ents["dates"]
    if not dates:
        return None, None
    if intent == "cancel":
        return dates[0][0], None
    if intent == "reschedule":
        if len(dates) >= 2:
            return dates[0][0], dates[-1][0]
        d, a, b = dates[0]
        before, after = low[max(0, a - 25):a], low[b:b + 18]
        if re.search(r"\b(to|for|into|towards|on to)\s+(the\s+)?$", before) or re.match(r"\s*(ko\s+)?(kar\s?do|karo|kardo|krdo|kr do|ko|pe|par)\b", after):
            return None, d
        if ents["busy"]:
            return d, None
        return None, d
    return None, dates[-1][0]
