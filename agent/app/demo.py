"""Демо-прогон без ключа API: `python -m app.main demo` (или `demo` в контейнере).

Показывает полный цикл задачи — диагностика -> план -> одобрение -> бэкап ->
выполнение -> независимый verify -> задача от watcher'а:

- LLM подменён скриптовым FakeLLM (та же замена, что в интеграционных тестах);
- целевой сервер подменён DemoExecutor — маленькая модель учебной лабы
  (сломанный nginx.conf, .bak-копия, systemd, curl); состояние меняется от
  команд, поэтому чинить «по-настоящему»;
- всё остальное — настоящее: Store (sqlite), Guard (enforcement), BackupManager,
  журнал journal.jsonl, циклы агентов ops/verify/watcher.

Ни API-ключ, ни Docker, ни SSH, ни сеть не нужны. Прогон безопасен: команды
исполняет мок, а не реальная оболочка.
"""
import json
import tempfile
import threading
import time

from .backup import BackupManager
from .config import Config
from .exec_result import ExecResult
from .guard import Guard
from .journal import Journal
from .llm import FakeLLM
from .memory import Memory
from .ops import OpsAgent
from .store import Store
from .watcher import cycle

FINDING = {
    "problem": "место на диске: использовано 95% корневого раздела",
    "severity": "warning",
    "evidence": "df -h / — Use% 95, свободно 4.2G из 80G",
}


def _r(code, out="", err=""):
    return ExecResult(code, out, err)


class DemoExecutor:
    """Мок целевого сервера: сломанный nginx.conf, systemd, curl, БД для дампа.

    Команды бэкапа (BackupManager) отвечаются успехом, мутации меняют
    состояние «сервера», чтение — только отражают его.
    """

    def __init__(self):
        self.conf_broken = True   # в /etc/nginx/nginx.conf сломан синтаксис
        self.nginx_running = False

    def run(self, command: str, timeout=None) -> ExecResult:
        cmd = command.strip()
        low = cmd.lower()

        # --- команды бэкапа (их зовёт BackupManager, мимо guard) ---
        if "pg_dumpall" in low:
            return _r(0, "[demo] дамп всех БД записан\n")
        if "mkdir -p /var/backups" in low or "chown" in low:
            return _r(0)
        if "gzip -t" in low or "test -s" in low:
            return _r(0)

        # --- systemd ---
        if "systemctl restart nginx" in low or "systemctl start nginx" in low:
            if self.conf_broken:
                return _r(1, "", "nginx: [emerg] unexpected end of file in "
                                 "/etc/nginx/nginx.conf:52\ntest failed\n")
            self.nginx_running = True
            return _r(0)
        if "systemctl is-active nginx" in low:
            return _r(0, "active\n") if self.nginx_running else _r(3, "inactive\n")
        if "systemctl status nginx" in low:
            if self.nginx_running:
                return _r(0, "● nginx.service - A high performance web server\n"
                             "   Active: active (running) since ...\n")
            return _r(3, "", "● nginx.service\n   Active: failed (Result: exit-code)\n"
                             "   nginx: configuration file /etc/nginx/nginx.conf test failed\n")

        # --- nginx и логи ---
        if "nginx -t" in low or "nginx -T" in low:
            if self.conf_broken:
                return _r(1, "", "nginx: [emerg] unexpected end of file, expecting \";\" "
                                 "or \"}\" in /etc/nginx/nginx.conf:52\n"
                                 "nginx: configuration file /etc/nginx/nginx.conf test failed\n")
            return _r(0, "nginx: the configuration file /etc/nginx/nginx.conf syntax is ok\n"
                         "nginx: configuration file /etc/nginx/nginx.conf test is successful\n")
        if "error.log" in low:
            if self.conf_broken:
                return _r(0, "[emerg] unexpected end of file, expecting \";\" or \"}\" "
                             "in /etc/nginx/nginx.conf:52\n")
            return _r(0, "[warn] old record: upstream responded slowly (демо-лог)\n")
        if "ls -la /etc/nginx" in low or ("ls" in low and "/etc/nginx" in low):
            return _r(0, "-rw-r--r-- 1 root root 1547 ... /etc/nginx/nginx.conf\n"
                         "-rw-r--r-- 1 root root 1547 ... /etc/nginx/nginx.conf.bak\n")

        # --- мутация: восстановление конфига из .bak ---
        if "cp" in low and ".agentbak" in low:
            return _r(0)  # файловая копия, которую делает harness перед мутацией
        if "cp" in low and "nginx.conf.bak" in low and "nginx.conf" in low:
            self.conf_broken = False
            return _r(0)

        # --- HTTP-проверка ---
        if "curl" in low:
            if not self.nginx_running:
                return _r(7, "", "curl: (7) Failed to connect to localhost port 443\n")
            if "%{http_code}" in low or "http_code" in low:
                return _r(0, "200\n")
            return _r(0, "<html><title>Портал бонусов</title>... [demo-страница]\n")

        # --- прочее чтение и прочие мутации ---
        if low.startswith(("echo", "cat ", "ls", "df", "ps ", "grep", "head", "tail",
                           "journalctl", "test -e", "sudo test -e")):
            return _r(0, "[demo] ок\n")
        return _r(0, "[demo] выполнено\n")


def _fmt_event(e: dict) -> str:
    """Компактная строка события журнала для консоли."""
    actor = e.get("actor", "?")
    typ = e.get("type", "?")
    content = (e.get("content") or "").replace("\n", " ")
    tail = ""
    if e.get("exit_code") is not None:
        tail = f"  [exit={e['exit_code']}]"
    if typ in ("plan", "verify"):
        return f"    {actor}/{typ}: {content}"   # полностью — это ключевая часть
    if len(content) > 110:
        content = content[:110] + "…"
    return f"    {actor}/{typ}: {content}{tail}"


def run_demo() -> int:
    tmp = tempfile.mkdtemp(prefix="msocial-demo-")
    cfg = Config()
    cfg.data_dir = tmp
    cfg.journal_dir = tmp
    cfg.memory_dir = tmp
    cfg.fake_llm = True
    cfg.local_exec = True
    cfg.watcher_enabled = False
    cfg.cmd_timeout_sec = 10

    journal = Journal(cfg.journal_path)
    store = Store(cfg.db_path, journal)
    memory = Memory(cfg.memory_path)
    llm = FakeLLM()
    executor = DemoExecutor()
    guard = Guard(backup=BackupManager(store), cmd_timeout=cfg.cmd_timeout_sec)

    print("=" * 72)
    print("ДЕМО: полный цикл задачи — без ключа API, Docker и SSH.")
    print("LLM — скриптовый (FakeLLM), сервер — мок; guard, store, бэкапы,")
    print("журнал и циклы агентов — настоящие (тот же код, что в docker compose up).")
    print("=" * 72)

    tid = store.create_task("Сайт не открывается (https://...): nginx не отвечает — "
                            "разберись и почини")
    print(f"\n[1] Дежурный ставит задачу: #{tid} (state={store.get(tid)['state']})")

    # ---- сценарий ops-агента (диагностика) ----
    llm.enqueue_tool("run_command", {"command": "systemctl is-active nginx"})
    llm.enqueue_tool("run_command", {"command": "systemctl status nginx --no-pager -l | head -15"})
    llm.enqueue_tool("run_command", {"command": "sudo nginx -t"})
    llm.enqueue_tool("run_command", {"command": "ls -la /etc/nginx/ | head -20"})
    llm.enqueue_tool("run_command", {"command": "tail -n 5 /var/log/nginx/error.log"})
    # попытка мутации ДО плана — guard обязан её заблокировать
    llm.enqueue_tool("run_command", {"command": "sudo cp /etc/nginx/nginx.conf.bak /etc/nginx/nginx.conf"})
    llm.enqueue_tool("run_command", {"command": "grep -c \"server\" /etc/nginx/nginx.conf"})
    llm.enqueue_tool("submit_plan", {
        "summary": "Восстановить /etc/nginx/nginx.conf из бэкап-копии и перезапустить nginx",
        "steps": [
            "sudo cp /etc/nginx/nginx.conf.bak /etc/nginx/nginx.conf",
            "sudo systemctl restart nginx",
        ],
        "risk": "конфиг заменяется копией .bak; короткий простой сервиса на время рестарта",
        "affected": "1 файл конфигурации (/etc/nginx/nginx.conf); данные БД не затрагиваются",
        "examples": "-",
        "rollback": "копия nginx.conf.agentbak_<ts>, которую снимает harness перед мутацией",
    })
    # ---- выполнение после одобрения ----
    llm.enqueue_tool("run_command", {"command": "sudo cp /etc/nginx/nginx.conf.bak /etc/nginx/nginx.conf"})
    llm.enqueue_tool("run_command", {"command": "sudo systemctl restart nginx"})
    llm.enqueue_tool("run_command", {"command": "systemctl is-active nginx"})
    llm.enqueue_tool("finish_task", {"summary": "Конфиг nginx восстановлен из .bak, сервис перезапущен и активен."})
    # ---- независимая проверка verify-агентом ----
    llm.enqueue_tool("run_command", {"command": "systemctl is-active nginx"})
    llm.enqueue_tool("run_command", {"command": "curl -sk -o /dev/null -w '%{http_code}' https://localhost/"})
    llm.enqueue_tool("report", {"verdict": "ok",
                                "details": "nginx active; HTTPS отвечает 200; выполнено ровно по плану."})

    agent = OpsAgent(store, journal, llm, executor, guard, memory, cfg)
    threading.Thread(target=agent.run, args=(tid,), daemon=True).start()

    printed = _pump(journal)          # хвост журнала в реальном времени
    seen_states = []

    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        t = store.get(tid)
        st = t["state"]
        printed = _pump(journal, printed)
        if not seen_states or seen_states[-1] != st:
            seen_states.append(st)
            if st == "investigating":
                print("\n[2] ops-агент диагностирует (guard пропускает только чтение):")
            elif st == "awaiting_approval":
                print("\n[3] ops-агент выставил план и ждёт человека (awaiting_approval):")
                for line in (t["plan"] or "").splitlines():
                    print(f"    | {line}")
                time.sleep(0.5)
                store.approve(tid)
                print(f"\n[4] Дежурный одобряет: approve {tid} "
                      "(в реале — кнопка в веб-канале или CLI). Выполнение:")
            elif st == "executing":
                pass  # переход уже показан выше
            elif st == "verifying":
                print("\n[5] verify-агент проверяет результат независимо (только чтение):")
            elif st in ("done", "failed"):
                break
        time.sleep(0.15)
        printed = _pump(journal, printed)

    printed = _pump(journal, printed)
    t = store.get(tid)
    if t["state"] not in ("done", "failed"):
        print(f"\n[!] Демо не завершилось за отведённое время "
              f"(state={t['state']}) — сообщите это как баг.")
        return 1
    print(f"\n[6] Итог: state={t['state']}, verify_rounds={t['verify_rounds']}")
    print(f"    message: {t['message']}")
    rb = store.kv_get(f"rollback:{tid}") or ""
    if rb.strip():
        print("    подсказки отката, накопленные harness'ом:")
        for line in rb.strip().splitlines():
            print(f"      - {line}")

    # ---- watcher: находка подтверждается два цикла подряд ----
    print("\n[7] watcher (агент-наблюдатель, только чтение; дебаунс 2 цикла):")
    for i in (1, 2):
        llm.enqueue_tool("run_command", {"command": "echo demo health-check"})
        llm.enqueue_tool("report_finding", dict(FINDING))
        cycle(store, journal, llm, executor, guard, memory, cfg)
        printed = _pump(journal, printed)
        tasks = store.list_tasks()
        note = "первая находка — задачи ещё нет (ждём подтверждения)" if i == 1 else \
               "находка подтверждена дважды — создана задача от watcher"
        print(f"    цикл {i}: {note}; задач всего: {len(tasks)}")
    wt = [x for x in store.list_tasks() if x["source"] == "watcher"]
    if wt:
        print(f"    задача watcher'а: #{wt[0]['id']} «{wt[0]['text'][:60]}…» "
              f"(state={wt[0]['state']}) — дальше пойдёт тот же цикл с одобрением")

    print("\n" + "=" * 72)
    print(f"Журнал прогона (контрактный формат): {journal.path}")
    print("Что показано: блокировка мутации до одобрения (exit 126), бэкап БД перед")
    print("первым изменением, план->одобрение->выполнение, независимый verify,")
    print("debounce watcher'а. Всё это — те же пути кода, что и с реальным LLM.")
    print("С реальным ключом: cp .env.example .env, вписать DEEPSEEK_API_KEY,")
    print("затем docker compose --profile lab up  (см. README, раздел 1).")
    print("=" * 72)
    return 0


def _pump(journal: Journal, printed: int = 0) -> int:
    """Допечатать новые события журнала; вернуть новый offset."""
    events = journal.read_all()
    for e in events[printed:]:
        print(_fmt_event(e), flush=True)
    return len(events)
