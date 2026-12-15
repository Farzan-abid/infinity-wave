# ShifaCare AI Clinic Booking Assistant

**Team:** _<team name / ID>_ · **Members:** _<4 names>_ · **University:** _<name>_
**Live link:** _<paste deployed URL>_ · **Demo video:** _<paste Drive link>_

A patient chats in plain language (English or Roman Urdu); the assistant understands the request, checks the real
schedule, shows what it found, and only books / reschedules / cancels after the patient presses **Confirm**.
Reception sees every appointment and a change history.

## Stack
Python 3 · Flask · SQLite (WAL, partial UNIQUE index) · vanilla HTML/CSS/JS (streamed chat via NDJSON) · pytest-style tests.
Optional LLM assist via any OpenAI-compatible API (OpenRouter free models work). **No AI key is needed to run the demo.**

## How the "AI only understands, backend decides" rule is enforced
| Layer | Does | File |
|---|---|---|
| Understanding | intent + entities (doctor, relative dates like *day after tomorrow / parson / next Monday*, times). Rule-based English + Roman Urdu, optional LLM fallback that returns JSON only | `nlu.py`, `llm.py` |
| Rules | working days/hours, 30-min grid, not in the past, slot free, no self-overlap, nearest free alternatives | `scheduling.py` |
| Saving | one function re-validates inside `BEGIN IMMEDIATE`; DB `UNIQUE(doctor_id,start) WHERE status='BOOKED'` blocks races | `assistant.py: execute`, `db.py` |
| Dialog | draft -> proposal card -> Confirm/Cancel; follow-ups ("11:30 is fine", "yes", "No, leave it") use saved chat state | `assistant.py` |

Every tool uses the logged-in user from the session, never a name typed in chat. Replies never mention other patients.
Safety: emergency keywords -> "call 1122" and no booking; prompt-injection / "show all patients" -> refusal + own appointments only;
no diagnosis or medicine advice.

## Features
Login (no signup/OTP) · patient chat + live "My appointments" · clinic date always visible · loading/progress messages
("Checking Dr. Nadia Rehman's availability on Friday 18 December 2026...") · confirm cards · double-booking blocked with
nearest free slots · reception table with doctor/date/status filters · **Reset demo data** · change history
("Rescheduled from Thu 17 Dec 11:00 ... by patient") · Roman Urdu replies · doctor logins (read-only own schedule) ·
clear errors incl. AI-service failure · data persists across refresh.

## Run locally
```bash
pip install -r requirements.txt
cp .env.example .env        # optional
python app.py               # http://localhost:5000
python tests/test_flow.py   # 11 end-to-end tests (judge scenarios, races, privacy, Roman Urdu)
```

## Environment variables (see `.env.example`)
`CLINIC_TODAY` (fixed demo date, the ONLY place it is set; default `2026-12-15`) · `CLINIC_NOW_TIME` (`09:00`) ·
`SECRET_KEY` · `DB_PATH` · `OPENROUTER_API_KEY`, `LLM_MODEL`, `LLM_BASE_URL` (all optional) · `PROGRESS_DELAY`.

## Demo logins (password `Demo123!` for all)
`reception@shifacare.example` · `bilal@` · `usama@` · `rabia@` · `hira@` · doctors `nadia@` / `kashif@` / `amna@` (all `@shifacare.example`)

## Deploy
Needs a host with a **persistent disk** because data is in SQLite: Render (disk at `/var/data`, see `render.yaml`) or Railway
(volume + `DB_PATH`). Start command is in `Procfile`. Run with **one gunicorn worker** (threads are fine). After deploying: open in
incognito and on mobile data, log in with every demo account, press *Reset demo data*.
Serverless hosts with ephemeral filesystems (e.g. plain Vercel functions) would lose data, so point `db.py` at Postgres (Supabase/Neon) first.

## Known limitations
- Understanding is keyword/regex based, so unusual phrasing may get "I didn't get that"; set `OPENROUTER_API_KEY` to let an LLM extract the fields (the backend still decides everything).
- SQLite is single-node. A bare weekday that equals today's weekday means next week ("Tuesday" on Tue 15 Dec = 22 Dec).
- Roman Urdu: common words/days only. Patients can't book on behalf of a named child (reason text only).
