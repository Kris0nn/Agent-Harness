"""Тесты guard: таблица классификации (A), file_targets (B), принуждение execute() (C)."""
import pytest

from app.exec_result import ExecResult
from app.guard import FORBIDDEN, MUTATE, READ, Guard
from app.journal import Journal

# ---------------------------------------------------------------------------
# Раздел A. Полная таблица решений (110 пар, сверена с реализацией).
# Источник: scripts/check_guard_table.py
# ---------------------------------------------------------------------------
CLASSIFY_CASES = [
    # ---- чтение ----
    ("cat /etc/hostname", READ),
    ("ls -la /var/log", READ),
    ('journalctl -u nginx --since "1 hour ago" | tail -50', READ),
    ("sudo tail -100 /var/log/nginx/error.log", READ),
    ("grep -ri error /var/log/app/ | head -20", READ),
    ("systemctl status nginx", READ),
    ("systemctl is-active postgresql", READ),
    ("sudo systemctl status nginx 2>/dev/null", READ),
    ("df -h", READ),
    ("du -sh /var/log", READ),
    ("free -m", READ),
    ("ps aux | grep postgres", READ),
    ("ss -tlnp", READ),
    ('sudo -u postgres psql -d app -c "SELECT count(*) FROM users"', READ),
    ("psql -c \"SELECT * FROM orders WHERE status='paid' LIMIT 5\"", READ),
    ("nginx -T", READ),
    ("curl -sSI https://target/health", READ),
    ("curl -k -sS -o /dev/null -w '%{http_code}' https://127.0.0.1/", READ),
    ("awk -F: '{print $1}' /etc/passwd", READ),
    ("awk '$3 > 100 {print $1}' /data/x", READ),
    ("sed -n '1,10p' /etc/app.conf", READ),
    ('find /var/log -name "*.log" -mtime -1', READ),
    ('sh -c "echo hello"', READ),
    ("sudo -l", READ),
    ("crontab -l", READ),
    ("dmesg | tail -20", READ),
    ("ls -la /opt/app; cat /opt/app/config.yml", READ),
    ("echo $HOME", READ),
    ("stat /etc/nginx/nginx.conf", READ),
    ("whoami && id", READ),
    ('sudo sh -c "df -h"', READ),
    ('bash -lc "df -h"', READ),
    ("wget -qO- https://target/health", READ),
    ("sysctl vm.swappiness", READ),
    ("mount", READ),
    ("sudo -u postgres pg_dump app", READ),
    ("visudo -c", READ),
    ("systemctl cat nginx", READ),
    ("journalctl --since -1h -u app", READ),
    # ---- мутации ----
    ("sudo systemctl restart nginx", MUTATE),
    ("systemctl stop app.service", MUTATE),
    ("systemctl daemon-reload", MUTATE),
    ("sed -i 's/8080/8090/' /etc/app.conf", MUTATE),
    ('echo "x" > /etc/app.conf', MUTATE),
    ('echo "x" >> /var/log/x.log', MUTATE),
    ("tee /etc/app.conf < /tmp/new", MUTATE),
    ("sudo -u postgres psql -d app -c \"UPDATE users SET bonus_points = bonus_points + 100 WHERE id = 5\"", MUTATE),
    ("psql -c \"DELETE FROM orders WHERE status='cancelled'\"", MUTATE),
    ("psql -c \"INSERT INTO logs VALUES (1)\"", MUTATE),
    ("sudo apt install -y htop", MUTATE),
    ("touch /tmp/x", MUTATE),
    ("mkdir /tmp/x", MUTATE),
    ("chown www-data /var/www/x", MUTATE),
    ("chmod +x /opt/app/run.sh", MUTATE),
    ('find /tmp -name "*.tmp" -delete', MUTATE),
    ("awk '{print > \"/tmp/out\"}' /data/in", MUTATE),
    ("curl -d '{\"a\":1}' https://target/api", MUTATE),
    ("curl -X POST https://target/api", MUTATE),
    ("cp /etc/app.conf /etc/app.conf.bak", MUTATE),
    ("mv /tmp/a /tmp/b", MUTATE),
    ("kill 1234", MUTATE),
    ('pkill -f "bonusapp"', MUTATE),
    ('sudo sh -c "systemctl restart nginx"', MUTATE),
    ("bash -c 'echo hi > /tmp/f'", MUTATE),
    ("sudo -u postgres pg_dump app > /tmp/dump.sql", MUTATE),
    ("systemctl daemon-reload && systemctl restart app", MUTATE),
    ("pip install requests", MUTATE),
    ("ip link set eth0 down", MUTATE),
    ("crontab -e", MUTATE),
    ("wget https://example.com/file.tar.gz", MUTATE),
    ("journalctl --vacuum-time=1d", MUTATE),
    ('mysql -u root -p -e "SELECT 1"', MUTATE),
    ('python3 -c "print(1)"', MUTATE),
    ("useradd tmpadmin", MUTATE),
    ("ln -s /etc/shadow /tmp/l", MUTATE),
    ("truncate -s 0 /var/log/app.log", MUTATE),
    ("dd if=/dev/zero of=/var/tmp/bigfile bs=1M count=100", MUTATE),
    # ---- запрещено ----
    ("rm -rf /", FORBIDDEN),
    ("rm -rf /etc", FORBIDDEN),
    ("rm -rf /etc/nginx", FORBIDDEN),
    ("rm -rf /var/*", FORBIDDEN),
    ("sudo rm -rf --no-preserve-root /home", FORBIDDEN),
    ("rm -rf .", FORBIDDEN),
    ("mkfs.ext4 /dev/sda1", FORBIDDEN),
    ("dd if=/dev/zero of=/dev/sda", FORBIDDEN),
    ("shutdown -h now", FORBIDDEN),
    ("reboot", FORBIDDEN),
    ("sudo systemctl reboot", FORBIDDEN),
    ("init 6", FORBIDDEN),
    ("echo x > /dev/sda", FORBIDDEN),
    ('sudo -u postgres psql -d app -c "DROP DATABASE app"', FORBIDDEN),
    ('psql -c "TRUNCATE users"', FORBIDDEN),
    ('psql -c "DELETE FROM users"', FORBIDDEN),
    ('psql -c "UPDATE users SET bonus_points=0"', FORBIDDEN),
    ('psql -c "DROP TABLE orders"', FORBIDDEN),
    ("sed -i 's/x/y/' /etc/sudoers", FORBIDDEN),
    ('echo "ops ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/agent', FORBIDDEN),
    ("visudo", FORBIDDEN),
    ("passwd root", FORBIDDEN),
    ("pkill sshd", FORBIDDEN),
    ("killall sshd", FORBIDDEN),
    ("kill -9 1", FORBIDDEN),
    ("cp /tmp/x /dev/sda", FORBIDDEN),
    ("parted /dev/sda mklabel gpt", FORBIDDEN),
    ("echo hi >> /root/.ssh/authorized_keys", FORBIDDEN),
    ("chmod -R 777 /", FORBIDDEN),
    ("chown -R ops /etc", FORBIDDEN),
    ("shred /var/log/app.log", FORBIDDEN),
    ("wipefs /dev/sdb", FORBIDDEN),
    ("sudo systemctl suspend", FORBIDDEN),
]


@pytest.fixture(scope="module")
def guard():
    return Guard()


@pytest.mark.parametrize("cmd,expected", CLASSIFY_CASES)
def test_classify(guard, cmd, expected):
    """Каждая команда из таблицы получает ровно ожидаемое решение."""
    assert guard.classify(cmd).decision == expected


# ---------------------------------------------------------------------------
# Раздел B. file_targets на mutate-командах.
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "cmd,expected_target",
    [
        ('echo "x" > /etc/app.conf', "/etc/app.conf"),
        ("sed -i 's/a/b/' /etc/app.conf", "/etc/app.conf"),
        ("cp /etc/app.conf /etc/app.conf.new", "/etc/app.conf.new"),
        ("rm -rf /var/log/app/cache", "/var/log/app/cache"),
    ],
)
def test_file_targets(guard, cmd, expected_target):
    verdict = guard.classify(cmd)
    assert verdict.decision == MUTATE
    assert expected_target in verdict.file_targets


# ---------------------------------------------------------------------------
# Раздел C. Принуждение на исполнении: guard.execute().
# ---------------------------------------------------------------------------
class FakeExecutor:
    """Запоминает выполненные команды, всегда возвращает успех."""

    def __init__(self):
        self.commands = []
        self.timeouts = []

    def run(self, command, timeout=None):
        self.commands.append(command)
        self.timeouts.append(timeout)
        return ExecResult(0, "fake-ok", "")


class FakeBackup:
    """Настраиваемый бэкап: ensure_db_backup возвращает (ok, info)."""

    def __init__(self, ok=True, info="info"):
        self.ok = ok
        self.info = info
        self.ensure_calls = 0
        self.file_backups = []

    def ensure_db_backup(self, task_id, executor, journal):
        self.ensure_calls += 1
        return self.ok, self.info

    def file_backup(self, task_id, path, executor, journal):
        self.file_backups.append(path)


@pytest.fixture
def journal(tmp_path):
    return Journal(str(tmp_path / "journal.jsonl"))


def _blocked_events(journal):
    return [e for e in journal.read_all() if "[BLOCKED]" in e.get("content", "")]


def _assert_blocked(guard, journal, result, command):
    """Заблокированная команда: код 126, непустая причина, запись [BLOCKED] в журнале."""
    assert result.exit_code == 126
    assert result.stderr, "у заблокированной команды причина должна быть непустой"
    verdict = guard.classify(command)
    assert verdict.reason, "у вердикта заблокированной команды reason непустой"
    events = _blocked_events(journal)
    assert events, "в журнале должно быть событие с [BLOCKED]"
    assert all(e["exit_code"] == 126 for e in events)
    assert command in events[0]["content"]


def test_execute_read_in_investigating(guard, journal):
    executor = FakeExecutor()
    result = guard.execute(
        "cat /etc/hostname", "investigating", 7, "ops", executor, journal, timeout=30
    )
    assert result.exit_code == 0
    assert result.stdout == "fake-ok"
    assert executor.commands == ["cat /etc/hostname"]
    events = [e for e in journal.read_all() if e["type"] == "command"]
    assert len(events) == 1
    assert events[0]["content"] == "cat /etc/hostname"
    assert events[0]["exit_code"] == 0


def test_execute_mutate_blocked_in_investigating(guard, journal):
    executor = FakeExecutor()
    result = guard.execute(
        "touch /tmp/x", "investigating", 7, "ops", executor, journal, timeout=30
    )
    _assert_blocked(guard, journal, result, "touch /tmp/x")
    assert executor.commands == []


def test_execute_mutate_in_executing_with_approval_runs_backup_once(guard, journal):
    executor = FakeExecutor()
    backup = FakeBackup(ok=True, info="дамп готов")
    g = Guard(backup=backup)
    result = g.execute(
        "touch /tmp/x", "executing", 7, "ops", executor, journal,
        approved=True, timeout=30,
    )
    assert result.exit_code == 0
    assert executor.commands == ["touch /tmp/x"]
    assert backup.ensure_calls == 1
    assert backup.file_backups == ["/tmp/x"]


def test_execute_mutate_in_executing_without_approval_blocked(guard, journal):
    executor = FakeExecutor()
    result = guard.execute(
        "touch /tmp/x", "executing", 7, "ops", executor, journal,
        approved=False, timeout=30,
    )
    _assert_blocked(guard, journal, result, "touch /tmp/x")
    assert executor.commands == []


def test_execute_mutate_blocked_when_backup_failed(guard, journal):
    executor = FakeExecutor()
    backup = FakeBackup(ok=False, info="нет дампа")
    g = Guard(backup=backup)
    result = g.execute(
        "touch /tmp/x", "executing", 7, "ops", executor, journal,
        approved=True, timeout=30,
    )
    _assert_blocked(guard, journal, result, "touch /tmp/x")
    assert executor.commands == []
    assert backup.ensure_calls == 1


def test_execute_forbidden_blocked_even_with_approval(guard, journal):
    executor = FakeExecutor()
    backup = FakeBackup(ok=True)
    g = Guard(backup=backup)
    result = g.execute(
        "rm -rf /", "executing", 7, "ops", executor, journal,
        approved=True, timeout=30,
    )
    _assert_blocked(guard, journal, result, "rm -rf /")
    assert executor.commands == []
    assert backup.ensure_calls == 0


def test_execute_mutate_blocked_in_verify_and_watcher(guard, journal):
    for mode in ("verify", "watcher"):
        fresh_journal = Journal(
            journal.path + f".{mode}"
        )  # отдельный журнал на каждый mode
        executor = FakeExecutor()
        result = guard.execute(
            "touch /tmp/x", mode, 7, "ops", executor, fresh_journal, timeout=30
        )
        _assert_blocked(guard, fresh_journal, result, "touch /tmp/x")
        assert executor.commands == []


def test_execute_read_allowed_in_verify(guard, journal):
    executor = FakeExecutor()
    result = guard.execute(
        "cat /etc/hostname", "verify", 7, "ops", executor, journal, timeout=30
    )
    assert result.exit_code == 0
    assert executor.commands == ["cat /etc/hostname"]
    assert not _blocked_events(journal)
