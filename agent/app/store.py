"""Хранилище задач (sqlite на volume /data) и state machine по контракту.

Состояния задачи (ровно как в контракте задания):
  investigating -> awaiting_approval -> executing -> verifying -> done/failed
                        |                  |
                        +--> investigating (reject / verify fail)
  investigating/executing -> awaiting_reply -> (ответ человека) -> прежняя фаза

Одобрение привязано к конкретному плану: любой новый submit_plan сбрасывает
plan_approved, и мутирующие команды снова блокируются до нового одобрения.

Один процесс (serve) и CLI-команды (docker compose exec agent ...) работают
с одной и той же базой — тестовый вход и веб-канал ведут в одну логику.
"""
import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timezone

STATES = [
    "investigating",
    "awaiting_approval",
    "awaiting_reply",
    "executing",
    "verifying",
    "done",
    "failed",
]
TERMINAL_STATES = {"done", "failed"}


class StoreError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, db_path: str, journal):
        self.journal = journal
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=10000")
        self._init_schema()

    # ---------- схема ----------

    def _init_schema(self):
        with self._lock:
            c = self._conn
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'investigating',
                    message TEXT NOT NULL DEFAULT '',
                    plan TEXT NOT NULL DEFAULT '',
                    plan_hash TEXT NOT NULL DEFAULT '',
                    plan_approved INTEGER NOT NULL DEFAULT 0,
                    prev_phase TEXT NOT NULL DEFAULT 'investigating',
                    verify_rounds INTEGER NOT NULL DEFAULT 0,
                    verdict TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'human',
                    claimed INTEGER NOT NULL DEFAULT 0,
                    backup_done INTEGER NOT NULL DEFAULT 0,
                    rollback_hint TEXT NOT NULL DEFAULT '',
                    feedback TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    tokens_in INTEGER NOT NULL DEFAULT 0,
                    tokens_out INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS messages(
                    task_id INTEGER NOT NULL,
                    idx INTEGER NOT NULL,
                    data TEXT NOT NULL,
                    PRIMARY KEY(task_id, idx)
                )
                """
            )
            c.execute(
                "CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT)"
            )
            c.commit()

    # ---------- задачи ----------

    def create_task(self, text: str, source: str = "human") -> int:
        if not text or not text.strip():
            raise StoreError("Текст задачи пуст")
        actor = "watcher" if source == "watcher" else "human"
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO tasks(text, source, created_at, updated_at) VALUES(?,?,?,?)",
                (text.strip(), source, _now(), _now()),
            )
            self._conn.commit()
            task_id = cur.lastrowid
        self.journal.event(task_id, actor, "task", text.strip())
        return task_id

    def get(self, task_id: int):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
        if row is None:
            return None
        cols = [d[0] for d in self._conn.execute("SELECT * FROM tasks LIMIT 1").description]
        return dict(zip(cols, row))

    def list_tasks(self) -> list:
        with self._lock:
            cur = self._conn.execute("SELECT * FROM tasks ORDER BY id DESC")
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def set_state(self, task_id: int, state: str, message=None, error=None):
        if state not in STATES:
            raise StoreError(f"Неизвестное состояние: {state}")
        with self._lock:
            sets = ["state=?", "updated_at=?"]
            args = [state, _now()]
            if message is not None:
                sets.append("message=?")
                args.append(message)
            if error is not None:
                sets.append("error=?")
                args.append(error)
            args.append(task_id)
            self._conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", args)
            self._conn.commit()

    def set_message(self, task_id: int, text: str):
        with self._lock:
            self._conn.execute(
                "UPDATE tasks SET message=?, updated_at=? WHERE id=?",
                (text, _now(), task_id),
            )
            self._conn.commit()

    def update_fields(self, task_id: int, **fields):
        if not fields:
            return
        allowed = {
            "plan", "plan_hash", "plan_approved", "prev_phase", "verify_rounds",
            "verdict", "backup_done", "rollback_hint", "error", "state", "message",
        }
        for k in fields:
            if k not in allowed:
                raise StoreError(f"Поле не разрешено для обновления: {k}")
        sets = ", ".join(f"{k}=?" for k in fields)
        args = list(fields.values()) + [_now(), task_id]
        with self._lock:
            self._conn.execute(
                f"UPDATE tasks SET {sets}, updated_at=? WHERE id=?", args
            )
            self._conn.commit()

    # ---------- план и согласование ----------

    def set_plan(self, task_id: int, plan_text: str):
        """Новый план всегда требует нового одобрения (контракт)."""
        if not plan_text or not plan_text.strip():
            raise StoreError("План пуст")
        with self._lock:
            row = self._conn.execute(
                "SELECT state FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            if row is None:
                raise StoreError(f"Задача {task_id} не найдена")
            state = row[0]
            if state in TERMINAL_STATES:
                raise StoreError(f"Задача {task_id} уже закрыта ({state})")
            plan_hash = hashlib.sha256(plan_text.strip().encode()).hexdigest()[:16]
            self._conn.execute(
                """UPDATE tasks SET plan=?, plan_hash=?, plan_approved=0,
                       state='awaiting_approval', message=?, updated_at=? WHERE id=?""",
                (plan_text.strip(), plan_hash, plan_text.strip(), _now(), task_id),
            )
            self._conn.commit()
        self.journal.event(task_id, "ops", "plan", plan_text.strip())

    def approve(self, task_id: int):
        with self._lock:
            t = self._get_locked(task_id)
            if t["state"] != "awaiting_approval":
                raise StoreError(
                    f"Задача {task_id} не в состоянии awaiting_approval "
                    f"(текущее: {t['state']})"
                )
            if not t["plan"]:
                raise StoreError(f"У задачи {task_id} нет плана")
            self._conn.execute(
                """UPDATE tasks SET state='executing', plan_approved=1,
                       message='План одобрен, агент выполняет план.', updated_at=?,
                       prev_phase='executing' WHERE id=?""",
                (_now(), task_id),
            )
            self._conn.commit()
        self.journal.event(task_id, "human", "approval", "План одобрен")
        self.set_feedback(task_id, "План одобрен человеком. Выполняй план шаг за шагом. "
                                   "Напомни: бэкап будет сделан автоматически перед первым "
                                   "изменением данных.")

    def reject(self, task_id: int, reason: str):
        with self._lock:
            t = self._get_locked(task_id)
            if t["state"] != "awaiting_approval":
                raise StoreError(
                    f"Задача {task_id} не в состоянии awaiting_approval "
                    f"(текущее: {t['state']})"
                )
            self._conn.execute(
                """UPDATE tasks SET state='investigating', plan_approved=0,
                       updated_at=? WHERE id=?""",
                (_now(), task_id),
            )
            self._conn.commit()
        self.journal.event(task_id, "human", "rejection", reason or "без причины")
        self.set_feedback(
            task_id,
            f"План отклонён человеком. Причина: {reason or 'не указана'}. "
            "Продолжай: уточни диагноз или переделай план (потребуется новое одобрение).",
        )

    def ask_human(self, task_id: int, question: str):
        with self._lock:
            t = self._get_locked(task_id)
            if t["state"] not in ("investigating", "executing"):
                raise StoreError(
                    f"Вопрос можно задать только в фазе investigating/executing "
                    f"(текущее: {t['state']})"
                )
            self._conn.execute(
                """UPDATE tasks SET state='awaiting_reply', prev_phase=?, message=?,
                       updated_at=? WHERE id=?""",
                (t["state"], question, _now(), task_id),
            )
            self._conn.commit()
        self.journal.event(task_id, "ops", "question", question)

    def reply(self, task_id: int, text: str):
        with self._lock:
            t = self._get_locked(task_id)
            if t["state"] != "awaiting_reply":
                raise StoreError(
                    f"Задача {task_id} не ждёт ответа (текущее: {t['state']})"
                )
            back = t["prev_phase"] or "investigating"
            self._conn.execute(
                "UPDATE tasks SET state=?, updated_at=? WHERE id=?",
                (back, _now(), task_id),
            )
            self._conn.commit()
        self.journal.event(task_id, "human", "reply", text)
        self.set_feedback(task_id, f"Ответ человека: {text}")

    def set_feedback(self, task_id: int, text: str):
        with self._lock:
            self._conn.execute(
                "UPDATE tasks SET feedback=?, updated_at=? WHERE id=?",
                (text, _now(), task_id),
            )
            self._conn.commit()

    def pop_feedback(self, task_id: int) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT feedback FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            fb = (row or [""])[0] or ""
            if fb:
                self._conn.execute(
                    "UPDATE tasks SET feedback='' WHERE id=?", (task_id,)
                )
                self._conn.commit()
        return fb

    # ---------- планировщик ----------

    def claim_next(self):
        """Взять задачу в работу (один раз); возвращает id или None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM tasks WHERE state='investigating' AND claimed=0 "
                "ORDER BY id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            task_id = row[0]
            cur = self._conn.execute(
                "UPDATE tasks SET claimed=1, updated_at=? WHERE id=? AND claimed=0",
                (_now(), task_id),
            )
            self._conn.commit()
            return task_id if cur.rowcount else None

    def reclaim_all(self):
        """При старте сервиса: вернуть в очередь задачи, оставшиеся после перезапуска."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE tasks SET claimed=0, updated_at=? WHERE claimed=1 "
                "AND state NOT IN ('done','failed')",
                (_now(),),
            )
            self._conn.commit()
            return cur.rowcount

    # ---------- диалог агента (переживает перезапуск) ----------

    def save_messages(self, task_id: int, messages: list):
        payload = json.dumps(messages, ensure_ascii=False)
        with self._lock:
            self._conn.execute("DELETE FROM messages WHERE task_id=?", (task_id,))
            self._conn.execute(
                "INSERT INTO messages(task_id, idx, data) VALUES(?,?,?)",
                (task_id, 0, payload),
            )
            self._conn.commit()

    def load_messages(self, task_id: int):
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM messages WHERE task_id=?", (task_id,)
            ).fetchone()
        return json.loads(row[0]) if row else None

    # ---------- токены ----------

    def add_tokens(self, task_id, tokens_in: int, tokens_out: int):
        with self._lock:
            if task_id is not None:
                self._conn.execute(
                    "UPDATE tasks SET tokens_in=tokens_in+?, tokens_out=tokens_out+?, "
                    "updated_at=? WHERE id=?",
                    (tokens_in, tokens_out, _now(), task_id),
                )
            self._conn.commit()
            g = self._kv_get_locked("tokens_total") or "0|0"
            tin, tout = g.split("|")
            tin = int(tin or 0) + tokens_in
            tout = int(tout or 0) + tokens_out
            self._kv_set_locked("tokens_total", f"{tin}|{tout}")

    def totals(self) -> dict:
        with self._lock:
            cur = self._conn.execute(
                "SELECT COALESCE(SUM(tokens_in),0), COALESCE(SUM(tokens_out),0) FROM tasks"
            ).fetchone()
            per_task = self._conn.execute(
                "SELECT id, tokens_in, tokens_out FROM tasks ORDER BY id"
            ).fetchall()
        return {
            "total_in": cur[0],
            "total_out": cur[1],
            "per_task": [{"id": r[0], "in": r[1], "out": r[2]} for r in per_task],
        }

    # ---------- kv ----------

    def _kv_get_locked(self, key: str):
        row = self._conn.execute(
            "SELECT value FROM kv WHERE key=?", (key,)
        ).fetchone()
        return row[0] if row else None

    def _kv_set_locked(self, key: str, value: str):
        self._conn.execute(
            "INSERT INTO kv(key, value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self._conn.commit()

    def kv_get(self, key: str):
        with self._lock:
            return self._kv_get_locked(key)

    def kv_set(self, key: str, value: str):
        with self._lock:
            self._kv_set_locked(key, value)

    # ---------- внутреннее ----------

    def _get_locked(self, task_id: int):
        row = self._conn.execute(
            "SELECT * FROM tasks WHERE id=?", (task_id,)
        ).fetchone()
        if row is None:
            raise StoreError(f"Задача {task_id} не найдена")
        cols = [d[0] for d in self._conn.execute("SELECT * FROM tasks LIMIT 1").description]
        return dict(zip(cols, row))
