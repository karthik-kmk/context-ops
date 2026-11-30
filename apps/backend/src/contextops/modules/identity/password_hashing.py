from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from argon2.profiles import RFC_9106_LOW_MEMORY

from .password_policy import validate_password


class Argon2idPasswordHasher:
    def __init__(self) -> None:
        self._hasher = PasswordHasher.from_parameters(RFC_9106_LOW_MEMORY)

    def hash(self, password: str) -> str:
        validate_password(password)
        return self._hasher.hash(password)

    def verify(self, password: str, encoded_hash: str) -> bool:
        if not encoded_hash.startswith("$argon2id$"):
            return False
        try:
            return self._hasher.verify(encoded_hash, password)
        except (InvalidHashError, VerificationError, UnicodeError):
            return False

    def needs_rehash(self, encoded_hash: str) -> bool:
        """Compare parameters after a successful verification."""
        try:
            return self._hasher.check_needs_rehash(encoded_hash)
        except (InvalidHashError, ValueError):
            return False
