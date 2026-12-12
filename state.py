"""
state.py — слой хранения состояния (паттерн Sellbird: state).

Отвечает за работу с локальной базой данных SQLite (data/leads.db):
хранение лидов, их SEO-профиля, контактов, контекста сайта, черновиков писем,
статусов прохождения gate, а также настроек отправки (таблица settings).

Все операции над базой инкапсулированы здесь, чтобы остальные модули
(collectors, prompts, gate, agents, dashboard) не знали деталей хранения.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

# --- Пути и константы ------------------------------------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "leads.db")

# Статусы прохождения gate
GATE_PENDING = "PENDING"
GATE_PASSED = "PASSED"
GATE_REJECTED = "REJECTED"

# Статусы жизненного цикла лида
STATUS_NEW = "NEW"
STATUS_PROFILED = "PROFILED"
STATUS_DRAFT_READY = "DRAFT_READY"
STATUS_APPROVED = "APPROVED"
STATUS_REJECTED = "REJECTED"
STATUS_SKIPPED = "SKIPPED"                # точек роста не найдено
STATUS_MANUAL_CONTACT = "MANUAL_CONTACT"  # есть зацепки, но только телефон/форма
STATUS_SENT = "SENT"                      # сообщение отправлено клиенту

# Режимы работы пайплайна
MODE_SELLBIRD_B2B = "sellbird_b2b"
MODE_SEO_AUDIT = "seo_audit"

# Настройки отправки по умолчанию (пользователь меняет их в дашборде).
DEFAULT_SETTINGS: dict[str, str] = {
    "smtp_host": "smtp.yandex.ru",
    "smtp_port": "465",
    "smtp_user": "",
    "smtp_password": "",
    "tg_bot_token": "",
    "tg_api_id": "",
    "tg_api_hash": "",
    "dry_run": "1",  # 1 = тестовый режим имитации отправки
}

# Все ожидаемые колонки таблицы leads (имя -> SQL-тип) для миграции старых баз.
_EXPECTED_COLUMNS: dict[str, str] = {
    "email": "TEXT",
    "seo_issues": "TEXT",
    "seo_score": "INTEGER",
    "draft_email": "TEXT",
    "gate_status": "TEXT",
    "gate_reason": "TEXT",
    "status": "TEXT",
    "updated_at": "TEXT",
    "telegram": "TEXT",
    "whatsapp": "TEXT",
    "phone": "TEXT",
    "contact_form": "TEXT",
    "inn": "TEXT",
    "director_name": "TEXT",
    "has_chat": "INTEGER",
    "site_context": "TEXT",
    "mode": "TEXT",
    "solution_plan": "TEXT",
}


# --- Внутренние помощники --------------------------------------------------

def _ensure_data_dir() -> None:
    """Создаёт папку data, если её ещё нет."""
    os.makedirs(DATA_DIR, exist_ok=True)


def _connect() -> sqlite3.Connection:
    """Открывает соединение с базой (папка data создаётся автоматически)."""
    _ensure_data_dir()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _now() -> str:
    """Текущее время в ISO-формате (UTC)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _extract_domain(url: str) -> str:
    """
    Извлекает домен из URL.

    Пример: 'https://inuclear.ru/page' -> 'inuclear.ru'
    Если протокол не указан — считаем всю строку доменом.
    """
    candidate = url.strip()
    if not candidate.startswith(("http://", "https://")):
        candidate = "https://" + candidate
    domain = urlparse(candidate).netloc.lower()
    return domain.split(":")[0]


def _ensure_columns(conn: sqlite3.Connection) -> None:
    """Добавляет недостающие колонки в существующую таблицу (миграция)."""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(leads)")}
    for name, col_type in _EXPECTED_COLUMNS.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE leads ADD COLUMN {name} {col_type}")


# --- Публичный API ---------------------------------------------------------

def init_db() -> None:
    """
    Инициализирует базу: создаёт папку data, таблицы leads и settings,
    добавляет недостающие колонки. Безопасно вызывать многократно.
    """
    _ensure_data_dir()
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS leads (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                domain        TEXT UNIQUE,
                url           TEXT,
                email         TEXT,
                seo_issues    TEXT,
                seo_score     INTEGER,
                draft_email   TEXT,
                gate_status   TEXT DEFAULT 'PENDING',
                gate_reason   TEXT,
                status        TEXT DEFAULT 'NEW',
                updated_at    TEXT,
                telegram      TEXT,
                whatsapp      TEXT,
                phone         TEXT,
                contact_form  TEXT,
                inn           TEXT,
                director_name TEXT,
                has_chat      INTEGER,
                site_context  TEXT,
                mode          TEXT,
                solution_plan TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key   TEXT PRIMARY KEY,
                value TEXT
            )
            """
        )
        _ensure_columns(conn)
        conn.commit()


def add_lead(url: str, mode: str | None = None) -> None:
    """
    Регистрирует новый лид по URL (статус NEW).

    Домен используется как уникальный ключ: повторный вызов не создаёт дубликат.
    """
    init_db()
    domain = _extract_domain(url)
    with _connect() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO leads
                (domain, url, status, gate_status, updated_at, mode)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (domain, url, STATUS_NEW, GATE_PENDING, _now(), mode),
        )
        conn.commit()


def save_profiled_lead(
    url: str,
    profile: dict[str, Any],
    mode: str,
    status: str = STATUS_PROFILED,
) -> None:
    """
    Сохраняет полный профиль сайта.

    :param url: адрес сайта
    :param profile: словарь с полями email/telegram/whatsapp/phone/contact_form/
                    inn/director_name/has_chat/site_context/issues/score
    :param mode: режим, в котором найден лид
    :param status: итоговый статус (PROFILED — можно автоотправить,
                   SKIPPED — только форма/телефон, автоотправка невозможна)
    """
    init_db()
    domain = _extract_domain(url)
    issues_json = json.dumps(profile.get("issues", []), ensure_ascii=False)
    context_json = json.dumps(profile.get("site_context", {}), ensure_ascii=False)
    score = max(0, min(100, int(profile.get("score", 0))))

    with _connect() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO leads
                (domain, url, status, gate_status, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (domain, url, STATUS_NEW, GATE_PENDING, _now()),
        )
        conn.execute(
            """
            UPDATE leads
               SET url = ?, email = ?, telegram = ?, whatsapp = ?, phone = ?,
                   contact_form = ?, inn = ?, director_name = ?, has_chat = ?,
                   site_context = ?, seo_issues = ?, seo_score = ?, mode = ?,
                   status = ?, updated_at = ?
             WHERE domain = ?
            """,
            (
                url,
                profile.get("email"),
                profile.get("telegram"),
                profile.get("whatsapp"),
                profile.get("phone"),
                profile.get("contact_form"),
                profile.get("inn"),
                profile.get("director_name"),
                1 if profile.get("has_chat") else 0,
                context_json,
                issues_json,
                score,
                mode,
                status,
                _now(),
                domain,
            ),
        )
        conn.commit()


def update_profile(
    domain: str, email: str | None, issues: list[str], score: int
) -> None:
    """Упрощённое сохранение результата SEO-профилирования (статус PROFILED)."""
    init_db()
    issues_json = json.dumps(issues, ensure_ascii=False)
    score = max(0, min(100, int(score)))
    with _connect() as conn:
        conn.execute(
            """
            UPDATE leads
               SET email = ?, seo_issues = ?, seo_score = ?,
                   status = ?, updated_at = ?
             WHERE domain = ?
            """,
            (email, issues_json, score, STATUS_PROFILED, _now(), domain),
        )
        conn.commit()


def delete_lead(domain: str) -> None:
    """Удаляет лид по домену."""
    init_db()
    with _connect() as conn:
        conn.execute("DELETE FROM leads WHERE domain = ?", (domain,))
        conn.commit()


def get_lead(domain: str) -> dict[str, Any] | None:
    """Возвращает одного лида по домену или None."""
    init_db()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM leads WHERE domain = ?", (domain,)
        ).fetchone()
    return dict(row) if row else None


def get_leads_by_status(status: str) -> list[dict[str, Any]]:
    """Возвращает список лидов с указанным статусом."""
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM leads WHERE status = ? ORDER BY updated_at DESC",
            (status,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_all_leads() -> list[dict[str, Any]]:
    """Возвращает все лиды, отсортированные по времени обновления."""
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM leads ORDER BY updated_at DESC"
        ).fetchall()
    return [dict(row) for row in rows]


def update_draft(
    domain: str, draft_email: str, gate_status: str, gate_reason: str, status: str
) -> None:
    """Сохраняет черновик письма и вердикт gate."""
    init_db()
    with _connect() as conn:
        conn.execute(
            """
            UPDATE leads
               SET draft_email = ?, gate_status = ?, gate_reason = ?,
                   status = ?, updated_at = ?
             WHERE domain = ?
            """,
            (draft_email, gate_status, gate_reason, status, _now(), domain),
        )
        conn.commit()


def update_lead_status(domain: str, new_status: str) -> None:
    """Меняет статус лида (например, на 'SENT' или 'REJECTED')."""
    init_db()
    with _connect() as conn:
        conn.execute(
            "UPDATE leads SET status = ?, updated_at = ? WHERE domain = ?",
            (new_status, _now(), domain),
        )
        conn.commit()


def update_draft_text(domain: str, new_text: str) -> None:
    """Перезаписывает текст черновика письма."""
    init_db()
    with _connect() as conn:
        conn.execute(
            "UPDATE leads SET draft_email = ?, updated_at = ? WHERE domain = ?",
            (new_text, _now(), domain),
        )
        conn.commit()


def update_solution(domain: str, solution_plan: str) -> None:
    """
    Сохраняет подробный разбор ошибок и план исправлений для оператора.

    :param domain: домен лида (уникальный ключ)
    :param solution_plan: текст шпаргалки на русском языке
    """
    init_db()
    with _connect() as conn:
        conn.execute(
            "UPDATE leads SET solution_plan = ?, updated_at = ? WHERE domain = ?",
            (solution_plan, _now(), domain),
        )
        conn.commit()


def clear_db() -> int:
    """Полностью очищает таблицу leads. Возвращает число удалённых строк."""
    init_db()
    with _connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
        conn.execute("DELETE FROM leads")
        conn.commit()
    return int(count)


# --- Настройки отправки ----------------------------------------------------

def get_settings() -> dict[str, str]:
    """
    Возвращает настройки отправки: значения по умолчанию, перекрытые
    сохранёнными в таблице settings.
    """
    init_db()
    result = dict(DEFAULT_SETTINGS)
    with _connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    for row in rows:
        result[row["key"]] = row["value"]
    return result


def save_settings(data: dict[str, Any]) -> None:
    """
    Сохраняет настройки отправки (upsert по ключу).

    :param data: словарь {ключ: значение}
    """
    init_db()
    with _connect() as conn:
        for key, value in data.items():
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (str(key), "" if value is None else str(value)),
            )
        conn.commit()


# --- Самопроверка при прямом запуске ---------------------------------------

if __name__ == "__main__":
    init_db()
    leads = get_all_leads()
    print(f"База данных: {DB_PATH}")
    print(f"Всего лидов: {len(leads)}")
    for lead in leads:
        print(
            f"  - {lead['domain']} | статус={lead['status']} | "
            f"email={lead['email']} | tg={lead['telegram']}"
        )
    print("Настройки отправки:", get_settings())
