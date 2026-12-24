"""Резервные копии перед изменениями (требование: агент не должен терять данные).

- Перед ПЕРВЫМ изменением данных в задаче harness снимает дамп всех БД
  (pg_dumpall через sudo -u postgres) на целевой сервер.
- Перед мутацией конкретного файла guard просит скопировать его рядом
  (path -> path.agentbak_<ts>).
- Если бэкап сделать не удалось — мутация блокируется (fail-safe).

Команды бэкапа выполняются от actor=system мимо guard (это доверенные
команды самого харнесса, а не модели) и попадают в журнал с кодом возврата.
"""
import json
import shlex
import time

BACKUP_DIR = "/var/backups/agent_backups"


class BackupManager:
    def __init__(self, store):
        self.store = store

    # ------------------------------------------------------------------ #
    # Дамп базы
    # ------------------------------------------------------------------ #

    def ensure_db_backup(self, task_id, executor, journal):
        if self.store.kv_get(f"backup_done:{task_id}") == "1":
            return True, "бэкап уже сделан"
        ts = time.strftime("%Y%m%d-%H%M%S")
        target = f"{BACKUP_DIR}/pre_task_{task_id}_{ts}.sql.gz"

        journal.event(
            task_id, "system", "command",
            f"sudo mkdir -p {BACKUP_DIR} && sudo chown $(whoami) {BACKUP_DIR}",
            exit_code=0,
        )
        prep = executor.run(
            f"sudo mkdir -p {BACKUP_DIR} && sudo chown $(whoami) {BACKUP_DIR}", 30
        )
        if not prep.ok:
            self._fail(task_id, journal, f"не удалось создать {BACKUP_DIR}: {prep.stderr[:300]}")
            return False, f"mkdir/chown не прошли: {prep.stderr[:200]}"

        dump_cmd = (
            "sudo sh -c 'set -o pipefail; sudo -u postgres pg_dumpall "
            f"| gzip > {shlex.quote(target)}'"
        )
        res = executor.run(dump_cmd, 300)
        if res.ok:
            check = executor.run(
                f"sudo test -s {shlex.quote(target)} && sudo gzip -t {shlex.quote(target)}", 60
            )
            if check.ok:
                self._success(task_id, journal, target, dump_cmd)
                return True, target
            self._fail(task_id, journal, f"проверка дампа не прошла: {check.stderr[:200]}")
        else:
            self._fail(task_id, journal, f"pg_dumpall не прошёл: {res.stderr[:200]}")
            # Вторая попытка: без gzip (иногда нет gzip или странный PATH у postgres).
            plain = f"{BACKUP_DIR}/pre_task_{task_id}_{ts}.sql"
            cmd2 = (
                "sudo sh -c 'set -o pipefail; sudo -u postgres pg_dumpall "
                f"> {shlex.quote(plain)}'"
            )
            res2 = executor.run(cmd2, 300)
            if res2.ok:
                check2 = executor.run(f"sudo test -s {shlex.quote(plain)}", 60)
                if check2.ok:
                    self._success(task_id, journal, plain, cmd2)
                    return True, plain

        fails = int(self.store.kv_get(f"backup_fails:{task_id}") or "0") + 1
        self.store.kv_set(f"backup_fails:{task_id}", str(fails))
        return False, "резервное копирование не удалось"

    def _success(self, task_id, journal, target, cmd):
        self.store.kv_set(f"backup_done:{task_id}", "1")
        hint = (f"Восстановление БД: gunzip -c {target} | sudo -u postgres psql -X -1"
                if target.endswith(".gz")
                else f"Восстановление БД: sudo -u postgres psql -X -1 -f {target}")
        prev = self.store.kv_get(f"rollback:{task_id}") or ""
        self.store.kv_set(f"rollback:{task_id}", (prev + "\n" + hint).strip())
        journal.event(task_id, "system", "command", cmd, exit_code=0)
        journal.event(
            task_id, "system", "result",
            f"Резервная копия создана: {target}. {hint}",
        )

    def _fail(self, task_id, journal, why):
        journal.event(task_id, "system", "result", f"Ошибка бэкапа: {why}")

    # ------------------------------------------------------------------ #
    # Копия файла перед мутацией
    # ------------------------------------------------------------------ #

    def file_backup(self, task_id, path, executor, journal):
        if not path or "*" in path or "?" in path:
            return
        done = json.loads(self.store.kv_get(f"filebak:{task_id}") or "[]")
        if path in done:
            return
        exists = executor.run(f"sudo test -e {shlex.quote(path)}", 30)
        if not exists.ok:
            # файла ещё нет — ничего копировать, мутация создаст новый файл
            done.append(path)
            self.store.kv_set(f"filebak:{task_id}", json.dumps(done))
            return
        ts = time.strftime("%Y%m%d-%H%M%S")
        bak = f"{path}.agentbak_{ts}"
        cmd = f"sudo cp -a -- {shlex.quote(path)} {shlex.quote(bak)}"
        res = executor.run(cmd, 60)
        journal.event(task_id, "system", "command", cmd, exit_code=res.exit_code)
        done.append(path)
        self.store.kv_set(f"filebak:{task_id}", json.dumps(done))
        if res.ok:
            prev = self.store.kv_get(f"rollback:{task_id}") or ""
            self.store.kv_set(
                f"rollback:{task_id}",
                (prev + f"\nВосстановление файла: sudo cp -a -- {bak} {path}").strip(),
            )
