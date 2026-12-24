"""ExecResult — общий результат выполнения команды (SSH или локально в тестах)."""
from dataclasses import dataclass


@dataclass
class ExecResult:
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    def combined(self) -> str:
        out = self.stdout or ""
        err = self.stderr or ""
        return (out + ("\n" + err if err else "")).strip()
