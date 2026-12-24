"""Исполнители команд: SSH до целевого сервера (paramiko) и локальный (для тестов).

SSH-параметры берутся из переменных окружения по контракту:
  TARGET_SSH_HOST, TARGET_SSH_USER, TARGET_SSH_KEY.
Host key заранее неизвестен — AutoAddPolicy (задание явно разрешает такой режим
учебного контура; риск MITM описан в README «Известные ограничения»).
"""
import os
import threading
import time

from .exec_result import ExecResult

MAX_OUTPUT = 60000


class SSHExecutor:
    def __init__(self, host: str, user: str, key_path: str, cmd_timeout: int = 60,
                 port: int = 22):
        self.host = host
        self.user = user
        self.key_path = key_path
        self.cmd_timeout = cmd_timeout
        self.port = port
        self._client = None
        self._lock = threading.Lock()

    def _connect(self):
        import paramiko  # ленивый импорт: тестам ядра paramiko не нужен

        if not os.path.exists(self.key_path):
            raise FileNotFoundError(
                f"Ключ SSH не найден: {self.key_path} "
                "(см. TARGET_SSH_KEY в .env.example)"
            )
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        client.connect(
            self.host,
            port=self.port,
            username=self.user,
            key_filename=self.key_path,
            timeout=15,
            banner_timeout=15,
            auth_timeout=15,
            allow_agent=False,
            look_for_keys=False,
        )
        return client

    def _get_client(self):
        with self._lock:
            if self._client is not None:
                try:
                    transport = self._client.get_transport()
                    if transport is not None and transport.is_active():
                        return self._client
                except Exception:
                    pass
            try:
                if self._client is not None:
                    self._client.close()
            except Exception:
                pass
            self._client = self._connect()
            return self._client

    def run(self, command: str, timeout: int = None) -> ExecResult:
        timeout = timeout or self.cmd_timeout
        deadline = time.monotonic() + timeout
        try:
            client = self._get_client()
            transport = client.get_transport()
            channel = transport.open_session(timeout=15)
            channel.settimeout(10.0)
            channel.exec_command(command)
        except Exception as e:
            # Пересоединение один раз при обрыве.
            try:
                self._client = None
                client = self._get_client()
                transport = client.get_transport()
                channel = transport.open_session(timeout=15)
                channel.settimeout(10.0)
                channel.exec_command(command)
            except Exception as e2:
                return ExecResult(-1, "", f"SSH ошибка: {type(e).__name__}: {e2}")

        out_buf, err_buf = [], []

        def reader(chan, recv, buf):
            try:
                while True:
                    data = recv(4096)
                    if not data:
                        break
                    buf.append(data.decode("utf-8", "replace"))
                    if sum(len(b) for b in buf) > MAX_OUTPUT:
                        buf.append("\n...[обрезано]...")
                        break
            except Exception:
                pass

        t_out = threading.Thread(target=reader, args=(channel, channel.recv, out_buf), daemon=True)
        t_err = threading.Thread(target=reader, args=(channel, channel.recv_stderr, err_buf), daemon=True)
        t_out.start()
        t_err.start()

        while True:
            if channel.exit_status_ready():
                break
            if time.monotonic() > deadline:
                channel.close()
                return ExecResult(
                    -1,
                    "".join(out_buf),
                    ("".join(err_buf) or "") + f"\n[timeout {timeout}s: команда остановлена]",
                )
            time.sleep(0.1)

        t_out.join(timeout=2)
        t_err.join(timeout=2)
        code = channel.recv_exit_status()
        channel.close()
        return ExecResult(code, "".join(out_buf), "".join(err_buf))


class LocalExecutor:
    """Для интеграционных тестов и отладки: команды идут локально, без SSH.
    Включается только явно (AGENT_LOCAL_EXEC=1); в бою всегда SSHExecutor."""

    def __init__(self, cmd_timeout: int = 60):
        self.cmd_timeout = cmd_timeout

    def run(self, command: str, timeout: int = None) -> ExecResult:
        import subprocess

        try:
            p = subprocess.run(
                command, shell=True, capture_output=True, text=True,
                timeout=timeout or self.cmd_timeout,
            )
            out = (p.stdout or "")[:MAX_OUTPUT]
            err = (p.stderr or "")[:MAX_OUTPUT]
            return ExecResult(p.returncode, out, err)
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            err = (e.stderr or b"").decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
            return ExecResult(-1, out, err + f"\n[timeout {timeout or self.cmd_timeout}s]")
