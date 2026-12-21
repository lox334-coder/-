#!/usr/bin/env python3
"""
Автоматично оновлює schedule.json для віджета «Світло · Чернігів (ГПВ)»
із сайту https://alerts.energy/chernigivska-oblast

Що збирає:
1. Статус аварійних відключень по Чернігівській області (emergency):
   - none    — діють графіки погодинних відключень (ГПВ)
   - partial — графіки та локальні аварії
   - local   — локальні аварійні відключення
   - full    — аварійні відключення по всій області
2. Графіки ГПВ для черг 1.1–6.2 (пріоритет — оператор АТ «Чернігівобленерго»).
   Скрипт шукає структуровані дані в JSON/вбудованих скриптах сторінки,
   а також розбирає текстові/табличні інтервали HH:MM–HH:MM.

Чиста стандартна бібліотека Python — жодних зовнішніх пакетів не потрібно.
"""

from __future__ import annotations

import html
import http.client
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SOURCE_URL = "https://alerts.energy/chernigivska-oblast"
SCHEDULE_PATH = Path(__file__).resolve().parent / "schedule.json"
KYIV_TZ = ZoneInfo("Europe/Kyiv")

QUEUES = [
    "1.1", "1.2", "2.1", "2.2", "3.1", "3.2",
    "4.1", "4.2", "5.1", "5.2", "6.1", "6.2",
]

MONTHS_UK = {
    "січ": 1, "лют": 2, "бер": 3, "кві": 4, "тра": 5, "чер": 6,
    "лип": 7, "сер": 8, "вер": 9, "жов": 10, "лис": 11, "гру": 12,
}

MAX_DAYS_HISTORY = 14


def fetch_html(url: str = SOURCE_URL) -> str:
    ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    )
    headers = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
        "Cache-Control": "no-cache",
        "Connection": "close",
        "Upgrade-Insecure-Requests": "1",
    }
    last_err: Exception | None = None

    # 1. Пробуємо urllib (до 3 спроб з паузою)
    for attempt in range(1, 4):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=25) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
            last_err = exc
            if attempt < 3:
                time.sleep(attempt * 2)

    # 2. Запасний варіант через curl (інший TLS-відбиток, ніж у Python urllib)
    try:
        proc = subprocess.run(
            [
                "curl", "-sSL", "--compressed", "--max-time", "25",
                "-H", f"User-Agent: {ua}",
                "-H", "Accept-Language: uk-UA,uk;q=0.9,en;q=0.8",
                "-H", "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                url,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        if proc.stdout and len(proc.stdout) > 500:
            return proc.stdout
    except (subprocess.SubprocessError, OSError) as exc:
        last_err = exc

    raise RuntimeError(f"Не вдалося завантажити {url}: {last_err}")


def html_to_text(raw_html: str) -> str:
    text = re.sub(r"<script\b[^>]*>.*?</script>", " ", raw_html, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style\b[^>]*>.*?</style>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<br\s*/?>|</p>|</div>|</tr>|</li>|</h[1-6]>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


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


def extract_updated_at(page_text: str) -> str:
    """Витягує час оновлення, вказаний на сторінці alerts.energy."""
    # Напр.: "Оновлено 21 груд. 2026 р., 09:56"
    m_word = re.search(
        r"Оновлено\s+([0-3]?\d)\s+([а-яіїєґ]+)\.?\s+(\d{4})\s*р?\.?,?\s*([0-2]\d:[0-5]\d)",
        page_text,
        flags=re.IGNORECASE,
    )
    if m_word:
        day = int(m_word.group(1))
        month_prefix = m_word.group(2).lower()[:3]
        month = MONTHS_UK.get(month_prefix)
        if month:
            return f"{day:02d}.{month:02d}.{m_word.group(3)}, {m_word.group(4)}"

    # Напр.: "Оновлено 20.12.26, 20:44" або "20.12.2026, 20:44"
    m_num = re.search(
        r"Оновлено\s+([0-3]?\d)\.([01]?\d)\.(\d{2,4}),?\s*([0-2]\d:[0-5]\d)",
        page_text,
        flags=re.IGNORECASE,
    )
    if m_num:
        year = int(m_num.group(3))
        if year < 100:
            year += 2000
        return f"{int(m_num.group(1)):02d}.{int(m_num.group(2)):02d}.{year}, {m_num.group(4)}"

    return datetime.now(KYIV_TZ).strftime("%d.%m.%Y, %H:%M")


def parse_emergency_status(page_text: str, updated_at: str) -> dict:
    """
    Визначає статус аварійних відключень у Чернігівській області
    за верхнім блоком «Станом на зараз у Чернігівській області ...».
    """
    # Берімо лише фрагмент до блоку легенди/FAQ, щоб не реагувати на слово «аварійні» у довідці
    head_match = re.search(
        r"(Станом на зараз у Чернігівській області[^\n]*(?:\n[^\n]+){0,3})",
        page_text,
        flags=re.IGNORECASE,
    )
    status_text = head_match.group(1).strip() if head_match else ""
    if not status_text:
        # Запасний пошук у перших 2500 символах сторінки
        status_text = page_text[:2500]

    lower = status_text.lower()

    if re.search(r"аварійні відключення по (всій )?області|діють (екстрені|аварійні) відключення|графіки погодинних відключень (наразі )?не діють", lower):
        return {
            "level": "full",
            "active": True,
            "label": "Аварійні відключення по області",
            "message": head_match.group(1).strip()[:280] if head_match else "У Чернігівській області діють аварійні відключення. Планові графіки можуть не діяти.",
            "updatedAt": updated_at,
        }

    if re.search(r"графіки та локальні аварії", lower):
        return {
            "level": "partial",
            "active": True,
            "label": "Графіки та локальні аварії",
            "message": head_match.group(1).strip()[:280] if head_match else "Діють графіки погодинних відключень та локальні аварійні відключення.",
            "updatedAt": updated_at,
        }

    if re.search(r"локальні аварійні відключення", lower):
        return {
            "level": "local",
            "active": True,
            "label": "Локальні аварійні відключення",
            "message": head_match.group(1).strip()[:280] if head_match else "У Чернігівській області зафіксовані локальні аварійні відключення.",
            "updatedAt": updated_at,
        }

    return {
        "level": "none",
        "active": False,
        "label": "Діють графіки погодинних відключень",
        "message": (
            head_match.group(1).splitlines()[0].strip()[:280]
            if head_match
            else "Станом на зараз аварійних відключень по області не зафіксовано."
        ),
        "updatedAt": updated_at,
    }


def extract_date_key(text: str) -> str | None:
    """Шукає дату DD.MM.YY або DD.MM.YYYY у тексті блоку."""
    m = re.search(r"\b([0-3]?\d)\.([01]?\d)\.(\d{2,4})\b", text)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if year < 100:
            year += 2000
        try:
            return datetime(year, month, day).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return datetime.now(KYIV_TZ).strftime("%Y-%m-%d")


def merge_intervals(intervals: list[list[str]]) -> list[list[str]]:
    if not intervals:
        return []
    pairs = sorted((to_minutes(s), to_minutes(e)) for s, e in intervals if to_minutes(e) > to_minutes(s))
    if not pairs:
        return []
    merged: list[list[int]] = [[pairs[0][0], pairs[0][1]]]
    for s, e in pairs[1:]:
        if s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [[f"{s // 60:02d}:{s % 60:02d}", f"{e // 60:02d}:{e % 60:02d}"] for s, e in merged]


def parse_intervals_in_line(line: str) -> list[list[str]]:
    time_re = re.compile(r"\b([01]?\d|2[0-4]):([0-5]\d)\s*(?:-|–|—|до)\s*([01]?\d|2[0-4]):([0-5]\d)\b")
    found: list[list[str]] = []
    for tm in time_re.finditer(line):
        s = normalize_hhmm(f"{tm.group(1)}:{tm.group(2)}")
        e = normalize_hhmm(f"{tm.group(3)}:{tm.group(4)}")
        if s and e and to_minutes(e) > to_minutes(s):
            found.append([s, e])
    return merge_intervals(found)


def walk_json_for_queues(obj, found: dict[str, dict[str, list[list[str]]]]):
    """Рекурсивно шукає у вбудованому JSON об'єкти з чергами 1.1–6.2 та інтервалами."""
    if isinstance(obj, dict):
        # Якщо ключі словника схожі на черги ("1.1", "1.2", ...)
        queue_keys = [k for k in obj.keys() if k in QUEUES]
        if len(queue_keys) >= 4:
            date_key = None
            for dk_field in ("date", "day", "scheduleDate", "forDate"):
                val = obj.get(dk_field)
                if isinstance(val, str) and re.match(r"^\d{4}-\d{2}-\d{2}", val):
                    date_key = val[:10]
                    break
            target_date = date_key or datetime.now(KYIV_TZ).strftime("%Y-%m-%d")
            day_map = found.setdefault(target_date, {})
            for qk in queue_keys:
                val = obj[qk]
                if isinstance(val, list):
                    ivs: list[list[str]] = []
                    for item in val:
                        if isinstance(item, list) and len(item) == 2:
                            s, e = normalize_hhmm(item[0]), normalize_hhmm(item[1])
                            if s and e and to_minutes(e) > to_minutes(s):
                                ivs.append([s, e])
                        elif isinstance(item, dict):
                            s = normalize_hhmm(item.get("start") or item.get("from") or "")
                            e = normalize_hhmm(item.get("end") or item.get("to") or "")
                            if s and e and to_minutes(e) > to_minutes(s):
                                ivs.append([s, e])
                    if ivs or val == []:
                        day_map[qk] = merge_intervals(ivs)
        for v in obj.values():
            walk_json_for_queues(v, found)
    elif isinstance(obj, list):
        for item in obj:
            walk_json_for_queues(item, found)


def parse_embedded_json_schedules(raw_html: str) -> dict[str, dict[str, list[list[str]]]]:
    """Намагається знайти структурований JSON (__NEXT_DATA__ або application/json) на сторінці."""
    found: dict[str, dict[str, list[list[str]]]] = {}
    for m in re.finditer(
        r'<script[^>]+type=["\']application/(?:ld\+)?json["\'][^>]*>(.*?)</script>',
        raw_html,
        flags=re.DOTALL | re.IGNORECASE,
    ):
        blob = m.group(1).strip()
        if not blob:
            continue
        try:
            data = json.loads(blob)
            walk_json_for_queues(data, found)
        except json.JSONDecodeError:
            continue
    return found


def parse_changelog_updates(page_text: str, existing_days: dict) -> tuple[dict, set[str]]:
    """
    Парсить блок «Оновлення графіків на сьогодні» на alerts.energy, де прямо є рядки:
      Черга 3.2 ... На сьогодні · 21.12.26 ... Стало 08:00-14:00, 18:00-23:00
    """
    updated_dates: set[str] = set()
    block_match = re.search(
        r"Оновлення графіків на сьогодні(.*?)(?:Останні повідомлення|Часті запитання|$)",
        page_text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if not block_match:
        return existing_days, updated_dates

    section = block_match.group(1)
    # Проходимо по секції оператора АТ «Чернігівобленерго»
    lines = section.splitlines()
    current_operator = ""
    current_queue = None
    current_date = None
    awaiting_new_value = False

    # Йдемо в зворотному порядку (від старіших до новіших записів на сторінці)
    entries: list[tuple[str, str, str, list[list[str]]]] = []
    for line in lines:
        low = line.lower()
        if "чернігівобленерго" in low:
            current_operator = "chernihivoblenergo"
            continue
        if "укрзалізниця" in low:
            current_operator = "uz"
            continue

        qm = re.search(r"Черга\s*([1-6]\.[12])", line, flags=re.IGNORECASE)
        if qm:
            current_queue = qm.group(1)
            awaiting_new_value = False
            continue

        if "на сьогодні" in low or "на завтра" in low:
            current_date = extract_date_key(line)
            continue

        if low.strip() == "стало":
            awaiting_new_value = True
            continue

        if awaiting_new_value:
            awaiting_new_value = False
            if current_operator == "chernihivoblenergo" and current_queue and current_date:
                ivs = parse_intervals_in_line(line)
                if ivs or "без відключень" in low:
                    entries.append((current_date, current_queue, current_operator, ivs))

    # На сторінці новіші зміни зверху — застосовуємо від нижніх до верхніх
    for date_key, q_key, _, ivs in reversed(entries):
        day_map = dict(existing_days.get(date_key, {}))
        if day_map.get(q_key) != ivs:
            day_map[q_key] = ivs
            existing_days[date_key] = day_map
            updated_dates.add(date_key)

    return existing_days, updated_dates


def load_existing_schedule(path: Path) -> dict:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("days"), dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {
        "meta": {"updatedAt": "", "source": "Alerts Energy (Чернігівська область)"},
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
    try:
        raw_html = fetch_html()
    except (RuntimeError, urllib.error.URLError, http.client.HTTPException, OSError) as exc:
        print(f"Попередження: {exc}. Поточний schedule.json залишено без змін.", file=sys.stderr)
        return 0

    page_text = html_to_text(raw_html)
    existing = load_existing_schedule(SCHEDULE_PATH)
    updated_at = extract_updated_at(page_text)
    emergency = parse_emergency_status(page_text, updated_at)

    days = dict(existing.get("days", {}))
    updated_dates: set[str] = set()
    changed = False

    # 1. Пробуємо витягнути повні графіки із вбудованого JSON на сторінці
    embedded_days = parse_embedded_json_schedules(raw_html)
    for date_key, q_map in embedded_days.items():
        current_day = dict(days.get(date_key, {}))
        for q_key, ivs in q_map.items():
            if current_day.get(q_key) != ivs:
                current_day[q_key] = ivs
                updated_dates.add(date_key)
                changed = True
        if date_key in updated_dates:
            days[date_key] = current_day

    # 2. Додатково застосовуємо оперативні правки «Стало» з блоку «Оновлення графіків на сьогодні»
    days, changelog_dates = parse_changelog_updates(page_text, days)
    if changelog_dates:
        updated_dates.update(changelog_dates)
        changed = True

    # 3. Перевіряємо, чи змінився статус аварійних відключень
    old_em = existing.get("emergency") if isinstance(existing.get("emergency"), dict) else {}
    em_changed = (
        old_em.get("level") != emergency["level"]
        or old_em.get("active") != emergency["active"]
        or old_em.get("message") != emergency["message"]
    )
    if em_changed:
        changed = True

    if not changed:
        print(f"Змін немає (статус: {emergency['label']}, оновлено на сайті: {updated_at}).")
        return 0

    sorted_keys = sorted(days.keys())
    if len(sorted_keys) > MAX_DAYS_HISTORY:
        for old_key in sorted_keys[:-MAX_DAYS_HISTORY]:
            days.pop(old_key, None)

    ordered_days = {
        k: {q: days[k][q] for q in QUEUES if q in days[k]}
        for k in sorted(days.keys())
    }

    output = {
        "meta": {
            "updatedAt": updated_at,
            "source": "Alerts Energy (Чернігівська область)",
        },
        "emergency": emergency,
        "days": ordered_days,
    }

    SCHEDULE_PATH.write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"Оновлено schedule.json | аварійний статус: {emergency['level']} "
        f"({emergency['label']}) | змінені дати: {', '.join(sorted(updated_dates)) or 'лише статус'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())