"""Смоук-тест служебного режима serve — без Docker и без DeepSeek.

Проверяет связку, которую юнит-тесты не трогают: Config.from_env -> serve ->
(планировщик + воркер на FakeLLM/LocalExecutor) -> веб-канал FastAPI -> CLI-согласованность.
Раньше здесь была регрессия: build_app(store, journal) при сигнатуре build_app(store) —
serve падал при старте контейнера. Этот тест такие ошибки ловит.

Отказоустойчивость: задача с исчерпанным сценарием FakeLLM уходит в failed
(воркер не роняет процесс), сервис продолжает отвечать HTTP и разбирать очередь.
"""
import json
import os
import socket
import threading
import time
import urllib.request

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")

from app import main as harness  # noqa: E402
from app.journal import Journal  # noqa: E402
from app.store import Store  # noqa: E402


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _get(base: str, path: str, timeout=3):
    with urllib.request.urlopen(base + path, timeout=timeout) as r:
        return r.status, r.read()


def _post_json(base: str, path: str, payload: dict, timeout=3):
    req = urllib.request.Request(
        base + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read())


def _wait_failed(base: str, task_id: int, timeout=25) -> str:
    deadline = time.monotonic() + timeout
    state = None
    while time.monotonic() < deadline:
        try:
            _, raw = _get(base, "/api/tasks")
            tasks = json.loads(raw)["tasks"]
            state = next(x["state"] for x in tasks if x["id"] == task_id)
            if state == "failed":
                return state
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.2)
    raise AssertionError(f"задача #{task_id} не ушла в failed (state={state})")


def test_serve_smoke(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("AGENT_DATA_DIR", str(data))
    monkeypatch.setenv("AGENT_JOURNAL_DIR", str(tmp_path))
    monkeypatch.setenv("AGENT_MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.setenv("AGENT_FAKE_LLM", "1")     # без DeepSeek
    monkeypatch.setenv("AGENT_LOCAL_EXEC", "1")   # без SSH
    monkeypatch.setenv("WATCHER_ENABLED", "0")
    port = _free_port()
    monkeypatch.setenv("CHANNEL_PORT", str(port))

    # Задачи создаём ДО старта serve: планировщик обязан их разобрать.
    journal = Journal(os.path.join(str(tmp_path), "journal.jsonl"))
    pre = Store(os.path.join(str(data), "agent_state.db"), journal)
    tid1 = pre.create_task("смоук: проверка планировщика")

    t = threading.Thread(target=harness.main, args=(["", "serve"],), daemon=True)
    t.start()

    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20
    err = None
    while time.monotonic() < deadline:
        try:
            status, _ = _get(base, "/api/tasks")
            assert status == 200
            break
        except Exception as e:  # noqa: BLE001
            err = e
            if not t.is_alive():
                raise AssertionError(f"serve завершился до поднятия канала: {err}")
            time.sleep(0.2)
    else:
        raise AssertionError(f"веб-канал не поднялся: {err}")

    # Страница канала отдаётся
    status, body = _get(base, "/")
    assert status == 200 and b"html" in body[:200].lower()

    # Веб-канал создаёт задачу (тот же Store, что и CLI)
    status, resp = _post_json(base, "/api/ask", {"text": "смоук: задача через веб-канал"})
    assert status == 200 and resp.get("id")
    tid2 = resp["id"]

    # Отказоустойчивость: FakeLLM без сценария -> обе задачи failed, сервис жив.
    _wait_failed(base, tid1)
    _wait_failed(base, tid2)

    status, _ = _get(base, "/api/tasks")           # канал всё ещё отвечает
    assert status == 200
    status, _ = _get(base, "/api/tokens")
    assert status == 200

    # CLI-статус согласован с HTTP (одна база, тестовый вход не привилегия)
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert harness.main(["", "status", str(tid1)]) == 0
    cli = json.loads(buf.getvalue())
    assert cli["tasks"][0]["id"] == tid1 and cli["tasks"][0]["state"] == "failed"

    # журнал содержит и задачу от human, и итог failed
    events = journal.read_all()
    kinds = {(e["actor"], e["type"]) for e in events}
    assert ("human", "task") in kinds
    assert any(e["type"] == "result" and "failed" in e["content"] for e in events)
