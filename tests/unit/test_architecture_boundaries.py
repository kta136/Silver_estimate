"""Which parts of the app may use which libraries and layers."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _imports(path: Path) -> Iterator[str]:
    """Yield the full name of everything the module imports, at any depth."""
    package = path.relative_to(ROOT).parent.parts
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else ()
            module = ".".join([*base, *filter(None, [node.module])])
            yield from (f"{module}.{alias.name}" for alias in node.names)


def _users_of(library: str, package: str = "") -> set[str]:
    """Return the modules below ``package`` that import ``library`` in any form."""
    return {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "silverestimate" / package).rglob("*.py")
        if any(f"{name}.".startswith(f"{library}.") for name in _imports(path))
    }


def test_the_database_is_only_opened_through_the_encrypted_driver() -> None:
    assert _users_of("sqlite3") == set()
    assert _users_of("apsw") == {"silverestimate/persistence/apsw_dbapi.py"}


def test_password_and_key_derivation_stay_in_the_security_package() -> None:
    assert _users_of("argon2") == {
        "silverestimate/security/encryption.py",
        "silverestimate/security/password_service.py",
    }


@pytest.mark.parametrize("package", ["domain", "persistence", "security", "services"])
def test_the_inner_layers_never_open_a_window(package: str) -> None:
    """Messages and dialogs belong to the controllers and screens that call them."""
    assert (ROOT / "silverestimate" / package).is_dir()
    for outer in (
        "silverestimate.ui",
        "silverestimate.controllers",
        "PySide6.QtWidgets",
    ):
        assert _users_of(outer, package) == set()


def test_screens_reach_the_layer_check_through_every_kind_of_import() -> None:
    """The check above would prove nothing if it could not see these imports."""
    assert "silverestimate/controllers/main_commands.py" in _users_of(
        "silverestimate.ui"
    )
    assert "silverestimate/ui/estimate_entry.py" in _users_of("silverestimate.ui")
