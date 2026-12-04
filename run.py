#!/usr/bin/env python3
"""Запуск приложения: python run.py

Поднимает локальный веб-сервер и открывает браузер.
Работает только с локальной Ollama (по умолчанию http://127.0.0.1:11434).
"""
from __future__ import annotations

import sys
import threading
import time
import webbrowser


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def _open_browser(url: str) -> None:
    time.sleep(1.4)
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001 - браузер не критичен
        pass


def _check_ollama(settings) -> None:
    from core import OllamaClient, OllamaError, OllamaUnavailable

    client = OllamaClient(
        base_url=settings.ollama_url,
        connect_timeout=3,
        read_timeout=20,
        keep_alive=settings.keep_alive,
    )
    try:
        models = client.list_models()
    except OllamaUnavailable as error:
        print(f"[!] Ollama недоступна: {error}")
        print("    Запустите Ollama и повторите: ollama serve")
        print("    Скачать: https://ollama.com/download")
        return
    except OllamaError as error:
        print(f"[!] Ollama ответила ошибкой: {error}")
        return

    if not models:
        print("[!] В Ollama нет моделей.")
        print("    Скачайте модель, например: ollama pull qwen2.5:7b")
        return

    print(f"[ok] Ollama: {settings.ollama_url}")
    print(f"     Моделей доступно: {len(models)}")
    sample = ", ".join(model.name for model in models[:5])
    if sample:
        print(f"     Например: {sample}{' …' if len(models) > 5 else ''}")


def main() -> int:
    _configure_stdio()

    if sys.version_info < (3, 9):
        print("Нужен Python 3.9 или новее.")
        return 1

    try:
        import uvicorn
    except ModuleNotFoundError:
        print("Не установлен uvicorn. Выполните:")
        print("  python -m pip install -r requirements.txt")
        return 1

    from config import settings

    settings.ensure_dirs()
    _check_ollama(settings)

    try:
        import app as application
    except ModuleNotFoundError as error:
        print(f"Не удалось загрузить приложение: {error}")
        print("Установите зависимости: python -m pip install -r requirements.txt")
        return 1

    display_host = "127.0.0.1" if settings.host in ("0.0.0.0", "::") else settings.host
    url = f"http://{display_host}:{settings.port}"

    print()
    print(f"Сервер: {url}")
    print("Остановка: Ctrl+C")
    print()

    threading.Thread(target=_open_browser, args=(url,), daemon=True).start()

    try:
        uvicorn.run(
            application.app,
            host=settings.host,
            port=settings.port,
            log_level=settings.log_level.lower(),
        )
    except SystemExit as error:  # uvicorn завершился сам (например, порт занят)
        code = error.code if isinstance(error.code, int) else 1
        if code:
            print(f"Сервер не запустился (код {code}). Проверьте, свободен ли порт {settings.port}.")
        return code
    except KeyboardInterrupt:
        print("\nОстановлено.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
