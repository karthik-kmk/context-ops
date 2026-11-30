from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from .password_policy import validate_password
from .ports import PasswordHashing


@dataclass(frozen=True, slots=True)
class BootstrapDetails:
    tenant_name: str
    tenant_slug: str
    admin_email: str
    admin_name: str

    def __post_init__(self) -> None:
        for name, label, limit in (
            ("tenant_name", "Company name", 150),
            ("tenant_slug", "Company slug", 100),
            ("admin_email", "Administrator email", 254),
            ("admin_name", "Administrator name", 150),
        ):
            value: str = getattr(self, name).strip()
            if name == "admin_email":
                value = value.lower()
            if not value or len(value) > limit or "\0" in value:
                raise ValueError(
                    f"{label} must contain 1–{limit} characters and no NUL."
                )
            object.__setattr__(self, name, value)

        local, separator, host = self.admin_email.partition("@")
        if (
            not (local and separator and host)
            or "@" in host
            or any(char.isspace() for char in self.admin_email)
        ):
            raise ValueError("Enter a valid administrator email address.")


@dataclass(frozen=True, slots=True)
class BootstrapResult:
    tenant_id: UUID
    user_id: UUID


class AdminBootstrapStore(Protocol):
    def initialize(
        self, details: BootstrapDetails, *, password_hash: str
    ) -> BootstrapResult | None: ...


def bootstrap_admin(
    details: BootstrapDetails,
    password: str,
    *,
    hasher: PasswordHashing,
    store: AdminBootstrapStore,
) -> BootstrapResult | None:
    validate_password(password)
    return store.initialize(details, password_hash=hasher.hash(password))
