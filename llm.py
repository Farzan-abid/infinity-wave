"""Optional LLM assist. The LLM ONLY extracts intent/entities as JSON; it never touches the database,
never decides availability and never writes the reply. If no key is set, the rule-based parser is used alone."""
import json
import re
import urllib.request
import config


class LLMError(Exception):
    pass


def enabled():
    return bool(config.LLM_API_KEY)


def extract(text, history=()):
    today = config.CLINIC_TODAY
    system = (
        "You extract a clinic-booking request as JSON. Today is "
        f"{today.strftime('%A')} {today.isoformat()}. Reply with JSON only: "
        '{"intent":"book|reschedule|cancel|view|availability|help|other","doctor":"nadia|kashif|amna|null",'
        '"date":"YYYY-MM-DD or null","old_date":"YYYY-MM-DD or null","time":"HH:MM 24h or null"}. '
        "Doctors: nadia=general physician, kashif=dentist, amna=paediatrician. 'date' is the NEW/target date, "
        "'old_date' the date of an existing appointment being moved or cancelled. Understand English and Roman Urdu. "
        "No explanations, no extra keys."
    )
    body = json.dumps({"model": config.LLM_MODEL, "temperature": 0, "max_tokens": 150,
                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": text[:500]}]}).encode()
    req = urllib.request.Request(config.LLM_BASE_URL.rstrip("/") + "/chat/completions", data=body, headers={
        "Authorization": f"Bearer {config.LLM_API_KEY}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            content = json.loads(r.read())["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", content, re.S)
        data = json.loads(m.group(0))
    except Exception as e:  # network, quota, bad JSON ...
        raise LLMError(str(e))
    return data
