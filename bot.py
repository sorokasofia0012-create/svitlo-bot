"""
Бот «Світло» для сімейної групи в Telegram.
Бере графік погодинних вимкнень Прикарпаттяобленерго (svitlo.oe.if.ua)
для однієї підчерги і:
  1) надсилає графік, щойно він з'являється або змінюється;
  2) нагадує приблизно за годину до кожного вимкнення.
Запускається кожні 15 хвилин через GitHub Actions.
"""
import hashlib
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

QUEUE = os.environ.get("QUEUE", "5.1")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = os.environ.get("CHAT_ID", "")
PLACE = os.environ.get("PLACE", "Чукалівка")
REMIND_MINUTES = int(os.environ.get("REMIND_MINUTES", "60"))

API = f"https://be-svitlo.oe.if.ua/schedule-by-queue?queue={QUEUE}"
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
TZ = ZoneInfo("Europe/Kyiv")

MONTHS = ["січня", "лютого", "березня", "квітня", "травня", "червня",
          "липня", "серпня", "вересня", "жовтня", "листопада", "грудня"]
WEEKDAYS = ["понеділок", "вівторок", "середа", "четвер", "пʼятниця", "субота", "неділя"]


def http_json(url, data=None):
    req = urllib.request.Request(
        url,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Content-Type": "application/json",
                 "User-Agent": "Mozilla/5.0 (family svitlo bot)",
                 "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read().decode("utf-8")
        return json.loads(body) if body.strip() else None


def send(text):
    if not BOT_TOKEN or not CHAT_ID:
        print("[DRY RUN]\n" + text + "\n")
        return
    http_json(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
              {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"})


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"schedules": {}, "reminded": []}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)


def parse_dt(date_str, hhmm):
    day = datetime.strptime(date_str, "%d.%m.%Y").replace(tzinfo=TZ)
    h, m = (int(x) for x in hhmm.split(":"))
    return day + timedelta(hours=h, minutes=m)  # коректно обробляє 24:00


def nice_date(date_str, now):
    d = datetime.strptime(date_str, "%d.%m.%Y").date()
    label = f"{d.day} {MONTHS[d.month - 1]}, {WEEKDAYS[d.weekday()]}"
    if d == now.date():
        return f"сьогодні ({label})"
    if d == (now + timedelta(days=1)).date():
        return f"завтра ({label})"
    return label


def duration(a, b):
    mins = int((b - a).total_seconds() // 60)
    h, m = divmod(mins, 60)
    return f"{h} год {m} хв" if m else f"{h} год"


def slot_line(date_str, s):
    a, b = parse_dt(date_str, s["from"]), parse_dt(date_str, s["to"])
    mark = "⚫️" if s.get("status", 1) == 1 else "🟡 можливо"
    return f"{mark} <b>{s['from']}–{s['to']}</b> ({duration(a, b)})"


def main():
    now = datetime.now(TZ)
    state = load_state()
    state.setdefault("schedules", {})
    state.setdefault("reminded", [])

    data = http_json(API) or []
    print(f"{now:%d.%m %H:%M} отримано днів: {len(data)}")

    for day in data:
        date_str = day.get("eventDate")
        slots = (day.get("queues") or {}).get(QUEUE) or []
        if not date_str:
            continue
        slots = sorted(slots, key=lambda s: s["from"])

        # 1) Графік: новий або змінений
        fingerprint = hashlib.md5(json.dumps(slots, sort_keys=True).encode()).hexdigest()
        old = state["schedules"].get(date_str)
        day_end = parse_dt(date_str, "24:00")
        if old != fingerprint and day_end > now:
            title = "🔄 Графік змінився" if old else "📅 Графік світла"
            lines = [f"{title} — {nice_date(date_str, now)}",
                     f"📍 {PLACE}, підчерга {QUEUE}", ""]
            if slots:
                lines.append("Світла не буде:")
                lines += [slot_line(date_str, s) for s in slots]
                lines += ["", "Решту часу світло має бути ✅"]
            else:
                lines.append("✅ Вимкнень за графіком немає")
            lines += ["", "<i>Можливі аварійні вимкнення поза графіком.</i>"]
            send("\n".join(lines))
            state["schedules"][date_str] = fingerprint

        # 2) Нагадування приблизно за годину
        for s in slots:
            start = parse_dt(date_str, s["from"])
            end = parse_dt(date_str, s["to"])
            mins_left = (start - now).total_seconds() / 60
            key = f"{date_str} {s['from']}-{s['to']}"
            if 0 < mins_left <= REMIND_MINUTES + 15 and key not in state["reminded"]:
                maybe = "" if s.get("status", 1) == 1 else " (можливе вимкнення)"
                send(f"⏰ Нагадую: о <b>{s['from']}</b> вимикають світло{maybe}\n"
                     f"Не буде з <b>{s['from']}</b> до <b>{s['to']}</b> ({duration(start, end)})\n"
                     f"📍 {PLACE}, підчерга {QUEUE}\n\n"
                     f"Зарядіть телефони й павербанки 🔋")
                state["reminded"].append(key)

    # прибираємо старе
    cutoff = (now - timedelta(days=3)).date()
    def fresh(date_str):
        return datetime.strptime(date_str, "%d.%m.%Y").date() >= cutoff
    state["schedules"] = {k: v for k, v in state["schedules"].items() if fresh(k)}
    state["reminded"] = [k for k in state["reminded"] if fresh(k.split(" ")[0])]

    save_state(state)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"Помилка: {e}", file=sys.stderr)
        sys.exit(1)
