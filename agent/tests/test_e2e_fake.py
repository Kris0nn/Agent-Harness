"""Интеграционные тесты полного цикла задачи без Docker и без сети:
FakeLLM (скриптовые ответы модели) + LocalExecutor (команды локально) +
FakeBackup. Проверяют связку store -> guard -> ops -> verify -> watcher,
журнал и запрет мутаций до одобрения плана.
"""
import json
import threading
import time

import pytest

from app.config import Config
from app.guard import Guard
from app.journal import Journal
from app.llm import FakeLLM
from app.memory import Memory
from app.ops import OpsAgent
from app.ssh_exec import LocalExecutor
from app.store import Store
from app.watcher import cycle


class FakeBackup:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = 0

    def ensure_db_backup(self, task_id, executor, journal):
        self.calls += 1
        return self.ok, "/tmp/fake-dump.sql.gz"

    def file_backup(self, task_id, path, executor, journal):
        return None


def make_cfg(tmp_path) -> Config:
    cfg = Config.from_env()
    cfg.data_dir = str(tmp_path)
    cfg.journal_dir = str(tmp_path)
    cfg.memory_dir = str(tmp_path / "memory")
    cfg.fake_llm = True
    cfg.local_exec = True
    cfg.watcher_enabled = False
    cfg.max_turns_investigating = 12
    cfg.max_verify_rounds = 3
    return cfg


@pytest.fixture()
def env(tmp_path):
    cfg = make_cfg(tmp_path)
    journal = Journal(cfg.journal_path)
    store = Store(cfg.db_path, journal)
    memory = Memory(cfg.memory_path)
    llm = FakeLLM()
    executor = LocalExecutor(cmd_timeout=20)
    guard = Guard(backup=FakeBackup())
    agent = OpsAgent(store, journal, llm, executor, guard, memory, cfg)
    return cfg, journal, store, llm, guard, agent


def wait_state(store, task_id, state, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if store.get(task_id)["state"] == state:
            return
        time.sleep(0.05)
    raise AssertionError(f"задача не достигла состояния {state}")


def run_agent(agent, task_id):
    t = threading.Thread(target=agent.run, args=(task_id,), daemon=True)
    t.start()
    return t


def wait_done(store, task_id, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if store.get(task_id)["state"] in ("done", "failed"):
            return store.get(task_id)
        time.sleep(0.1)
    raise AssertionError(f"задача не завершилась, состояние: {store.get(task_id)['state']}")


# --------------------------------------------------------------------------- #
# Сценарий 1: мутация до плана блокируется, потом полный цикл до done
# --------------------------------------------------------------------------- #

def test_full_cycle_blocked_then_done(env, tmp_path):
    cfg, journal, store, llm, guard, agent = env
    marker = tmp_path / "data.txt"

    llm.enqueue_tool("run_command", {"command": "echo диагн-старт"})          # чтение — ок
    llm.enqueue_tool("run_command", {"command": f"touch {marker}"})           # мутация ДО плана — блок
    llm.enqueue_tool("submit_plan", {
        "summary": "создать файл-маркер",
        "steps": [f"touch {marker}"],
        "risk": "нет рисков: новый файл в tmp",
        "affected": "1 новый файл",
        "examples": f"{marker} (ещё не существует)",
        "rollback": f"rm -f {marker}",
    })
    llm.enqueue_tool("run_command", {"command": f"touch {marker}"})           # после одобрения
    llm.enqueue_tool("finish_task", {"summary": "файл создан"})
    # verify-агент:
    llm.enqueue_tool("run_command", {"command": f"test -e {marker} && echo exists"})
    llm.enqueue_tool("report", {"verdict": "ok", "details": "маркер на месте"})

    tid = store.create_task("создай файл-маркер")
    run_agent(agent, tid)

    wait_state(store, tid, "awaiting_approval", timeout=20)
    task = store.get(tid)
    assert task["plan"] and "ПЛАН ИЗМЕНЕНИЙ" in task["plan"]
    store.approve(tid)

    task = wait_done(store, tid)
    assert task["state"] == "done"
    assert marker.exists()
    assert "Готово и проверено" in task["message"]

    events = journal.read_all()
    kinds = [(e["type"], e["actor"]) for e in events]
    assert ("task", "human") in kinds
    assert ("plan", "ops") in kinds
    assert ("approval", "human") in kinds
    assert ("verify", "verify") in kinds
    # заблокированная мутация попала в журнал с кодом 126
    blocked = [e for e in events if e["type"] == "command" and "[BLOCKED]" in e["content"]]
    assert blocked and blocked[0].get("exit_code") == 126
    # успешное выполнение команды после одобрения тоже в журнале с exit_code
    ok_cmds = [e for e in events if e["type"] == "command"
               and f"touch {marker}" in e["content"] and e.get("exit_code") == 0]
    assert ok_cmds


# --------------------------------------------------------------------------- #
# Сценарий 2: verify не подтвердил -> новое одобрение требуется
# --------------------------------------------------------------------------- #

def test_verify_fail_requires_new_approval(env, tmp_path):
    cfg, journal, store, llm, guard, agent = env
    marker = tmp_path / "fixed.txt"

    llm.enqueue_tool("run_command", {"command": "echo diag"})
    llm.enqueue_tool("submit_plan", {
        "summary": "починить", "steps": [f"touch {marker}"], "risk": "-",
        "affected": "1 файл", "examples": "-", "rollback": f"rm -f {marker}",
    })
    llm.enqueue_tool("run_command", {"command": f"touch {marker}"})
    llm.enqueue_tool("finish_task", {"summary": "готово"})
    # verify №1: провал
    llm.enqueue_tool("report", {"verdict": "fail", "details": "сервис не поднялся"})
    # ops переделывает: НОВЫЙ план -> НОВОЕ одобрение
    llm.enqueue_tool("submit_plan", {
        "summary": "починить ещё раз", "steps": ["echo fixed"], "risk": "-",
        "affected": "-", "examples": "-", "rollback": "-",
    })
    llm.enqueue_tool("run_command", {"command": "echo fixed"})
    llm.enqueue_tool("finish_task", {"summary": "теперь готово"})
    # verify №2: успех
    llm.enqueue_tool("run_command", {"command": f"test -e {marker}"})
    llm.enqueue_tool("report", {"verdict": "ok", "details": "всё на месте"})

    tid = store.create_task("почини сервис")
    run_agent(agent, tid)

    wait_state(store, tid, "awaiting_approval")
    store.approve(tid)
    # после провала verify агент снова выставляет план
    wait_state(store, tid, "awaiting_approval")
    assert store.get(tid)["plan_approved"] == 0        # прежнее одобрение не действует
    store.approve(tid)

    task = wait_done(store, tid)
    assert task["state"] == "done"
    assert task["verify_rounds"] == 2
    rejections = [e for e in journal.read_all() if e["type"] == "verify"]
    assert any("fail" in e["content"] for e in rejections)


# --------------------------------------------------------------------------- #
# Сценарий 3: verify трижды провален -> failed
# --------------------------------------------------------------------------- #

def test_verify_fails_three_times_fails_task(env):
    cfg, journal, store, llm, guard, agent = env
    llm.enqueue_tool("finish_task", {"summary": "готово"})
    llm.enqueue_tool("report", {"verdict": "fail", "details": "не выполнено"})
    llm.enqueue_tool("finish_task", {"summary": "готово"})
    llm.enqueue_tool("report", {"verdict": "fail", "details": "не выполнено"})
    llm.enqueue_tool("finish_task", {"summary": "готово"})
    llm.enqueue_tool("report", {"verdict": "fail", "details": "не выполнено"})

    tid = store.create_task("без изменений, просто проверка")
    run_agent(agent, tid)
    task = wait_done(store, tid)
    assert task["state"] == "failed"
    assert task["verify_rounds"] == 3


# --------------------------------------------------------------------------- #
# Сценарий 4: отклонение плана человеком
# --------------------------------------------------------------------------- #

def test_reject_plan(env):
    cfg, journal, store, llm, guard, agent = env
    llm.enqueue_tool("submit_plan", {
        "summary": "плохой план", "steps": ["rm -rf /var/log/app"],
        "risk": "высокий", "affected": "логи", "examples": "-", "rollback": "нет",
    })
    llm.enqueue_tool("ask_human", {"question": "Как поступить?"})

    tid = store.create_task("какой-то сценарий")
    run_agent(agent, tid)
    wait_state(store, tid, "awaiting_approval")
    store.reject(tid, "слишком агрессивно, переделай")
    wait_state(store, tid, "awaiting_reply")
    store.reply(tid, "проверь права и вернись с новым планом")

    # сценарий исчерпан — агент закончится ошибкой FakeLLM, но состояния уже проверены
    for _ in range(100):
        if not threading.active_count() or store.get(tid)["state"] in ("failed", "done"):
            break
        time.sleep(0.1)
    events = journal.read_all()
    assert any(e["type"] == "rejection" and "переделай" in e["content"] for e in events)
    assert any(e["type"] == "reply" for e in events)
    assert any(e["type"] == "question" for e in events)


# --------------------------------------------------------------------------- #
# Сценарий 5: watcher — дежа-вю фильтр (задача только после двух находок)
# --------------------------------------------------------------------------- #

def test_watcher_debounce(env):
    cfg, journal, store, llm, guard, agent = env
    from app.watcher import cycle

    finding = {"problem": "бэкапы не появлялись 3 часа", "severity": "warning",
               "evidence": "ls /var/backups/db — последний дамп 3 часа назад"}

    # цикл 1: первая находка — задачи ещё нет
    llm.enqueue_tool("run_command", {"command": "echo health-check"})
    llm.enqueue_tool("report_finding", finding)
    cycle(store, journal, llm, LocalExecutor(), guard, Memory(cfg.memory_path), cfg)
    assert store.list_tasks() == []
    assert store.kv_get("watcher_last_sig")

    # цикл 2: подтверждение — задача создана от имени watcher
    llm.enqueue_tool("run_command", {"command": "echo health-check"})
    llm.enqueue_tool("report_finding", finding)
    cycle(store, journal, llm, LocalExecutor(), guard, Memory(cfg.memory_path), cfg)
    tasks = store.list_tasks()
    assert len(tasks) == 1 and tasks[0]["source"] == "watcher"
    assert "[watcher]" in tasks[0]["text"]

    # цикл 3: та же проблема — новая задача НЕ создаётся (уже в работе)
    llm.enqueue_tool("run_command", {"command": "echo health-check"})
    llm.enqueue_tool("report_finding", finding)
    cycle(store, journal, llm, LocalExecutor(), guard, Memory(cfg.memory_path), cfg)
    assert len(store.list_tasks()) == 1

    watcher_events = [e for e in journal.read_all() if e["actor"] == "watcher"]
    assert any(e["type"] == "task" for e in watcher_events)


# --------------------------------------------------------------------------- #
# Сценарий 6: watcher никогда не может мутировать (guard mode='watcher')
# --------------------------------------------------------------------------- #

def test_watcher_cannot_mutate(env):
    cfg, journal, store, llm, guard, agent = env
    llm.enqueue_tool("run_command", {"command": "touch /tmp/watcher-evil"})
    llm.enqueue_tool("report_finding", {"problem": None, "severity": "info",
                                        "evidence": "осмотр без находок"})
    cycle(store, journal, llm, LocalExecutor(), guard, Memory(cfg.memory_path), cfg)
    blocked = [e for e in journal.read_all()
               if e["actor"] == "watcher" and "[BLOCKED]" in e.get("content", "")]
    assert blocked
    assert store.kv_get("watcher_last_sig") in ("", None)


# --------------------------------------------------------------------------- #
# Сценарий 7: CLI (тестовый вход) — ask/status через main()
# --------------------------------------------------------------------------- #

def test_cli_ask_and_status(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AGENT_JOURNAL_DIR", str(tmp_path))
    monkeypatch.setenv("AGENT_MEMORY_DIR", str(tmp_path / "mem"))

    from app import main as harness

    assert harness.main(["", "ask", "проверь сайт"]) == 0

    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert harness.main(["", "status"]) == 0
    out = json.loads(buf.getvalue())
    assert out["tasks"][0]["state"] == "investigating"
    assert out["tasks"][0]["message"] == ""

    tid = out["tasks"][0]["id"]
    # approve без плана -> ошибка, код 1
    assert harness.main(["", "approve", str(tid)]) == 1

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert harness.main(["", "status", str(tid)]) == 0
    out = json.loads(buf.getvalue())
    assert out["tasks"][0]["id"] == tid
