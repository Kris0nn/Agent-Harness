"""Долговременная память агента (volume /memory, переживает перезапуск).

Всё, что агент узнал о сервере (стек, имена сервисов, пути, свои ошибки),
пишется строками в memory.md и подмешивается в системный промпт следующих задач.
"""
import os
import threading
from datetime import datetime, timezone

MAX_LINES = 400
MAX_READ_CHARS = 12000


class Memory:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._lock = threading.Lock()

    def read(self) -> str:
        if not os.path.exists(self.path):
            return ""
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return f.read()[-MAX_READ_CHARS:]
        except OSError:
            return ""

    def add(self, fact: str, task_id=None) -> None:
        fact = (fact or "").strip()
        if not fact:
            return
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        line = f"- [{ts}{' задача ' + str(task_id) if task_id else ''}] {fact}"
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            self._trim()

    def _trim(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            if len(lines) > MAX_LINES:
                with open(self.path, "w", encoding="utf-8") as f:
                    f.writelines(lines[-MAX_LINES:])
        except OSError:
            pass
