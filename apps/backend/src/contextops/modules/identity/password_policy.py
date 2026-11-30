from secrets import token_urlsafe


def validate_password(password: str) -> None:
    if not 15 <= len(password) <= 128:
        raise ValueError("Password must contain 15–128 characters.")


def generate_temporary_password() -> str:
    return token_urlsafe(32)
