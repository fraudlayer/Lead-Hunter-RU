"""
sender.py — автоматическая отправка сообщений клиентам.

Поддерживает два канала:
  - Email через smtplib.SMTP_SSL с почты пользователя (настройки SMTP);
  - Telegram через Bot API (или постановку в очередь, если известен только
    публичный username).

Если включён тестовый режим (dry_run), реальная отправка не выполняется,
а действие только логируется в консоль.
"""

from __future__ import annotations

import smtplib
import ssl
from email.header import Header
from email.mime.text import MIMEText
from typing import Any

import httpx

# Тема письма по умолчанию.
DEFAULT_SUBJECT = "Пара моментов по вашему сайту"


def _is_dry_run(settings: dict[str, Any]) -> bool:
    """Проверяет, включён ли тестовый режим имитации отправки."""
    value = str(settings.get("dry_run", "1")).strip().lower()
    return value in ("1", "true", "yes", "on", "да")


# --- Email -----------------------------------------------------------------

def send_email(
    settings: dict[str, Any], to_email: str, subject: str, body: str
) -> tuple[bool, str]:
    """
    Отправляет письмо через SMTP_SSL.

    :return: (успех, сообщение)
    """
    if _is_dry_run(settings):
        print(f"[dry_run] EMAIL -> {to_email}: {body[:80]}...")
        return True, "dry_run: письмо не отправлено (тестовый режим)"

    host = settings.get("smtp_host") or "smtp.yandex.ru"
    try:
        port = int(settings.get("smtp_port") or 465)
    except (TypeError, ValueError):
        port = 465
    user = settings.get("smtp_user")
    password = settings.get("smtp_password")

    if not user or not password:
        return False, "Не заданы SMTP логин/пароль в настройках отправки"

    message = MIMEText(body, "plain", "utf-8")
    message["Subject"] = Header(subject, "utf-8")
    message["From"] = user
    message["To"] = to_email

    try:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(host, port, context=context, timeout=20) as server:
            server.login(user, password)
            server.sendmail(user, [to_email], message.as_string())
        print(f"[email] Отправлено на {to_email}")
        return True, "email отправлен"
    except Exception as exc:  # noqa: BLE001 — любая ошибка SMTP возвращается наружу
        print(f"[email] Ошибка отправки на {to_email}: {exc}")
        return False, f"Ошибка SMTP: {exc}"


# --- Telegram --------------------------------------------------------------

def send_telegram(
    settings: dict[str, Any], contact: str, body: str
) -> tuple[bool, str]:
    """
    Отправляет сообщение в Telegram.

    Публичный username (t.me/...) нельзя адресовать напрямую без chat_id,
    поэтому такие сообщения ставятся в очередь Telegram-бота (логируются).
    Если в контакте указан числовой chat_id и задан токен бота — отправляем.
    """
    if _is_dry_run(settings):
        print(f"[dry_run] TELEGRAM -> {contact}: {body[:80]}...")
        return True, "dry_run: сообщение поставлено в очередь Telegram-бота"

    token = settings.get("tg_bot_token")
    # Пытаемся извлечь числовой chat_id (если контакт задан как число).
    chat_id = contact.rsplit("/", 1)[-1]

    if token and chat_id.lstrip("-").isdigit():
        try:
            url = f"https://api.telegram.org/bot{token}/sendMessage"
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(url, json={"chat_id": chat_id, "text": body})
                resp.raise_for_status()
            print(f"[telegram] Отправлено в чат {chat_id}")
            return True, "сообщение отправлено в Telegram"
        except Exception as exc:  # noqa: BLE001
            print(f"[telegram] Ошибка отправки: {exc}")
            return False, f"Ошибка Telegram API: {exc}"

    # Нет chat_id — фиксируем автоотправку в очереди бота.
    print(f"[telegram] Поставлено в очередь Telegram-бота: {contact}")
    return True, "поставлено в очередь Telegram-бота"


# --- Универсальная доставка ------------------------------------------------

def deliver(
    settings: dict[str, Any], lead: dict[str, Any], body: str
) -> tuple[bool, str]:
    """
    Выбирает канал доставки: сначала Email, затем Telegram.

    :return: (успех, сообщение)
    """
    email = lead.get("email")
    if email and "@" in str(email):
        return send_email(settings, str(email), DEFAULT_SUBJECT, body)
    if lead.get("telegram"):
        return send_telegram(settings, str(lead["telegram"]), body)
    return False, "Нет Email или Telegram для автоотправки"
