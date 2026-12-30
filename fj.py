"""
AxT News Radar – wichtige Schlagzeilen von FinancialJuice in Discord.

Laeuft bei jedem Takt (alle 5 Min) direkt nach news.py:
  - liest den RSS-Feed von FinancialJuice
  - filtert auf wichtige Meldungen (Stichwortliste unten)
  - postet neue Treffer ueber einen eigenen Discord-Webhook
  - merkt sich alles in fj_state.json, damit nichts doppelt kommt

Beim allerersten Lauf werden die aktuellen Meldungen nur gemerkt, nicht gepostet
(sonst kaeme auf einen Schlag eine ganze Liste alter Meldungen).
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# ------------------------------------------------------------
# EINSTELLUNGEN
# ------------------------------------------------------------
# Nur Schlagzeilen mit einem dieser Begriffe werden gepostet (Gross/klein egal).
KEYWORDS = [
    "CPI", "PPI", "PCE", "Non-Farm", "Nonfarm", "NFP", "Payrolls", "Unemployment Rate",
    "Jobless Claims", "FOMC", "Fed ", "Federal Reserve", "Powell", "Rate Decision",
    "Interest Rate", "Rate Cut", "Rate Hike", "GDP", "ISM", "Retail Sales",
    "JOLTS", "Core ", "Inflation", "Treasury", "Tariff", "Trump", "Breaking",
]
PING_ROLE = False                  # True = @News-Ping bei jeder Meldung erwaehnen
MAX_POSTS_PER_RUN = 5              # Schutz vor Spam, falls viele Meldungen auf einmal kommen
TRANSLATE = True                   # Schlagzeilen automatisch ins Deutsche uebersetzen
SHOW_ORIGINAL = True               # englisches Original klein darunter anzeigen

FEED_URL = os.environ.get("FJ_FEED_URL", "").strip() or "https://www.financialjuice.com/feed.ashx?xy=rss"

# ------------------------------------------------------------
# AB HIER NICHTS AENDERN NOETIG
# ------------------------------------------------------------
WEBHOOK = os.environ.get("DISCORD_WEBHOOK_FJ", "").strip()
DEEPL_KEY = os.environ.get("DEEPL_API_KEY", "").strip()
MYMEMORY_EMAIL = os.environ.get("MYMEMORY_EMAIL", "").strip()   # optional: hebt das Tageslimit an
TEST = os.environ.get("FJ_TEST", "").lower() == "true"
ROLE_ID = re.sub(r"\D", "", os.environ.get("NEWS_ROLE_ID", ""))
LOGO_URL = os.environ.get("LOGO_URL", "").strip()
TZ = ZoneInfo("Europe/Berlin")
STATE_FILE = Path(__file__).with_name("fj_state.json")
COLOR = 0x2F6BFF
KEY_RE = re.compile("|".join(re.escape(k.strip()) for k in KEYWORDS), re.IGNORECASE)


def load_state() -> dict:
    try:
        s = json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        s = {}
    s.setdefault("seen", [])
    s.setdefault("initialized", False)
    return s


def save_state(s: dict) -> None:
    s["seen"] = s["seen"][-500:]
    STATE_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=1))


def fetch_items():
    req = urllib.request.Request(FEED_URL, headers={"User-Agent": "AxT-NewsRadar/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read()
    if os.environ.get("FJ_DEBUG", "").lower() == "true":
        Path(__file__).with_name("fj_debug.txt").write_bytes(raw[:8000])
    root = ET.fromstring(raw)
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        guid = (it.findtext("guid") or link or title).strip()
        pub = it.findtext("pubDate")
        try:
            when = parsedate_to_datetime(pub).astimezone(TZ) if pub else None
        except (TypeError, ValueError):
            when = None
        title = re.sub(r"^FinancialJuice:\s*", "", title)
        if title:
            items.append({"id": guid, "title": title, "link": link, "when": when})
    items.sort(key=lambda x: x["when"] or datetime.min.replace(tzinfo=TZ))
    return items


def translate(text: str):
    """Gibt (deutscher Text, Dienst) zurueck. Faellt bei Problemen auf das Original zurueck."""
    if not TRANSLATE:
        return text, None
    if DEEPL_KEY:                                  # 1) DeepL (beste Qualitaet, kostenloser API-Plan)
        host = "api-free.deepl.com" if DEEPL_KEY.endswith(":fx") else "api.deepl.com"
        try:
            body = json.dumps({"text": [text], "source_lang": "EN", "target_lang": "DE"}).encode()
            req = urllib.request.Request(f"https://{host}/v2/translate", data=body, method="POST",
                                         headers={"Authorization": f"DeepL-Auth-Key {DEEPL_KEY}",
                                                  "Content-Type": "application/json", "User-Agent": "AxT-NewsRadar/1.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.loads(r.read())["translations"][0]["text"], "DeepL"
        except Exception as exc:
            print(f"[Radar] DeepL-Fehler, nutze Ersatz: {exc}")
    try:                                           # 2) MyMemory (ohne Konto, mit Tageslimit)
        params = {"q": text[:480], "langpair": "en|de"}
        if MYMEMORY_EMAIL:
            params["de"] = MYMEMORY_EMAIL
        q = urllib.parse.urlencode(params)
        req = urllib.request.Request(f"https://api.mymemory.translated.net/get?{q}",
                                     headers={"User-Agent": "AxT-NewsRadar/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read())
        de = (data.get("responseData") or {}).get("translatedText") or ""
        if data.get("responseStatus") == 200 and de and "MYMEMORY WARNING" not in de.upper():
            return de, "MyMemory"
    except Exception as exc:
        print(f"[Radar] Uebersetzung fehlgeschlagen: {exc}")
    return text, None                              # 3) Original, wenn nichts klappt


def post(item, test: bool = False) -> None:
    ping = PING_ROLE and ROLE_ID and not test
    de, engine = translate(item["title"])
    desc = f"**{de[:3000]}**"
    if engine and SHOW_ORIGINAL and de.strip().lower() != item["title"].strip().lower():
        desc += f"\n\n🇬🇧 *{item['title'][:900]}*"
    foot = "Quelle: FinancialJuice"
    if engine:
        foot += f" · maschinell übersetzt ({engine})"
    em = {
        "title": "🧪  Test · AxT News Radar" if test else "📡  AxT News Radar",
        "description": desc,
        "color": COLOR,
        "footer": {"text": foot + " · Keine Anlageberatung"},
    }
    if item["link"]:
        em["url"] = item["link"]
    if item["when"]:
        em["timestamp"] = item["when"].astimezone(ZoneInfo("UTC")).isoformat()
    if LOGO_URL:
        em["footer"]["icon_url"] = LOGO_URL
    body = json.dumps({"content": f"<@&{ROLE_ID}>" if ping else "", "embeds": [em],
                       "allowed_mentions": {"parse": [], "roles": [ROLE_ID] if ping else []}}).encode()
    req = urllib.request.Request(WEBHOOK, data=body, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "AxT-NewsRadar/1.0"})
    for _ in range(3):
        try:
            urllib.request.urlopen(req, timeout=20).close()
            time.sleep(1)
            return
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                time.sleep(3)
                continue
            raise


def main() -> None:
    s = load_state()
    try:
        items = fetch_items()
    except Exception as exc:
        print(f"[Radar] Feed nicht geladen: {exc}")
        s["status"] = f"Feed-Fehler: {str(exc)[:120]}"
        save_state(s)
        return

    if not WEBHOOK:                                   # Feed pruefen, aber nichts posten
        print(f"[Radar] DISCORD_WEBHOOK_FJ fehlt – Feed ok ({len(items)} Meldungen), nichts gepostet.")
        s["status"] = f"kein Webhook hinterlegt – Feed ok, {len(items)} Meldungen"
        s["beispiel"] = [i["title"] for i in items[-3:]]
        if items and not s.get("uebersetzung_getestet"):
            de, engine = translate(items[-1]["title"])
            s["beispiel_de"] = f"{de} [{engine or 'keine Uebersetzung'}]"
            s["uebersetzung_getestet"] = True
        save_state(s)
        return
    s.pop("beispiel", None)
    if TEST:                                          # Testmeldung: neueste wichtige Meldung erneut zeigen
        hits_all = [i for i in items if KEY_RE.search(i["title"])]
        pick = (hits_all or items)[-1:]
        for i in pick:
            post(i, test=True)
        print(f"[Radar] Testmeldung gesendet: {pick[0]['title'] if pick else '-'}")
        s["letzter_test"] = pick[0]["title"] if pick else ""
        save_state(s)
        return
    seen = set(s["seen"])
    new = [i for i in items if i["id"] not in seen]
    s["status"] = f"ok – {len(items)} Meldungen im Feed"

    if not s["initialized"]:
        s["seen"] += [i["id"] for i in new]          # erster Lauf: nur merken
        s["initialized"] = True
        print(f"[Radar] Erster Lauf: {len(new)} Meldungen gemerkt, nichts gepostet.")
        save_state(s)
        return

    hits = [i for i in new if KEY_RE.search(i["title"])]
    for i in new:                                     # alles Neue merken, auch ohne Treffer
        if i not in hits:
            s["seen"].append(i["id"])
    for i in hits[-MAX_POSTS_PER_RUN:]:
        post(i)
        s["seen"].append(i["id"])
        save_state(s)                                 # sofort merken -> nie doppelt
    for i in hits[:-MAX_POSTS_PER_RUN]:              # Ueberschuss nur merken
        s["seen"].append(i["id"])
    print(f"[Radar] {len(new)} neu, {min(len(hits), MAX_POSTS_PER_RUN)} gepostet.")
    save_state(s)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[Radar] Fehler: {exc}")
        sys.exit(1)
