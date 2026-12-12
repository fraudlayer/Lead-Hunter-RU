"""
agents/writer.py — агент трёхэтапной генерации черновиков холодных писем.

Паттерн Sellbird: agents. Связывает данные из state, генерацию через brain,
редактуру по правилам Википедии и двойной контроль качества через gate.

Этапы:
  1. Писатель — живое персональное письмо с привязкой к фактам сайта.
  2. Редактор — humanize_by_wiki_rules(): точечно убирает маркеры ИИ,
     сохраняя факты о компании и смысл.
  3. Двойной Gate — анти-ИИ + проверка смысла/экспертности; при провале
     одна повторная генерация.

Запуск теста:
    python agents/writer.py
"""

from __future__ import annotations

import json
import os
import re
import sys

# Позволяем запускать файл напрямую: добавляем корень проекта в sys.path.
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import brain  # noqa: E402
import gate  # noqa: E402
import state  # noqa: E402

PROMPT_PATH = os.path.join(_PROJECT_ROOT, "prompts", "writer.md")

# Системная инструкция для генерации второго письма (ответ клиенту).
# Это ответ на "Да, расскажите подробнее", поэтому письмо не дублирует первое,
# а сразу переходит к конкретике по найденным ошибкам и нашему предложению.
SOLUTION_SYSTEM_PROMPT = (
    "Ты SEO-специалист из команды, которая продвигает клиники и компании в "
    "Яндексе под ключ. Пишешь второе письмо заинтересованному клиенту: он уже "
    "ответил 'Да, расскажите подробнее', поэтому не повторяй первое письмо и не "
    "представляйся заново. Сразу переходи к конкретным страницам с ошибками и к "
    "своему предложению как исполнителя. Пиши живым деловым языком, чистым "
    "текстом без Markdown (без ### и **), без длинных тире, канцелярита и "
    "технических терминов. Строго запрещены квадратные скобки и плейсхолдеры "
    "([Ваше имя], [Компания]), сырой тег <title>, кавычки-ёлочки, подпись "
    "'С уважением' и технические URL-пути со слешами (/specs/, /uslugi/ и т.п.), "
    "а также слово 'комплексное' (например, 'комплексное SEO-продвижение') — "
    "вместо него пиши живые формулировки вроде 'возьмем продвижение сайта на "
    "себя'. Название компании упоминай не более одного раза. Ровно два коротких "
    "абзаца, 350-550 символов."
)

# Системная инструкция для второго письма в B2B-режиме (ответ клиенту).
# В B2B предлагаем не SEO, а внедрение AI-ассистента для записи клиентов и
# ответов в мессенджерах. Без упоминания года в подвале и SEO.
SOLUTION_B2B_SYSTEM_PROMPT = (
    "Ты специалист по внедрению AI-ассистентов для клиник и компаний из команды, "
    "которая автоматизирует запись клиентов и ответы в мессенджерах под ключ. "
    "Пишешь второе письмо заинтересованному клиенту: он уже ответил 'Да, "
    "расскажите подробнее', поэтому не повторяй первое письмо и не представляйся "
    "заново. Сразу переходи к предложению: внедрение AI-ассистента, который берет "
    "на себя онлайн-запись клиентов и ответы на вопросы в мессенджерах и чате "
    "24/7, чтобы не терять тех, кому неудобно звонить. Пиши живым деловым языком, "
    "чистым текстом без Markdown (без ### и **), без длинных тире и канцелярита, "
    "без технических терминов. Строго запрещены квадратные скобки и плейсхолдеры, "
    "сырой тег <title>, кавычки-ёлочки. Строго запрещено упоминать год в подвале, "
    "страницы сайта, SEO и чужой город из текста страницы. Ровно два коротких "
    "абзаца, 350-550 символов."
)

# Системная инструкция для скрипта звонка/формы (когда нет Email/TG).
SCRIPT_SYSTEM_PROMPT = (
    "Ты опытный менеджер по продажам. Составляешь короткий скрипт-предложение "
    "для звонка или для формы на сайте: 2-3 предложения, деловой живой тон, "
    "без технических терминов и штампов. Строго запрещены квадратные скобки и "
    "плейсхолдеры, сырой тег <title>, кавычки-ёлочки и длинные тире. "
    "Приветствие: Добрый день! или Здравствуйте!"
)

# Инструкция по написанию живого первого письма (после приветствия).
OPENING_DIVERSITY_GUIDE = (
    "Пиши первое письмо так же естественно, грамотно и живо, как второе письмо, "
    "только сжато (3-4 предложения, 300-450 символов). Структура: приветствие, "
    "суть, мягкий вопрос. Пример сути: 'Заглянул на сайт вашей клиники - у вас "
    "сильные направления, но на части страниц не заполнены описания для поиска и "
    "не выделены главные заголовки. Из-за этого Яндекс хуже понимает приоритетные "
    "услуги и ставит сайт ниже конкурентов.' Пример вопроса: 'Подскажите, "
    "актуально ли сейчас увеличить поток заявок из поиска - могу коротко прислать, "
    "что именно стоит поправить в первую очередь?'. Строго запрещено: начинать "
    "предложение с обрывков заголовка (например 'Стоматология цифрового дизайна "
    "улыбки в Улан:') и подставлять название компании перед фрагментом "
    "('Диагрупп не везде заполнены...'). Не начинай со слабого 'На вашем сайте' / "
    "'На сайте'. Заканчивай только мягким вопросом, без 'Спасибо за внимание'."
)

# --- Редактура по правилам Википедии ---------------------------------------

# Замена штампов/канцелярита на простые формулировки.
WIKI_REPLACEMENTS = {
    "доброго времени суток": "здравствуйте",
    "уникальное торговое предложение": "предложение",
    "уникальное предложение": "предложение",
    "комплексный подход": "подход",
    "комплексное seo-продвижение": "продвижение сайта под ключ",
    "комплексное продвижение": "продвижение сайта под ключ",
    "комплексное": "возьмем продвижение сайта на себя",
    "повысить конверсию": "получать больше клиентов",
    "в современном мире": "",
    "вывести в топ": "поднять в поиске",
    "эффективное решение": "решение",
    "бесшовный": "удобный",
    "ключевой": "главный",
    "данный": "этот",
    "является": "это",
}

# Замена технических терминов на понятные слова.
TECH_REPLACEMENTS = {
    "meta description": "описание страницы",
    "мета-тег": "описание страницы",
    "schema.org": "разметка",
    "viewport": "адаптация под телефон",
    "ранжирование": "позиции в поиске",
    "индексация": "появление в поиске",
    "robots.txt": "служебный файл сайта",
    "sitemap": "карта сайта",
    "title": "заголовок страницы",
    "h1": "заголовок",
    "h2": "подзаголовок",
    "seo": "продвижение",
}


# --- Вспомогательные функции -----------------------------------------------

def load_system_prompt() -> str:
    """Читает системный промпт из prompts/writer.md."""
    with open(PROMPT_PATH, encoding="utf-8") as f:
        return f.read().strip()


def _parse_json(raw: str | None, default):
    """Безопасно разбирает JSON из базы, возвращая default при ошибке."""
    try:
        parsed = json.loads(raw) if raw else default
        return parsed if isinstance(parsed, type(default)) else default
    except (json.JSONDecodeError, TypeError):
        return default


def _primary_contact(lead: dict) -> str | None:
    """Возвращает лучший доступный способ связи для лида."""
    if lead.get("email"):
        return lead["email"]
    if lead.get("telegram"):
        return lead["telegram"]
    if lead.get("whatsapp"):
        return lead["whatsapp"]
    if lead.get("phone"):
        return lead["phone"]
    if lead.get("contact_form"):
        return f"Форма на сайте: {lead['contact_form']}"
    return None


def _clean_placeholders(text: str) -> str:
    """
    Убирает плейсхолдеры и мусор, чтобы письмо было готово к отправке:
    квадратные скобки ([Ваше имя], [Компания]), сырой тег <title> вместе с его
    содержимым. После удаления нормализует пробелы.
    """
    # Сырой <title>...</title> и его содержимое — вырезаем целиком.
    text = re.sub(r"<title[^>]*>.*?</title>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"</?title[^>]*>", "", text, flags=re.IGNORECASE)
    # Плейсхолдеры вида [Ваше имя], [Компания], [Имя].
    text = re.sub(r"\[[^\]]{0,60}\]", "", text)
    # Одиночные оставшиеся квадратные скобки тоже убираем.
    text = text.replace("[", "").replace("]", "")
    # Нормализуем пробелы, оставшиеся после удаления.
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)
    return text.strip()


def _collapse_duplicate_company(text: str, company_name: str | None) -> str:
    """
    Убирает подряд идущее дублирование названия компании, которое возникает
    при вставке бренда в начало предложения (например «Диагрупп: диагрупп»
    или «Диагрупп Диагрупп»).
    """
    if not company_name:
        return text
    name = company_name.strip()
    if not name:
        return text
    # «Диагрупп: диагрупп» -> «Диагрупп».
    text = re.sub(
        rf"{re.escape(name)}\s*[:\-]\s*{re.escape(name)}\b",
        name, text, flags=re.IGNORECASE,
    )
    # «Диагрупп Диагрупп» -> «Диагрупп».
    text = re.sub(
        rf"\b{re.escape(name)}(?:\s+{re.escape(name)})+\b",
        name, text, flags=re.IGNORECASE,
    )
    return text


def _strip_signature(text: str) -> str:
    """
    Убирает подписи и служебные фразы: «С уважением, Иван» вместе со всем, что
    идёт после него, а также фразу «непонятно, чем вы занимаетесь». Письмо
    должно заканчиваться только коротким вовлекающим вопросом.
    """
    # Всё от «С уважением» до конца письма удаляем (подпись с именем и т.п.).
    text = re.sub(r"\s*с\s+уважением\b.*$", "", text, flags=re.IGNORECASE | re.DOTALL)
    # «непонятно, чем вы занимаетесь» и близкие вариации убираем.
    text = re.sub(
        r"непонятно,?\s+чем\s+(?:вы\s+)?занимает\w*",
        "", text, flags=re.IGNORECASE,
    )
    text = re.sub(r"\s+([,.!?])", r"\1", text)
    return text.strip()


def _plain_issue_text(issue: str) -> str:
    """
    Убирает из текста ошибки технический путь страницы («Страница /uslugi/: ...»)
    и любые URL-пути со слешами, оставляя понятное руководителю описание.
    """
    text = re.sub(r"^\s*Страница\s+\S+\s*:\s*", "", issue).strip()
    text = re.sub(r"/[a-z][a-z0-9\-]+/", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def humanize_by_wiki_rules(draft: str, site_context: dict | None = None) -> str:
    """
    Этап 2 (Редактор). Точечно убирает маркеры ИИ по правилам Википедии:
    длинные тире, кавычки-ёлочки, канцелярит, штампы и технические термины.

    Факты о компании и смысл предложения сохраняются (только замены слов).

    :param draft: текст от «Писателя»
    :param site_context: контекст сайта (не изменяется, используется для контроля)
    :return: отредактированный текст
    """
    text = gate.sanitize_draft(draft or "")
    # Убираем шаблонные заходы ИИ («Заглянул на сайт», «заметил») и гарантируем
    # начало письма с приветствия «Добрый день!».
    text = gate.remove_forbidden_openers(text)

    # Переписываем слабое начало второго предложения («На вашем сайте»/
    # «На сайте») с упором на название компании или конкретную услугу.
    company_name = None
    service = None
    if isinstance(site_context, dict):
        company_name = site_context.get("company_name")
        services = site_context.get("services")
        if isinstance(services, list) and services:
            service = services[0]
    text = gate.rewrite_weak_opener(text, company_name, service)

    # Убираем плейсхолдеры/скобки/сырой <title> и дублирование названия компании,
    # чтобы письмо было живым и готовым к отправке (без «Диагрупп: диагрупп»).
    text = _clean_placeholders(text)
    text = _collapse_duplicate_company(text, company_name)

    # Убираем подписи («С уважением») и фразу «непонятно, чем вы занимаетесь».
    text = _strip_signature(text)

    # Заменяем штампы/канцелярит на простые формулировки.
    for bad, good in WIKI_REPLACEMENTS.items():
        text = re.sub(re.escape(bad), good, text, flags=re.IGNORECASE)

    # Заменяем технические термины на понятные слова.
    for bad, good in TECH_REPLACEMENTS.items():
        text = re.sub(rf"\b{re.escape(bad)}\b", good, text, flags=re.IGNORECASE)

    # Убираем возможные дубли пробелов и пробелы перед знаками препинания.
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([,.!?])", r"\1", text)
    return text.strip()


# --- Шпаргалка для оператора (подробный разбор + план) ---------------------

def _extract_page_paths(issues: list[str]) -> list[str]:
    """
    Извлекает реальные URL/пути страниц из текста ошибок.

    Профайлер формирует ошибки вида "Страница /uslugi/: ...", поэтому вытаскиваем
    именно эти пути, чтобы во втором письме ссылаться на конкретные страницы.
    """
    paths: list[str] = []
    for issue in issues:
        match = re.search(r"Страница\s+(\S+?)\s*:", issue)
        if match:
            path = match.group(1)
            if path not in paths:
                paths.append(path)
    return paths


def build_solution_prompt(lead: dict, mode: str) -> str:
    """Формирует запрос к LLM на составление второго письма (ответ клиенту)."""
    domain = lead.get("domain", "")
    context = _parse_json(lead.get("site_context"), {})
    issues = _parse_json(lead.get("seo_issues"), [])
    signals = context.get("signals", []) if isinstance(context, dict) else []

    lines: list[str] = [f"Сайт: {domain}"]
    if isinstance(context, dict):
        if context.get("company_name"):
            lines.append(f"Компания: {context['company_name']}")
        # Город в B2B НЕ подставляем: он часто из текста страницы и может быть
        # чужим (например Иваново при поиске по Улан-Удэ).
        if context.get("city") and mode != state.MODE_SELLBIRD_B2B:
            lines.append(f"Город: {context['city']}")
        if context.get("services"):
            lines.append("Услуги: " + ", ".join(context["services"][:6]))

    # --- Режим B2B: предложение AI-ассистента для записи и ответов ---
    if mode == state.MODE_SELLBIRD_B2B:
        lines.append("Режим: универсальный B2B (компания в ТОПе, нужна AI-автоматизация).")
        lines.append("Реальные бизнес-сигналы с сайта:")
        lines += [f"- {s}" for s in signals] or ["- нет данных"]
        lines.append("")
        lines.append(
            "Напиши ВТОРОЕ письмо клиенту, который уже ответил 'Да, расскажите "
            "подробнее'. Это ответ заинтересованному человеку, а не первое "
            "холодное письмо, поэтому не повторяй приветствие и рассказ о себе и "
            "сразу переходи к делу. Структура ровно из двух коротких абзацев:\n"
            "1) Что мы предлагаем: внедрение AI-ассистента, который берет на себя "
            "онлайн-запись клиентов и ответы на вопросы в мессенджерах и чате "
            "24/7, чтобы не терять тех, кому неудобно звонить, и разгрузить "
            "администраторов.\n"
            "2) Как это работает у вас: ассистент отвечает на частые вопросы и "
            "записывает клиентов круглосуточно, вы получаете больше записей без "
            "роста нагрузки на сотрудников, плюс легкий призыв обсудить детали.\n"
            "Пиши без Markdown (без ### и **), без длинных тире и канцелярита, "
            "без технических терминов. Строго запрещено упоминать год в подвале, "
            "страницы сайта и SEO. Объем 350-550 символов. Говори от лица "
            "исполнителя, который внедряет ассистента под ключ."
        )
        return "\n".join(lines)

    # --- Режим SEO-аудита: суть проблемы простым языком, БЕЗ ссылок ---
    lines.append("Найденные проблемы (опиши простым языком, БЕЗ ссылок и адресов):")
    plain_issues = [_plain_issue_text(i) for i in issues]
    lines += [f"- {i}" for i in plain_issues] or ["- критичных проблем не найдено"]

    if signals:
        lines.append("Наблюдения по сайту:")
        lines += [f"- {s}" for s in signals]

    lines.append("")
    lines.append(
        "Напиши ВТОРОЕ письмо клиенту, который уже ответил 'Да, расскажите "
        "подробнее'. Это ответ заинтересованному человеку, а не первое холодное "
        "письмо, поэтому не повторяй приветствие и рассказ о себе и сразу "
        "переходи к делу. Структура ровно из двух коротких абзацев:\n"
        "1) В чём суть проблемы простым языком, БЕЗ технических URL-путей и "
        "адресов: например, в карточках врачей и разделе услуг не заполнены "
        "описания для поиска, а на основных страницах не выделены главные "
        "заголовки, из-за этого Яндекс ставит сайт ниже конкурентов на 2-3 "
        "страницу выдачи и теряются заявки.\n"
        "2) Что конкретно мы как команда предлагаем поправить, чтобы поднять "
        "страницы в поиске (соберем целевые запросы клиентов, настроим "
        "структуру заголовков и коммерческие факторы под алгоритмы Яндекса), и "
        "легкий призыв обсудить детали или прислать полный разбор.\n"
        "Пиши без Markdown (без ### и **), без длинных тире и канцелярита, без "
        "технических терминов (meta description, schema.org, H1) и без подписи "
        "'С уважением'. Строго запрещено вставлять URL-пути со слешами "
        "(/specs/, /uslugi/ и т.п.). Не используй слово 'комплексное' — вместо "
        "него пиши живые формулировки вроде 'возьмем продвижение сайта на себя'. "
        "Объем 350-550 символов. Говори от лица исполнителя, который предлагает "
        "услуги под ключ."
    )
    return "\n".join(lines)


def _fallback_solution_plan(lead: dict, mode: str = state.MODE_SEO_AUDIT) -> str:
    """Собирает второе письмо без LLM, если генерация недоступна."""
    context = _parse_json(lead.get("site_context"), {})

    # --- Режим B2B: предложение AI-ассистента для записи и ответов ---
    if mode == state.MODE_SELLBIRD_B2B:
        company = context.get("company_name") if isinstance(context, dict) else None
        first = (
            "Предлагаем внедрить AI-ассистента, который берет на себя онлайн-"
            "запись клиентов и ответы на вопросы в мессенджерах и чате "
            "круглосуточно. Часть пациентов не любит звонить и уходит к "
            "конкурентам, а ассистент не теряет такие обращения и записывает "
            "клиентов 24/7."
        )
        second = (
            "Он разгружает администраторов, отвечает на частые вопросы и "
            "записывает клиентов без ожидания. Готовы обсудить детали и "
            "показать, как это будет работать у вас."
        )
        if company:
            first = f"{company}: " + first[0].lower() + first[1:]
        return first + "\n\n" + second

    issues = _parse_json(lead.get("seo_issues"), [])

    if issues:
        first = (
            "В карточках врачей и разделе услуг не заполнены описания для поиска, "
            "а на основных страницах не выделены главные заголовки. Из-за этого "
            "Яндекс ставит сайт ниже конкурентов на 2-3 страницу выдачи, и вы "
            "теряете заявки там, где ищут ваши клиенты."
        )
    else:
        first = (
            "На основных страницах не заполнены описания для поиска и не выделены "
            "главные заголовки. Из-за этого Яндекс ставит сайт ниже конкурентов "
            "на 2-3 страницу выдачи, и вы теряете заявки там, где ищут ваши "
            "клиенты."
        )

    second = (
        "Мы берем это под ключ: соберем целевые запросы ваших клиентов, настроим "
        "правильную структуру заголовков и коммерческие факторы под алгоритмы "
        "Яндекса, чтобы поднять страницы в поиске. Готовы обсудить детали или "
        "прислать полный разбор сайта."
    )
    return first + "\n\n" + second


def _strip_markdown(text: str) -> str:
    """Убирает Markdown-символы (###, **, ```) из текста."""
    text = re.sub(r"```+", "", text)
    text = re.sub(r"\*\*+", "", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    return text.strip()


def generate_solution_plan(lead: dict, mode: str) -> str:
    """
    Генерирует второе письмо (ответ заинтересованному клиенту) простым текстом
    без Markdown.

    В режиме seo_audit — конкретика по страницам с ошибками плюс продвижение;
    в режиме sellbird_b2b — предложение AI-ассистента для записи клиентов и
    ответов в мессенджерах (без года в подвале и SEO).

    При ошибке LLM возвращает запасной вариант, собранный из данных аудита.
    """
    system_prompt = (
        SOLUTION_B2B_SYSTEM_PROMPT
        if mode == state.MODE_SELLBIRD_B2B
        else SOLUTION_SYSTEM_PROMPT
    )
    try:
        plan = brain.ask_llm(system_prompt, build_solution_prompt(lead, mode))
        plan = _strip_markdown(plan or "")
        # Чистим текст от кавычек-ёлочек и шаблонного слова «комплексное».
        plan = gate.sanitize_draft(plan)
        if plan:
            return plan
    except Exception as exc:  # noqa: BLE001 — ответ не должен ронять генерацию
        print(f"  [!] Не удалось сгенерировать ответ для {lead.get('domain')}: {exc}")
    return gate.sanitize_draft(_fallback_solution_plan(lead, mode))


def generate_sales_script(lead: dict, mode: str) -> str:
    """
    Генерирует короткий скрипт-предложение для звонка или формы на сайте.

    Используется, когда у лида нет Email/Telegram (статус MANUAL_CONTACT).
    При ошибке LLM возвращает запасной вариант из данных аудита.
    """
    try:
        script = brain.ask_llm(
            SCRIPT_SYSTEM_PROMPT, build_user_prompt(lead, mode)
        )
        script = _strip_markdown(script or "")
        # Чистим от кавычек-ёлочек и шаблонного слова «комплексное».
        script = gate.sanitize_draft(script)
        if script:
            return script
    except Exception as exc:  # noqa: BLE001 — скрипт не должен ронять генерацию
        print(f"  [!] Не удалось сгенерировать скрипт для {lead.get('domain')}: {exc}")
    return gate.sanitize_draft(_fallback_solution_plan(lead, mode))


def build_user_prompt(lead: dict, mode: str) -> str:
    """Формирует пользовательский запрос с контекстом сайта и зацепками."""
    domain = lead.get("domain", "")
    context = _parse_json(lead.get("site_context"), {})
    issues = _parse_json(lead.get("seo_issues"), [])
    signals = context.get("signals", []) if isinstance(context, dict) else []

    lines: list[str] = [f"Сайт: {domain}"]
    if isinstance(context, dict):
        if context.get("company_name"):
            lines.append(f"Компания: {context['company_name']}")
        # Город в B2B НЕ подставляем: он часто из текста страницы и может быть
        # чужим (например Иваново при поиске по Улан-Удэ).
        if context.get("city") and mode != state.MODE_SELLBIRD_B2B:
            lines.append(f"Город: {context['city']}")
        if context.get("services"):
            lines.append("Услуги: " + ", ".join(context["services"][:6]))
        if context.get("promotions"):
            lines.append("Акции: " + "; ".join(context["promotions"]))

    if mode == state.MODE_SELLBIRD_B2B:
        lines.append("Режим: универсальный B2B (компания в ТОПе, нужна AI-автоматизация).")
        lines.append("Реальные факты со страницы компании (услуги, онлайн-запись, "
                     "чат, мессенджеры, цены):")
        lines += [f"- {s}" for s in signals] or ["- нет данных"]
        lines.append(
            "Опирайся ТОЛЬКО на реальные факты со страницы: какие услуги оказывают, "
            "есть ли онлайн-запись, чат, мессенджеры, цены. Строго запрещено "
            "подставлять чужой город из текста страницы и повторять одну и ту же "
            "общую фразу про 'большой поток услуг'. Не упоминай устаревший год в "
            "подвале и малое число страниц. Предлагай конкретную пользу именно для "
            "этой компании (3-4 коротких предложения, 280-450 символов). Если нет "
            "онлайн-записи или чата, опирайся на то, что часть клиентов не любит "
            "звонить и уходит к конкурентам, а AI-помощник берет запись и ответы "
            "на вопросы на себя 24/7."
        )
    else:
        lines.append("Режим: SEO-аудит (компания теряет клиентов из поиска).")
        lines.append("Что можно улучшить (простыми словами):")
        lines += [f"- {i}" for i in issues] or ["- нет данных"]
        if signals:
            lines.append("Дополнительные наблюдения:")
            lines += [f"- {s}" for s in signals]

    lines.append("")
    lines.append(OPENING_DIVERSITY_GUIDE)
    lines.append("")
    if mode == state.MODE_SELLBIRD_B2B:
        length_rule = "280-450 символов"
    else:
        length_rule = "300-450 символов"
    lines.append(
        "Напиши короткое холодное письмо владельцу так же живо и грамотно, как "
        f"второе письмо: 3-4 коротких предложения, {length_rule}, без технических "
        "терминов и штампов, с мягким вопросом в конце. Название компании упомяни "
        "не более одного раза в естественном виде. Начинай сразу с 'Добрый день!' "
        "или 'Здравствуйте!'. Строго запрещено: вставлять сырой <title> и его "
        "обрывки, начинать предложение с фрагмента заголовка ('Стоматология "
        "цифрового дизайна улыбки в Улан:') и подставлять компанию перед "
        "фрагментом ('Диагрупп не везде заполнены...'). Не вставляй квадратные "
        "скобки и плейсхолдеры, не пиши 'Спасибо за внимание'."
    )
    return "\n".join(lines)


# --- Обработка лида --------------------------------------------------------

def process_lead(lead: dict, system_prompt: str) -> dict | None:
    """
    Обрабатывает один лид.

    - есть Email -> трёхэтапное письмо + двойной gate (DRAFT_READY);
    - только телефон/Telegram/WhatsApp/форма -> короткий скрипт для звонка или
      формы на сайте (MANUAL_CONTACT).

    :return: словарь с результатом или None, если лид не подходит.
    """
    domain = lead.get("domain", "")
    mode = lead.get("mode") or state.MODE_SEO_AUDIT
    context = _parse_json(lead.get("site_context"), {})
    issues = _parse_json(lead.get("seo_issues"), [])
    signals = context.get("signals", []) if isinstance(context, dict) else []
    hooks = list(issues) + list(signals)

    # Автоотправка — только по Email. Telegram, WhatsApp, телефон и форма на
    # сайте — это ручной контакт для менеджера (статус MANUAL_CONTACT).
    has_autosend = bool(lead.get("email"))
    has_manual = (
        bool(lead.get("telegram")) or bool(lead.get("whatsapp"))
        or bool(lead.get("phone")) or bool(lead.get("contact_form"))
    )
    if not hooks or not (has_autosend or has_manual):
        return None

    # Шпаргалка оператору (общая для обоих каналов).
    solution_plan = generate_solution_plan(lead, mode)
    state.update_solution(domain, solution_plan)

    # --- Канал "вручную": только телефон или форма на сайте ---
    if not has_autosend:
        script = generate_sales_script(lead, mode)
        state.update_draft(
            domain, script, state.GATE_PASSED,
            "Скрипт для звонка / формы", state.STATUS_MANUAL_CONTACT,
        )
        return {
            "domain": domain,
            "contact": _primary_contact(lead),
            "mode": mode,
            "issues": issues,
            "signals": signals,
            "draft": script,
            "passed": True,
            "reason": "Скрипт для звонка / формы",
            "solution_plan": solution_plan,
            "channel": "manual",
        }

    # --- Канал "авто": есть Email/Telegram ---
    contact = _primary_contact(lead)
    user_prompt = build_user_prompt(lead, mode)
    raw = brain.ask_llm(system_prompt, user_prompt)
    draft = humanize_by_wiki_rules(raw, context)
    passed, reason = gate.check_lead_gate(contact, hooks, draft, context)

    # Одна повторная генерация при провале.
    if not passed:
        retry_prompt = (
            user_prompt
            + f"\n\nПредыдущий вариант отклонён контролем качества: {reason}. "
            "Перепиши проще, живым языком, с привязкой к компании, "
            "без технических терминов и штампов, 3-4 коротких предложения."
        )
        raw_retry = brain.ask_llm(system_prompt, retry_prompt)
        draft = humanize_by_wiki_rules(raw_retry, context)
        passed, reason = gate.check_lead_gate(contact, hooks, draft, context)

    if passed:
        state.update_draft(
            domain, draft, state.GATE_PASSED, reason, state.STATUS_DRAFT_READY
        )
    else:
        state.update_draft(
            domain, draft, state.GATE_REJECTED, reason,
            lead.get("status", state.STATUS_DRAFT_READY),
        )

    return {
        "domain": domain,
        "contact": contact,
        "mode": mode,
        "issues": issues,
        "signals": signals,
        "draft": draft,
        "passed": passed,
        "reason": reason,
        "solution_plan": solution_plan,
        "channel": "auto",
    }


def run_writer_agent(mode: str | None = None) -> list[dict]:
    """
    Прогоняет агент по лидам, которым нужна генерация:
    DRAFT_READY (письмо для Email/TG) и MANUAL_CONTACT (скрипт для звонка/формы).

    :param mode: если задан — обрабатываем только лиды этого режима.
    """
    system_prompt = load_system_prompt()
    leads = state.get_all_leads()
    candidate_statuses = {
        state.STATUS_DRAFT_READY,
        state.STATUS_MANUAL_CONTACT,
        state.STATUS_PROFILED,  # на случай лидов из старых прогонов
    }

    results: list[dict] = []
    for lead in leads:
        if lead.get("status") not in candidate_statuses:
            continue
        if mode and (lead.get("mode") or state.MODE_SEO_AUDIT) != mode:
            continue
        try:
            result = process_lead(lead, system_prompt)
        except Exception as exc:  # noqa: BLE001 — не роняем весь прогон из-за одного лида
            print(f"  [!] Ошибка обработки {lead.get('domain')}: {exc}")
            continue
        if result is not None:
            results.append(result)
    return results


# --- Тестовый режим --------------------------------------------------------

def _ensure_test_lead() -> None:
    """Добавляет тестовый лид, если в базе нет подходящих."""
    leads = state.get_leads_by_status(state.STATUS_PROFILED)
    has_usable = any(
        _primary_contact(lead)
        and (_parse_json(lead.get("seo_issues"), [])
             or _parse_json(lead.get("site_context"), {}).get("signals"))
        for lead in leads
    )
    if has_usable:
        return

    print("[test] Нет подходящих лидов. Добавляю тестовый лид example-clinic.ru...")
    context = {
        "company_name": "Клиника Пример",
        "city": "Москва",
        "services": ["Стоматология", "Имплантация", "Ортодонтия"],
        "promotions": ["Скидка 15% на имплантацию"],
        "signals": ["Нет онлайн-записи", "Маленький сайт: мало внутренних страниц"],
    }
    state.save_profiled_lead(
        "https://example-clinic.ru",
        {
            "email": "info@example-clinic.ru",
            "issues": [
                "Отсутствует описание страницы",
                "На странице найдено 2 заголовка",
            ],
            "score": 36,
            "site_context": context,
            "signals": context["signals"],
        },
        mode=state.MODE_SEO_AUDIT,
    )


def _print_result(result: dict) -> None:
    """Красиво печатает результат работы агента."""
    line = "=" * 60
    print(line)
    print(f"ДОМЕН:   {result['domain']}")
    print(f"КОНТАКТ: {result['contact']}")
    print(f"РЕЖИМ:   {result['mode']}")
    print(f"GATE:    {'ПРОЙДЕН' if result['passed'] else 'ОТКЛОНЁН'} "
          f"({result['reason']})")
    print("-" * 60)
    print("ЧЕРНОВИК ПИСЬМА:")
    print(result["draft"])
    print(line)
    print()


if __name__ == "__main__":
    print("Запуск агента генерации писем...\n")
    _ensure_test_lead()
    results = run_writer_agent()

    if not results:
        print("Нет подходящих лидов для генерации писем.")
    else:
        for res in results:
            _print_result(res)
