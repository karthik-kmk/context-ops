import asyncio
from base64 import b64encode
from secrets import token_bytes
from uuid import uuid4

import httpx
import pytest
from cryptography.exceptions import InvalidTag

from contextops.modules.integrations.crypto import Cipher, binding
from contextops.modules.integrations.google import SCOPES, Google
from contextops.shared.config import Settings
from contextops.shared.database import AuthorizationContext


def test_binding_and_configuration() -> None:
    owner = AuthorizationContext(uuid4(), uuid4())
    row = uuid4()
    cipher = Cipher(b64encode(token_bytes(32)).decode())
    aad = binding(owner, row, "access")
    data, nonce = cipher.seal("synthetic", aad)
    assert cipher.open(data, nonce, aad) == "synthetic"
    assert nonce != cipher.seal("synthetic", aad)[1]
    for context in (
        binding(owner, row, "refresh"),
        binding(owner, uuid4(), "access"),
        binding(AuthorizationContext(uuid4(), owner.user_id), row, "access"),
    ):
        with pytest.raises(InvalidTag):
            cipher.open(data, nonce, context)
    with pytest.raises(InvalidTag):
        cipher.open(bytes([data[0] ^ 1]) + data[1:], nonce, aad)
    with pytest.raises(ValueError):
        Settings(gmail_client_id="synthetic", gmail_master_key=None)
    with pytest.raises(ValueError):
        Cipher("AAAA")


@pytest.mark.parametrize(
    "case", ["redirect", "denied", "scope", "refresh", "access", "profile", "timeout"]
)
def test_reject(case: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if case == "timeout":
            raise httpx.ReadTimeout("private")
        if case == "redirect":
            return httpx.Response(
                302, headers={"Location": "https://example.invalid/private"}
            )
        if case == "denied":
            return httpx.Response(400, text="private")
        if request.method == "GET":
            return httpx.Response(200, json={})
        payload = dict(
            access_token="synthetic",
            refresh_token="synthetic",
            scope=" ".join(SCOPES),
            token_type="Bearer",
            expires_in=3600,
        )
        if case in ("refresh", "access"):
            del payload[case + "_token"]
        if case == "scope":
            payload["scope"] = SCOPES[0]
        return httpx.Response(200, json=payload)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(ValueError, match="^Google authorization failed$"):
                await Google("test", "private", "test", client).exchange(
                    "private", "private"
                )

    asyncio.run(run())
