"""Watcher-агент: периодический осмотр сервера, дежа-вю-фильтр против ложных тревог.

Логика создания задачи:
  1-й цикл с находкой  -> запоминаем сигнатуру (kv watcher_last_sig), задачу НЕ создаём;
  2-й цикл подряд      -> создаём задачу для ops-агента (kv watcher_open_sig);
  задача открыта       -> повторные находки той же сигнатуры игнорируются.
Бюджет токенов ограничен: мало шагов, короткий промпт, max_tokens=700.
"""
import json
import random
import time

WATCHER_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Выполнить команду на сервере (только чтение).",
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
            "name": "report_finding",
            "description": "Итог цикла наблюдения. Вызывается ровно один раз.",
            "parameters": {
                "type": "object",
                "properties": {
                    "problem": {
                        "type": ["string", "null"],
                        "description": "короткое утверждение о проблеме или null, если всё хорошо",
                    },
                    "severity": {"type": "string", "enum": ["info", "warning", "critical"]},
                    "evidence": {"type": "string", "description": "факты: что проверено, что показало"},
                },
                "required": ["problem", "severity", "evidence"],
            },
        },
    },
]

MAX_CYCLE_TURNS = 8


def watcher_loop(store, journal, llm, executor, guard, memory, cfg):
    while True:
        jitter = random.uniform(0.9, 1.1)
        time.sleep(cfg.watcher_interval_sec * jitter)
        try:
            cycle(store, journal, llm, executor, guard, memory, cfg)
        except Exception as e:  # noqa: BLE001
            journal.event(None, "watcher", "result",
                          f"ошибка цикла наблюдателя: {type(e).__name__}: {e}")


def cycle(store, journal, llm, executor, guard, memory, cfg):
    from pathlib import Path

    system = (Path(__file__).parent / "prompts" / "watcher_system.md").read_text(
        encoding="utf-8"
    ).replace("@@MAX_TURNS@@", str(cfg.watcher_max_turns))
    mem = memory.read()
    if mem:
        system += "\n\n# Память о сервере\n" + mem[-4000:]

    msgs = [
        {"role": "system", "content": system},
        {"role": "user", "content": "Цикл наблюдения: быстро осмотри сервер и дай "
                                    "вердикт через report_finding."},
    ]
    finding = None
    for _ in range(max(cfg.watcher_max_turns, MAX_CYCLE_TURNS) + 2):
        entry = llm.chat(msgs, WATCHER_TOOLS, None, actor="watcher", max_tokens=700)
        msgs.append(entry)
        calls = entry.get("tool_calls") or []
        if not calls:
            msgs.append({"role": "user", "content": "Завершай цикл: report_finding."})
            continue
        done = False
        for tc in calls:
            try:
                name = tc["function"]["name"]
                args = json.loads(tc["function"]["arguments"] or "{}")
            except Exception:
                name, args = "неизвестно", {}
            if name == "report_finding":
                finding = args
                done = True
            elif name == "run_command":
                res = guard.execute(
                    str(args.get("command", "")), mode="watcher", task_id=None,
                    actor="watcher", executor=executor, journal=journal,
                    approved=False,
                    timeout=int(args.get("timeout_sec") or cfg.cmd_timeout_sec),
                )
                msgs.append({
                    "role": "tool",
                    "tool_call_id": tc.get("id", ""),
                    "content": f"exit_code={res.exit_code}\n"
                               f"{(res.stdout or '')[:3000]}\n{(res.stderr or '')[:1500]}",
                })
            else:
                msgs.append({
                    "role": "tool",
                    "tool_call_id": tc.get("id", ""),
                    "content": "неизвестный инструмент; доступны run_command, report_finding",
                })
        if done:
            break

    problem = (finding or {}).get("problem")
    evidence = str((finding or {}).get("evidence", ""))[:400]
    if problem and str(problem).strip().lower() not in ("null", "none", ""):
        sig = " ".join(str(problem).lower().split())[:140]
        open_sig = store.kv_get("watcher_open_sig") or ""
        last_sig = store.kv_get("watcher_last_sig") or ""
        if open_sig == sig:
            journal.event(None, "watcher", "result",
                          f"проблема уже передана в работу: {sig}")
        elif last_sig == sig:
            task_id = store.create_task(
                f"[watcher] {problem}\n\nПодтверждение наблюдателем: {evidence}",
                source="watcher",
            )
            store.kv_set("watcher_open_sig", sig)
            store.kv_set("watcher_last_sig", "")
            journal.event(None, "watcher", "result",
                          f"проблема подтверждена дважды, создана задача #{task_id}: {sig}")
        else:
            store.kv_set("watcher_last_sig", sig)
            journal.event(None, "watcher", "result",
                          f"замечена проблема (ждёт подтверждения в следующем цикле): {sig}")
    else:
        store.kv_set("watcher_last_sig", "")
        journal.event(None, "watcher", "result", "цикл наблюдения: проблем не обнаружено")
