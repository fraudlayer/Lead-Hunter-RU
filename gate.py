"""
gate.py — контроль качества письма (Rule-Based Gate, паттерн Sellbird: gate).

Оставляем только реальные проверки качества, чтобы хорошие живые письма
проходили фильтр:
  1) есть контакт (Email или Telegram);
  2) длина письма от 150 до 750 символов;
  3) нет запрещённых маркеров ИИ (длинные тире, кавычки-ёлочки, штампы,
     квадратные скобки-плейсхолдеры вида [Ваше имя], слова sentry, youremail,
     «потенциальные клиенты», «поисковых систем»);
  4) нет заумных SEO-терминов (meta description, schema.org, viewport, ранжируется);
  5) нет шаблонных заходов ИИ («Заглянул на сайт», «Зашел на сайт», «заметил»)
     и слова «комплексное» (принудительно переписываются в sanitize_draft());
  6) второе предложение не начинается со слов «На вашем сайте»/«На сайте»
     (принудительно переписывается в rewrite_weak_opener() с упоминанием
     названия компании или её услуги).

Возвращается кортеж (passed: bool, reason: str).
"""

from __future__ import annotations

import re

# --- Правила ---------------------------------------------------------------

# Простая проверка формата email.
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")

# Границы длины письма.
MIN_LENGTH = 150
MAX_LENGTH = 750

# Автоматическая чистка: замены запрещённых символов на допустимые.
SANITIZE_MAP = {
    "—": "-",
    "–": "-",
    "«": '"',
    "»": '"',
    "“": '"',
    "”": '"',
    "’": "'",
}

# Штампы и канцелярит ИИ.
AI_STOP_WORDS = [
    "доброго времени суток",
    "уникальное предложение",
    "уникальное торговое предложение",
    "комплексный подход",
    "комплексное",
    "в современном мире",
    # Запрет скучных однотипных текстов.
    "политика конфиденциальности",
    "потенциальные клиенты",
    "поисковых систем",
    "на вашем сайте заметил",
    # Запрет технических/фейковых адресов и их фрагментов в тексте письма.
    "sentry",
    "youremail",
    # Запрет подписей и служебных фраз: письмо заканчивается только вопросом.
    "с уважением",
    "спасибо за внимание",
    "чем вы занимаетесь",
    # Запрет шаблонного маркера ИИ.
    "заметил",
    # Запрет фамильярного приветствия (нужно "Добрый день!" / "Здравствуйте!").
    "привет",
]

# Заумные SEO-термины, непонятные владельцу бизнеса.
TECHNICAL_TERMS = [
    "meta description",
    "schema.org",
    "viewport",
    "ранжируется",
    "ранжирование",
]

# Остаточные запрещённые символы (после автоочистки их быть не должно).
# Квадратные скобки — это плейсхолдеры/шаблоны вида "[Ваше имя]", "[Компания]",
# поэтому письмо с ними отклоняется: оно не готово к отправке.
FORBIDDEN_CHARS = {
    "—": "длинное тире (—)",
    "«": "кавычка-ёлочка («)",
    "»": "кавычка-ёлочка (»)",
    "[": "квадратная скобка — плейсхолдер/шаблон ([)",
    "]": "квадратная скобка — плейсхолдер/шаблон (])",
}

# Шаблонные заходы ИИ, с которых запрещено начинать письмо.
# Пусто: живой заход вроде «Заглянул на сайт вашей клиники» теперь разрешён —
# запрет остаётся только на слабое «На вашем сайте»/«На сайте» (см. ниже).
FORBIDDEN_OPENERS: tuple[str, ...] = ()

# Живые замены шаблонного слова «комплексное» (и его форм).
# Например: «комплексное SEO-продвижение» -> «продвижение сайта под ключ».
COMPLEX_REPLACEMENTS = (
    (r"комплексн\w*\s+seo[\s-]*продвижени\w*", "продвижение сайта под ключ"),
    (r"комплексн\w*\s+продвижени\w*", "продвижение сайта под ключ"),
    (r"комплексн\w*\s+подход\w*", "подход"),
    (r"комплексн\w*", "возьмем продвижение сайта на себя"),
)

# Слово «комплексное» в любой форме (для финальной проверки).
COMPLEX_WORD_RE = re.compile(r"комплексн\w*", re.IGNORECASE)
# Формы слова «заметил» (запрещённый маркер ИИ).
NOTICED_RE = re.compile(r"\bзамети(л|ла|ли)\b", re.IGNORECASE)

# Технические URL-пути со слешами (/specs/, /uslugi/ и т.п.) запрещены в тексте
# письма: руководителю нужен простой язык, а не адреса страниц.
TECH_PATH_RE = re.compile(r"/[a-z][a-z0-9\-]+/", re.IGNORECASE)

# Слабое начало предложения (после приветствия): запрещено начинать текст
# со слов «На вашем сайте» или «На сайте».
WEAK_OPENER_RE = re.compile(
    r"^\s*(?:на вашем сайте|на сайте)\b[\s,:;\-—]*", re.IGNORECASE
)

# Границы предложений (для поиска второго предложения письма).
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _is_valid_email(email: str) -> bool:
    """Проверяет, что строка имеет корректный формат email."""
    return bool(EMAIL_RE.match(email.strip()))


def _has_word(text: str, word: str) -> bool:
    """Проверяет наличие слова/фразы по границам слов (без учёта регистра)."""
    pattern = rf"(?<![a-zа-яё0-9]){re.escape(word)}(?![a-zа-яё0-9])"
    return bool(re.search(pattern, text, re.IGNORECASE))


def _is_telegram_contact(contact: str) -> bool:
    """Проверяет, что контакт является ссылкой на Telegram."""
    low = contact.lower()
    return "t.me/" in low or "telegram.me/" in low


# --- Публичный API ---------------------------------------------------------

def _replace_complex(text: str) -> str:
    """Заменяет шаблонное слово «комплексное» на живые формулировки."""
    for pattern, replacement in COMPLEX_REPLACEMENTS:
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    return text


def sanitize_draft(text: str) -> str:
    """
    Автоматически чистит текст: заменяет длинные тире на дефисы,
    кавычки-ёлочки «» на обычные кавычки "", убирает шаблонное слово
    «комплексное», а также правит простые опечатки после генерации LLM
    (« и. » -> «, », двойные пробелы -> одинарные).
    """
    if not text:
        return ""
    for bad, good in SANITIZE_MAP.items():
        text = text.replace(bad, good)
    text = _replace_complex(text)
    # Простая правка опечаток после LLM: обрыв слова перед точкой («и. Также»)
    # превращаем в запятую, а случайные двойные пробелы схлопываем в один.
    text = re.sub(r"\s+и\.\s+", ", ", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def remove_forbidden_openers(text: str) -> str:
    """
    Убирает слово-маркер ИИ «заметил» и гарантирует, что письмо начинается с
    вежливого приветствия «Добрый день!». Естественные живые заходы вроде
    «Заглянул на сайт вашей клиники» не удаляются.
    """
    if not text:
        return ""
    result = text.strip()
    for opener in FORBIDDEN_OPENERS:
        result = re.sub(re.escape(opener), "", result, flags=re.IGNORECASE)
    result = NOTICED_RE.sub("", result)
    # Убираем лишние пробелы и пробелы перед знаками препинания.
    result = re.sub(r"\s+", " ", result)
    result = re.sub(r"\s+([,.!?;:])", r"\1", result).strip()
    # Гарантируем приветствие в начале письма.
    if result and not re.match(r"^(добрый день|здравствуйте)", result, re.IGNORECASE):
        result = "Добрый день! " + result
    return result


def _content_sentence(text: str) -> str:
    """
    Возвращает первое содержательное предложение после приветствия
    (то самое «второе предложение письма»).
    """
    parts = _SENTENCE_SPLIT_RE.split((text or "").strip())
    if len(parts) > 1:
        return parts[1].strip()
    return parts[0].strip() if parts else ""


def has_weak_opener(text: str) -> bool:
    """Проверяет, что второе предложение начинается с «На вашем сайте»/«На сайте»."""
    return bool(WEAK_OPENER_RE.match(_content_sentence(text)))


def _rewrite_weak_sentence(sentence: str, company_name: str | None, service: str | None) -> str:
    """
    Переписывает слабое начало «На вашем сайте...» в естественную живую фразу.

    «На вашем сайте не заполнено описание...» -> «У вас не заполнено описание...».

    Название компании здесь НЕ подставляем: конструкция «Компания: фрагмент»
    давала несогласованные обрывки («Диагрупп не везде заполнены...»). Параметры
    company_name/service оставлены для совместимости сигнатуры.
    """
    match = WEAK_OPENER_RE.match(sentence)
    if not match:
        return sentence
    rest = sentence[match.end():].lstrip()
    if rest:
        rest = rest[0].lower() + rest[1:] if rest[0].isupper() else rest
    return "У вас " + rest if rest else "У вас"


def rewrite_weak_opener(
    text: str,
    company_name: str | None = None,
    service: str | None = None,
) -> str:
    """
    Если второе предложение начинается с «На вашем сайте»/«На сайте»,
    переписывает начало с упором на название компании или конкретную услугу.

    Если письмо ещё не содержит приветствия (одно предложение), переписывает
    его целиком, чтобы заход всё равно не начинался с «На вашем сайте».
    """
    if not text:
        return ""
    parts = _SENTENCE_SPLIT_RE.split(text.strip())
    if len(parts) >= 2:
        parts[1] = _rewrite_weak_sentence(parts[1], company_name, service)
        return " ".join(parts)
    return _rewrite_weak_sentence(text.strip(), company_name, service)


def check_lead_gate(
    contact: str,
    hooks: list,
    draft_email: str,
    site_context: dict | None = None,
) -> tuple[bool, str]:
    """
    Проверяет контакт и черновик письма по набору правил.

    :param contact: способ связи (Email или Telegram)
    :param hooks: список зацепок (нужен хотя бы один повод написать)
    :param draft_email: сгенерированный текст письма
    :param site_context: контекст сайта (не влияет на вердикт, оставлен для совместимости)
    :return: (True, "OK") если письмо прошло gate, иначе (False, причина)
    """
    contact_str = (contact or "").strip()

    # Правило 1: есть контакт для автоотправки (Email или Telegram).
    is_email = "@" in contact_str and not contact_str.lower().startswith("форма")
    is_telegram = _is_telegram_contact(contact_str)
    if not (is_email or is_telegram):
        return False, "Нет контакта для автоотправки (нужен Email или Telegram)"
    if is_email and not _is_valid_email(contact_str):
        return False, "Некорректный формат email получателя"

    # Зацепка нужна, чтобы письмо имело повод.
    if not hooks:
        return False, "Нет зацепки (ошибок/сигналов) для письма"

    text = sanitize_draft(draft_email or "")

    # Правило 3: запрещённые маркеры ИИ.
    for char, description in FORBIDDEN_CHARS.items():
        if char in text:
            return False, f"Найден запрещённый маркер ИИ: {description}"

    # Принудительная проверка шаблонных заходов ИИ и слова «комплексное».
    low_text = text.lower()
    for opener in FORBIDDEN_OPENERS:
        if opener in low_text:
            return False, f"Шаблонный заход ИИ: «{opener}»"
    if NOTICED_RE.search(text):
        return False, "Найден штамп/канцелярит: «заметил»"
    if COMPLEX_WORD_RE.search(text):
        return False, "Найден штамп/канцелярит: «комплексное»"

    # Проверка разнообразия начала: второе предложение не должно начинаться
    # со слов «На вашем сайте»/«На сайте».
    if has_weak_opener(text):
        return False, ("Слабое начало: второе предложение начинается со слов "
                       "«На вашем сайте»/«На сайте»")

    for word in AI_STOP_WORDS:
        if _has_word(text, word):
            return False, f"Найден штамп/канцелярит: «{word}»"

    # Правило 4: заумные SEO-термины.
    for term in TECHNICAL_TERMS:
        if _has_word(text, term):
            return False, f"Найден технический термин: «{term}»"

    # Запрет технических URL-путей со слешами (/specs/, /uslugi/ и т.п.).
    if TECH_PATH_RE.search(text):
        return False, "Найден технический URL-путь со слешами в тексте письма"

    # Правило 2: длина письма.
    if len(text) < MIN_LENGTH:
        return False, f"Письмо слишком короткое ({len(text)} симв., минимум {MIN_LENGTH})"
    if len(text) > MAX_LENGTH:
        return False, f"Письмо слишком длинное ({len(text)} симв., максимум {MAX_LENGTH})"

    return True, "OK"


if __name__ == "__main__":
    good = (
        "Добрый день! У вас на сайте не заполнено описание страницы с "
        "имплантацией, из-за этого клиенты, которые ищут врача рядом, не "
        "доходят до вас и уходят к конкурентам из соседнего района. Могу "
        "подсказать, что стоит поправить в первую очередь. Подсказать?"
    )
    # Автозамена ёлочек и слова «комплексное».
    print(sanitize_draft("Текст — с «ёлочками» и комплексное SEO-продвижение"))
    # Принудительное переписывание шаблонного захода.
    print(remove_forbidden_openers(
        "Заглянул на сайт клиники и заметил проблему. Нужна помощь?"
    ))
    # Переписывание слабого начала второго предложения.
    print(rewrite_weak_opener(
        "Добрый день! На вашем сайте не заполнено описание страницы с "
        "имплантацией. Нужна помощь?",
        company_name="Dent studio",
    ))
    print(check_lead_gate("info@example.ru", ["Нет онлайн-записи"], good))
    print(check_lead_gate("t.me/clinic", ["Нет онлайн-записи"], good))
    print(check_lead_gate("", ["Нет онлайн-записи"], good))
    print(check_lead_gate("info@example.ru", ["Нет H1"],
                          "В письме про meta description. Вопрос?"))
    print(check_lead_gate(
        "info@example.ru", ["Нет онлайн-записи"],
        "Заглянул на сайт клиники, предлагаем комплексное SEO-продвижение. Вопрос?"
    ))
