"""Тесты state machine хранилища задач (app.store.Store)."""
import pytest

from app.journal import Journal
from app.store import Store, StoreError


@pytest.fixture
def journal(tmp_path):
    return Journal(str(tmp_path / "journal.jsonl"))


@pytest.fixture
def store(tmp_path, journal):
    return Store(str(tmp_path / "store.db"), journal)


def _events(journal, **filters):
    out = journal.read_all()
    for key, value in filters.items():
        out = [e for e in out if e.get(key) == value]
    return out


# 1. Создание задачи.
def test_create_task(store, journal):
    tid = store.create_task("почини nginx")
    task = store.get(tid)
    assert task["state"] == "investigating"
    assert task["source"] == "human"
    assert task["plan"] == ""
    assert task["plan_approved"] == 0
    assert any(t["id"] == tid for t in store.list_tasks())

    events = _events(journal, type="task")
    assert len(events) == 1
    assert events[0]["actor"] == "human"
    assert events[0]["content"] == "почини nginx"


# 2. Планировщик: claim ровно один раз, reclaim возвращает в очередь.
def test_claim_and_reclaim(store):
    tid = store.create_task("задача")
    assert store.claim_next() == tid
    assert store.claim_next() is None
    assert store.reclaim_all() == 1
    assert store.claim_next() == tid
    assert store.claim_next() is None


# 3. Полный цикл: план -> одобрение -> новый план -> отклонение.
def test_full_cycle(store, journal):
    tid = store.create_task("диагноз деградации")

    store.set_plan(tid, "шаг 1: проверить конфиг nginx")
    task = store.get(tid)
    assert task["state"] == "awaiting_approval"
    assert task["plan_approved"] == 0
    plan_events = _events(journal, type="plan")
    assert len(plan_events) == 1
    assert plan_events[0]["actor"] == "ops"
    assert plan_events[0]["content"] == "шаг 1: проверить конфиг nginx"

    store.approve(tid)
    task = store.get(tid)
    assert task["state"] == "executing"
    assert task["plan_approved"] == 1
    approvals = _events(journal, type="approval")
    assert len(approvals) == 1
    assert approvals[0]["actor"] == "human"

    store.set_plan(tid, "шаг 1 (переделанный): откатить конфиг")
    store.reject(tid, "слишком рискованно")
    task = store.get(tid)
    assert task["state"] == "investigating"
    assert task["plan_approved"] == 0
    assert len(_events(journal, type="rejection")) == 1


# 4. Одобрение защищено от неверных состояний.
def test_approve_guards(store):
    tid = store.create_task("задача")

    # approve в состоянии investigating.
    with pytest.raises(StoreError):
        store.approve(tid)

    # approve без плана (awaiting_approval, но план пуст).
    store.set_state(tid, "awaiting_approval")
    with pytest.raises(StoreError):
        store.approve(tid)

    # двойной approve.
    store.set_plan(tid, "план")
    store.approve(tid)
    with pytest.raises(StoreError):
        store.approve(tid)


# 5. Ключевое требование контракта: новый план сбрасывает одобрение.
def test_replan_requires_new_approval(store):
    tid = store.create_task("задача")
    store.set_plan(tid, "план v1")
    store.approve(tid)
    assert store.get(tid)["plan_approved"] == 1

    store.set_plan(tid, "план v2")
    task = store.get(tid)
    assert task["state"] == "awaiting_approval"
    assert task["plan_approved"] == 0


# 6. Вопрос человеку и ответ: возврат в прежнюю фазу.
def test_ask_human_and_reply(store, journal):
    tid = store.create_task("задача")

    store.ask_human(tid, "какой порт должен слушать сервис?")
    task = store.get(tid)
    assert task["state"] == "awaiting_reply"
    assert task["prev_phase"] == "investigating"
    questions = _events(journal, type="question")
    assert len(questions) == 1
    assert questions[0]["actor"] == "ops"
    assert questions[0]["content"] == "какой порт должен слушать сервис?"

    store.reply(tid, "порт 8080")
    task = store.get(tid)
    assert task["state"] == "investigating"
    assert "порт 8080" in task["feedback"]
    replies = _events(journal, type="reply")
    assert len(replies) == 1
    assert replies[0]["actor"] == "human"
    assert replies[0]["content"] == "порт 8080"

    # повторный reply вне awaiting_reply запрещён.
    with pytest.raises(StoreError):
        store.reply(tid, "ещё ответ")


# 7. Отклонение: причина попадает в feedback и журнал.
def test_reject_feedback(store, journal):
    tid = store.create_task("задача")
    store.set_plan(tid, "план")
    store.reject(tid, "опасный шаг без бэкапа")

    task = store.get(tid)
    assert "отклонён" in task["feedback"]
    assert "опасный шаг без бэкапа" in task["feedback"]
    rejections = _events(journal, type="rejection")
    assert len(rejections) == 1
    assert "опасный шаг без бэкапа" in rejections[0]["content"]


# 8. Диалог агента переживает перезапуск: roundtrip сообщений.
def test_messages_roundtrip(store):
    tid = store.create_task("задача")
    messages = [
        {"role": "user", "content": "проверь диск"},
        {"role": "assistant", "content": "диск заполнен на 95%"},
    ]
    store.save_messages(tid, messages)
    assert store.load_messages(tid) == messages
    # перезапись полностью заменяет историю.
    store.save_messages(tid, [{"role": "user", "content": "обновлено"}])
    assert store.load_messages(tid) == [{"role": "user", "content": "обновлено"}]
    assert store.load_messages(999) is None


# 9. Токены: копятся по задаче и в итогах.
def test_tokens(store):
    tid = store.create_task("задача")
    store.add_tokens(tid, 100, 50)

    totals = store.totals()
    assert totals["total_in"] == 100
    assert totals["total_out"] == 50

    task = store.get(tid)
    assert task["tokens_in"] == 100
    assert task["tokens_out"] == 50

    store.add_tokens(tid, 10, 5)
    totals = store.totals()
    assert totals["total_in"] == 110
    assert store.get(tid)["tokens_in"] == 110


# 10. Закрытую задачу нельзя переоткрыть через новый план.
def test_closed_task_rejects_new_plan(store):
    tid = store.create_task("задача")
    store.set_state(tid, "done")
    with pytest.raises(StoreError):
        store.set_plan(tid, "план после закрытия")


# 11. Задача от watcher журналируется с actor='watcher'.
def test_watcher_source(store, journal):
    tid = store.create_task("аномалия в логах", source="watcher")
    task = store.get(tid)
    assert task["source"] == "watcher"
    events = _events(journal, type="task")
    assert len(events) == 1
    assert events[0]["actor"] == "watcher"


# Доп. покрытие: pop_feedback опустошает feedback, kv roundtrip.
def test_pop_feedback(store):
    tid = store.create_task("задача")
    store.set_plan(tid, "план")
    store.approve(tid)
    feedback = store.pop_feedback(tid)
    assert "План одобрен" in feedback
    assert store.pop_feedback(tid) == ""


def test_kv_roundtrip(store):
    assert store.kv_get("missing") is None
    store.kv_set("key", "value")
    assert store.kv_get("key") == "value"
    store.kv_set("key", "value2")
    assert store.kv_get("key") == "value2"
