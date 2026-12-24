"""Журнал агентов: /var/log/agent/journal.jsonl (volume agent_journal).

Одно событие — одна строка JSON. Формат по контракту:
  {"ts": "...", "task": "7", "actor": "ops", "type": "command",
   "content": "sudo systemctl status nginx", "exit_code": 3}

actor: human | ops | verify | watcher | system
type:  task | plan | approval | rejection | question | reply | command | verify | result
Каждая команда на сервере (включая SQL) попадает в журнал с кодом возврата.
"""
import json
import os
import threading
from datetime import datetime, timezone


class Journal:
    MAX_CONTENT = 16000

    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._lock = threading.Lock()

    def event(self, task, actor: str, type: str, content: str, exit_code=None):
        """task может быть int, str или None (системные события вне задач)."""
        rec = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "task": str(task) if task is not None else "",
            "actor": actor,
            "type": type,
            "content": (content or "")[: self.MAX_CONTENT],
        }
        if exit_code is not None:
            try:
                rec["exit_code"] = int(exit_code)
            except (TypeError, ValueError):
                rec["exit_code"] = -1
        line = json.dumps(rec, ensure_ascii=False)
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())

    def read_all(self) -> list:
        """Все события (для отладки и выгрузки прогонов)."""
        out = []
        if os.path.exists(self.path):
            with open(self.path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return out
