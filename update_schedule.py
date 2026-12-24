#!/usr/bin/env python3
"""
Автоматично оновлює schedule.json для віджета «Світло · Чернігів (ГПВ)».

Комбіноване надійне джерело (без API-ключів та без сторонніх бібліотек):
1. Планові графіки ГПВ (черги 1.1–6.2):
   https://raw.githubusercontent.com/Svitlobot-official/timetables/main/chernihiv/<черга>.json
   (відкритий репозиторій Світлобот, CC BY 4.0; не блокується на GitHub Actions).
2. Статус аварійних відключень (ГАВ / СГАВ / екстрені):
   https://t.me/s/chernigivoblenergo
   (офіційний публічний Telegram-канал АТ «Чернігівобленерго»).

Формат вихідного schedule.json повністю сумісний з index.html.
"""

from __future__ import annotations

import html
import http.client
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SVITLOBOT_BASE = (
    "https://raw.githubusercontent.com/Svitlobot-official/timetables/main/chernihiv"
)
TELEGRAM_URL = "https://t.me/s/chernigivoblenergo"
SCHEDULE_PATH = Path(__file__).resolve().parent / "schedule.json"
KYIV_TZ = ZoneInfo("Europe/Kyiv")

QUEUES = [
    "1.1", "1.2", "2.1", "2.2", "3.1", "3.2",
    "4.1", "4.2", "5.1", "5.2", "6.1", "6.2",
]

MAX_DAYS_HISTORY = 3
EMERGENCY_LOOKBACK_HOURS = 18

EMERGENCY_ACTIVE_RE = re.compile(
    r"(діють|запроваджен[оі]|введен[оі]|розпочато|застосову[ює]ться)\s+"
    r"(?:[^\n.]{0,30})?"
    r"(аварійн\w*\s+відключен\w*|екстрені\s+відключен\w*|графік\w*\s+аварійн\w*\s+відключен\w*|\bсгав\b|\bгав\b)",
    flags=re.IGNORECASE,
)
EMERGENCY_LOCAL_RE = re.compile(
    r"(локальн\w*\s+аварійн\w*\s+відключен\w*|аварійн\w*\s+знеструмлен\w*)",
    flags=re.IGNORECASE,
)
EMERGENCY_CANCEL_RE = re.compile(
    r"(скасован\w*|відмінен\w*|завершен\w*)\s+(?:[^\n.]{0,25})?"
    r"(аварійн\w*\s+відключен\w*|екстрені\s+відключен\w*|\bсгав\b|\bгав\b)"
    r"|повертаємося\s+до\s+гпв|діють\s+лише\s+гпв",
    flags=re.IGNORECASE,
)


def http_get_text(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (compatible; ChernihivSvitloWidget/2.0; "
                "+https://github.com/)"
            ),
            "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8",
            "Cache-Control": "no-cache",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def to_minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def normalize_hhmm(value: str) -> str | None:
    m = re.match(r"^\s*([01]?\d|2[0-4]):([0-5]\d)\s*$", str(value))
    if not m:
        return None
    h, mn = int(m.group(1)), m.group(2)
    if h == 24 and mn != "00":
        return None
    return f"{h:02d}:{mn}"


def normalize_intervals(raw_outages) -> list[list[str]]:
    if not isinstance(raw_outages, list):
        return []
    pairs: list[tuple[int, int]] = []
    for item in raw_outages:
        if not isinstance(item, list) or len(item) != 2:
            continue
        s = normalize_hhmm(item[0])
        e = normalize_hhmm(item[1])
        if s and e and to_minutes(e) > to_minutes(s):
            pairs.append((to_minutes(s), to_minutes(e)))
    if not pairs:
        return []
    pairs.sort()
    merged: list[list[int]] = [[pairs[0][0], pairs[0][1]]]
    for s, e in pairs[1:]:
        if s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [[f"{s // 60:02d}:{s % 60:02d}", f"{e // 60:02d}:{e % 60:02d}"] for s, e in merged]


def format_iso_to_kyiv_stamp(iso_str: str) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone(KYIV_TZ)
        return dt.strftime("%d.%m.%Y, %H:%M")
    except ValueError:
        return ""


def fetch_svitlobot_schedules() -> tuple[dict[str, dict[str, list[list[str]]]], str, int]:
    """
    Завантажує всі 12 черг Чернігова з Svitlobot-official/timetables.
    Повертає (days_map, latest_updated_iso, success_count).
    """
    days_map: dict[str, dict[str, list[list[str]]]] = {}
    latest_iso = ""
    ok_count = 0

    for q in QUEUES:
        url = f"{SVITLOBOT_BASE}/{q}.json"
        try:
            payload = json.loads(http_get_text(url, timeout=15))
        except (urllib.error.URLError, http.client.HTTPException, OSError, json.JSONDecodeError) as exc:
            print(f"Попередження: не вдалося завантажити чергу {q}: {exc}", file=sys.stderr)
            continue

        if not isinstance(payload, dict) or not isinstance(payload.get("days"), list):
            continue

        ok_count += 1
        src_upd = payload.get("source_updated_at") or payload.get("updated_at") or ""
        if isinstance(src_upd, str) and src_upd > latest_iso:
            latest_iso = src_upd

        for day_obj in payload["days"]:
            if not isinstance(day_obj, dict):
                continue
            date_key = day_obj.get("date")
            if not isinstance(date_key, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", date_key):
                continue
            # outages == null означає, що графік ще не опубліковано — пропускаємо
            if day_obj.get("outages") is None:
                continue
            intervals = normalize_intervals(day_obj["outages"])
            days_map.setdefault(date_key, {})[q] = intervals

    return days_map, latest_iso, ok_count


def extract_telegram_messages(page_html: str) -> list[dict[str, str]]:
    blocks = re.split(r'<div class="tgme_widget_message_wrap\b', page_html)[1:]
    messages: list[dict[str, str]] = []
    for block in blocks:
        time_match = re.search(r'<time[^>]+datetime="([^"]+)"', block)
        msg_dt = time_match.group(1) if time_match else ""
        text_match = re.search(
            r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
            block,
            flags=re.DOTALL,
        )
        if not text_match:
            continue
        raw = text_match.group(1)
        raw = re.sub(r"<br\s*/?>", "\n", raw, flags=re.IGNORECASE)
        raw = re.sub(r"<[^>]+>", "", raw)
        clean = html.unescape(raw).strip()
        if clean:
            messages.append({"datetime": msg_dt, "text": clean})
    return messages


def parse_emergency_from_telegram(
    messages: list[dict[str, str]],
    now_kyiv: datetime | None = None,
) -> dict:
    """
    Аналізує останні повідомлення (за останні EMERGENCY_LOOKBACK_HOURS годин)
    в хронологічному порядку, щоб правильно врахувати скасування ГАВ/СГАВ.
    """
    now = now_kyiv or datetime.now(KYIV_TZ)
    cutoff = now - timedelta(hours=EMERGENCY_LOOKBACK_HOURS)

    state = {
        "level": "none",
        "active": False,
        "label": "Діють графіки погодинних відключень",
        "message": "За останніми повідомленнями АТ «Чернігівобленерго», діють планові графіки ГПВ.",
        "updatedAt": now.strftime("%d.%m.%Y, %H:%M"),
    }

    for msg in messages:
        dt_iso = msg.get("datetime", "")
        msg_dt: datetime | None = None
        if dt_iso:
            try:
                msg_dt = datetime.fromisoformat(dt_iso.replace("Z", "+00:00")).astimezone(KYIV_TZ)
            except ValueError:
                msg_dt = None

        if msg_dt is not None and msg_dt < cutoff:
            continue

        text = msg.get("text", "")
        first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        snippet = re.sub(r"\s+", " ", first_line)[:220]
        stamp = msg_dt.strftime("%d.%m.%Y, %H:%M") if msg_dt else state["updatedAt"]

        if EMERGENCY_CANCEL_RE.search(text):
            state = {
                "level": "none",
                "active": False,
                "label": "Аварійні відключення скасовано",
                "message": snippet or "Аварійні відключення скасовано. Діють графіки погодинних відключень.",
                "updatedAt": stamp,
            }
        elif EMERGENCY_ACTIVE_RE.search(text):
            state = {
                "level": "full",
                "active": True,
                "label": "Аварійні відключення (ГАВ / СГАВ)",
                "message": snippet or "За вказівкою Укренерго запроваджено аварійні відключення.",
                "updatedAt": stamp,
            }
        elif EMERGENCY_LOCAL_RE.search(text):
            state = {
                "level": "local",
                "active": True,
                "label": "Локальні аварійні відключення",
                "message": snippet or "Зафіксовано локальні аварійні відключення в області.",
                "updatedAt": stamp,
            }

    return state


def load_existing_schedule(path: Path) -> dict:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("days"), dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {
        "meta": {"updatedAt": "", "source": "Світлобот + Чернігівобленерго"},
        "emergency": {
            "level": "none",
            "active": False,
            "label": "Діють графіки погодинних відключень",
            "message": "Станом на зараз аварійних відключень не зафіксовано.",
            "updatedAt": "",
        },
        "days": {},
    }


def main() -> int:
    existing = load_existing_schedule(SCHEDULE_PATH)
    days = dict(existing.get("days", {}))
    updated_dates: set[str] = set()
    changed = False

    # 1. Планові графіки ГПВ зі Svitlobot-official/timetables (GitHub raw JSON)
    fetched_days, latest_iso, ok_count = fetch_svitlobot_schedules()
    print(f"Світлобот: завантажено {ok_count}/{len(QUEUES)} черг.")

    for date_key, q_map in fetched_days.items():
        current_day = dict(days.get(date_key, {}))
        for q_key, ivs in q_map.items():
            if current_day.get(q_key) != ivs:
                current_day[q_key] = ivs
                updated_dates.add(date_key)
                changed = True
        if date_key in updated_dates:
            days[date_key] = current_day

    # 2. Аварійні відключення з офіційного Telegram АТ «Чернігівобленерго»
    old_em = existing.get("emergency") if isinstance(existing.get("emergency"), dict) else {}
    emergency = old_em or {
        "level": "none",
        "active": False,
        "label": "Діють графіки погодинних відключень",
        "message": "Станом на зараз аварійних відключень не зафіксовано.",
        "updatedAt": "",
    }
    try:
        tg_html = http_get_text(TELEGRAM_URL, timeout=20)
        tg_msgs = extract_telegram_messages(tg_html)
        new_em = parse_emergency_from_telegram(tg_msgs)
        em_changed = (
            old_em.get("level") != new_em["level"]
            or old_em.get("active") != new_em["active"]
            or old_em.get("label") != new_em["label"]
            or old_em.get("message") != new_em["message"]
        )
        if em_changed:
            emergency = new_em
            changed = True
        print(f"Telegram: перевірено {len(tg_msgs)} повідомлень, статус = {new_em['level']}.")
    except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
        print(f"Попередження: не вдалося перевірити Telegram: {exc}", file=sys.stderr)

    if not changed:
        print("Змін немає (schedule.json актуальний).")
        return 0

    sorted_keys = sorted(days.keys())
    if len(sorted_keys) > MAX_DAYS_HISTORY:
        for old_key in sorted_keys[:-MAX_DAYS_HISTORY]:
            days.pop(old_key, None)

    ordered_days = {
        k: {q: days[k][q] for q in QUEUES if q in days[k]}
        for k in sorted(days.keys())
    }

    updated_stamp = format_iso_to_kyiv_stamp(latest_iso) or datetime.now(KYIV_TZ).strftime("%d.%m.%Y, %H:%M")

    output = {
        "meta": {
            "updatedAt": updated_stamp,
            "source": "Світлобот (CC BY 4.0) + Чернігівобленерго",
        },
        "emergency": emergency,
        "days": ordered_days,
    }

    SCHEDULE_PATH.write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"Оновлено schedule.json | дати: {', '.join(sorted(updated_dates)) or 'лише статус'} "
        f"| аварії: {emergency['level']} | {updated_stamp}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
