"""Заглушка Ollama для ручной проверки интерфейса без моделей.

Запуск:
    python tests/fake_ollama_server.py --port 11500

Затем приложение:
    OLLAMA_URL=http://127.0.0.1:11500 python run.py

Отвечает на /api/tags, /api/ps и /api/generate (потоком).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

MODELS = ["qwen2.5:7b", "llama3.1:8b", "gemma2:9b"]

ANNOTATION = (
    "Документ представляет собой договор поставки оборудования между заказчиком "
    "и поставщиком. Стороны согласовали предмет поставки, сроки передачи товара "
    "и порядок оплаты. Отдельный раздел посвящён гарантийным обязательствам и "
    "ответственности за нарушение сроков. Общая сумма договора и реквизиты "
    "сторон указаны в приложении."
)

REPORT_PASS = (
    "===СТАТУС===\nPASS\n"
    "===ОТЧЁТ===\nЗамечаний нет: факты соответствуют документу.\n"
    "===ПЕРЕСКАЗ===\n" + ANNOTATION + "\n"
    "===КОНЕЦ==="
)


def classify(prompt: str) -> str:
    if "Исправь аннотацию" in prompt:
        return "fix"
    if "===СТАТУС===" in prompt:
        return "review"
    if "Составь конспект фрагмента" in prompt:
        return "digest"
    if "Переведи фрагмент документа" in prompt:
        return "translate"
    if "Составь аннотацию документа" in prompt:
        return "annotate"
    return "unknown"


def build_response(prompt: str) -> str:
    kind = classify(prompt)
    if kind == "translate":
        return "Переведённый текст фрагмента документа."
    if kind == "digest":
        return "· Поставка оборудования по договору.\n· Сроки и порядок оплаты согласованы."
    if kind == "annotate":
        return ANNOTATION
    if kind == "review":
        return REPORT_PASS
    if kind == "fix":
        return ANNOTATION
    return "Тестовый ответ."


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    delay = 0.02
    reject_keep_alive = False

    def log_message(self, fmt, *args):  # тихий режим
        return

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/api/tags"):
            self._send_json(
                {
                    "models": [
                        {"name": name, "size": 4_000_000_000, "modified_at": ""}
                        for name in MODELS
                    ]
                }
            )
        elif self.path.startswith("/api/ps"):
            self._send_json({"models": [{"name": MODELS[0], "size": 4_000_000_000}]})
        else:
            self._send_json({"error": "not found"}, status=404)

    def do_POST(self):  # noqa: N802
        if not self.path.startswith("/api/generate"):
            self._send_json({"error": "not found"}, status=404)
            return

        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            payload = {}

        response = build_response(payload.get("prompt", ""))
        if Handler.reject_keep_alive and "keep_alive" in payload:
            self._send_json(
                {
                    "error": (
                        "time: missing unit in duration "
                        f'"{payload["keep_alive"]}"'
                    )
                },
                status=400,
            )
            return
        if not payload.get("stream"):
            self._send_json({"model": payload.get("model", ""), "response": response, "done": True})
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        pieces = [response[index : index + 40] for index in range(0, len(response), 40)] or [""]
        for piece in pieces:
            line = json.dumps(
                {"model": payload.get("model", ""), "response": piece, "done": False},
                ensure_ascii=False,
            )
            self.wfile.write((line + "\n").encode("utf-8"))
            self.wfile.flush()
            time.sleep(self.delay)

        final = json.dumps({"model": payload.get("model", ""), "response": "", "done": True})
        self.wfile.write((final + "\n").encode("utf-8"))
        self.wfile.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description="Заглушка Ollama")
    parser.add_argument("--port", type=int, default=11500)
    parser.add_argument("--delay", type=float, default=0.02)
    parser.add_argument(
        "--reject-keep-alive",
        action="store_true",
        help="Отвечать HTTP 400, если в запросе есть keep_alive",
    )
    args = parser.parse_args()
    Handler.delay = max(0.0, args.delay)
    Handler.reject_keep_alive = args.reject_keep_alive

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Фейковая Ollama: http://127.0.0.1:{args.port}")
    print("Модели:", ", ".join(MODELS))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
