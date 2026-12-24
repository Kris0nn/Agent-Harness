"""Конфигурация харнесса. Всё берётся из переменных окружения (никаких секретов в коде)."""
import os
from dataclasses import dataclass, field


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name, "1" if default else "0").strip().lower()
    return raw in ("1", "true", "yes", "on")


@dataclass
class Config:
    # DeepSeek API (OpenAI-совместимый протокол)
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    temperature: float = 0.2

    # SSH до целевого сервера (контракт задания)
    ssh_host: str = "target"
    ssh_port: int = 22
    ssh_user: str = "ops"
    ssh_key_path: str = "/keys/id_ed25519"

    # Каталоги внутри контейнера (на именованных volume)
    data_dir: str = "/data"
    journal_dir: str = "/var/log/agent"
    memory_dir: str = "/memory"

    # Канал
    channel_port: int = 8080

    # Лимиты
    cmd_timeout_sec: int = 60
    max_turns_investigating: int = 30
    max_turns_executing: int = 60
    max_total_turns: int = 120
    max_task_tokens: int = 350000
    max_verify_rounds: int = 3
    max_output_chars: int = 12000

    # Watcher
    watcher_enabled: bool = True
    watcher_interval_sec: int = 300
    watcher_max_turns: int = 6

    # Режимы для локальных тестов (в проде выключены)
    fake_llm: bool = False
    local_exec: bool = False

    @property
    def db_path(self) -> str:
        return os.path.join(self.data_dir, "agent_state.db")

    @property
    def journal_path(self) -> str:
        return os.path.join(self.journal_dir, "journal.jsonl")

    @property
    def memory_path(self) -> str:
        return os.path.join(self.memory_dir, "memory.md")

    @property
    def prompts_dir(self):
        from pathlib import Path

        return Path(os.path.dirname(os.path.abspath(__file__))) / "prompts"

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            deepseek_api_key=_env("DEEPSEEK_API_KEY"),
            deepseek_base_url=_env("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
            model=_env("LLM_MODEL", "deepseek-chat"),
            temperature=float(_env("LLM_TEMPERATURE", "0.2") or 0.2),
            ssh_host=_env("TARGET_SSH_HOST", "target"),
            ssh_port=_env_int("TARGET_SSH_PORT", 22),
            ssh_user=_env("TARGET_SSH_USER", "ops"),
            ssh_key_path=_env("TARGET_SSH_KEY", "/keys/id_ed25519"),
            data_dir=_env("AGENT_DATA_DIR", "/data"),
            journal_dir=_env("AGENT_JOURNAL_DIR", "/var/log/agent"),
            memory_dir=_env("AGENT_MEMORY_DIR", "/memory"),
            channel_port=_env_int("CHANNEL_PORT", 8080),
            cmd_timeout_sec=_env_int("CMD_TIMEOUT_SEC", 60),
            max_turns_investigating=_env_int("MAX_TURNS_INVESTIGATING", 30),
            max_turns_executing=_env_int("MAX_TURNS_EXECUTING", 60),
            max_total_turns=_env_int("MAX_TOTAL_TURNS", 120),
            max_task_tokens=_env_int("MAX_TASK_TOKENS", 350000),
            max_verify_rounds=_env_int("MAX_VERIFY_ROUNDS", 3),
            max_output_chars=_env_int("AGENT_MAX_OUTPUT_CHARS", 12000),
            watcher_enabled=_env_bool("WATCHER_ENABLED", True),
            watcher_interval_sec=_env_int("WATCHER_INTERVAL_SEC", 300),
            watcher_max_turns=_env_int("WATCHER_MAX_TURNS", 6),
            fake_llm=_env_bool("AGENT_FAKE_LLM", False),
            local_exec=_env_bool("AGENT_LOCAL_EXEC", False),
        )

    def validate_for_serve(self) -> list:
        """Ошибки, без которых сервис не стартует. Возвращает список текстов."""
        problems = []
        if not self.fake_llm and not self.deepseek_api_key:
            problems.append("DEEPSEEK_API_KEY не задан (см. .env.example)")
        if not self.fake_llm and not self.local_exec:
            if not self.ssh_key_path or not os.path.exists(self.ssh_key_path):
                problems.append(
                    f"Файл ключа SSH не найден: {self.ssh_key_path}. "
                    "При проверке смонтируйте ключ как файл по пути из TARGET_SSH_KEY "
                    "(например: -v /путь/к/ключу:/keys/id_ed25519:ro). "
                    "В профиле lab ключ создаёт одноразовый сервис keygen: "
                    "docker compose --profile lab up -d --build keygen — "
                    "дождитесь строки «SSH-ключ готов», затем docker compose restart agent "
                    "(если volume старый — сначала down -v)."
                )
            elif not os.access(self.ssh_key_path, os.R_OK):
                problems.append(
                    f"Файл ключа SSH не читаем для пользователя контейнера (uid 10001): {self.ssh_key_path}"
                )
        return problems
