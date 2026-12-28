"""
AxT Wirtschaftskalender – laeuft kostenlos ueber GitHub Actions.

Postet ueber einen Discord-Webhook (mit Ping der Rolle @News-Ping):
  - Sonntag 20:00  : alle Red-Folder-News der kommenden Woche
  - Taeglich 06:00 : alle Red-Folder-News von heute
  - 30 Min vorher  : Alert vor jeder Red-Folder-News

Datenquelle: oeffentlicher Wochen-Feed von Forex Factory.
Nur Python-Standardbibliothek, nichts zu installieren.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

# ------------------------------------------------------------
# EINSTELLUNGEN
# ------------------------------------------------------------
NEWS_CURRENCIES = {"USD"}          # z. B. {"USD", "EUR", "GBP"}
NEWS_IMPACTS = {"High"}            # "High" = Red Folder, mit "Medium" auch orange
SHOW_BANK_HOLIDAYS = True          # Feiertage (graue Folder) in den Uebersichten zeigen
REMINDER_MINUTES = 30              # Alert so viele Minuten vorher
DAILY_TIME = (6, 0)                # Tagesuebersicht 06:00
WEEKLY_DAY = 6                     # 0 = Montag ... 6 = Sonntag
WEEKLY_TIME = (20, 0)              # Wochenuebersicht Sonntag 20:00
CATCH_UP_MINUTES = 120             # Uebersicht hoechstens so viel spaeter nachholen

FLAGS = {"USD": "🇺🇸", "EUR": "🇪🇺", "GBP": "🇬🇧", "JPY": "🇯🇵", "CHF": "🇨🇭",
         "CAD": "🇨🇦", "AUD": "🇦🇺", "NZD": "🇳🇿", "CNY": "🇨🇳"}

# ------------------------------------------------------------
# AB HIER NICHTS AENDERN NOETIG
# ------------------------------------------------------------
WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "")
ROLE_ID = os.environ.get("NEWS_ROLE_ID", "").strip()
TEST_MODE = os.environ.get("TEST_MODE", "").lower() == "true"

FF_URLS = ["https://nfs.faireconomy.media/ff_calendar_thisweek.json",
           "https://nfs.faireconomy.media/ff_calendar_nextweek.json"]
FEED_REFRESH_MINUTES = 60          # Feed hoechstens 1x pro Stunde laden
TZ = ZoneInfo("Europe/Berlin")
STATE_FILE = Path(__file__).with_name("state.json")
WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
DISCORD_LIMIT = 1900
FOOTER = "⚠️ Rund um diese Termine kann der Markt stark schwanken. Keine Anlageberatung."


# ---------------- Zustand (wird im Repo gespeichert) ----------------

def load_state() -> dict:
    try:
        s = json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        s = {}
    s.setdefault("reminded", [])
    s.setdefault("daily_date", "")
    s.setdefault("weekly_date", "")
    s.setdefault("feed_fetched", "")
    s.setdefault("events", [])
    return s


def save_state(s: dict) -> None:
    s["reminded"] = s["reminded"][-300:]
    STATE_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=1))


# ---------------- Feed ----------------

def http_get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "AxT-News/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, ValueError, TimeoutError) as exc:
        print(f"[Feed] {url} nicht geladen: {exc}")
        return None


def fetch_events():
    """Laedt diese + naechste Woche, filtert Red Folder. None = Fehler."""
    merged, ok = {}, False
    for url in FF_URLS:
        raw = http_get_json(url)
        if raw is None:
            continue
        ok = True
        for e in raw:
            holiday = e.get("impact") == "Holiday"
            if e.get("country") not in NEWS_CURRENCIES:
                continue
            if not (e.get("impact") in NEWS_IMPACTS or (holiday and SHOW_BANK_HOLIDAYS)):
                continue
            try:
                when = datetime.fromisoformat(e["date"]).astimezone(TZ)
            except (KeyError, ValueError):
                continue
            key = f'{e.get("country")}|{e.get("title")}|{e["date"]}'
            merged[key] = {"key": key, "title": e.get("title", "?"),
                           "country": e.get("country", ""), "when": when.isoformat(),
                           "forecast": e.get("forecast") or "–",
                           "previous": e.get("previous") or "–",
                           "holiday": holiday}
        time.sleep(2)
    if not ok:
        return None
    return sorted(merged.values(), key=lambda x: x["when"])


def when(e) -> datetime:
    return datetime.fromisoformat(e["when"]).astimezone(TZ)


# ---------------- Nachrichten ----------------

def role() -> str:
    return f"<@&{ROLE_ID}>" if ROLE_ID else ""


def is_holiday(e) -> bool:
    return bool(e.get("holiday"))


def event_line(e, with_date: bool = False) -> str:
    ts = int(when(e).timestamp())
    if is_holiday(e):
        day = f"{WEEKDAYS[when(e).weekday()]}, {when(e):%d.%m.} · " if with_date else ""
        return (f"🏦 {day}ganztägig · {FLAGS.get(e['country'], '🌐')} **{e['country']} · {e['title']}**\n"
                f"　Banken geschlossen, geringe Liquidität möglich")
    stamp = f"<t:{ts}:f>" if with_date else f"<t:{ts}:t>"   # f = Datum + Uhrzeit
    return (f"🔴 {stamp} · {FLAGS.get(e['country'], '🌐')} **{e['country']} · {e['title']}**\n"
            f"　Prognose: `{e['forecast']}` · Vorher: `{e['previous']}`")


def split_messages(header: str, blocks: list) -> list:
    msgs, cur = [], header
    for b in blocks + [FOOTER]:
        if len(cur) + len(b) + 2 > DISCORD_LIMIT:
            msgs.append(cur)
            cur = ""
        cur += ("\n\n" if cur else "") + b
    msgs.append(cur)
    return msgs


def daily_messages(evs: list) -> list:
    d = when(evs[0])
    header = f"📅 **Wichtige News heute · {WEEKDAYS[d.weekday()]}, {d:%d.%m.}** {role()}"
    return split_messages(header, [event_line(e) for e in evs])


def weekly_messages(evs: list) -> list:
    first, last = when(evs[0]), when(evs[-1])
    header = (f"🗓️ **Wichtige News der Woche · {first:%d.%m.} – {last:%d.%m.}** {role()}\n"
              f"Alle wichtigen Termine auf einen Blick. Alerts kommen ca. {REMINDER_MINUTES} Min vorher.")
    by_day = {}
    for e in evs:
        by_day.setdefault(when(e).date(), []).append(e)
    blocks = [f"**━━ {WEEKDAYS[d.weekday()]}, {d:%d.%m.} ━━**\n" + "\n".join(event_line(e) for e in es)
              for d, es in by_day.items()]
    return split_messages(header, blocks)


def reminder_message(e) -> str:
    ts = int(when(e).timestamp())
    return (f"🚨 {role()} **Red Folder News <t:{ts}:R>**\n\n"
            f"{FLAGS.get(e['country'], '🌐')} **{e['country']} · {e['title']}** um <t:{ts}:t>\n"
            f"Prognose: `{e['forecast']}` · Vorher: `{e['previous']}`")


def post(content: str, ping: bool = True) -> None:
    if not WEBHOOK:
        print("[Discord] DISCORD_WEBHOOK_URL fehlt – Nachricht nur angezeigt:\n" + content)
        return
    mentions = {"parse": [], "roles": [ROLE_ID] if (ping and ROLE_ID) else []}
    body = json.dumps({"content": content, "allowed_mentions": mentions}).encode()
    req = urllib.request.Request(WEBHOOK, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "AxT-News/1.0"})
    for attempt in range(3):
        try:
            urllib.request.urlopen(req, timeout=20).close()
            time.sleep(1)
            return
        except urllib.error.HTTPError as exc:
            if exc.code == 429:          # Discord-Rate-Limit: kurz warten
                time.sleep(3)
                continue
            raise
    raise RuntimeError("Discord hat die Nachricht mehrfach abgelehnt.")


def post_all(messages: list) -> None:
    for i, m in enumerate(messages):
        post(m, ping=(i == 0))           # nur die erste Nachricht pingt


def due(now: datetime, hm: tuple) -> bool:
    target = now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
    return target <= now < target + timedelta(minutes=CATCH_UP_MINUTES)


# ---------------- Ablauf ----------------

def main() -> None:
    now = datetime.now(TZ)
    s = load_state()
    today = now.date().isoformat()

    # Feed hoechstens 1x pro Stunde laden (oder direkt vor der Wochenuebersicht)
    weekly_due = now.weekday() == WEEKLY_DAY and s["weekly_date"] != today and due(now, WEEKLY_TIME)
    last = datetime.fromisoformat(s["feed_fetched"]) if s["feed_fetched"] else None
    max_age = timedelta(minutes=10 if weekly_due else FEED_REFRESH_MINUTES)
    if last is None or now - last >= max_age or TEST_MODE:
        fresh = fetch_events()
        if fresh is not None:
            s["events"] = fresh
            print(f"[Feed] {len(fresh)} Red-Folder-Termine geladen.")
        s["feed_fetched"] = now.isoformat()
    events = s["events"]

    if TEST_MODE:
        post("✅ **Test:** Der AxT Wirtschaftskalender ist verbunden.", ping=False)
        upcoming = [e for e in events if when(e) > now][:8]
        if upcoming:
            post_all(split_messages("🧪 **Test · nächste wichtige Termine:**",
                                    [event_line(e, with_date=True) for e in upcoming]))
        save_state(s)
        return

    # 1) Wochenuebersicht Sonntag 20:00
    if weekly_due:
        week = [e for e in events if now < when(e) <= now + timedelta(days=7)]
        if week:
            post_all(weekly_messages(week))
            s["weekly_date"] = today
        else:
            print("[Woche] Noch keine Termine fuer die kommende Woche – neuer Versuch spaeter.")

    # 2) Tagesuebersicht 06:00
    if s["daily_date"] != today and due(now, DAILY_TIME):
        todays = [e for e in events if when(e).date() == now.date()
                  and (when(e) > now or is_holiday(e))]
        if todays:
            post_all(daily_messages(todays))
        s["daily_date"] = today

    # 3) Alert ca. 30 Min vor jeder Red-Folder-News
    for e in events:
        lead = when(e) - now
        if is_holiday(e):
            continue                     # Feiertage: kein 30-Min-Alert
        if timedelta(0) < lead <= timedelta(minutes=REMINDER_MINUTES) and e["key"] not in s["reminded"]:
            post(reminder_message(e))
            s["reminded"].append(e["key"])

    save_state(s)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Fehler: {exc}")
        sys.exit(1)
