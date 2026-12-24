"""Тесты keygen (профиль lab): генерация ключа и диагностика при недоступном volume.

paramiko есть в образе агента; в чистом окружении тесты пропускаются (importorskip).

Критично (регрессия 2024-12): имя файла приватного ключа должно совпадать
с TARGET_SSH_KEY агента (по умолчанию id_ed25519). Старый keygen на свежих
версиях paramiko (>=4.0, где нет Ed25519Key.generate()) молча писал id_rsa,
и агент уходил в бесконечный перезапуск «Файл ключа SSH не найден».
"""
import os
import shutil
import stat
import subprocess

import pytest

pytest.importorskip("paramiko")

from app.keygen import generate  # noqa: E402


def test_keygen_writes_canonical_id_ed25519(tmp_path, monkeypatch):
    """Ключ появляется ровно там, где его ждёт агент (TARGET_SSH_KEY)."""
    monkeypatch.delenv("TARGET_SSH_KEY", raising=False)
    kd = tmp_path / "keys"
    ld = tmp_path / "lab_keys"
    kd.mkdir()
    ld.mkdir()

    generate(str(kd), str(ld))

    priv = kd / "id_ed25519"
    pub = kd / "id_ed25519.pub"
    assert priv.exists() and pub.exists()
    # приватный ключ — 600, публичный — 644
    assert stat.S_IMODE(priv.stat().st_mode) == 0o600
    assert stat.S_IMODE(pub.stat().st_mode) == 0o644
    # это действительно ed25519 в формате OpenSSH
    assert priv.read_text().startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
    assert pub.read_text().startswith("ssh-ed25519 ")
    # authorized_keys в lab_keys согласован с pub
    ak = ld / "authorized_keys"
    assert ak.exists()
    assert ak.read_text().strip() == pub.read_text().strip()
    assert stat.S_IMODE(ak.stat().st_mode) == 0o644
    # лишних файлов нет (никаких id_rsa)
    assert sorted(p.name for p in kd.iterdir()) == ["id_ed25519", "id_ed25519.pub"]


def test_keygen_paramiko_roundtrip(tmp_path, monkeypatch):
    """paramiko загружает сгенерированный ключ, pub соответствует приватному."""
    import paramiko

    monkeypatch.delenv("TARGET_SSH_KEY", raising=False)
    kd = tmp_path / "keys"
    ld = tmp_path / "lab_keys"
    kd.mkdir()
    ld.mkdir()

    generate(str(kd), str(ld))

    key = paramiko.Ed25519Key.from_private_key_file(str(kd / "id_ed25519"))
    pub_line = (kd / "id_ed25519.pub").read_text().split()
    assert pub_line[0] == key.get_name()
    assert pub_line[1] == key.get_base64()


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="нет утилиты ssh-keygen")
def test_keygen_openssh_crosscheck(tmp_path, monkeypatch):
    """OpenSSH извлекает из приватного ключа тот же pub, что записан в .pub."""
    monkeypatch.delenv("TARGET_SSH_KEY", raising=False)
    kd = tmp_path / "keys"
    ld = tmp_path / "lab_keys"
    kd.mkdir()
    ld.mkdir()

    generate(str(kd), str(ld))

    derived = subprocess.run(
        ["ssh-keygen", "-y", "-f", str(kd / "id_ed25519")],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    recorded = (kd / "id_ed25519.pub").read_text().strip()
    # recorded = "<type> <base64> agent-lab"; derived = "<type> <base64>"
    assert derived == " ".join(recorded.split()[:2])


def test_keygen_honors_absolute_target_ssh_key(tmp_path, monkeypatch):
    """Если TARGET_SSH_KEY задан абсолютным путём — ключ пишется именно туда."""
    kd = tmp_path / "keys"
    ld = tmp_path / "lab_keys"
    kd.mkdir()
    ld.mkdir()
    custom = tmp_path / "elsewhere" / "my_key"
    monkeypatch.setenv("TARGET_SSH_KEY", str(custom))

    generate(str(kd), str(ld))

    assert custom.exists()
    assert (custom.parent / "my_key.pub").exists()
    assert (ld / "authorized_keys").read_text().strip() == (
        (custom.parent / "my_key.pub").read_text().strip()
    )


def test_keygen_generates_and_is_idempotent(tmp_path, monkeypatch):
    """Повторный запуск не перевыпускает ключ (идемпотентность)."""
    monkeypatch.delenv("TARGET_SSH_KEY", raising=False)
    kd = tmp_path / "keys"
    ld = tmp_path / "lab_keys"
    kd.mkdir()
    ld.mkdir()

    generate(str(kd), str(ld))
    pub_before = (kd / "id_ed25519.pub").read_text()
    generate(str(kd), str(ld))
    assert (kd / "id_ed25519.pub").read_text() == pub_before
    assert len(list(kd.iterdir())) == 2


def test_keygen_regenerates_if_pub_missing(tmp_path, monkeypatch):
    """Если .pub потерян — ключ перевыпускается целиком (pub и authorized_keys согласованы)."""
    monkeypatch.delenv("TARGET_SSH_KEY", raising=False)
    kd = tmp_path / "keys"
    ld = tmp_path / "lab_keys"
    kd.mkdir()
    ld.mkdir()

    generate(str(kd), str(ld))
    (kd / "id_ed25519.pub").unlink()
    generate(str(kd), str(ld))

    pub = kd / "id_ed25519.pub"
    assert pub.exists()
    assert (ld / "authorized_keys").read_text().strip() == pub.read_text().strip()


def test_keygen_clear_error_on_unwritable_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("TARGET_SSH_KEY", raising=False)
    kd = tmp_path / "keys"
    ld = tmp_path / "lab_keys"
    kd.mkdir()
    ld.mkdir()
    # имитируем root-owned volume: доступ на запись запрещён
    os.chmod(kd, 0o555)
    os.chmod(ld, 0o555)
    with pytest.raises(SystemExit) as e:
        generate(str(kd), str(ld))
    assert e.value.code == 1
    # ключи не появились
    assert list(kd.iterdir()) == []
    os.chmod(kd, 0o755)
    os.chmod(ld, 0o755)
