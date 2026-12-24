"""E2E: keygen -> authorized_keys -> реальный SSHExecutor -> команда исполнена.

В процессе теста поднимается SSH-сервер (paramiko.ServerInterface), который
принимает ТОЛЬКО ключ из authorized_keys, созданного сервисом keygen.
Клиентская сторона — ровно тот код, которым агент работает в бою
(app.ssh_exec.SSHExecutor, key_filename = TARGET_SSH_KEY).

Это закрывает регрессию, из-за которой keygen на свежих версиях paramiko
писал ключ в id_rsa, а агент ждал /keys/id_ed25519 (бесконечный
перезапуск контейнера «Файл ключа SSH не найден»).
"""
import socket
import subprocess
import threading

import pytest

pytest.importorskip("paramiko")

import paramiko  # noqa: E402

from app.keygen import _generate_ed25519, _write, generate  # noqa: E402
from app.ssh_exec import SSHExecutor  # noqa: E402


class _LabSSHServer(paramiko.ServerInterface):
    """Мини-sshd: принимает только ключ из authorized_keys лабы."""

    def __init__(self, authorized_keys_path: str, log: list):
        with open(authorized_keys_path, "r", encoding="utf-8") as f:
            parts = f.read().split()
        self._pub_name, self._pub_base64 = parts[0], parts[1]
        self._log = log

    def get_allowed_auths(self, username):
        return "publickey"

    def check_auth_publickey(self, username, key):
        self._log.append(f"auth {username} {key.get_name()} {key.get_base64()[:16]}")
        if username == "ops" and key.get_name() == self._pub_name \
                and key.get_base64() == self._pub_base64:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        if kind == "session":
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_shell_request(self, channel):
        return False

    def check_channel_exec_request(self, channel, command):
        cmd = command.decode("utf-8", "replace") if isinstance(command, bytes) else command
        try:
            p = subprocess.run(
                cmd, shell=True, capture_output=True, text=True, timeout=5,
            )
            if p.stdout:
                channel.sendall(p.stdout)
            if p.stderr:
                channel.sendall_stderr(p.stderr)
            channel.send_exit_status(p.returncode)
        except Exception as e:  # noqa: BLE001
            channel.sendall_stderr(f"server error: {e}\n")
            channel.send_exit_status(127)
        channel.shutdown_write()
        return True


class _ServerThread(threading.Thread):
    """Принимает нужное число соединений на эфемерном порту 127.0.0.1."""

    def __init__(self, host_key: paramiko.PKey, iface: _LabSSHServer,
                 connections: int = 1):
        super().__init__(daemon=True)
        self._host_key = host_key
        self._iface = iface
        self._connections = connections
        self._stop = threading.Event()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(4)
        sock.settimeout(0.2)
        self.port = sock.getsockname()[1]
        self._sock = sock
        self.ready = threading.Event()
        self.exc = None

    def stop(self):
        self._stop.set()

    def run(self):
        self.ready.set()
        served = 0
        while served < self._connections and not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            served += 1
            try:
                transport = paramiko.Transport(conn)
                transport.add_server_key(self._host_key)
                transport.start_server(server=self._iface)
                # ждём завершения сессии (клиент сам закроет соединение)
                deadline = 30
                while transport.is_active() and deadline > 0:
                    deadline -= 0.1
                    threading.Event().wait(0.1)
                transport.close()
            except Exception as e:  # noqa: BLE001
                self.exc = e


@pytest.fixture()
def lab_ssh(tmp_path, monkeypatch):
    """Поднимает сервер; возвращает (port, authorized_keys_path, log, stop)."""
    monkeypatch.delenv("TARGET_SSH_KEY", raising=False)
    keys_dir = tmp_path / "keys"
    lab_dir = tmp_path / "lab_keys"
    keys_dir.mkdir()
    lab_dir.mkdir()
    generate(str(keys_dir), str(lab_dir))

    # отдельный ключ для сервера (host key)
    host_pem, _ = _generate_ed25519()
    host_path = tmp_path / "host_ed25519"
    _write(str(host_path), host_pem, 0o600)
    host_key = paramiko.Ed25519Key.from_private_key_file(str(host_path))

    log = []
    iface = _LabSSHServer(str(lab_dir / "authorized_keys"), log)
    server = _ServerThread(host_key, iface, connections=2)
    server.start()
    server.ready.wait(2)
    yield {"port": server.port, "authorized_keys": str(lab_dir / "authorized_keys"),
           "log": log, "server": server}
    server.stop()


def test_agent_executes_command_with_keygen_key(lab_ssh, tmp_path):
    """Ключ от keygen по каноническому пути — агент исполняет команду на сервере."""
    ex = SSHExecutor(
        host="127.0.0.1", user="ops",
        key_path=str(tmp_path / "keys" / "id_ed25519"),
        cmd_timeout=15, port=lab_ssh["port"],
    )
    res = ex.run("echo hello-e2e; echo to-stderr >&2")
    assert res.exit_code == 0, f"stderr: {res.stderr!r}"
    assert "hello-e2e" in res.stdout
    # stderr тоже доходит до агента (reader-баг был найден именно этим e2e)
    assert "to-stderr" in res.stderr
    # сервер видел ровно одну попытку auth, и она прошла нашим ключом
    assert any("auth ops ssh-ed25519" in line for line in lab_ssh["log"])
    lab_ssh["server"].stop()
    assert lab_ssh["server"].exc is None


def test_server_rejects_wrong_key(lab_ssh, tmp_path):
    """Чужой ключ не пускает: сервер проверяет authorized_keys, а не что попало."""
    other_pem, _ = _generate_ed25519()
    other_path = tmp_path / "other_ed25519"
    _write(str(other_path), other_pem, 0o600)

    ex = SSHExecutor(
        host="127.0.0.1", user="ops",
        key_path=str(other_path),
        cmd_timeout=15, port=lab_ssh["port"],
    )
    res = ex.run("echo should-not-run")
    assert res.exit_code == -1
    assert "Authentication" in res.stderr or "SSH ошибка" in res.stderr
    lab_ssh["server"].stop()
