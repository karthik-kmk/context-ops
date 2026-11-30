import sys
from collections.abc import Iterator

import pytest
from argon2 import PasswordHasher

from contextops import cli
from contextops.modules.identity.password_hashing import Argon2idPasswordHasher
from contextops.modules.identity.password_policy import generate_temporary_password


def test_argon2id_salts_and_preserves_password() -> None:
    hasher = Argon2idPasswordHasher()
    password = "  café password phrase  "
    first, second = hasher.hash(password), hasher.hash(password)
    assert first.startswith("$argon2id$")
    assert first != second
    assert hasher.verify(password, first)
    assert not hasher.verify(password.strip(), first)
    assert not hasher.verify(password, "$argon2id$malformed")
    assert not hasher.needs_rehash(first)
    assert not hasher.needs_rehash("malformed")
    legacy = PasswordHasher(time_cost=1, memory_cost=1024).hash(password)
    assert hasher.verify(password, legacy)
    assert hasher.needs_rehash(legacy)


@pytest.mark.parametrize("length", [14, 15, 128, 129])
def test_password_length(length: int) -> None:
    password = "é" * length
    hasher = Argon2idPasswordHasher()
    if 15 <= length <= 128:
        assert hasher.verify(password, hasher.hash(password))
    else:
        with pytest.raises(ValueError, match="15–128"):
            hasher.hash(password)


def test_temporary_passwords_fit_policy() -> None:
    passwords = {generate_temporary_password() for _ in range(8)}
    assert len(passwords) == 8
    assert all(15 <= len(password) <= 128 for password in passwords)


@pytest.mark.parametrize(
    ("passwords", "message"),
    [
        (("too short",), "15–128"),
        (("valid initial password", "different initial password"), "do not match"),
    ],
)
def test_cli_rejects_invalid_password_before_database_access(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    passwords: tuple[str, ...],
    message: str,
) -> None:
    fields: Iterator[str] = iter(
        ("Company", "company", "Admin@example.invalid", "Admin")
    )
    secrets = iter(passwords)
    monkeypatch.setattr(sys, "argv", ["contextops", "bootstrap-admin"])
    monkeypatch.setattr("builtins.input", lambda _: next(fields))
    monkeypatch.setattr(cli, "_hidden", lambda _: next(secrets))
    monkeypatch.setattr(
        cli, "_connect", lambda _: pytest.fail("Unexpected database access")
    )
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert message in captured.err
    assert all(password not in captured.out + captured.err for password in passwords)
