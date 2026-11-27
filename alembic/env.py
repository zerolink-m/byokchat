import asyncio

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from byokchat.db.metadata import metadata
from byokchat.settings import Settings


def run_migrations(connection=None, url=None):
    options = {"target_metadata": metadata, "compare_type": True}
    if connection is None:
        options.update(url=url, literal_binds=True, dialect_opts={"paramstyle": "named"})
    else:
        options["connection"] = connection
    context.configure(**options)
    with context.begin_transaction():
        context.run_migrations()


async def online(url):
    engine = create_async_engine(url, poolclass=NullPool, hide_parameters=True)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_migrations)
    finally:
        await engine.dispose()


url = Settings().database_url
if context.is_offline_mode():
    run_migrations(url=url)
else:
    asyncio.run(online(url))
