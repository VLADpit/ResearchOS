import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from researchos.core.config import get_settings
from researchos.core.database import Base

# Import ORM models explicitly so Base.metadata is complete for autogenerate
# regardless of which application modules happen to be imported elsewhere.
from researchos.documents.models import (  # noqa: F401
    Document,
    ExtractionResult,
    StructuredExtraction,
)
from researchos.documents.translation.models import (  # noqa: F401
    TranslatedSegment,
    TranslationRun,
)
from researchos.documents.visuals.models import (  # noqa: F401
    VisualAsset,
    VisualExtractionRun,
)
from researchos.papers.models import Paper  # noqa: F401
from researchos.workspace.models import PaperLibraryState  # noqa: F401

# Alembic config object
config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

settings = get_settings()
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL and not an Engine,
    though an Engine is acceptable here as well.  By skipping the Engine
    creation we don't even need a DBAPI to be available.
    """
    url = settings.database_url
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine and associate a connection
    with the context.  Using NullPool avoids connection pool issues during
    migrations.
    """
    connectable = create_async_engine(
        settings.database_url,
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
