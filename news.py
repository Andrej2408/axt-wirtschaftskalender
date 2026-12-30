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
import re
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
CATCH_UP_MINUTES = 240             # Uebersicht hoechstens so viel spaeter nachholen (Sicherheitsnetz)

FLAGS = {"USD": "🇺🇸", "EUR": "🇪🇺", "GBP": "🇬🇧", "JPY": "🇯🇵", "CHF": "🇨🇭",
         "CAD": "🇨🇦", "AUD": "🇦🇺", "NZD": "🇳🇿", "CNY": "🇨🇳"}

# ------------------------------------------------------------
# AB HIER NICHTS AENDERN NOETIG
# ------------------------------------------------------------
WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "")
_ROLE_RAW = os.environ.get("NEWS_ROLE_ID", "")
ROLE_ID = re.sub(r"\D", "", _ROLE_RAW)          # nur Ziffern, z. B. aus "<@&123>" -> "123"
if _ROLE_RAW.strip() and not (17 <= len(ROLE_ID) <= 20):
    print(f"[Warnung] NEWS_ROLE_ID sieht falsch aus ({len(ROLE_ID)} Ziffern) – Ping wird weggelassen.")
    ROLE_ID = ""
TEST_MODE = os.environ.get("TEST_MODE", "").lower() == "true"
TEST_PING = os.environ.get("TEST_PING", "").lower() == "true"   # Test mit @News-Ping
FORCE_DAILY = os.environ.get("FORCE_DAILY", "").lower() == "true"  # Tagesuebersicht sofort nachsenden

FF_URLS = ["https://nfs.faireconomy.media/ff_calendar_thisweek.json",
           "https://nfs.faireconomy.media/ff_calendar_nextweek.json"]
FEED_REFRESH_MINUTES = 60          # Feed hoechstens 1x pro Stunde laden
TZ = ZoneInfo("Europe/Berlin")
STATE_FILE = Path(__file__).with_name("state.json")
WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]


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


ALL_RED = {}                       # alle High-Impact-Termine (jede Waehrung) fuer den News Radar


def fetch_events():
    """Laedt diese + naechste Woche, filtert Red Folder. None = Fehler."""
    merged, ok = {}, False
    ALL_RED.clear()
    for url in FF_URLS:
        raw = http_get_json(url)
        if raw is None:
            continue
        ok = True
        for e in raw:
            holiday = e.get("impact") == "Holiday"
            if e.get("impact") == "High" and e.get("date"):
                ALL_RED[f'{e.get("country")}|{e.get("title")}|{e["date"]}'] = {
                    "country": e.get("country", ""), "title": e.get("title", ""), "date": e["date"]}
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


# ---------------- Nachrichten (Discord-Embeds) ----------------

COLOR_OVERVIEW = 0x2F6BFF          # AxT-Blau
COLOR_ALERT = 0xE5383B             # Rot
COLOR_TEST = 0x2ECC71              # Gruen
FOOTER_TEXT = "AxT Trades · Daten: Forex Factory · Keine Anlageberatung"
LOGO_URL = os.environ.get("LOGO_URL", "").strip()   # optional: Link zu deinem Wappen (PNG)


def role() -> str:
    return f"<@&{ROLE_ID}>" if ROLE_ID else ""


def is_holiday(e) -> bool:
    return bool(e.get("holiday"))


def event_line(e, with_date: bool = False) -> str:
    ts = int(when(e).timestamp())
    flag = FLAGS.get(e["country"], "🌐")
    if is_holiday(e):
        day = f"{WEEKDAYS[when(e).weekday()]}, {when(e):%d.%m.} · " if with_date else ""
        return (f"🏦 {day}**ganztägig** · {flag} {e['country']} · **{e['title']}**\n"
                f"　Banken geschlossen, geringe Liquidität möglich")
    stamp = f"<t:{ts}:f>" if with_date else f"<t:{ts}:t>"
    return (f"🔴 **{stamp}** · {flag} {e['country']} · **{e['title']}**\n"
            f"　Prognose: `{e['forecast']}` · Vorher: `{e['previous']}`")


def embed(title: str, color: int, description: str = "", fields=None, ts=None) -> dict:
    em = {"title": title, "color": color, "description": description[:4096],
          "footer": {"text": FOOTER_TEXT}}
    if LOGO_URL:
        em["footer"]["icon_url"] = LOGO_URL
        em["thumbnail"] = {"url": LOGO_URL}
    if fields:
        em["fields"] = fields
    if ts:
        em["timestamp"] = ts.astimezone(ZoneInfo("UTC")).isoformat()
    return em


def chunk_lines(lines: list, limit: int) -> list:
    """Teilt Zeilen in Bloecke, die unter das Discord-Limit passen."""
    out, cur = [], ""
    for ln in lines:
        if cur and len(cur) + len(ln) + 1 > limit:
            out.append(cur)
            cur = ""
        cur += ("\n" if cur else "") + ln
    if cur:
        out.append(cur)
    return out


def daily_embeds(evs: list, now: datetime) -> list:
    d = when(evs[0])
    desc = f"**{WEEKDAYS[d.weekday()]}, {d:%d.%m.%Y}**\n\n" + "\n\n".join(event_line(e) for e in evs)
    desc += "\n\n⚠️ Rund um diese Termine kann der Markt stark schwanken."
    return [embed("📅  Wichtige News heute", COLOR_OVERVIEW, desc, ts=now)]


def weekly_embeds(evs: list, now: datetime) -> list:
    first, last = when(evs[0]), when(evs[-1])
    by_day = {}
    for e in evs:
        by_day.setdefault(when(e).date(), []).append(e)
    fields = []
    for d, es in by_day.items():
        parts = chunk_lines([event_line(e) for e in es], 1000)
        for i, part in enumerate(parts):
            name = f"━━  {WEEKDAYS[d.weekday()]}, {d:%d.%m.}  ━━" if i == 0 else "\u200b"
            fields.append({"name": name, "value": part, "inline": False})
    desc = (f"**{first:%d.%m.} – {last:%d.%m.%Y}**\n"
            f"Alle wichtigen USD-Termine auf einen Blick.\n"
            f"Alerts kommen ca. {REMINDER_MINUTES} Min vor jeder Red-Folder-News.")
    # max. 25 Felder pro Embed
    embeds = []
    for i in range(0, len(fields), 25):
        title = "🗓️  Wichtige News der Woche" if i == 0 else "🗓️  Fortsetzung"
        embeds.append(embed(title, COLOR_OVERVIEW, desc if i == 0 else "", fields[i:i + 25],
                            ts=now))
    return embeds


def reminder_embed(e, now: datetime) -> dict:
    ts = int(when(e).timestamp())
    flag = FLAGS.get(e["country"], "🌐")
    desc = (f"**{flag} {e['country']} · {e['title']}**\n"
            f"🕒 **<t:{ts}:t> Uhr** · <t:{ts}:R>")
    fields = [{"name": "Prognose", "value": f"`{e['forecast']}`", "inline": True},
              {"name": "Vorher", "value": f"`{e['previous']}`", "inline": True}]
    return embed("🚨  Red Folder News", COLOR_ALERT, desc, fields, ts=now)


def post(embeds: list, ping: bool = True) -> None:
    content = role() if (ping and ROLE_ID) else ""
    if not WEBHOOK:
        print("[Discord] DISCORD_WEBHOOK_URL fehlt – Nachricht nur angezeigt:\n"
              + json.dumps({"content": content, "embeds": embeds}, ensure_ascii=False, indent=1))
        return
    mentions = {"parse": [], "roles": [ROLE_ID] if (ping and ROLE_ID) else []}
    body = json.dumps({"content": content, "embeds": embeds[:10],
                       "allowed_mentions": mentions}).encode()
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
            print(f"[Discord] Fehler {exc.code}: {exc.read().decode(errors='ignore')}")
            raise
    raise RuntimeError("Discord hat die Nachricht mehrfach abgelehnt.")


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
            s["all_red"] = sorted(ALL_RED.values(), key=lambda x: x["date"])
            print(f"[Feed] {len(fresh)} Red-Folder-Termine geladen.")
        s["feed_fetched"] = now.isoformat()
    events = s["events"]

    if TEST_MODE:
        upcoming = [e for e in events if when(e) > now][:8]
        lines = "\n\n".join(event_line(e, with_date=True) for e in upcoming) or "Aktuell keine Termine im Feed."
        post([embed("✅  Test erfolgreich", COLOR_TEST,
                    "Der AxT Wirtschaftskalender ist verbunden.\n\n**Nächste wichtige Termine:**\n\n"
                    + lines, ts=now)], ping=TEST_PING)
        save_state(s)
        return

    # 1) Wochenuebersicht Sonntag 20:00
    if weekly_due:
        week = [e for e in events if now < when(e) <= now + timedelta(days=7)]
        if week:
            post(weekly_embeds(week, now))
            s["weekly_date"] = today
            save_state(s)
        else:
            print("[Woche] Noch keine Termine fuer die kommende Woche – neuer Versuch spaeter.")

    # 2) Tagesuebersicht 06:00 (oder sofort, wenn per "daily_now" angefordert)
    if FORCE_DAILY or (s["daily_date"] != today and due(now, DAILY_TIME)):
        todays = [e for e in events if when(e).date() == now.date()
                  and (when(e) > now or is_holiday(e))]
        if todays:
            post(daily_embeds(todays, now))
        s["daily_date"] = today
        save_state(s)

    # 3) Alert ca. 30 Min vor jeder Red-Folder-News
    for e in events:
        lead = when(e) - now
        if is_holiday(e):
            continue                     # Feiertage: kein 30-Min-Alert
        if timedelta(0) < lead <= timedelta(minutes=REMINDER_MINUTES) and e["key"] not in s["reminded"]:
            post([reminder_embed(e, now)])
            s["reminded"].append(e["key"])
            save_state(s)                # sofort merken, damit nichts doppelt kommt

    save_state(s)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Fehler: {exc}")
        sys.exit(1)
