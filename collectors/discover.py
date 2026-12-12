"""
collectors/discover.py — поиск сайтов компаний через Yandex Search API (v2).

Паттерн Sellbird: collectors. Модуль читает ключи из config.yaml и, если они
заполнены (не заглушки), обращается к Yandex Search API v2, декодирует
base64-поле rawData (XML выдачи Яндекса), извлекает домены компаний и
добавляет их в базу через state.add_lead() со статусом NEW.

Страницы выдачи: первая страница (ТОП-10, page=0) ПРОПУСКАЕТСЯ, так как
компании с первого экрана поиска уже видны и им не нужен базовый SEO-аудит.
Забираем результаты со 2-й по 5-ю страницы выдачи (page=1, 2, 3, 4 при
нумерации с нуля, то есть позиции с 11 по 50). После фильтрации агрегаторов
(2ГИС, ПроДокторов, Zoon, Яндекс Карты) на проверку уходит 20-30 уникальных
сайтов компаний за один запуск. Это одинаково для всех режимов:
  - "sellbird_b2b" — компании с позиций 11-50, нужна AI-автоматизация;
  - "seo_audit"    — компании с позиций 11-50, нужен рост в ТОП.

Если ключи не заданы — печатает понятное сообщение и возвращает пустой список
(в этом случае используйте ручной ввод списка сайтов в дашборде).

Запуск для теста:
    python collectors/discover.py "стоматология Улан-Удэ" seo_audit
"""

from __future__ import annotations

import base64
import os
import re
import sys
from urllib.parse import urlparse

import httpx
import yaml
from bs4 import BeautifulSoup

# Позволяем запускать файл напрямую: добавляем корень проекта в sys.path.
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import state  # noqa: E402  (импорт после настройки sys.path)

# --- Константы -------------------------------------------------------------

CONFIG_PATH = os.path.join(_PROJECT_ROOT, "config.yaml")

# Эндпоинт Yandex Search API v2.
YANDEX_SEARCH_URL = "https://searchapi.api.cloud.yandex.net/v2/web/search"

TIMEOUT = 30.0

# Сколько доменов максимум возвращаем за один запуск (общий предохранитель).
# Жёсткое ограничение в 6-10 сайтов убрано: после фильтрации агрегаторов
# на проверку должно уходить 20-30 уникальных сайтов компаний.
MAX_RESULTS = 30

# Страницы выдачи (параметр page) в зависимости от режима.
# page=0 — это 1-я страница выдачи (ТОП-10), page=1 — 2-я и т.д.
# Первую страницу (ТОП-10) ПРОПУСКАЕМ: компании на первом экране поиска уже
# видны и им не нужен базовый SEO-аудит. Забираем страницы 2-5 (page=1, 2, 3, 4),
# то есть позиции с 11 по 50 — там компании, которым реально нужен рост в ТОП.
MODE_PAGES: dict[str, tuple[int, ...]] = {
    # Компании с позиций 11-50: нужен рост в ТОП / AI-автоматизация.
    state.MODE_SELLBIRD_B2B: (1, 2, 3, 4),
    state.MODE_SEO_AUDIT: (1, 2, 3, 4),
}

# Целевой лимит уникальных доменов после фильтрации агрегаторов и СМИ.
# Ориентир — 20-30 уникальных сайтов компаний за один запуск.
MODE_TARGET: dict[str, int] = {
    state.MODE_SELLBIRD_B2B: 25,
    state.MODE_SEO_AUDIT: 25,
}

# Агрегаторы, маркетплейсы, справочники, госпорталы, соцсети и СМИ — исключаем.
# Важно: карты и каталоги (yandex.ru/maps, 2gis.ru, zoon.ru, prodoctorov.ru и т.п.)
# отдают компании из ДРУГИХ городов (например, Иваново при поиске по Улан-Удэ),
# поэтому их домены строго исключаем — в выдаче должны остаться только сайты
# самих компаний. Поддомены (*.yandex.ru, *.gosuslugi.ru) отсекаются _is_excluded.
EXCLUDED_DOMAINS = {
    "2gis.ru", "yandex.ru", "vk.com", "zoon.ru", "prodoctorov.ru",
    "avito.ru", "hh.ru", "youtube.com", "dzen.ru", "wildberries.ru",
    "ozon.ru", "gosuslugi.ru", "napopravku.ru", "doctu.ru",
    "sberhealth.ru", "docdoc.ru", "yell.ru", "flamp.ru", "spravker.ru",
    "catalyst.ru", "like.doctor", "32top.ru",
    # СМИ и новостные порталы — не являются потенциальными клиентами.
    "mk.ru", "kp.ru", "aif.ru", "rbc.ru", "baikal-daily.ru", "infpol.ru",
    "arigus.tv", "tass.ru", "ria.ru", "lenta.ru",
}

# Регулярка для поиска ФИО директора в тексте сниппетов.
_DIRECTOR_RE = re.compile(
    r"(?:генеральн\w+\s+)?директор\w*[^\n]{0,40}?"
    r"\b([А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё]+(?:\s+[А-ЯЁ][а-яё]+)?)",
    re.IGNORECASE,
)


# --- Загрузка конфигурации -------------------------------------------------

def load_config() -> dict:
    """Читает config.yaml и возвращает словарь настроек."""
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# --- Внутренние помощники --------------------------------------------------

def _is_placeholder(value: str) -> bool:
    """Проверяет, что значение пустое или содержит заглушку YOUR_..."""
    return (not value) or ("YOUR_" in value)


def _normalize_domain(domain: str) -> str:
    """Приводит домен к нижнему регистру и убирает префикс www."""
    domain = domain.lower().split(":")[0]
    if domain.startswith("www."):
        domain = domain[4:]
    return domain


def _is_excluded(domain: str) -> bool:
    """Проверяет, входит ли домен в список исключённых (агрегаторы/соцсети)."""
    for blocked in EXCLUDED_DOMAINS:
        if domain == blocked or domain.endswith("." + blocked):
            return True
    return False


def _extract_domains_from_xml(xml_text: str) -> list[str]:
    """
    Извлекает домены из XML выдачи Яндекса.

    В XML есть теги <url> (адрес документа) и <domain> (домен). Берём оба,
    приводя к чистому домену.
    """
    soup = BeautifulSoup(xml_text, "xml")
    domains: list[str] = []

    for tag in soup.find_all(["url", "domain"]):
        raw = tag.get_text(strip=True)
        if not raw:
            continue
        candidate = raw if "://" in raw else "https://" + raw
        domain = _normalize_domain(urlparse(candidate).netloc)
        if domain:
            domains.append(domain)

    return domains


def _auth_headers(api_key: str) -> dict[str, str]:
    """Формирует заголовки авторизации для Yandex Search API."""
    return {
        "Authorization": f"Api-Key {api_key}",
        "Content-Type": "application/json",
    }


# --- Публичный API ---------------------------------------------------------

def _search_page(
    client: httpx.Client,
    headers: dict[str, str],
    query: str,
    folder_id: str,
    page: int,
) -> list[str]:
    """
    Выполняет один запрос к Yandex Search API для указанной страницы выдачи.

    :param page: номер страницы выдачи (0 = 1-я страница)
    :return: список доменов из XML-ответа (без фильтрации агрегаторов)
    """
    payload = {
        "query": {
            "searchType": "SEARCH_TYPE_RU",
            "queryText": query,
            "page": page,  # номер страницы выдачи
        },
        "folderId": folder_id,
        # XML выдачи возвращается в base64-поле rawData.
        "responseFormat": "FORMAT_XML",
    }

    # --- Запрос к Yandex Search API ---
    try:
        resp = client.post(YANDEX_SEARCH_URL, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, httpx.TransportError) as exc:
        print(f"[discover] Ошибка запроса (страница {page}): "
              f"{exc.__class__.__name__}: {exc}")
        return []

    raw_b64 = data.get("rawData")
    if not raw_b64:
        print(f"[discover] Пустой ответ (страница {page}, нет rawData).")
        return []

    # --- Декодирование base64 -> XML ---
    try:
        xml_text = base64.b64decode(raw_b64).decode("utf-8", errors="ignore")
    except Exception as exc:  # noqa: BLE001 — некорректный base64
        print(f"[discover] Не удалось декодировать rawData (страница {page}): {exc}")
        return []

    return _extract_domains_from_xml(xml_text)


def discover(query: str, mode: str = state.MODE_SEO_AUDIT) -> list[str]:
    """
    Ищет сайты компаний через Yandex Search API v2 с учётом режима.

    :param query: поисковый запрос, например "стоматология Улан-Удэ"
    :param mode: режим из state.MODE_* (определяет страницы выдачи)
    :return: список найденных доменов (до MAX_RESULTS) или [] при отсутствии ключей
    """
    cfg = load_config()
    api_key = str(cfg.get("yandex_api_key", ""))
    folder_id = str(cfg.get("yandex_folder_id", ""))

    # Ключи не заполнены — понятное сообщение вместо падения.
    if _is_placeholder(api_key) or _is_placeholder(folder_id):
        print("[discover] Ключи Yandex Search API не заданы (yandex_api_key / "
              "yandex_folder_id в config.yaml).")
        print("           Укажите их для автопоиска ИЛИ используйте ручной ввод "
              "списка сайтов в дашборде (кнопка «Проверить список»).")
        return []

    headers = _auth_headers(api_key)
    pages = MODE_PAGES.get(mode, MODE_PAGES[state.MODE_SEO_AUDIT])
    # Целевой лимит уникальных доменов после фильтрации агрегаторов и СМИ.
    target = MODE_TARGET.get(mode, MAX_RESULTS)
    print(f"[discover] Режим: {mode}, страницы выдачи: {pages}, "
          f"цель: {target} доменов")

    domains: list[str] = []
    seen: set[str] = set()

    with httpx.Client(timeout=TIMEOUT) as client:
        for page in pages:
            # Набрали нужное количество — дальше страницы не запрашиваем.
            if len(domains) >= target:
                break

            print(f"[discover] Обработка страницы выдачи: {page}")
            for domain in _search_page(client, headers, query, folder_id, page):
                if _is_excluded(domain) or domain in seen:
                    continue
                seen.add(domain)
                domains.append(domain)
                if len(domains) >= target:
                    break

    # Регистрируем найденные домены в базе со статусом NEW.
    for domain in domains:
        state.add_lead(f"https://{domain}", mode=mode)

    return domains


def find_director_by_inn(inn: str) -> str | None:
    """
    Best-effort поиск ФИО директора по ИНН через Yandex Search API.

    Возвращает найденное ФИО или None. При отсутствии ключей или ошибке — None.
    """
    if not inn:
        return None

    cfg = load_config()
    api_key = str(cfg.get("yandex_api_key", ""))
    folder_id = str(cfg.get("yandex_folder_id", ""))
    if _is_placeholder(api_key) or _is_placeholder(folder_id):
        return None

    payload = {
        "query": {
            "searchType": "SEARCH_TYPE_RU",
            "queryText": f"ИНН {inn} директор",
        },
        "folderId": folder_id,
        "responseFormat": "FORMAT_XML",
    }

    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            resp = client.post(
                YANDEX_SEARCH_URL, headers=_auth_headers(api_key), json=payload
            )
            resp.raise_for_status()
            data = resp.json()
        raw_b64 = data.get("rawData")
        if not raw_b64:
            return None
        xml_text = base64.b64decode(raw_b64).decode("utf-8", errors="ignore")
    except Exception:  # noqa: BLE001 — поиск директора не критичен
        return None

    # Склеиваем текст всех тегов и ищем упоминание директора.
    text = BeautifulSoup(xml_text, "xml").get_text(" ", strip=True)
    match = _DIRECTOR_RE.search(text)
    if match:
        return match.group(1).strip()
    return None


if __name__ == "__main__":
    # Тестовый прогон: запрос и режим из аргументов или по умолчанию.
    query = sys.argv[1] if len(sys.argv) > 1 else "стоматология Улан-Удэ"
    mode = sys.argv[2] if len(sys.argv) > 2 else state.MODE_SEO_AUDIT
    print(f"Поиск сайтов по запросу: {query} (режим: {mode})\n")

    found = discover(query, mode)
    if found:
        print(f"Найдено доменов ({len(found)}):")
        for i, dom in enumerate(found, start=1):
            print(f"  {i}. {dom}")
    else:
        print("Ничего не найдено (или ключи не заданы / поисковик недоступен).")
