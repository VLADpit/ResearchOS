"""Regression tests for Alembic revision metadata.

Guards two hard constraints of the migration chain:

- every revision ID must fit the default ``alembic_version.version_num``
  ``VARCHAR(32)`` column (a longer ID breaks ``alembic upgrade`` at stamp
  time with a StringDataRightTruncation error);
- the chain must be a single linear path: exactly one base revision and no
  orphan ``down_revision`` references.

Migration scripts are parsed with ``ast`` instead of imported: the
repository-root ``alembic/`` script directory shadows the installed
``alembic`` package when the project root is on ``sys.path`` (the same
reason the test fixture runs alembic in isolated mode).
"""

import ast
from pathlib import Path

VERSIONS_DIR = Path(__file__).resolve().parents[1] / "alembic" / "versions"

# alembic creates alembic_version.version_num as VARCHAR(32) by default.
_MAX_REVISION_LENGTH = 32


def _module_identifiers(path: Path) -> tuple[str, str | None]:
    """Extract the ``revision``/``down_revision`` literals from a script."""
    found: dict[str, str | None] = {}
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id in ("revision", "down_revision") and isinstance(
                node.value, ast.Constant
            ):
                found[node.target.id] = node.value.value
    revision = found.get("revision")
    assert isinstance(revision, str), f"{path.name}: missing revision literal"
    down = found.get("down_revision")
    assert down is None or isinstance(down, str), f"{path.name}: bad down_revision literal"
    return revision, down


def _load_revisions() -> dict[str, str | None]:
    """Load ``revision``/``down_revision`` from every migration script."""
    revisions: dict[str, str | None] = {}
    for path in sorted(VERSIONS_DIR.glob("*.py")):
        if path.name == "__init__.py":
            continue
        revision, down = _module_identifiers(path)
        revisions[revision] = down
    return revisions


def test_revision_ids_fit_version_num_column() -> None:
    revisions = _load_revisions()
    for revision in revisions:
        assert len(revision) <= _MAX_REVISION_LENGTH, (
            f"revision {revision!r} ({len(revision)} chars) exceeds the "
            f"VARCHAR({_MAX_REVISION_LENGTH}) alembic_version.version_num limit"
        )


def test_revision_ids_unique() -> None:
    scripts = [p for p in VERSIONS_DIR.glob("*.py") if p.name != "__init__.py"]
    assert len(_load_revisions()) == len(scripts)


def test_single_linear_chain() -> None:
    revisions = _load_revisions()
    bases = [revision for revision, down in revisions.items() if down is None]
    assert len(bases) == 1, f"expected exactly one base revision, got {bases}"
    for revision, down in revisions.items():
        if down is not None:
            assert down in revisions, f"revision {revision!r} references missing {down!r}"
