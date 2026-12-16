from base64 import b64decode
from secrets import token_bytes
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from contextops.shared.database import AuthorizationContext


class Cipher:
    def __init__(self, key: str):
        raw = b64decode(key, validate=True)
        if len(raw) != 32:
            raise ValueError("Expected a 256-bit Gmail key")
        self._aes = AESGCM(raw)

    def seal(self, value: str, aad: bytes) -> tuple[bytes, bytes]:
        nonce = token_bytes(12)
        return self._aes.encrypt(nonce, value.encode(), aad), nonce

    def open(self, data: bytes, nonce: bytes, aad: bytes) -> str:
        return self._aes.decrypt(nonce, data, aad).decode()


def binding(owner: AuthorizationContext, resource: UUID, purpose: str) -> bytes:
    return (
        b"gmail:v1:"
        + owner.tenant_id.bytes
        + owner.user_id.bytes
        + resource.bytes
        + purpose.encode()
    )
