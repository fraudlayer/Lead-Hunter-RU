"""
main.py — главный оркестратор пайплайна SEO-лидогенерации.

Паттерн Sellbird: orchestrator. Связывает все слои в один сценарий:
  1. discover — поиск доменов компаний по запросу (статус NEW);
  2. seo_profiler — углублённый аудит лидов со статусом NEW (статус PROFILED),
     пустышки удаляются из базы;
  3. writer — генерация писем для лидов PROFILED с проверкой через gate.

Поддерживаются режимы (mode):
  - state.MODE_SELLBIRD_B2B — компании из ТОПа (страницы 1-2 выдачи);
  - state.MODE_SEO_AUDIT    — SEO-аудит (страницы 2-4 выдачи).

Запуск для теста:
    python main.py "ремонт квартир Москва" seo_audit
"""

from __future__ import annotations

import sys
from typing import Any

import state
from agents import writer
from collectors import discover, seo_profiler


def run_pipeline(query: str, mode: str = state.MODE_SEO_AUDIT) -> dict[str, Any]:
    """
    Запускает полный пайплайн лидогенерации по поисковому запросу.

    :param query: поисковый запрос (ниша + город), например "ремонт квартир Москва"
    :param mode: режим из state.MODE_*
    :return: словарь со статистикой прогона
    """
    stats: dict[str, Any] = {
        "query": query,
        "mode": mode,
        "discovered": 0,
        "audited": 0,
        "skipped": 0,
        "drafts": 0,
        "passed": 0,
        "rejected": 0,
    }

    # --- Шаг 1: поиск доменов -------------------------------------------------
    print(f"\n[1/3] Поиск сайтов по запросу: {query} (режим: {mode})")
    domains = discover.discover(query, mode)
    stats["discovered"] = len(domains)
    print(f"      Найдено доменов: {len(domains)}")

    # --- Шаг 2: аудит новых лидов ---------------------------------------------
    print("\n[2/3] Углублённый аудит новых лидов...")
    new_leads = state.get_leads_by_status(state.STATUS_NEW)
    for lead in new_leads:
        url = lead.get("url")
        if not url:
            continue
        try:
            result = seo_profiler.profile_site(url, mode)
            if result is None:
                # Пустышка: удаляем из базы.
                state.delete_lead(lead.get("domain"))
                stats["skipped"] += 1
                print(f"      Отсеян: {lead.get('domain')}")
            else:
                stats["audited"] += 1
                print(f"      Аудит выполнен: {lead.get('domain')}")
        except Exception as exc:  # noqa: BLE001 — не роняем пайплайн из-за одного сайта
            print(f"      [!] Ошибка аудита {url}: {exc}")

    # --- Шаг 3: генерация писем -----------------------------------------------
    print("\n[3/3] Генерация писем и проверка через gate...")
    results = writer.run_writer_agent(mode)
    stats["drafts"] = len(results)
    stats["passed"] = sum(1 for r in results if r["passed"])
    stats["rejected"] = sum(1 for r in results if not r["passed"])
    print(f"      Черновиков: {stats['drafts']}, "
          f"прошли gate: {stats['passed']}, отклонено: {stats['rejected']}")

    return stats


def run_audit_urls(urls: list[str], mode: str = state.MODE_SEO_AUDIT) -> dict[str, Any]:
    """
    Прогоняет ручной список URL: углублённый аудит -> генерация писем.

    Пустышки (без контактов/зацепок) в базу не попадают.

    :param urls: список адресов сайтов (можно без схемы, напр. "site.ru")
    :param mode: режим из state.MODE_*
    :return: словарь со статистикой прогона
    """
    stats: dict[str, Any] = {
        "provided": len(urls),
        "mode": mode,
        "audited": 0,
        "skipped": 0,
        "drafts": 0,
        "passed": 0,
        "rejected": 0,
    }

    # --- Аудит каждого переданного сайта --------------------------------------
    print(f"\n[1/2] Ручной аудит списка ({len(urls)} адрес(ов)), режим: {mode}...")
    for raw in urls:
        url = (raw or "").strip()
        if not url:
            continue
        try:
            result = seo_profiler.profile_site(url, mode)
            if result is None:
                stats["skipped"] += 1
                print(f"      Отсеян: {url}")
            else:
                stats["audited"] += 1
                print(f"      Аудит выполнен: {url}")
        except Exception as exc:  # noqa: BLE001 — не роняем список из-за одного сайта
            print(f"      [!] Ошибка аудита {url}: {exc}")

    # --- Генерация писем ------------------------------------------------------
    print("\n[2/2] Генерация писем и проверка через gate...")
    results = writer.run_writer_agent(mode)
    stats["drafts"] = len(results)
    stats["passed"] = sum(1 for r in results if r["passed"])
    stats["rejected"] = sum(1 for r in results if not r["passed"])
    print(f"      Черновиков: {stats['drafts']}, "
          f"прошли gate: {stats['passed']}, отклонено: {stats['rejected']}")

    return stats


if __name__ == "__main__":
    # Запрос и режим из аргументов командной строки или значения по умолчанию.
    default_query = "ремонт квартир Москва"
    pipeline_query = sys.argv[1] if len(sys.argv) > 1 else default_query
    pipeline_mode = sys.argv[2] if len(sys.argv) > 2 else state.MODE_SEO_AUDIT

    print("=" * 60)
    print("ЗАПУСК ПАЙПЛАЙНА SEO-ЛИДОГЕНЕРАЦИИ")
    print("=" * 60)

    result_stats = run_pipeline(pipeline_query, pipeline_mode)

    print("\n" + "=" * 60)
    print("ИТОГИ ПРОГОНА:")
    for key, value in result_stats.items():
        print(f"  {key}: {value}")
    print("=" * 60)
