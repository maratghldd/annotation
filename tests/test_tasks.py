"""Тесты хранилища задач и очереди выполнения."""
import threading
import time

from core.errors import Cancelled
from core.tasks import (
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    TaskRunner,
    TaskStore,
)


def wait_for(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_logs_are_returned_after_sequence(tmp_path):
    store = TaskStore(tmp_path / "uploads")
    task = store.create("folder", "C:/docs", tmp_path / "out")
    store.log(task.id, "первая\nвторая\nтретья")

    snapshot = store.snapshot(task)
    assert snapshot["logs"] == ["первая", "вторая", "третья"]
    assert snapshot["log_seq"] == 3

    tail = store.snapshot(task, log_after=1)
    assert tail["logs"] == ["вторая", "третья"]


def test_store_lifecycle(tmp_path):
    store = TaskStore(tmp_path / "uploads")
    task = store.create("folder", "C:/docs", tmp_path / "out")
    assert task.status == STATUS_QUEUED

    store.mark_running(task.id)
    store.log(task.id, "первая строка\nвторая строка")
    store.set_progress(task.id, 0.5)
    store.set_counts(task.id, 10, 3)
    store.add_result(task.id, {"id": "r1", "status": "success", "title": "T"})

    snapshot = store.snapshot(task, log_from=0)
    assert snapshot["status"] == STATUS_RUNNING
    assert snapshot["progress"] == 0.5
    assert snapshot["processed_files"] == 3
    assert snapshot["success_count"] == 1
    assert snapshot["logs"] == ["первая строка", "вторая строка"]

    tail = store.snapshot(task, log_from=1)
    assert tail["logs"] == ["вторая строка"]

    assert store.get_result(task.id, "r1")["title"] == "T"
    store.update_result(task.id, "r1", {"title": "T2"})
    assert store.get_result(task.id, "r1")["title"] == "T2"

    store.finish(task.id, STATUS_COMPLETED)
    assert store.snapshot(task)["status"] == STATUS_COMPLETED
    assert store.request_cancel(task.id) is False


def test_cancel_sets_event_and_status_stays_running(tmp_path):
    store = TaskStore(tmp_path / "uploads")
    task = store.create("folder", "C:/docs", tmp_path / "out")
    store.mark_running(task.id)

    assert store.request_cancel(task.id) is True
    assert store.is_cancelled(task.id) is True
    assert store.snapshot(task)["cancel_requested"] is True


def test_cleanup_removes_created_files_only(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    store = TaskStore(tmp_path / "uploads")
    task = store.create("folder", "C:/docs", output)

    inside = output / "nested" / "a.docx"
    inside.parent.mkdir()
    inside.write_bytes(b"data")
    outside = tmp_path / "important.txt"
    outside.write_text("не трогать", encoding="utf-8")

    store.add_created_file(task.id, str(inside))
    store.add_created_file(task.id, str(outside))
    store.cleanup_created(task.id)

    assert not inside.exists()
    assert outside.exists()


def test_runner_completes_job(tmp_path):
    store = TaskStore(tmp_path / "uploads")
    runner = TaskRunner(store)
    task = store.create("folder", "C:/docs", tmp_path / "out")

    runner.start()
    try:
        runner.submit(task.id, lambda: store.log(task.id, "готово"))
        assert wait_for(lambda: store.snapshot(task)["status"] == STATUS_COMPLETED)
        assert "готово" in store.snapshot(task)["logs"]
    finally:
        runner.stop()


def test_runner_marks_failed_on_exception(tmp_path):
    store = TaskStore(tmp_path / "uploads")
    runner = TaskRunner(store)
    task = store.create("folder", "C:/docs", tmp_path / "out")

    def job():
        raise RuntimeError("сломалось")

    runner.start()
    try:
        runner.submit(task.id, job)
        assert wait_for(lambda: store.snapshot(task)["status"] == STATUS_FAILED)
        snapshot = store.snapshot(task)
        assert "сломалось" in (snapshot["error"] or "")
    finally:
        runner.stop()


def test_runner_cancelled_before_start_cleans_files(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    store = TaskStore(tmp_path / "uploads")
    runner = TaskRunner(store)
    task = store.create("folder", "C:/docs", output)

    created = output / "partial.docx"
    created.write_bytes(b"data")
    store.add_created_file(task.id, str(created))
    store.request_cancel(task.id)

    runner.start()
    try:
        runner.submit(task.id, lambda: None)
        assert wait_for(lambda: store.snapshot(task)["status"] == STATUS_CANCELLED)
        assert not created.exists()
    finally:
        runner.stop()


def test_runner_cleans_files_when_job_raises_cancelled(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    store = TaskStore(tmp_path / "uploads")
    runner = TaskRunner(store)
    task = store.create("folder", "C:/docs", output)

    def job():
        created = output / "partial.docx"
        created.write_bytes(b"data")
        store.add_created_file(task.id, str(created))
        raise Cancelled()

    runner.start()
    try:
        runner.submit(task.id, job)
        assert wait_for(lambda: store.snapshot(task)["status"] == STATUS_CANCELLED)
        assert not (output / "partial.docx").exists()
    finally:
        runner.stop()


def test_queue_preserves_fifo_order(tmp_path):
    store = TaskStore(tmp_path / "uploads")
    runner = TaskRunner(store)
    order = []
    first = store.create("folder", "C:/docs", tmp_path / "out1")
    second = store.create("folder", "C:/docs", tmp_path / "out2")

    runner.start()
    try:
        gate = threading.Event()

        def first_job():
            gate.wait(2)
            order.append("first")

        runner.submit(first.id, first_job)
        runner.submit(second.id, lambda: order.append("second"))
        assert wait_for(lambda: store.snapshot(first)["status"] == STATUS_RUNNING)
        gate.set()
        assert wait_for(lambda: order == ["first", "second"])
    finally:
        runner.stop()


def test_cleanup_uploads(tmp_path):
    uploads = tmp_path / "uploads"
    (uploads / "task1").mkdir(parents=True)
    (uploads / "task1" / "file.docx").write_bytes(b"x")
    (uploads / "loose.txt").write_text("x", encoding="utf-8")

    store = TaskStore(uploads)
    store.cleanup_uploads()

    assert list(uploads.iterdir()) == []
