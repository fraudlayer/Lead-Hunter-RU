"""
collectors/seo_profiler.py — углублённый профайлер сайта (паттерн Sellbird).

Паттерн Sellbird: collectors. Модуль собирает:
  - бизнес-сигналы Sellbird (нет онлайн-записи/чата, нет микроразметки,
    устаревший сайт, раздел вакансий);
  - технические SEO-ошибки на главной и до 3 внутренних страницах;
  - живой контекст сайта (название, город, услуги, акции);
  - контакты (email, Telegram, WhatsApp, телефон, ИНН, форма связи).

Все проблемы и сигналы формулируются простым человеческим языком (без слов
H1, meta description, schema.org, viewport).

Разделение режимов (mode):
  - seo_audit:   DRAFT_READY, если есть Email И есть хотя бы одна техническая
                 SEO-ошибка.
  - sellbird_b2b: DRAFT_READY, если есть Email И есть хотя бы один бизнес-сигнал
                 Sellbird.

Важно про сигналы в B2B: в режиме sellbird_b2b учитываются только реальные
бизнес-сигналы — нет онлайн-записи/чата, есть раздел вакансий, большой поток
услуг. Слабые сигналы (устаревший год в подвале, мало страниц, микроразметка,
блокировка AI-ботов) используются только в режиме seo_audit.
  Технические и фейковые адреса (sentry, example.com, domain.com, youremail@,
  email@, noreply, no-reply, wix, tilda) строго отбрасываются и не считаются
  Email. Если нормального Email нет, но найден телефон/Telegram/WhatsApp/форма
  на сайте — сайт не отбрасывается, а сохраняется как MANUAL_CONTACT (карточка
  для звонка / формы), а не DRAFT_READY.
  Во всех остальных случаях (контакт есть, но зацепок нет) — статус SKIPPED.

Запуск для теста:
    python collectors/seo_profiler.py
"""

from __future__ import annotations

import os
import random
import re
import sys
from datetime import datetime
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

# Позволяем запускать файл напрямую: добавляем корень проекта в sys.path.
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from collectors import discover  # noqa: E402 — поиск директора по ИНН
import state  # noqa: E402

# --- Константы -------------------------------------------------------------

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

TIMEOUT = 10.0

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")

# Технические и фейковые адреса, которые нельзя считать реальным контактом:
# это заглушки шаблонов (youremail@, email@, example.com, domain.com), сервисные
# адреса (noreply, no-reply) и домены-конструкторы (wix, tilda), а также
# системный домен мониторинга ошибок (sentry). Письма на них приводят к спаму
# и bounce-отказам, поэтому такие адреса строго отбрасываем.
BAD_EMAIL_MARKERS = (
    "sentry", "example.com", "domain.com", "youremail@", "email@",
    "noreply", "no-reply", "wix", "tilda",
)

TELEGRAM_RE = re.compile(r"(?:t\.me|telegram\.me)/([A-Za-z0-9_]{4,})", re.IGNORECASE)
WHATSAPP_RE = re.compile(
    r"(?:wa\.me/|api\.whatsapp\.com/send\?phone=)(\+?\d{10,15})", re.IGNORECASE
)
INN_RE = re.compile(r"ИНН[:\s]*([0-9]{10}|[0-9]{12})", re.IGNORECASE)

CONTACT_PATHS = ["/contacts", "/kontakty", "/about"]

SCORE_PER_ISSUE = 18
MAX_SCORE = 100

MAX_INTERNAL_PAGES = 3

# Расширения файлов, которые не являются HTML-страницами (пропускаем).
# .php добавлен, чтобы не проверять технические скрипты (вроде /ajax/reg3.php).
EXCLUDED_EXTENSIONS = (
    ".pdf", ".rtf", ".doc", ".docx", ".xls", ".xlsx",
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg",
    ".zip", ".rar", ".mp4", ".php",
)

# Служебные и юридические разделы, которые не проверяем (проверяем главную
# и продающие разделы: услуги, цены, акции, специалисты).
# "/ajax/" отсекает технические обработчики всплывающих окон (вроде /ajax/reg3.php).
EXCLUDED_PATH_PARTS = (
    "/contacts", "/kontakty", "/about",
    "policy", "privacy", "politika", "soglasie", "agreement", "terms",
    "cookie", "licenz", "requisit", "404", "search", "cart", "login",
    "/ajax/",
)

# Служебные query-параметры, которые не проверяем: это технические обработчики
# (например /index.php?action=feedback), а не продающие страницы.
EXCLUDED_QUERY_PARTS = (
    "action=",
)

# Маркеры онлайн-чата/записи.
CHAT_MARKERS = (
    "jivo", "jivosite", "bitrix24", "b24", "tawk", "carrotquest",
    "talk-me", "talkme", "marquiz", "verbox", "livechat", "chatra",
)
BOOKING_MARKERS = (
    "записаться онлайн", "онлайн-запись", "онлайн запись",
    "забронировать", "записаться на приём", "записаться на прием",
)
# Признаки вакансий/найма.
HIRING_MARKERS = (
    "вакансии", "работа у нас", "работа в компании", "найм",
    "присоединяйтесь к команде", "карьера", "мы ищем", "hiring",
)
# AI-боты для проверки robots.txt.
AI_BOTS = (
    "gptbot", "ccbot", "claudebot", "anthropic", "google-extended",
    "perplexitybot", "bytespider",
)
CURRENT_YEAR = datetime.now().year


# --- Внутренние помощники --------------------------------------------------

def _normalize_url(url: str) -> str:
    """Добавляет протокол https://, если он не указан."""
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def _fetch(client: httpx.Client, url: str) -> httpx.Response | None:
    """Скачивает страницу или возвращает None при ошибке сети/SSL."""
    try:
        return client.get(url, headers=HEADERS, timeout=TIMEOUT, follow_redirects=True)
    except (httpx.HTTPError, httpx.TransportError):
        return None


def _extract_email(html: str) -> str | None:
    """
    Ищет первый реальный email в HTML-тексте.

    Отбрасывает картинки-заглушки (*.png и т.п.) и технические/фейковые адреса
    (sentry, example.com, domain.com, youremail@, email@, noreply, wix, tilda).
    Если нормального адреса нет — возвращает None (тогда лид пойдёт как
    MANUAL_CONTACT для звонка / формы).
    """
    for candidate in EMAIL_RE.findall(html):
        low = candidate.lower()
        if low.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")):
            continue
        if any(marker in low for marker in BAD_EMAIL_MARKERS):
            continue
        return candidate
    return None


def _get_title(soup: BeautifulSoup) -> str:
    """Возвращает текст <title> (или пустую строку)."""
    tag = soup.find("title")
    return tag.get_text(strip=True) if tag else ""


def _get_meta_content(soup: BeautifulSoup, name: str) -> str:
    """Возвращает content мета-тега с указанным name (без учёта регистра)."""
    tag = soup.find("meta", attrs={"name": re.compile(name, re.IGNORECASE)})
    if tag and tag.get("content"):
        return tag["content"].strip()
    return ""


def _short_path(page_url: str) -> str:
    """Возвращает читаемый путь страницы (или '/')."""
    # Декодируем URL-кодировку, чтобы кириллица выводилась читаемо (/контакты/).
    return unquote(urlparse(page_url).path) or "/"


def _readable_domain(domain: str) -> str:
    """
    Преобразует Punycode-домен (xn--...) в читаемый русский текст.
    При ошибке возвращает исходный домен.
    """
    try:
        return domain.encode("ascii").decode("idna")
    except (UnicodeError, UnicodeDecodeError):
        return domain


def _collect_internal_links(soup: BeautifulSoup, base_url: str) -> list[str]:
    """Собирает внутренние ссылки того же домена (без файлов и контактов)."""
    base_domain = urlparse(base_url).netloc.lower().split(":")[0]
    links: list[str] = []
    seen: set[str] = set()

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue

        absolute = urljoin(base_url, href)
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            continue
        if parsed.netloc.lower().split(":")[0] != base_domain:
            continue

        # Декодируем путь и query, чтобы корректно отсекать кириллические
        # служебные разделы, .php-обработчики и ссылки вида ?action=...
        path = unquote(parsed.path).lower()
        query = unquote(parsed.query).lower()
        if path.endswith(EXCLUDED_EXTENSIONS):
            continue
        if any(part in path for part in EXCLUDED_PATH_PARTS):
            continue
        if any(part in query for part in EXCLUDED_QUERY_PARTS):
            continue

        clean = absolute.split("#")[0]
        if clean in seen or clean.rstrip("/") == base_url.rstrip("/"):
            continue
        seen.add(clean)
        links.append(clean)

    return links


def _check_internal_page(
    client: httpx.Client, page_url: str, main_title: str
) -> list[str]:
    """
    Проверяет одну внутреннюю страницу на типовые проблемы (простым языком).
    """
    issues: list[str] = []
    resp = _fetch(client, page_url)
    if resp is None or resp.status_code >= 400:
        return issues

    soup = BeautifulSoup(resp.text, "lxml")
    path = _short_path(page_url)

    if not _get_meta_content(soup, "description"):
        issues.append(
            f"Страница {path}: не заполнено описание для поиска, в Яндексе "
            f"карточка страницы выглядит обрезанной, клиенты реже кликают."
        )

    title = _get_title(soup)
    if title and main_title and title.lower() == main_title.lower():
        issues.append(
            f"Страница {path}: заголовок дублирует главную, поисковик считает "
            f"страницы похожими и хуже их показывает."
        )

    if not soup.find("h1"):
        issues.append(
            f"Страница {path}: не выделен главный заголовок, поисковикам сложнее "
            f"понять, какую услугу продвигать."
        )

    return issues


# --- Бизнес-сигналы Sellbird (простым языком) ------------------------------

def _has_chat_or_booking(soup: BeautifulSoup, html: str) -> bool:
    """Определяет наличие онлайн-чата или онлайн-записи на сайте."""
    low = html.lower()
    if any(marker in low for marker in CHAT_MARKERS):
        return True
    text = soup.get_text(" ", strip=True).lower()
    return any(marker in text for marker in BOOKING_MARKERS)


def _collect_signals(
    soup: BeautifulSoup,
    html: str,
    robots_text: str,
    internal_links: list[str],
    services: list[str] | None = None,
    mode: str = state.MODE_SEO_AUDIT,
) -> list[str]:
    """
    Собирает бизнес-сигналы Sellbird простым человеческим языком.

    Разделение режимов:
      - seo_audit:    технические/SEO-наблюдения (микроразметка, свежесть года
                      в подвале, размер сайта, блокировка AI-ботов) плюс бизнес-
                      сигналы;
      - sellbird_b2b: только реальные бизнес-сигналы (нет онлайн-записи/чата,
                      есть раздел вакансий, большой поток услуг). Слабые сигналы
                      вроде «устаревшего года в подвале» и «малого количества
                      страниц» здесь НЕ используются — на них нельзя строить
                      предложение AI-автоматизации.
    """
    signals: list[str] = []
    is_b2b = mode == state.MODE_SELLBIRD_B2B

    # --- SEO/технические наблюдения (только для seo_audit) ---
    if not is_b2b:
        # 1) Микроразметка (расширенная карточка в поиске).
        has_schema = bool(
            soup.find(attrs={"itemtype": re.compile("schema.org", re.IGNORECASE)})
            or soup.find("script", attrs={"type": re.compile(r"ld\+json", re.IGNORECASE)})
        )
        if not has_schema:
            signals.append(
                "Не настроена расширенная карточка в поиске Яндекса (цены, рейтинг "
                "и быстрые ссылки не видны в выдаче)."
            )

        # 2) Свежесть года в футере — слабый сигнал, только для seo_audit.
        footer = soup.find("footer")
        footer_text = footer.get_text(" ", strip=True) if footer else ""
        if (str(CURRENT_YEAR) not in footer_text
                and str(CURRENT_YEAR - 1) not in footer_text):
            signals.append(
                "Сайт выглядит устаревшим: в подвале нет актуального года, клиенты "
                "сомневаются, что вы работаете."
            )

        # 3) Размер сайта — слабый сигнал, только для seo_audit.
        if len(internal_links) < 5:
            signals.append(
                "На сайте мало страниц с услугами, клиентам и поисковикам не хватает "
                "информации для выбора."
            )

    # --- Реальные бизнес-сигналы (доступны в обоих режимах) ---

    # 4) Вакансии/найм (компания растёт, поток заявок стоит автоматизировать).
    text_lower = soup.get_text(" ", strip=True).lower()
    if any(marker in text_lower for marker in HIRING_MARKERS):
        signals.append(
            "У вас есть раздел вакансий, компания растёт, и поток заявок стоит "
            "автоматизировать."
        )

    # 5) Блокировка AI-ботов (техническое наблюдение — только seo_audit).
    if not is_b2b:
        robots_lower = robots_text.lower()
        if "disallow" in robots_lower and any(bot in robots_lower for bot in AI_BOTS):
            signals.append(
                "В настройках сайта закрыт доступ для AI-помощников, автоматизация "
                "на базе ИИ работать не сможет."
            )

    # Онлайн-чат/онлайн-запись — ключевой бизнес-сигнал для B2B.
    if not _has_chat_or_booking(soup, html):
        if is_b2b:
            signals.append(
                "На сайте нет кнопки онлайн-записи или чата: часть пациентов не "
                "любит звонить и уходит к конкурентам, а AI-помощник берет запись "
                "и ответы на вопросы на себя 24/7."
            )
        else:
            signals.append(
                "На сайте нет кнопки быстрой онлайн-записи или чата, посетители, "
                "которым неудобно звонить, уходят к конкурентам."
            )

    # 6) Большой поток услуг (много направлений) — бизнес-сигнал для B2B.
    if is_b2b and services and len(services) >= 4:
        signals.append(
            "У вас большой поток услуг (много направлений), записи и вопросы "
            "клиентов стоит автоматизировать, чтобы не терять заявки."
        )

    return signals


# --- Живой контекст сайта --------------------------------------------------

def _collect_context(soup: BeautifulSoup, url: str) -> dict[str, Any]:
    """Собирает живой контекст сайта: название, город, услуги, акции."""
    context: dict[str, Any] = {
        "company_name": None,
        "city": None,
        "services": [],
        "promotions": [],
    }

    og_name = soup.find("meta", attrs={"property": "og:site_name"})
    if og_name and og_name.get("content"):
        context["company_name"] = og_name["content"].strip()
    if not context["company_name"]:
        title = _get_title(soup)
        if title:
            context["company_name"] = (
                title.split("—")[0].split("-")[0].split("|")[0].strip()
            )

    text = soup.get_text(" ", strip=True)

    city_match = re.search(r"г\.?\s*([А-ЯЁ][а-яё\-]+)", text)
    if city_match:
        context["city"] = city_match.group(1)

    services: list[str] = []
    nav = soup.find("nav") or soup
    for a in nav.find_all("a", href=True):
        item = a.get_text(strip=True)
        if 3 <= len(item) <= 30 and item not in services:
            services.append(item)
        if len(services) >= 6:
            break
    context["services"] = services

    promotions: list[str] = []
    promo_re = re.compile(
        r"[^.!?\n]{0,60}(акци[яию]|скидк[аи]|спецпредложени[ея]|подарок)[^.!?\n]{0,60}",
        re.IGNORECASE,
    )
    for match in promo_re.finditer(text):
        promotions.append(match.group(0).strip())
        if len(promotions) >= 3:
            break
    context["promotions"] = promotions

    return context


# --- Контакты --------------------------------------------------------------

def _fill_contacts_from_text(contacts: dict[str, Any], html: str) -> None:
    """Дополняет словарь контактов данными из HTML (не перезаписывая найденное)."""
    if not contacts["email"]:
        contacts["email"] = _extract_email(html)
    if not contacts["telegram"]:
        m = TELEGRAM_RE.search(html)
        if m:
            contacts["telegram"] = f"t.me/{m.group(1)}"
    if not contacts["whatsapp"]:
        m = WHATSAPP_RE.search(html)
        if m:
            contacts["whatsapp"] = f"wa.me/{m.group(1).lstrip('+')}"
    if not contacts["phone"]:
        m = re.search(r'href="tel:([^"]+)"', html, re.IGNORECASE)
        if m:
            contacts["phone"] = m.group(1).strip()
    if not contacts["inn"]:
        m = INN_RE.search(html)
        if m:
            contacts["inn"] = m.group(1)


def _collect_contacts(
    client: httpx.Client, main_soup: BeautifulSoup, main_html: str, url: str
) -> dict[str, Any]:
    """Ищет способы связи: email, Telegram, WhatsApp, телефон, ИНН, форму."""
    contacts: dict[str, Any] = {
        "email": None,
        "telegram": None,
        "whatsapp": None,
        "phone": None,
        "inn": None,
        "contact_form": None,
        "director_name": None,
    }

    _fill_contacts_from_text(contacts, main_html)
    form_url: str | None = url if main_soup.find("form") else None

    need_contacts = not (contacts["email"] or contacts["telegram"] or contacts["whatsapp"])
    if need_contacts or not contacts["inn"]:
        for path in CONTACT_PATHS:
            contact_url = urljoin(url, path)
            resp = _fetch(client, contact_url)
            if resp is None or resp.status_code >= 400:
                continue
            _fill_contacts_from_text(contacts, resp.text)
            if form_url is None:
                page_soup = BeautifulSoup(resp.text, "lxml")
                if page_soup.find("form"):
                    form_url = contact_url
            if contacts["email"] or contacts["telegram"] or contacts["whatsapp"]:
                break

    if not (contacts["email"] or contacts["telegram"] or contacts["whatsapp"]) and form_url:
        contacts["contact_form"] = form_url

    return contacts


# --- Основная логика -------------------------------------------------------

def profile_site(url: str, mode: str = state.MODE_SEO_AUDIT) -> dict[str, Any] | None:
    """
    Выполняет углублённый аудит сайта и сохраняет результат в state.py.

    Возвращает профиль или None, если сайт не прошёл отсев (нет Email/Telegram).

    :param url: адрес сайта
    :param mode: режим из state.MODE_*
    """
    url = _normalize_url(url)
    domain = urlparse(url).netloc.lower().split(":")[0]

    with httpx.Client(verify=False) as client:
        resp = _fetch(client, url)
        if resp is None:
            print(f"    [skip] {domain}: сайт недоступен")
            return None

        soup = BeautifulSoup(resp.text, "lxml")
        issues: list[str] = []

        # 1) Код ответа HTTP.
        if resp.status_code >= 400:
            issues.append(
                f"Сайт отвечает ошибкой (код {resp.status_code}), часть "
                f"посетителей и поисковиков может не увидеть страницы."
            )

        # 2) Заголовок сайта в поиске.
        title = _get_title(soup)
        if not title:
            issues.append(
                "У сайта нет заголовка для поиска, в Яндексе и Google карточка "
                "сайта выглядит непонятно."
            )
        elif len(title) < 15:
            issues.append(
                f"Заголовок сайта в поиске слишком короткий ({len(title)} символов), "
                f"клиенты не понимают, чем вы занимаетесь."
            )

        # 3) Описание страницы для поиска.
        description = _get_meta_content(soup, "description")
        if not description:
            issues.append(
                "Не заполнено описание страницы для поиска, в Яндексе карточка "
                "сайта выглядит обрезанной, клиенты реже кликают."
            )
        elif title and description.lower() == title.lower():
            issues.append(
                "Описание страницы для поиска повторяет заголовок, карточка сайта "
                "в выдаче выглядит однообразно."
            )

        # 4) Главный заголовок.
        h1_tags = soup.find_all("h1")
        if len(h1_tags) == 0:
            issues.append(
                "На странице не выделен главный заголовок, поисковикам сложнее "
                "понять, какую услугу продвигать."
            )
        elif len(h1_tags) > 1:
            issues.append(
                f"На странице несколько главных заголовков ({len(h1_tags)}), "
                f"поисковик путается, какую услугу считать основной."
            )

        # 5) Адаптивность под телефоны.
        if not _get_meta_content(soup, "viewport"):
            issues.append(
                "Сайт не адаптирован под телефоны, с мобильных неудобно читать и "
                "звонить, клиенты уходят."
            )

        # 6) Служебный файл для поисковых систем.
        robots_resp = _fetch(client, urljoin(url, "/robots.txt"))
        robots_text = ""
        if robots_resp is not None and robots_resp.status_code == 200:
            robots_text = robots_resp.text
        else:
            issues.append(
                "Не настроен служебный файл для поисковых систем (robots.txt), "
                "продвижение в поиске работает хуже."
            )

        # 7) Карта сайта для поисковых систем.
        sitemap_resp = _fetch(client, urljoin(url, "/sitemap.xml"))
        if sitemap_resp is None or sitemap_resp.status_code != 200:
            issues.append(
                "Не настроена карта сайта для поисковых систем, новые страницы "
                "дольше появляются в поиске."
            )

        # 8) Внутренние страницы (до 3 случайных).
        internal_links = _collect_internal_links(soup, url)
        if internal_links:
            sample = random.sample(
                internal_links, min(MAX_INTERNAL_PAGES, len(internal_links))
            )
            for page_url in sample:
                issues.extend(_check_internal_page(client, page_url, title))

        # 9) Живой контекст сайта (нужен для бизнес-сигналов по услугам).
        context = _collect_context(soup, url)

        # 10) Сигналы Sellbird с учётом режима и найденных услуг.
        signals = _collect_signals(
            soup, resp.text, robots_text, internal_links,
            context.get("services"), mode,
        )
        context["signals"] = signals

        # 11) Контакты.
        contacts = _collect_contacts(client, soup, resp.text, url)

    # --- Разделение режимов ---
    if mode == state.MODE_SELLBIRD_B2B:
        has_hook = len(signals) > 0
    else:  # seo_audit
        has_hook = len(issues) > 0

    # Автоотправка возможна только по Email. Всё остальное (Telegram, WhatsApp,
    # телефон, форма на сайте) — это ручной контакт для менеджера.
    has_autosend = bool(contacts["email"])
    has_manual = (
        bool(contacts["telegram"]) or bool(contacts["whatsapp"])
        or bool(contacts["phone"]) or bool(contacts["contact_form"])
    )

    # Сохраняем ВСЕ проверенные сайты (кроме недоступных), разделяя по статусам:
    #   DRAFT_READY    — есть зацепки И есть Email (можно автоотправить);
    #   MANUAL_CONTACT — есть зацепки и есть телефон/Telegram/WhatsApp/форма,
    #                    но нет Email (карточка для звонка / формы на сайте);
    #   SKIPPED        — точек роста не найдено.
    if not has_hook:
        status = state.STATUS_SKIPPED
        print(f"    [skip] {domain}: точек роста не найдено (SKIPPED)")
    elif has_autosend:
        status = state.STATUS_DRAFT_READY
    elif has_manual:
        status = state.STATUS_MANUAL_CONTACT
        print(f"    [manual] {domain}: нет Email, но есть телефон/мессенджер/"
              f"форма — для звонка / формы на сайте (MANUAL_CONTACT)")
    else:
        status = state.STATUS_SKIPPED

    # Читаемый домен (раскодируем Punycode xn--...).
    context["display_domain"] = _readable_domain(domain)

    # Поиск ФИО директора по ИНН (best-effort).
    if contacts["inn"]:
        contacts["director_name"] = discover.find_director_by_inn(contacts["inn"])

    score = min(MAX_SCORE, len(issues) * SCORE_PER_ISSUE)

    profile: dict[str, Any] = {
        "issues": issues,
        "score": score,
        "site_context": context,
        "signals": signals,
        "has_chat": _has_chat_or_booking(soup, resp.text),
        **contacts,
    }

    state.save_profiled_lead(url, profile, mode, status=status)

    return {"domain": domain, "url": url, "status": status, **profile}


def _print_result(result: dict[str, Any]) -> None:
    """Красиво печатает результат аудита в консоль."""
    line = "=" * 64
    print(line)
    print(f"САЙТ:    {result['url']}")
    print(f"ДОМЕН:   {result['domain']}")
    print(f"СТАТУС:  {result['status']}")
    print(f"EMAIL:   {result['email'] or '—'}")
    print(f"TELEGRAM:{result['telegram'] or '—'}")
    print(f"БАЛЛ:    {result['score']} / {MAX_SCORE}")

    context = result.get("site_context", {})
    print("-" * 64)
    print(f"Компания: {context.get('company_name') or '—'}")
    print(f"Город:    {context.get('city') or '—'}")

    if result.get("signals"):
        print("-" * 64)
        print(f"Бизнес-сигналы ({len(result['signals'])}):")
        for i, sig in enumerate(result["signals"], start=1):
            print(f"  {i}. {sig}")

    print("-" * 64)
    if result.get("issues"):
        print(f"Проблемы на сайте ({len(result['issues'])}):")
        for i, issue in enumerate(result["issues"], start=1):
            print(f"  {i}. {issue}")
    else:
        print("Технических проблем не найдено.")
    print(line)
    print()


if __name__ == "__main__":
    TEST_URLS = ["https://inuclear.ru/", "https://dental-24.ru/"]

    print("Запуск углублённого аудита сайтов...\n")
    for test_url in TEST_URLS:
        result = profile_site(test_url, state.MODE_SEO_AUDIT)
        if result is None:
            print(f"Сайт отсеян: {test_url}\n")
            continue
        _print_result(result)
