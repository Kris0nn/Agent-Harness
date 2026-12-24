"""Verify-агент: независимая проверка результата ops-агента.

Работает в режиме только чтение (guard mode='verify' блокирует любые мутации,
даже при одобренном плане). Вердикт — инструментом report: ok | fail.
Журналируется типом 'verify' (actor='verify') по контракту.
"""
import json

VERIFY_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Выполнить shell-команду на сервере (только чтение; "
                           "изменения заблокированы guard'ом).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "timeout_sec": {"type": "integer"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "report",
            "description": "Вынести итоговый вердикт проверки. Вызывается ровно один раз, "
                           "в самом конце.",
            "parameters": {
                "type": "object",
                "properties": {
                    "verdict": {"type": "string", "enum": ["ok", "fail"]},
                    "details": {"type": "string",
                                "description": "конкретика: что проверено, что совпало/не совпало"},
                },
                "required": ["verdict", "details"],
            },
        },
    },
]

MAX_VERIFY_TURNS = 10


def run_verification(store, journal, llm, executor, guard, cfg, task_id,
                     task_text: str, plan: str, executed_cmds: list):
    from pathlib import Path

    system = (Path(__file__).parent / "prompts" / "verify_system.md").read_text(encoding="utf-8")
    cmds = "\n".join(executed_cmds[-30:]) if executed_cmds else "(команд не было)"
    user = (
        f"ЗАДАЧА (#{task_id}):\n{task_text}\n\n"
        f"ОДОБРЕННЫЙ ПЛАН:\n{plan or '(плана не было — задача не требовала изменений)'}\n\n"
        f"КОМАНДЫ, ВЫПОЛНЕННЫЕ OPS-АГЕНТОМ В ФАЗЕ ИСПОЛНЕНИЯ:\n{cmds}\n\n"
        "Проверь результат на сервере и вынеси вердикт инструментом report."
    )
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]

    for _ in range(MAX_VERIFY_TURNS):
        entry = llm.chat(msgs, VERIFY_TOOLS, task_id, actor="verify", max_tokens=1200)
        msgs.append(entry)
        calls = entry.get("tool_calls") or []
        if not calls:
            msgs.append({"role": "user", "content":
                         "Используй run_command для проверок и report для вердикта."})
            continue
        for tc in calls:
            try:
                name = tc["function"]["name"]
                args = json.loads(tc["function"]["arguments"] or "{}")
            except Exception:
                name, args = "неизвестно", {}
            if name == "report":
                verdict = str(args.get("verdict", "fail")).lower()
                details = str(args.get("details", ""))
                journal.event(task_id, "verify", "verify", f"{verdict}: {details}")
                return verdict == "ok", details or "(без деталей)"
            if name == "run_command":
                res = guard.execute(
                    str(args.get("command", "")), mode="verify", task_id=task_id,
                    actor="verify", executor=executor, journal=journal,
                    approved=False,
                    timeout=int(args.get("timeout_sec") or cfg.cmd_timeout_sec),
                )
                msgs.append({
                    "role": "tool",
                    "tool_call_id": tc.get("id", ""),
                    "content": f"exit_code={res.exit_code}\nSTDOUT:\n{(res.stdout or '')[:6000]}\n"
                               f"STDERR:\n{(res.stderr or '')[:3000]}",
                })
            else:
                msgs.append({
                    "role": "tool",
                    "tool_call_id": tc.get("id", ""),
                    "content": f"неизвестный инструмент {name}; доступы: run_command, report",
                })

    journal.event(
        task_id, "verify", "verify",
        "verify не вынес вердикт за отведённое число шагов — считаем проверку не пройденной",
    )
    return False, "verify-агент не завершил проверку (нет вердикта)"
