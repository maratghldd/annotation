"""Хранилище задач, очередь выполнения и отчёт о прогрессе."""
from __future__ import annotations

import logging
import queue
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .errors import Cancelled

logger = logging.getLogger(__name__)

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"

TERMINAL_STATUSES = frozenset({STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED})

_MAX_LOG_LINES = 20000
_MAX_TASKS = 200
_MAX_CHAT_MESSAGES = 40


@dataclass
class Task:
    id: str
    kind: str
    status: str
    source: str
    output_dir: Path
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    error: Optional[str] = None
    progress: float = 0.0
    total_files: int = 0
    processed_files: int = 0
    cancel_requested: bool = False
    logs: List[str] = field(default_factory=list)
    log_serials: List[int] = field(default_factory=list)
    log_seq: int = 0
    results: List[dict] = field(default_factory=list)
    created_files: List[str] = field(default_factory=list)
    chats: Dict[str, List[dict]] = field(default_factory=dict)
    cancel_event: threading.Event = field(default_factory=threading.Event)


class TaskStore:
    """Потокобезопасное in-memory хранилище задач."""

    def __init__(self, uploads_root: Path, ttl_seconds: int = 6 * 3600) -> None:
        self._tasks: Dict[str, Task] = {}
        self._lock = threading.RLock()
        self._uploads_root = Path(uploads_root).resolve()
        self._ttl_seconds = max(60, int(ttl_seconds))

    # ------------------------------------------------------------------ CRUD

    def create(
        self,
        kind: str,
        source: str,
        output_dir: Path,
        task_id: Optional[str] = None,
    ) -> Task:
        with self._lock:
            self._purge_locked()
            new_id = task_id or uuid.uuid4().hex
            task = Task(
                id=new_id,
                kind=kind,
                status=STATUS_QUEUED,
                source=str(source),
                output_dir=Path(output_dir),
            )
            self._tasks[new_id] = task
            logger.info("Создана задача %s (%s)", new_id, kind)
            return task

    def get(self, task_id: str) -> Optional[Task]:
        with self._lock:
            return self._tasks.get(task_id)

    def is_cancelled(self, task_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            return bool(task and task.cancel_event.is_set())

    def request_cancel(self, task_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task.status in TERMINAL_STATUSES:
                return False
            task.cancel_requested = True
            task.cancel_event.set()
            self._append_log_locked(task, "Запрошена остановка…")
            return True

    def remove(self, task_id: str) -> None:
        with self._lock:
            self._tasks.pop(task_id, None)

    # -------------------------------------------------------------- состояние

    def mark_running(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            task.status = STATUS_RUNNING
            task.started_at = time.time()

    def finish(self, task_id: str, status: str, error: Optional[str] = None) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            task.status = status
            task.finished_at = time.time()
            if error:
                task.error = error
            if status == STATUS_COMPLETED:
                task.progress = 1.0

    def set_counts(self, task_id: str, total: int, processed: int) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            task.total_files = max(0, int(total))
            task.processed_files = max(0, min(int(processed), task.total_files or int(processed)))

    def set_progress(self, task_id: str, value: float) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            task.progress = max(0.0, min(1.0, float(value)))

    def log(self, task_id: str, message: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                self._append_log_locked(task, message)

    def add_result(self, task_id: str, result: dict) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                task.results.append(result)

    def add_created_file(self, task_id: str, path: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None and path:
                task.created_files.append(str(path))

    def get_result(self, task_id: str, result_id: str) -> Optional[dict]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            for result in task.results:
                if result.get("id") == result_id:
                    return dict(result)
            return None

    def update_result(self, task_id: str, result_id: str, changes: dict) -> Optional[dict]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            for result in task.results:
                if result.get("id") == result_id:
                    result.update(changes)
                    return dict(result)
            return None

    # ------------------------------------------------------------------- чат

    def get_chat(self, task_id: str, result_id: str) -> List[dict]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return []
            return [dict(message) for message in task.chats.get(result_id, [])]

    def append_chat(self, task_id: str, result_id: str, role: str, content: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            messages = task.chats.setdefault(result_id, [])
            messages.append({"role": role, "content": str(content), "ts": time.time()})
            overflow = len(messages) - _MAX_CHAT_MESSAGES
            if overflow > 0:
                del messages[:overflow]

    def clear_chat(self, task_id: str, result_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                task.chats.pop(result_id, None)

    @staticmethod
    def _append_log_locked(task: Task, message: str) -> None:
        text = str(message)
        if not text:
            return
        for line in text.splitlines() or [""]:
            task.log_seq += 1
            task.logs.append(line)
            task.log_serials.append(task.log_seq)
        overflow = len(task.logs) - _MAX_LOG_LINES
        if overflow > 0:
            del task.logs[:overflow]
            del task.log_serials[:overflow]

    # ---------------------------------------------------------------- снимок

    def snapshot(self, task: Task, log_from: int = 0, log_after: int = 0) -> dict:
        with self._lock:
            logs = task.logs
            if log_after and log_after > 0:
                start = len(logs)
                for index, serial in enumerate(task.log_serials):
                    if serial > log_after:
                        start = index
                        break
            else:
                start = max(0, min(int(log_from or 0), len(logs)))
            success = sum(1 for item in task.results if item.get("status") == "success")
            errors = sum(1 for item in task.results if item.get("status") != "success")
            return {
                "id": task.id,
                "kind": task.kind,
                "status": task.status,
                "progress": round(task.progress, 4),
                "total_files": task.total_files,
                "processed_files": task.processed_files,
                "results_count": len(task.results),
                "success_count": success,
                "error_count": errors,
                "error": task.error,
                "cancel_requested": task.cancel_requested,
                "created_at": task.created_at,
                "started_at": task.started_at,
                "finished_at": task.finished_at,
                "output_dir": str(task.output_dir),
                "logs": logs[start:],
                "log_total": len(logs),
                "log_from": start,
                "log_seq": task.log_seq,
            }

    def list_results(self, task_id: str) -> List[dict]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return []
            return [dict(item) for item in task.results]

    def active_tasks(self) -> List[Task]:
        with self._lock:
            return [
                task
                for task in self._tasks.values()
                if task.status not in TERMINAL_STATUSES
            ]

    # ------------------------------------------------------------- очистка

    def _purge_locked(self) -> None:
        now = time.time()
        expired: List[str] = []
        for task_id, task in self._tasks.items():
            if task.status in TERMINAL_STATUSES and task.finished_at:
                if now - task.finished_at > self._ttl_seconds:
                    expired.append(task_id)
        for task_id in expired:
            self._remove_locked(task_id)

        if len(self._tasks) > _MAX_TASKS:
            finished = sorted(
                (task for task in self._tasks.values() if task.status in TERMINAL_STATUSES),
                key=lambda task: task.finished_at or task.created_at,
            )
            for task in finished[: len(self._tasks) - _MAX_TASKS]:
                self._remove_locked(task.id)

    def _remove_locked(self, task_id: str) -> None:
        task = self._tasks.pop(task_id, None)
        if task is None:
            return
        # Удаляем только временные загрузки, созданные приложением.
        try:
            output = task.output_dir.resolve()
            if output == self._uploads_root or self._uploads_root in output.parents:
                shutil.rmtree(self._uploads_root / task.id, ignore_errors=True)
        except OSError:
            pass

    def cleanup_created(self, task_id: str) -> None:
        """Удаляет файлы, созданные задачей (для отмены)."""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            output_root = task.output_dir.resolve()
            files = list(task.created_files)
            created_dirs = set()

        for raw_path in files:
            path = Path(raw_path)
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if not resolved.is_file():
                continue
            # Защита: удаляем только внутри папки результатов задачи.
            if resolved != output_root and output_root not in resolved.parents:
                logger.warning("Пропущено удаление вне папки задачи: %s", resolved)
                continue
            try:
                resolved.unlink()
                created_dirs.add(resolved.parent)
            except OSError as error:
                logger.warning("Не удалось удалить %s: %s", resolved, error)

        for directory in sorted(created_dirs, key=lambda item: len(item.parts), reverse=True):
            current = directory
            while current != output_root and output_root in current.parents:
                try:
                    current.rmdir()
                except OSError:
                    break
                current = current.parent

    def cleanup_uploads(self) -> None:
        """Удаляет все временные загрузки (вызывается при старте приложения)."""
        if not self._uploads_root.exists():
            return
        for child in self._uploads_root.iterdir():
            try:
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink()
            except OSError as error:
                logger.warning("Не удалось очистить %s: %s", child, error)


class TaskRunner:
    """Один рабочий поток: задачи выполняются последовательно."""

    def __init__(self, store: TaskStore) -> None:
        self._store = store
        self._queue: "queue.Queue" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._stopping = threading.Event()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stopping.clear()
        self._thread = threading.Thread(target=self._loop, name="annotator-worker", daemon=True)
        self._thread.start()

    def submit(self, task_id: str, job: Callable[[], None]) -> None:
        self._queue.put((task_id, job))

    def stop(self, timeout: float = 3.0) -> None:
        self._stopping.set()
        self._queue.put(None)
        if self._thread:
            self._thread.join(timeout)

    def _loop(self) -> None:
        while not self._stopping.is_set():
            item = self._queue.get()
            if item is None:
                break
            task_id, job = item
            task = self._store.get(task_id)
            if task is None or task.status in TERMINAL_STATUSES:
                continue

            if self._store.is_cancelled(task_id):
                self._store.cleanup_created(task_id)
                self._store.finish(task_id, STATUS_CANCELLED)
                continue

            self._store.mark_running(task_id)
            try:
                job()
            except Cancelled:
                self._store.log(task_id, "Задача остановлена.")
                self._store.cleanup_created(task_id)
                self._store.finish(task_id, STATUS_CANCELLED)
            except Exception as error:
                logger.exception("Задача %s завершилась ошибкой", task_id)
                self._store.log(task_id, f"Ошибка: {error}")
                self._store.finish(task_id, STATUS_FAILED, str(error))
            else:
                if self._store.is_cancelled(task_id):
                    self._store.cleanup_created(task_id)
                    self._store.finish(task_id, STATUS_CANCELLED)
                else:
                    self._store.finish(task_id, STATUS_COMPLETED)


class TaskReporter:
    """Репортёр уровня задачи: пишет в лог и обновляет прогресс."""

    def __init__(self, store: TaskStore, task_id: str) -> None:
        self._store = store
        self._task_id = task_id

    @property
    def cancelled(self) -> bool:
        return self._store.is_cancelled(self._task_id)

    def log(self, message: str) -> None:
        self._store.log(self._task_id, message)

    def progress(self, value: float) -> None:
        self._store.set_progress(self._task_id, value)


class FileReporter:
    """Репортёр одного файла: переводит локальный прогресс в общий."""

    def __init__(self, parent: TaskReporter, index: int, total: int) -> None:
        self._parent = parent
        self._index = index
        self._total = max(1, total)

    @property
    def cancelled(self) -> bool:
        return self._parent.cancelled

    def log(self, message: str) -> None:
        self._parent.log(f"   {message}")

    def progress(self, value: float) -> None:
        fraction = max(0.0, min(1.0, float(value)))
        self._parent.progress((self._index + fraction) / self._total)


class NullReporter:
    """Репортёр для одиночных операций вне очереди."""

    def __init__(self, logger_fn: Optional[Callable[[str], None]] = None) -> None:
        self._logger = logger_fn or (lambda message: None)

    @property
    def cancelled(self) -> bool:
        return False

    def log(self, message: str) -> None:
        self._logger(message)

    def progress(self, value: float) -> None:
        return None
