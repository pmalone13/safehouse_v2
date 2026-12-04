"""gzip-then-Fernet-encrypt, the proven Ted Protocol construction --
compress before encrypt (encrypted bytes are high-entropy and gain
nothing from compressing after). Used by the email transport only;
MCP-over-Tailscale inherits Tailscale's own WireGuard encryption
instead (Paul's explicit call, 2026-12 -- revisit if a second layer is
ever wanted there, since email crosses the open internet and Tailscale
doesn't).
"""
import gzip

from cryptography.fernet import Fernet, InvalidToken


def encrypt_text(text: str, key: bytes) -> bytes:
    return Fernet(key).encrypt(gzip.compress(text.encode("utf-8")))


def encrypt_bytes(data: bytes, key: bytes) -> bytes:
    return Fernet(key).encrypt(gzip.compress(data))


def decrypt_text(blob: bytes, key: bytes) -> str:
    return decrypt_bytes(blob, key).decode("utf-8")


def decrypt_bytes(blob: bytes, key: bytes) -> bytes:
    try:
        return gzip.decompress(Fernet(key).decrypt(blob))
    except (InvalidToken, OSError) as exc:
        raise ValueError(f"failed to decrypt/decompress: {exc}") from exc
