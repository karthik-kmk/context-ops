from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from contextops.modules.identity.auth import AuthContext, AuthError
from contextops.modules.identity.domain import Role, Status, User
from contextops.modules.identity.employee_cursor import EmployeeCursor
from contextops.modules.identity.employees import (
    EmployeeChange,
    EmployeeChangeRequest,
    EmployeeCreate,
    EmployeeFilters,
    EmployeePosition,
    check_employee_change,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_cursor_integrity_and_scope() -> None:
    context = AuthContext(uuid4(), uuid4(), Role.ADMIN, uuid4(), False)
    filters = EmployeeFilters("sample", Role.EMPLOYEE, Status.ACTIVE)
    position = EmployeePosition(NOW, uuid4())
    codec = EmployeeCursor(b"test-cursor-secret" * 2)
    token = codec.encode(context, filters, position)
    assert codec.decode(context, filters, token) == position
    invalid = ("A" if token[0] != "A" else "B") + token[1:]
    for actor, scope, cursor in (
        (replace(context, tenant_id=uuid4()), filters, token),
        (replace(context, user_id=uuid4()), filters, token),
        (context, replace(filters, status=Status.INACTIVE), token),
        (context, filters, invalid),
        (context, filters, ""),
    ):
        with pytest.raises(AuthError) as error:
            codec.decode(actor, scope, cursor)
        assert error.value.code == "INVALID_CURSOR"


def test_employee_input_and_last_admin_policy() -> None:
    command = EmployeeCreate.from_input(
        " A@EXAMPLE.INVALID ", " Employee ", Role.EMPLOYEE
    )
    assert (command.email, command.full_name) == ("a@example.invalid", "Employee")
    with pytest.raises(AuthError):
        EmployeeCreate.from_input("malformed", "Employee", Role.EMPLOYEE)

    user = User(
        uuid4(),
        uuid4(),
        "admin@example.invalid",
        "Admin",
        Role.ADMIN,
        Status.ACTIVE,
        False,
        None,
        None,
        None,
        NOW,
        NOW,
        None,
    )
    demote = EmployeeChangeRequest(EmployeeChange.ROLE, Role.EMPLOYEE)
    with pytest.raises(AuthError) as last:
        check_employee_change(user.id, user, demote, 1)
    assert last.value.code == "LAST_ACTIVE_ADMIN"
    with pytest.raises(AuthError) as self_denied:
        check_employee_change(user.id, user, demote, 2)
    assert self_denied.value.code == "SELF_MANAGEMENT_FORBIDDEN"
    check_employee_change(uuid4(), user, demote, 2)
