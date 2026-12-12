"""
dashboard.py — веб-дашборд оператора (Human-in-the-loop) на FastAPI.

Паттерн Sellbird: human-in-the-loop. Оператор запускает поиск, настраивает
аккаунты отправки прямо в интерфейсе, просматривает лидов и отправляет письма
одной кнопкой (Email или Telegram).

Запуск сервера:
    uvicorn dashboard:app --reload
"""

from __future__ import annotations

import os

from fastapi import Body, FastAPI
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

import sender
import state
from main import run_audit_urls, run_pipeline

# --- Пути ------------------------------------------------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INDEX_PATH = os.path.join(BASE_DIR, "web", "index.html")

# --- Автоопределение SMTP по домену почты ----------------------------------

# Известные почтовые сервисы: домен -> SMTP-хост.
SMTP_BY_DOMAIN: dict[str, str] = {
    "yandex.ru": "smtp.yandex.ru",
    "ya.ru": "smtp.yandex.ru",
    "mail.ru": "smtp.mail.ru",
    "inbox.ru": "smtp.mail.ru",
    "list.ru": "smtp.mail.ru",
    "bk.ru": "smtp.mail.ru",
    "gmail.com": "smtp.gmail.com",
    "googlemail.com": "smtp.gmail.com",
    "timeweb.ru": "smtp.timeweb.ru",
    "beget.com": "smtp.beget.com",
}

# Стандартный защищённый порт SMTP.
SMTP_PORT = 465


def detect_smtp(email: str) -> tuple[str, int]:
    """
    Определяет SMTP-хост и порт по домену адреса отправителя.

    :param email: адрес почты пользователя
    :return: (smtp_host, smtp_port)
    """
    domain = email.split("@")[-1].strip().lower() if "@" in email else ""
    if not domain:
        return "smtp.yandex.ru", SMTP_PORT
    host = SMTP_BY_DOMAIN.get(domain) or f"smtp.{domain}"
    return host, SMTP_PORT

# --- Приложение ------------------------------------------------------------

app = FastAPI(title="SEO Lead Hunter RU", version="2.0.0")


# --- Схемы запросов --------------------------------------------------------

class RunRequest(BaseModel):
    """Тело запроса на запуск пайплайна."""
    query: str
    mode: str = "seo_audit"


class AuditUrlsRequest(BaseModel):
    """Тело запроса на ручной аудит списка сайтов."""
    urls: list[str]
    mode: str = "seo_audit"


class ApproveRequest(BaseModel):
    """Тело запроса на одобрение и автоотправку письма."""
    domain: str
    draft_email: str | None = None


class RejectRequest(BaseModel):
    """Тело запроса на отклонение лида."""
    domain: str


# --- Эндпоинты -------------------------------------------------------------

@app.get("/")
def index() -> FileResponse:
    """Отдаёт HTML-страницу дашборда."""
    return FileResponse(INDEX_PATH)


@app.get("/api/leads")
def api_leads() -> JSONResponse:
    """
    Возвращает всех лидов в формате JSON (включая SKIPPED) для честной воронки.

    Фильтрацию по вкладкам выполняет фронтенд.
    """
    return JSONResponse(state.get_all_leads())


@app.get("/api/settings")
def api_get_settings() -> JSONResponse:
    """Возвращает сохранённые настройки отправки."""
    return JSONResponse(state.get_settings())


@app.post("/api/settings")
def api_save_settings(payload: dict = Body(...)) -> JSONResponse:
    """
    Сохраняет настройки отправки.

    :param payload: произвольный словарь {ключ: значение}
    """
    state.save_settings({k: ("" if v is None else str(v)) for k, v in payload.items()})
    return JSONResponse({"ok": True, "settings": state.get_settings()})


@app.post("/api/run")
def api_run(req: RunRequest) -> JSONResponse:
    """Запускает полный пайплайн по запросу оператора."""
    stats = run_pipeline(req.query, req.mode)
    return JSONResponse(stats)


@app.post("/api/audit-urls")
def api_audit_urls(req: AuditUrlsRequest) -> JSONResponse:
    """Ручной аудит списка сайтов: аудит и генерация писем."""
    stats = run_audit_urls(req.urls, req.mode)
    return JSONResponse(stats)


@app.post("/api/approve")
def api_approve(req: ApproveRequest) -> JSONResponse:
    """
    Одобряет письмо и выполняет автоматическую отправку клиенту.

    Логика:
      - берём настройки из таблицы settings;
      - если у лида есть Email -> отправка через smtplib.SMTP_SSL (или имитация
        в тестовом режиме dry_run);
      - если только Telegram -> отправка через Telegram API (или очередь);
      - при успехе статус лида переводится в SENT.
    """
    lead = state.get_lead(req.domain)
    if not lead:
        return JSONResponse({"ok": False, "error": "Лид не найден"}, status_code=404)

    # Сохраняем возможно отредактированный текст.
    text = req.draft_email
    if text is not None:
        state.update_draft_text(req.domain, text)
    else:
        text = lead.get("draft_email") or ""

    settings = state.get_settings()
    # Автоматически определяем SMTP-сервер по домену почты пользователя.
    smtp_user = str(settings.get("smtp_user") or "")
    if smtp_user:
        host, port = detect_smtp(smtp_user)
        settings = {**settings, "smtp_host": host, "smtp_port": str(port)}
    ok, message = sender.deliver(settings, lead, text)

    if ok:
        state.update_lead_status(req.domain, state.STATUS_SENT)
        return JSONResponse(
            {"ok": True, "domain": req.domain, "status": state.STATUS_SENT,
             "message": message}
        )

    return JSONResponse(
        {"ok": False, "domain": req.domain, "status": lead.get("status"),
         "message": message}
    )


@app.post("/api/reject")
def api_reject(req: RejectRequest) -> JSONResponse:
    """Отклоняет лид: переводит его в статус REJECTED."""
    state.update_lead_status(req.domain, state.STATUS_REJECTED)
    return JSONResponse(
        {"ok": True, "domain": req.domain, "status": state.STATUS_REJECTED}
    )


@app.post("/api/clear-db")
def api_clear_db() -> JSONResponse:
    """Полностью очищает базу лидов."""
    deleted = state.clear_db()
    return JSONResponse({"ok": True, "deleted": deleted})


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
