"""
brain.py — единый шлюз к языковым моделям (паттерн Sellbird: brain).

Все обращения к LLM идут через функцию ask_llm(). Провайдер берётся из
config.yaml:
  - "yandex" — облачный YandexGPT;
  - "ollama" — локальная модель через Ollama.

Если выбран Yandex, но он недоступен или в конфиге стоит заглушка ключа,
происходит автоматический fallback на локальную Ollama.
"""

from __future__ import annotations

import os
from typing import Any

import httpx
import yaml

# --- Пути и константы ------------------------------------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.yaml")

# Эндпоинт YandexGPT
YANDEX_URL = "https://llm.api.cloud.yandex.net/foundationModels/v1/completion"

# Температура генерации (одинаковая для обоих провайдеров)
TEMPERATURE = 0.3


# --- Загрузка конфигурации -------------------------------------------------

def load_config() -> dict[str, Any]:
    """Читает config.yaml и возвращает словарь настроек."""
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# --- Провайдеры ------------------------------------------------------------

def _call_yandex(system_prompt: str, user_prompt: str, cfg: dict[str, Any]) -> str:
    """Отправляет запрос в YandexGPT API и возвращает текст ответа."""
    api_key = str(cfg.get("yandex_api_key", ""))
    folder_id = str(cfg.get("yandex_folder_id", ""))
    model = str(cfg.get("yandex_model", "yandexgpt-lite"))

    headers = {
        "Authorization": f"Api-Key {api_key}",
        "x-folder-id": folder_id,
        "Content-Type": "application/json",
    }
    payload = {
        "modelUri": f"gpt://{folder_id}/{model}/latest",
        "completionOptions": {
            "stream": False,
            "temperature": TEMPERATURE,
            "maxTokens": 1000,
        },
        "messages": [
            {"role": "system", "text": system_prompt},
            {"role": "user", "text": user_prompt},
        ],
    }

    with httpx.Client(timeout=60.0) as client:
        resp = client.post(YANDEX_URL, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()

    try:
        return data["result"]["alternatives"][0]["message"]["text"].strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Некорректный ответ YandexGPT: {data}") from exc


def _call_ollama(system_prompt: str, user_prompt: str, cfg: dict[str, Any]) -> str:
    """Отправляет запрос в локальную Ollama и возвращает текст ответа."""
    base_url = str(cfg.get("ollama_url", "http://127.0.0.1:11434")).rstrip("/")
    model = str(cfg.get("ollama_model", "qwen2.5:7b"))
    url = f"{base_url}/api/chat"

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "stream": False,
        "options": {"temperature": TEMPERATURE},
    }

    with httpx.Client(timeout=120.0) as client:
        resp = client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()

    try:
        return data["message"]["content"].strip()
    except (KeyError, TypeError) as exc:
        raise RuntimeError(f"Некорректный ответ Ollama: {data}") from exc


# --- Публичный API ---------------------------------------------------------

def ask_llm(system_prompt: str, user_prompt: str) -> str:
    """
    Единая точка входа к LLM.

    Логика выбора провайдера:
      1. Если llm_provider == "yandex" и ключ задан (не заглушка) — пробуем YandexGPT.
      2. При ошибке YandexGPT или если провайдер "ollama"/ключ-заглушка —
         используем локальную Ollama.

    :param system_prompt: системная инструкция
    :param user_prompt: пользовательский запрос
    :return: текст ответа модели
    """
    cfg = load_config()
    provider = str(cfg.get("llm_provider", "ollama")).lower()
    yandex_key = str(cfg.get("yandex_api_key", ""))
    # Признак незаполненной заглушки из config.yaml
    key_is_placeholder = (not yandex_key) or ("YOUR_" in yandex_key)

    if provider == "yandex" and not key_is_placeholder:
        try:
            print("[brain] Провайдер: YandexGPT")
            return _call_yandex(system_prompt, user_prompt, cfg)
        except Exception as exc:  # noqa: BLE001 — нужен любой сбой для fallback
            print(f"[brain] YandexGPT недоступен ({exc.__class__.__name__}). "
                  f"Переключаюсь на Ollama...")
    elif provider == "yandex":
        print("[brain] YandexGPT не настроен (ключ-заглушка в config.yaml). "
              "Использую Ollama...")

    # Fallback и основной режим — локальная Ollama.
    print("[brain] Провайдер: Ollama")
    return _call_ollama(system_prompt, user_prompt, cfg)


if __name__ == "__main__":
    # Небольшой тест: отвечает ли модель.
    print(ask_llm("Ты полезный ассистент.", "Скажи одно короткое слово: привет"))
