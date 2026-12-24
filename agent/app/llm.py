"""Клиент LLM: DeepSeek (OpenAI-совместимый API) + скриптовый FakeLLM для тестов.

- ретраи на 429/таймауты/5xx с экспоненциальной паузой;
- учёт токенов пишется в store (по задаче и суммарно) — на команду `tokens` CLI
  и для отчёта о расходе.
"""
import json
import time

RETRY_EXC_PREFIXES = ("Rate limit", "Connection", "Timeout", "500", "502", "503", "504")
_BACKOFF = [2, 4, 8, 16, 30]


def _tool_entry(name: str, args: dict, call_id: str) -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }
        ],
    }


class DeepSeekLLM:
    def __init__(self, cfg, store):
        from openai import OpenAI  # ленивый импорт: тестам ядра openai не нужен

        if not cfg.deepseek_api_key:
            raise RuntimeError("DEEPSEEK_API_KEY не задан")
        self.client = OpenAI(api_key=cfg.deepseek_api_key, base_url=cfg.deepseek_base_url)
        self.model = cfg.model
        self.temperature = cfg.temperature
        self.store = store

    def chat(self, messages: list, tools, task_id, actor: str = "ops",
             max_tokens: int = 2000) -> dict:
        kwargs = dict(
            model=self.model,
            messages=messages,
            temperature=self.temperature,
            max_tokens=max_tokens,
        )
        if tools:
            kwargs["tools"] = tools
        last_err = None
        for i, pause in enumerate([0] + _BACKOFF):
            if pause:
                time.sleep(pause)
            try:
                resp = self.client.chat.completions.create(**kwargs)
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
                name = type(e).__name__
                text = f"{name}: {e}"
                retryable = name in (
                    "RateLimitError", "APITimeoutError", "APIConnectionError",
                    "InternalServerError",
                ) or any(p in str(e) for p in RETRY_EXC_PREFIXES)
                if not retryable or i >= len(_BACKOFF) - 1:
                    raise
        msg = resp.choices[0].message
        entry = {"role": "assistant", "content": msg.content or ""}
        if getattr(msg, "tool_calls", None):
            entry["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                }
                for tc in msg.tool_calls
            ]
        usage = getattr(resp, "usage", None)
        if usage is not None and task_id is not None:
            self.store.add_tokens(
                task_id,
                getattr(usage, "prompt_tokens", 0) or 0,
                getattr(usage, "completion_tokens", 0) or 0,
            )
        return entry


class FakeLLM:
    """Скриптовый LLM для интеграционных тестов: очередь заранее заданных ответов.

    enqueue_tool("run_command", {...}) / enqueue_text("...") — в порядке ответов модели.
    """

    def __init__(self):
        self.script = []
        self.chat_calls = 0

    def enqueue_tool(self, name: str, args: dict):
        self.script.append(("tool", name, args))

    def enqueue_text(self, text: str):
        self.script.append(("text", text, None))

    def chat(self, messages, tools, task_id, actor="ops", max_tokens=2000) -> dict:
        self.chat_calls += 1
        if not self.script:
            raise RuntimeError("FakeLLM: сценарий исчерпан")
        kind, a, b = self.script.pop(0)
        if kind == "tool":
            return _tool_entry(a, b, f"fake-{self.chat_calls}")
        return {"role": "assistant", "content": a}
