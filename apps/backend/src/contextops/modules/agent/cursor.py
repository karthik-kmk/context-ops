import base64
import hmac
import json
from uuid import UUID


class Cursor:
    def __init__(
        self, key: bytes, tenant_id: UUID, user_id: UUID, *filters: str | None
    ):
        if not key:
            raise ValueError("Missing signing key")
        self.key = key
        self.scope = json.dumps(
            ["agent-v1", str(tenant_id), str(user_id), *filters]
        ).encode()

    def encode(self, position: str) -> str:
        data = position.encode()
        signature = hmac.digest(self.key, self.scope + data, "sha256")
        return base64.urlsafe_b64encode(signature + data).decode().rstrip("=")

    def decode(self, value: str) -> str:
        if not 1 <= len(value) <= 256:
            raise ValueError("Invalid cursor")
        raw = base64.b64decode(
            value + "=" * (-len(value) % 4), altchars=b"-_", validate=True
        )
        position = raw[32:].decode()
        if not hmac.compare_digest(self.encode(position), value):
            raise ValueError("Invalid cursor")
        return position
