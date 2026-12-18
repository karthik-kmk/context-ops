from dataclasses import dataclass
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from contextops.modules.identity.auth import (
    AuthContext,
    AuthError,
    session_digest,
    unauthenticated,
)
from contextops.modules.identity.auth_api import (
    SESSION_COOKIE,
    AuthRoute,
    correlation_id,
    require_auth,
    require_csrf_header,
)
from contextops.modules.identity.auth_security import ValkeyUserLimiter
from contextops.shared.database import UnitOfWork

from .contracts import Accepted, ActionResponse, Compose, Decision, Edit, Filters, Page
from .management import Actions


@dataclass(frozen=True)
class ActionHttp:
    uow: UnitOfWork
    key: bytes
    general: ValkeyUserLimiter
    approvals: ValkeyUserLimiter


async def actions(
    request: Request, actor: Annotated[AuthContext, Depends(require_auth)]
) -> Actions:
    http: ActionHttp = request.state.action_http
    digest = session_digest(request.cookies.get(SESSION_COOKIE))
    if digest is None:
        raise unauthenticated()
    await http.general.check(actor.tenant_id, actor.user_id)
    if request.url.path.endswith(("/approve", "/reject")):
        await http.approvals.check(actor.tenant_id, actor.user_id)
    if len(request.query_params.multi_items()) != len(request.query_params):
        raise AuthError(422, "VALIDATION_ERROR", "Duplicate query parameter.")
    gmail = request.state.gmail
    return Actions(
        http.uow,
        actor,
        digest,
        http.key,
        correlation_id(),
        gmail.mail if gmail else None,
    )


User = Annotated[Actions, Depends(actions)]
BASE = "/api/v1/actions"
router = APIRouter(prefix=BASE, tags=["actions"], route_class=AuthRoute)
mutation = [Depends(require_csrf_header)]


@router.post("", status_code=201, dependencies=mutation)
async def compose(
    body: Compose,
    user: User,
    response: Response,
    request: Request,
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> ActionResponse:
    if not key.strip() or len(request.headers.getlist("idempotency-key")) != 1:
        raise AuthError(422, "VALIDATION_ERROR", "Invalid idempotency key.")
    result = await user.create(body, uuid5(NAMESPACE_URL, "contextops:actions:" + key))
    response.headers["Location"] = f"{BASE}/{result.id}"
    return result


@router.get("")
async def listing(user: User, filters: Annotated[Filters, Query()]) -> Page:
    return await user.listing(filters)


@router.get("/{id}")
async def detail(id: UUID, user: User) -> ActionResponse:
    return await user.detail(id)


@router.patch("/{id}", dependencies=mutation)
async def edit(id: UUID, user: User, body: Edit) -> ActionResponse:
    return await user.edit(id, body)


@router.post("/{id}/approve", status_code=202, dependencies=mutation)
async def approve(id: UUID, user: User, body: Decision, response: Response) -> Accepted:
    action = await user.decide(id, body, "APPROVED")
    approval = action.approval
    assert approval is not None
    response.headers["Location"] = f"{BASE}/{id}"
    return Accepted(
        action_id=id,
        approval_id=approval.id,
        status=action.status,
        approved_version_id=approval.version_id,
        approved_at=approval.decided_at,
    )


@router.post("/{id}/reject", dependencies=mutation)
async def reject(id: UUID, user: User, body: Decision) -> ActionResponse:
    return await user.decide(id, body, "REJECTED")


@router.post("/{id}/cancel", dependencies=mutation)
async def cancel(id: UUID, user: User, request: Request) -> ActionResponse:
    if await request.body():
        raise AuthError(422, "VALIDATION_ERROR", "Unexpected request body.")
    return await user.cancel(id)


@router.post("/{id}/reconcile", status_code=202, dependencies=mutation)
async def reconcile(
    id: UUID, user: User, request: Request, response: Response
) -> ActionResponse:
    if await request.body():
        raise AuthError(422, "VALIDATION_ERROR", "Unexpected request body.")
    response.headers["Location"] = f"{BASE}/{id}"
    return await user.reconcile(id)
