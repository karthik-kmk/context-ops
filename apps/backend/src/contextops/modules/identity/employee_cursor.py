import base64
import binascii
import hmac
import json
from datetime import datetime
from uuid import UUID

from .auth import AuthContext, AuthError
from .employees import EmployeeFilters, EmployeePosition


class EmployeeCursor:
    def __init__(self, key: bytes) -> None:
        self._key = key

    def encode(
        self, context: AuthContext, filters: EmployeeFilters, position: EmployeePosition
    ) -> str:
        payload = json.dumps(
            [position.created_at.isoformat(), str(position.user_id)]
        ).encode()
        signature = self._sign(context, filters, payload)
        return base64.urlsafe_b64encode(signature + payload).decode().rstrip("=")

    def decode(
        self, context: AuthContext, filters: EmployeeFilters, cursor: str
    ) -> EmployeePosition:
        try:
            if not 1 <= len(cursor) <= 256:
                raise ValueError
            data = base64.b64decode(
                cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
            )
            signature, payload = data[:32], data[32:]
            if not hmac.compare_digest(
                signature, self._sign(context, filters, payload)
            ):
                raise ValueError
            created, identifier = json.loads(payload)
            position = EmployeePosition(
                datetime.fromisoformat(created), UUID(identifier)
            )
            if position.created_at.tzinfo is None:
                raise ValueError
            return position
        except (ValueError, TypeError, binascii.Error, AttributeError) as error:
            raise AuthError(
                400, "INVALID_CURSOR", "The employee cursor is invalid."
            ) from error

    def _sign(
        self, context: AuthContext, filters: EmployeeFilters, payload: bytes
    ) -> bytes:
        scope = json.dumps(
            [
                "employee-cursor-v1",
                str(context.tenant_id),
                str(context.user_id),
                filters.q,
                filters.role,
                filters.status,
            ]
        ).encode()
        return hmac.digest(self._key, scope + b":" + payload, "sha256")
