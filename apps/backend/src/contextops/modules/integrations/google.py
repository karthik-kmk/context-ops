import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, Field, SecretStr

SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
)


class Tokens(BaseModel):
    access_token: SecretStr = Field(min_length=1)
    refresh_token: SecretStr = Field(min_length=1)
    expires_in: int = Field(strict=True, gt=0, le=86400)
    token_type: str
    scope: str


@dataclass(frozen=True, repr=False)
class Grant:
    email: str
    access: str
    refresh: str
    expires: datetime


@dataclass(frozen=True, repr=False)
class Google:
    client_id: str
    secret: str
    redirect: str
    http: httpx.AsyncClient

    def authorize(self, state: str, challenge: str) -> str:
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(
            dict(
                client_id=self.client_id,
                redirect_uri=self.redirect,
                response_type="code",
                scope=" ".join(SCOPES),
                access_type="offline",
                prompt="consent",
                state=state,
                code_challenge=challenge,
                code_challenge_method="S256",
            )
        )

    async def exchange(self, code: str, verifier: str) -> Grant:
        try:
            async with asyncio.timeout(15):
                issued = datetime.now(UTC)
                response = await self.http.post(
                    "https://oauth2.googleapis.com/token",
                    data=dict(
                        client_id=self.client_id,
                        client_secret=self.secret,
                        redirect_uri=self.redirect,
                        grant_type="authorization_code",
                        code=code,
                        code_verifier=verifier,
                    ),
                    timeout=7,
                    follow_redirects=False,
                )
                response.raise_for_status()
                tokens = Tokens.model_validate_json(response.content)
                access = tokens.access_token.get_secret_value()
                refresh = tokens.refresh_token.get_secret_value()
                if (
                    set(tokens.scope.split()) != set(SCOPES)
                    or tokens.token_type.lower() != "bearer"
                    or not access.strip()
                    or not refresh.strip()
                ):
                    raise ValueError
                profile = await self.http.get(
                    "https://gmail.googleapis.com/gmail/v1/users/me/profile",
                    headers={"Authorization": "Bearer " + access},
                    timeout=7,
                    follow_redirects=False,
                )
                profile.raise_for_status()
                email = profile.json()["emailAddress"]
                if (
                    not isinstance(email, str)
                    or len(email) > 254
                    or email.count("@") != 1
                    or not all(email.split("@"))
                    or any(c.isspace() for c in email)
                ):
                    raise ValueError
                return Grant(
                    email,
                    access,
                    refresh,
                    issued + timedelta(seconds=tokens.expires_in),
                )
        except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
            raise ValueError("Google authorization failed") from None
