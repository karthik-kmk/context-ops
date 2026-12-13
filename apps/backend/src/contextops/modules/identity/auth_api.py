from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.responses import JSONResponse
from structlog.contextvars import get_contextvars

from .auth import AuthContext, Authentication, AuthError, AuthProfile
from .auth_security import CsrfTokens
from .domain import SESSION_LIFETIME, Role, Status, User

SESSION_COOKIE = "contextops_session"
CSRF_COOKIE = "contextops_csrf"
COOKIE_PATH = "/api/v1"


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Annotated[str, Field(min_length=1, max_length=254, pattern=r"^[^\x00]+$")]
    password: Annotated[SecretStr, Field(max_length=128)]


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: Annotated[SecretStr, Field(min_length=15, max_length=128)]
    new_password: Annotated[SecretStr, Field(min_length=15, max_length=128)]


class UserResponse(BaseModel):
    id: UUID
    tenant_id: UUID
    email: str
    full_name: str
    role: Role
    status: Status
    must_change_password: bool
    created_at: datetime
    last_login_at: datetime | None

    @classmethod
    def from_user(cls, user: User) -> "UserResponse":
        return cls(
            id=user.id,
            tenant_id=user.tenant_id,
            email=user.email,
            full_name=user.full_name,
            role=user.role,
            status=user.status,
            must_change_password=user.must_change_password,
            created_at=user.created_at,
            last_login_at=user.last_login_at,
        )


class TenantResponse(BaseModel):
    id: UUID
    name: str
    slug: str


class AuthResponse(BaseModel):
    user: UserResponse
    tenant: TenantResponse
    session_expires_at: datetime

    @classmethod
    def from_profile(cls, profile: AuthProfile) -> "AuthResponse":
        user, tenant = profile.user, profile.tenant
        return cls(
            user=UserResponse.from_user(user),
            tenant=TenantResponse(id=tenant.id, name=tenant.name, slug=tenant.slug),
            session_expires_at=profile.session_expires_at,
        )


class CsrfResponse(BaseModel):
    csrf_token: str


class Problem(BaseModel):
    type: str
    title: str
    status: int
    detail: str
    code: str
    request_id: str


def request_id() -> str:
    return str(get_contextvars().get("request_id", ""))


def correlation_id() -> UUID:
    return uuid5(NAMESPACE_URL, f"contextops:request:{request_id()}")


def problem(error: AuthError) -> JSONResponse:
    from http import HTTPStatus

    headers = {"Cache-Control": "no-store"}
    if error.status == 429:
        headers["Retry-After"] = "60"
    return JSONResponse(
        Problem(
            type=f"urn:contextops:problem:{error.code}",
            title=HTTPStatus(error.status).phrase,
            status=error.status,
            detail=error.detail,
            code=error.code,
            request_id=request_id(),
        ).model_dump(),
        status_code=error.status,
        media_type="application/problem+json",
        headers=headers,
    )


class AuthRoute(APIRoute):
    def get_route_handler(
        self,
    ) -> Callable[[Request], Coroutine[object, object, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await handler(request)
            except AuthError as error:
                response = problem(error)
            except RequestValidationError:
                response = problem(
                    AuthError(422, "VALIDATION_ERROR", "Invalid request.")
                )
            except Exception:
                response = problem(AuthError(500, "INTERNAL_ERROR", "Request failed."))
            response.headers["Cache-Control"] = (
                "no-cache, no-transform"
                if response.media_type == "text/event-stream"
                else "no-store"
            )
            return response

        return handle


@dataclass(frozen=True, slots=True)
class AuthHttp:
    auth: Authentication
    csrf: CsrfTokens
    origins: frozenset[str]
    secure: bool

    def require_csrf(self, request: Request, token: str | None) -> None:
        origins = request.headers.getlist("origin")
        if len(origins) != 1 or origins[0] not in self.origins:
            raise AuthError(403, "ORIGIN_DENIED", "Request origin is not allowed.")
        submitted = request.headers.getlist("x-csrf-token")
        if len(submitted) != 1 or not self.csrf.valid(
            token,
            request.cookies.get(CSRF_COOKIE),
            request.cookies.get(SESSION_COOKIE),
        ):
            raise AuthError(403, "INVALID_CSRF", "A valid CSRF token is required.")

    def set_cookie(
        self, response: Response, name: str, value: str, max_age: int
    ) -> None:
        response.set_cookie(
            name,
            value,
            max_age=max_age,
            path=COOKIE_PATH,
            secure=self.secure,
            httponly=True,
            samesite="lax",
        )

    def clear_cookie(self, response: Response, name: str) -> None:
        self.set_cookie(response, name, "", 0)


def auth_http(request: Request) -> AuthHttp:
    http: AuthHttp | None = request.state.auth_http
    if http is None:
        raise AuthError(
            503, "AUTH_UNAVAILABLE", "Authentication is temporarily unavailable."
        )
    return http


async def auth_profile(
    request: Request, http: Annotated[AuthHttp, Depends(auth_http)]
) -> AuthProfile:
    return await http.auth.profile(request.cookies.get(SESSION_COOKIE))


async def require_auth(
    profile: Annotated[AuthProfile, Depends(auth_profile)],
) -> AuthContext:
    """Dependency for application routes that require a fully enabled session."""
    profile.context.require_password_changed()
    return profile.context


router = APIRouter(prefix="/api/v1/auth", tags=["identity"], route_class=AuthRoute)
Http = Annotated[AuthHttp, Depends(auth_http)]


@router.get("/csrf")
async def csrf(request: Request, response: Response, http: Http) -> CsrfResponse:
    session_token = request.cookies.get(SESSION_COOKIE)
    if session_token is not None:
        try:
            await http.auth.profile(session_token)
        except AuthError as error:
            if error.status != 401:
                raise
            session_token = None
            http.clear_cookie(response, SESSION_COOKIE)
    token = request.cookies.get(CSRF_COOKIE)
    if token is None or not http.csrf.valid(token, token, session_token):
        token = http.csrf.issue(session_token)
        http.set_cookie(response, CSRF_COOKIE, token, 3600)
    return CsrfResponse(csrf_token=token)


def require_csrf_header(
    request: Request,
    auth: Http,
    csrf_token: Annotated[
        str | None,
        Header(
            alias="X-CSRF-Token", description="Token returned by GET /api/v1/auth/csrf"
        ),
    ] = None,
) -> None:
    auth.require_csrf(request, csrf_token)


@router.post("/login", dependencies=[Depends(require_csrf_header)])
async def login(
    request: Request, response: Response, body: LoginRequest, http: Http
) -> AuthResponse:
    result = await http.auth.login(
        body.email,
        body.password.get_secret_value(),
        request.client.host if request.client is not None else "unknown",
        correlation_id(),
    )
    http.set_cookie(
        response, SESSION_COOKIE, result.token, int(SESSION_LIFETIME.total_seconds())
    )
    http.clear_cookie(response, CSRF_COOKIE)
    return AuthResponse.from_profile(result.profile)


@router.get("/me")
async def me(profile: Annotated[AuthProfile, Depends(auth_profile)]) -> AuthResponse:
    return AuthResponse.from_profile(profile)


@router.post("/logout", status_code=204, dependencies=[Depends(require_csrf_header)])
async def logout(request: Request, response: Response, http: Http) -> None:
    await http.auth.logout(request.cookies.get(SESSION_COOKIE), correlation_id())
    http.clear_cookie(response, SESSION_COOKIE)
    http.clear_cookie(response, CSRF_COOKIE)


@router.post(
    "/change-password", status_code=204, dependencies=[Depends(require_csrf_header)]
)
async def change_password(
    request: Request, response: Response, body: ChangePasswordRequest, http: Http
) -> None:
    await http.auth.change_password(
        request.cookies.get(SESSION_COOKIE),
        body.current_password.get_secret_value(),
        body.new_password.get_secret_value(),
        correlation_id(),
    )
    http.clear_cookie(response, SESSION_COOKIE)
    http.clear_cookie(response, CSRF_COOKIE)
