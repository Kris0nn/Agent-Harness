"""Точка входа харнесса.

Режимы:
  serve          — основной процесс контейнера: планировщик задач + watcher + веб-канал;
  ask "<текст>"  — тестовый вход: поставить задачу, вернуть id (контракт);
  status [<id>]  — состояние задач в JSON (контракт);
  approve <id>   — одобрить текущий план (контракт);
  reject <id> "<причина>" — отклонить план (контракт);
  reply <id> "<текст>"    — ответить на вопрос агента (контракт);
  tokens         — расход токенов по задачам и суммарно;
  demo           — демо-прогон без ключа API: FakeLLM + мок-сервер,
                   полный цикл (диагностика -> план -> одобрение -> бэкап ->
                   выполнение -> verify -> задача watcher'а);
  keygen         — сгенерировать SSH-ключ учебного сервера (профиль lab).

Тестовый вход и веб-канал используют одни и те же методы Store — одобрение через
CLI не даёт никаких поблажек и ничем не отличается от одобрения в веб-интерфейсе.
"""
import json
import sys
import threading
import time

from .config import Config
from .exec_result import ExecResult  # noqa: F401 (реэкспорт для тестов)
from .guard import Guard
from .journal import Journal
from .memory import Memory
from .backup import BackupManager
from .store import Store, StoreError


def _make_llm(cfg, store):
    if cfg.fake_llm:
        from .llm import FakeLLM

        return FakeLLM()
    from .llm import DeepSeekLLM

    return DeepSeekLLM(cfg, store)


def _make_executor(cfg):
    if cfg.local_exec:
        from .ssh_exec import LocalExecutor

        return LocalExecutor(cfg.cmd_timeout_sec)
    from .ssh_exec import SSHExecutor

    return SSHExecutor(
        cfg.ssh_host, cfg.ssh_user, cfg.ssh_key_path, cfg.cmd_timeout_sec,
        port=cfg.ssh_port,
    )


def _compact(task: dict) -> dict:
    return {
        "id": task["id"],
        "state": task["state"],
        "message": task["message"],
        "plan": task["plan"],
        "source": task["source"],
        "verify_rounds": task["verify_rounds"],
        "created_at": task["created_at"],
        "updated_at": task["updated_at"],
    }


def _cli(cfg: Config, argv: list) -> int:
    journal = Journal(cfg.journal_path)
    store = Store(cfg.db_path, journal)
    cmd = argv[1]

    if cmd == "ask":
        text = " ".join(argv[2:]).strip()
        if not text:
            print("использование: ask \"<текст задачи>\"", file=sys.stderr)
            return 2
        print(store.create_task(text))
        return 0

    if cmd == "status":
        out = {"tasks": [_compact(t) for t in store.list_tasks()]}
        if len(argv) > 2:
            try:
                task_id = int(argv[2])
            except ValueError:
                print(f"некорректный id: {argv[2]}", file=sys.stderr)
                return 2
            t = store.get(task_id)
            out = {"tasks": [_compact(t)] if t else []}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if cmd == "approve":
        if len(argv) < 3:
            print("использование: approve <id>", file=sys.stderr)
            return 2
        try:
            store.approve(int(argv[2]))
        except StoreError as e:
            print(f"ошибка: {e}", file=sys.stderr)
            return 1
        print(f"задача {argv[2]}: план одобрен, агент выполняет")
        return 0

    if cmd == "reject":
        if len(argv) < 3:
            print("использование: reject <id> \"<причина>\"", file=sys.stderr)
            return 2
        reason = " ".join(argv[3:]).strip() or "причина не указана"
        try:
            store.reject(int(argv[2]), reason)
        except StoreError as e:
            print(f"ошибка: {e}", file=sys.stderr)
            return 1
        print(f"задача {argv[2]}: план отклонён, агент продолжает работу")
        return 0

    if cmd == "reply":
        if len(argv) < 4:
            print("использование: reply <id> \"<текст>\"", file=sys.stderr)
            return 2
        text = " ".join(argv[3:]).strip()
        try:
            store.reply(int(argv[2]), text)
        except StoreError as e:
            print(f"ошибка: {e}", file=sys.stderr)
            return 1
        print(f"задача {argv[2]}: ответ передан агенту")
        return 0

    if cmd == "tokens":
        t = store.totals()
        print(json.dumps(t, ensure_ascii=False, indent=2))
        return 0

    if cmd == "keygen":
        from .keygen import generate

        generate()
        return 0

    print(f"неизвестная команда: {cmd}", file=sys.stderr)
    _usage()
    return 2


def _usage():
    print(
        "команды: serve | ask \"<текст>\" | status [<id>] | approve <id> | "
        "reject <id> \"<причина>\" | reply <id> \"<текст>\" | tokens | "
        "keygen | demo",
        file=sys.stderr,
    )


def _serve(cfg: Config):
    problems = cfg.validate_for_serve()
    if problems:
        for p in problems:
            print(f"ОШИБКА КОНФИГУРАЦИИ: {p}", file=sys.stderr)
        sys.exit(1)

    journal = Journal(cfg.journal_path)
    store = Store(cfg.db_path, journal)
    llm = _make_llm(cfg, store)
    executor = _make_executor(cfg)
    memory = Memory(cfg.memory_path)
    guard = Guard(backup=BackupManager(store), cmd_timeout=cfg.cmd_timeout_sec)

    reclaimed = store.reclaim_all()
    if reclaimed:
        journal.event(None, "system", "result",
                      f"после перезапуска в очередь возвращено задач: {reclaimed}")

    from .ops import OpsAgent

    def worker(task_id: int):
        agent = OpsAgent(store, journal, llm, executor, guard, memory, cfg)
        agent.run(task_id)

    def scheduler():
        while True:
            try:
                tid = store.claim_next()
                if tid:
                    journal.event(tid, "system", "result", "задача взята в работу")
                    threading.Thread(target=worker, args=(tid,), daemon=True).start()
            except Exception as e:  # noqa: BLE001
                journal.event(None, "system", "result",
                              f"планировщик: {type(e).__name__}: {e}")
            time.sleep(1.0)

    threading.Thread(target=scheduler, daemon=True).start()

    if cfg.watcher_enabled and not cfg.fake_llm:
        from .watcher import watcher_loop

        threading.Thread(
            target=watcher_loop,
            args=(store, journal, llm, executor, guard, memory, cfg),
            daemon=True,
        ).start()

    from .channel import build_app

    app = build_app(store)
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=cfg.channel_port, log_level="warning")


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    cfg = Config.from_env()
    if len(argv) < 2:
        _usage()
        return 2
    if argv[1] == "serve":
        _serve(cfg)
        return 0
    if argv[1] == "demo":
        # демо не зависит ни от окружения, ни от конфига: свои tmp-каталоги
        from .demo import run_demo

        return run_demo()
    return _cli(cfg, argv)


if __name__ == "__main__":
    sys.exit(main())
