"""Однократная локальная подготовка секретов и сертификата."""

import getpass
import hashlib
from pathlib import Path
import secrets
import subprocess

root = Path(__file__).resolve().parents[1]
private = root / ".local"
private.mkdir(exist_ok=True, mode=0o700)
env = root / ".env"
if env.exists():
    raise SystemExit(".env уже существует. Текущие ключи сохранены.")
password = getpass.getpass("Придумайте пароль организатора: ")
if not password:
    raise SystemExit("Нужен непустой пароль")
salt = secrets.token_bytes(16)
digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 300000)
subprocess.run(
    [
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-days",
        "365",
        "-subj",
        "/CN=localhost",
        "-addext",
        "subjectAltName=DNS:localhost,DNS:web,DNS:provider,IP:127.0.0.1",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
        "-keyout",
        str(private / "key.pem"),
        "-out",
        str(private / "cert.pem"),
    ],
    check=True,
)
values = {
    k: secrets.token_hex(32)
    for k in ("POSTGRES_PASSWORD", "APP_PASSWORD", "SIGNING_KEY", "PROVIDER_KEY")
}
values["ADMIN_HASH"] = salt.hex() + ":" + digest.hex()
env.touch(mode=0o600, exist_ok=False)
env.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
