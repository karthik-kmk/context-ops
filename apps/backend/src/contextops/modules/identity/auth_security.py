import hmac
import re
from hashlib import sha256
from secrets import token_urlsafe
from time import time
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from .auth import AuthError, session_digest

_CSRF = re.compile(r"([0-9]{1,12})\.([A-Za-z0-9_-]{43})\.([0-9a-f]{64})")
_CSRF_LIFETIME = 3600

# Increment both fixed-window counters and give newly created keys a TTL atomically.
_RATE_LIMIT = """
local allowed = 1
for _, key in ipairs(KEYS) do
    local count = redis.call('INCR', key)
    if count == 1 then redis.call('EXPIRE', key, 60) end
    if count > tonumber(ARGV[1]) then allowed = 0 end
end
return allowed
"""


class CsrfTokens:
    def __init__(self, key: bytes) -> None:
        self._key = key

    def issue(self, session_token: str | None) -> str:
        payload = f"{int(time())}.{token_urlsafe(32)}"
        return f"{payload}.{self._sign(payload, session_token)}"

    def valid(
        self, submitted: str | None, cookie: str | None, session_token: str | None
    ) -> bool:
        if (
            submitted is None
            or cookie is None
            or len(submitted) > 121
            or len(cookie) > 121
        ):
            return False
        fields = _CSRF.fullmatch(submitted)
        if fields is None or not hmac.compare_digest(
            submitted.encode(), cookie.encode()
        ):
            return False
        timestamp, nonce, signature = fields.groups()
        return 0 <= int(time()) - int(
            timestamp
        ) < _CSRF_LIFETIME and hmac.compare_digest(
            signature, self._sign(f"{timestamp}.{nonce}", session_token)
        )

    def _sign(self, payload: str, session_token: str | None) -> str:
        digest = session_digest(session_token)
        binding = digest.hex() if digest is not None else "preauth"
        return hmac.digest(
            self._key, f"csrf:{binding}:{payload}".encode(), "sha256"
        ).hex()


class ValkeyLoginLimiter:
    def __init__(self, client: Redis | None, key: bytes, tenant_slug: str) -> None:
        self._client = client
        self._key = key
        self._tenant_slug = tenant_slug

    async def check(self, email: str, ip: str) -> None:
        if self._client is None:
            raise AuthError(
                503, "LOGIN_UNAVAILABLE", "Login is temporarily unavailable."
            )
        keys = (
            self._counter("account", f"{self._tenant_slug}:{email}"),
            self._counter("ip", ip),
        )
        try:
            allowed = await self._client.eval(_RATE_LIMIT, len(keys), *keys, 5)
        except RedisError:
            raise AuthError(
                503, "LOGIN_UNAVAILABLE", "Login is temporarily unavailable."
            ) from None
        if allowed != 1:
            raise AuthError(
                429, "RATE_LIMITED", "Too many login attempts. Try again later."
            )

    def _counter(self, category: str, value: str) -> str:
        digest = hmac.new(self._key, f"login:{category}:{value}".encode(), sha256)
        return f"contextops:login:{category}:{digest.hexdigest()}"


class ValkeyUserLimiter:
    def __init__(
        self,
        client: Redis | None,
        key: bytes,
        *,
        namespace: str,
        limit: int,
        unavailable_code: str,
        unavailable_detail: str,
    ) -> None:
        self._client = client
        self._key = key
        self._namespace = namespace
        self._limit = limit
        self._unavailable_code = unavailable_code
        self._unavailable_detail = unavailable_detail

    async def check(self, tenant_id: UUID, user_id: UUID) -> None:
        if self._client is None:
            raise AuthError(503, self._unavailable_code, self._unavailable_detail)
        digest = hmac.digest(
            self._key, f"{self._namespace}:{tenant_id}:{user_id}".encode(), "sha256"
        ).hex()
        try:
            allowed = await self._client.eval(
                _RATE_LIMIT, 1, f"contextops:{self._namespace}:{digest}", self._limit
            )
        except RedisError:
            raise AuthError(
                503, self._unavailable_code, self._unavailable_detail
            ) from None
        if allowed != 1:
            raise AuthError(429, "RATE_LIMITED", "Too many requests. Try again later.")


class ValkeyEmployeeLimiter(ValkeyUserLimiter):
    def __init__(self, client: Redis | None, key: bytes) -> None:
        super().__init__(
            client,
            key,
            namespace="employee",
            limit=120,
            unavailable_code="EMPLOYEE_UNAVAILABLE",
            unavailable_detail="Employee management is temporarily unavailable.",
        )
