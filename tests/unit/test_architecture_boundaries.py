"""Libraries that only one module may use, because safety depends on it."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _users_of(library: str) -> set[str]:
    """Return the app modules that import ``library`` in any form."""
    users = set()
    for path in (ROOT / "silverestimate").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            else:
                continue
            if any(name.split(".")[0] == library for name in names):
                users.add(path.relative_to(ROOT).as_posix())
    return users


def test_the_database_is_only_opened_through_the_encrypted_driver() -> None:
    assert _users_of("sqlite3") == set()
    assert _users_of("apsw") == {"silverestimate/persistence/apsw_dbapi.py"}


def test_password_and_key_derivation_stay_in_the_security_package() -> None:
    assert _users_of("argon2") == {
        "silverestimate/security/encryption.py",
        "silverestimate/security/password_service.py",
    }
