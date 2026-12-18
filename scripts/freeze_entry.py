"""PyInstaller freeze entry point for the ResearchOS backend sidecar.

``researchos.main`` uses relative imports, which fail when it is executed as
a top-level frozen script (PYI-ERROR: attempted relative import with no known
parent package). This tiny module imports the application as a package and
delegates to ``researchos.main:main``; PyInstaller freezes this file instead
of ``main.py`` directly (Task 07.5-E0.1 finding).

Since Task 07.5-E2.3 the sidecar also serves as the desktop migration runner:
``researchos-backend.exe --migrate`` applies ``alembic upgrade head`` against
the ``DATABASE_URL`` environment variable and exits. The desktop supervisor
runs this mode before starting the server (docs/embedded_postgresql_design.md
§8.1). Alembic scripts (``alembic.ini`` + the ``alembic`` directory) are
bundled into ``_internal`` by scripts/build_backend_sidecar.ps1.
"""

import os
import sys


def _run_migrations() -> int:
    """Apply Alembic migrations to the configured DATABASE_URL.

    The Alembic project files are bundled next to the frozen interpreter
    (``sys._MEIPASS`` in onedir mode), so both ``alembic.ini`` and the
    script location are resolved absolutely instead of relative to the CWD.
    """
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    base = Path(getattr(sys, "_MEIPASS", Path.cwd()))
    config = Config(str(base / "alembic.ini"))
    config.set_main_option("script_location", str(base / "alembic"))
    command.upgrade(config, "head")
    return 0


def _report_migration_result(code: int, message: str) -> None:
    """Write the migration outcome to ROS_MIGRATE_LOG when configured.

    The frozen sidecar runs without a console (``--noconsole``), so stdout is
    not a reliable channel; the supervisor reads this file for diagnostics.
    """
    log_path = os.environ.get("ROS_MIGRATE_LOG")
    if log_path:
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(message + "\n")
    else:
        print(message)


if __name__ == "__main__":
    if "--migrate" in sys.argv:
        try:
            exit_code = _run_migrations()
            _report_migration_result(exit_code, "migrations: success (upgrade head)")
        except Exception as exc:  # noqa: BLE001 - process boundary: report, never crash silently
            _report_migration_result(1, f"migrations: failed: {exc!r}")
            exit_code = 1
        sys.exit(exit_code)

    from researchos.main import main

    main()
