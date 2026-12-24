"""Генерация SSH-ключа для учебного сервера (сервис keygen, профиль lab).

Приватный ключ кладётся в volume agent_keys (агент его читает),
публичный authorized_keys — в volume lab_keys (монтируется в target).
Секретов в образе и репозитории нет: ключ существует только в named volumes.

Имя файла приватного ключа берётся из TARGET_SSH_KEY (по умолчанию
/keys/id_ed25519) — то есть ровно тот путь, по которому агент ищет ключ.
Тип ключа всегда ed25519 и от имени файла не зависит: paramiko определяет
тип по содержимому при загрузке (key_filename в ssh_exec.py).

Почему ключ генерируется через cryptography напрямую, а не через
paramiko: методы вида Ed25519Key.generate() удалены из paramiko начиная
с версии 4.0 — на свежих сборках образа они отсутствуют, из-за чего
старая версия keygen молча уходила в RSA-фолбэк и писала ключ в
id_rsa, а агент ждал /keys/id_ed25519 (бесконечный перезапуск).
cryptography — жёсткая зависимость paramiko, присутствует в образе всегда.
"""
import os
import sys


def _write(path: str, data: str, mode: int):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(data)
    os.chmod(path, mode)


def _generate_ed25519():
    """Возвращает (priv_pem: str, pub_line: str) в формате OpenSSH."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    priv_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.OpenSSH,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    pub_base = key.public_key().public_bytes(
        encoding=serialization.Encoding.OpenSSH,
        format=serialization.PublicFormat.OpenSSH,
    ).decode("ascii")
    return priv_pem, f"{pub_base} agent-lab"


def _key_path(keys_dir: str) -> str:
    """Путь приватного ключа = TARGET_SSH_KEY (тот же, что читает агент)."""
    raw = os.environ.get("TARGET_SSH_KEY", "").strip() or "id_ed25519"
    if not os.path.isabs(raw):
        # Относительное имя — относительно каталога ключей (для тестов/CLI).
        raw = os.path.join(keys_dir, raw)
    parent = os.path.dirname(raw) or keys_dir
    if parent != keys_dir and not parent.startswith(keys_dir):
        # TARGET_SSH_KEY указан вне /keys: для лабы это почти наверняка
        # ошибка конфигурации — ключ должен лежать в volume agent_keys.
        print(
            f"ПРЕДУПРЕЖДЕНИЕ: TARGET_SSH_KEY={raw} вне {keys_dir} — "
            "агент этот файл не увидит через volume agent_keys.",
            file=sys.stderr,
        )
    return raw


def generate(keys_dir: str = "/keys", lab_dir: str = "/lab_keys") -> None:
    for d in (keys_dir, lab_dir):
        if not os.access(d, os.W_OK):
            print(
                f"ОШИБКА: каталог {d} недоступен для записи (uid {os.getuid()}).\n"
                "Обычно это volume, созданный старой версией образа с владельцем root.\n"
                "Исправление: docker compose down && docker volume rm <имя_volume>"
                " && docker compose --profile lab up --build",
                file=sys.stderr,
            )
            raise SystemExit(1)

    priv = _key_path(keys_dir)
    pub = priv + ".pub"

    if os.path.exists(priv) and os.path.exists(pub):
        # Ключ уже есть (перезапуск keygen): переиспользуем его,
        # authorized_keys восстановим на случай пересоздания target.
        with open(pub, "r", encoding="utf-8") as f:
            pub_line = f.read().strip()
    else:
        priv_pem, pub_line = _generate_ed25519()
        _write(priv, priv_pem, 0o600)
        _write(pub, pub_line + "\n", 0o644)

    _write(os.path.join(lab_dir, "authorized_keys"), pub_line + "\n", 0o644)
    print(f"SSH-ключ готов: {priv}")
