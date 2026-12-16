import asyncio
import json
import time
from hashlib import sha256
from unittest.mock import AsyncMock
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from grants import Verifier


def test_grants() -> None:
    key = generate_private_key(65537, 2048)
    ledger = AsyncMock()
    verifier = Verifier(
        key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
        ledger,
    )
    now = int(time.time())
    user = str(uuid4())
    args = {"message_id": "example"}
    claims = {
        "iss": "contextops-backend",
        "aud": "contextops-gmail-mcp",
        "sub": user,
        "user_id": user,
        "tenant_id": str(uuid4()),
        "connection_id": str(uuid4()),
        "connection_version": 1,
        "execution_id": None,
        "jti": str(uuid4()),
        "iat": now,
        "exp": now + 60,
        "operation": "get_email",
        "access_token_fingerprint": sha256(b"fixture").hexdigest(),
        "payload_hash": sha256(
            json.dumps(args, separators=(",", ":")).encode()
        ).hexdigest(),
    }
    signed = jwt.encode(claims, key, algorithm="RS256")

    def check(
        grant: str = signed,
        token: str = "fixture",
        operation: str = "get_email",
        message: str = "example",
    ) -> None:
        asyncio.run(
            verifier.authorize(grant, token, operation, {"message_id": message})
        )

    for changes in (
        {"aud": "other"},
        {"iat": now - 61, "exp": now - 1},
        {"exp": now + 61},
        {"sub": str(uuid4())},
        {"connection_version": True},
        {"action_id": str(uuid4())},
        {"jti": "bad"},
        {"iss": "other"},
    ):
        with pytest.raises(PermissionError):
            check(jwt.encode({**claims, **changes}, key, algorithm="RS256"))
    for bad in (
        "invalid",
        jwt.encode(claims, generate_private_key(65537, 2048), algorithm="RS256"),
        jwt.encode(claims, key, algorithm="RS512"),
    ):
        with pytest.raises(PermissionError):
            check(bad)
    with pytest.raises(PermissionError):
        check(operation="search_emails")
    with pytest.raises(PermissionError):
        check(token="other")
    with pytest.raises(PermissionError):
        check(message="other")
    ledger.consume.assert_not_awaited()
    check()
    ledger.consume.assert_awaited_once()
    ledger.consume.side_effect = TimeoutError
    with pytest.raises(PermissionError, match="unavailable"):
        check()
