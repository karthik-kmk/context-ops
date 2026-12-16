import asyncio
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from pydantic import SecretStr

from contextops.modules.integrations.grants import GrantIssuer
from contextops.modules.integrations.tokens import Access
from contextops.shared.database import AuthorizationContext


def test_issue_checks_connection_and_execution() -> None:
    uow = MagicMock()
    db = AsyncMock()
    uow.authenticated.return_value.__aenter__.return_value = db
    owner = AuthorizationContext(uuid4(), uuid4())
    access = Access(uuid4(), 1, SecretStr("fixture"), 1)
    key = generate_private_key(65537, 2048)
    issuer = GrantIssuer(uow, key)
    execution = uuid4()

    def issue() -> SecretStr:
        return asyncio.run(
            issuer.issue(
                owner, access, "get_email", {"message_id": "example"}, execution
            )
        )

    db.scalar.side_effect = [None, 1, None, 1, 1]
    with pytest.raises(PermissionError):
        issue()
    with pytest.raises(PermissionError):
        issue()
    signed = issue()
    uow.authenticated.assert_called_with(owner)
    claims = jwt.decode(
        signed.get_secret_value(),
        key.public_key(),
        algorithms=["RS256"],
        audience="contextops-gmail-mcp",
        issuer="contextops-backend",
    )
    assert claims["exp"] - claims["iat"] == 60
    assert claims["execution_id"] == str(execution)
    assert claims["sub"] == str(owner.user_id)
    assert "fixture" not in str(claims)
