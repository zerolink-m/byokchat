from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.engine import make_url


def create_database(url: str) -> tuple[AsyncEngine, async_sessionmaker]:
    options = {"isolation_level": "READ COMMITTED"} if make_url(url).get_backend_name() == "mysql" else {}
    engine = create_async_engine(url, pool_pre_ping=True, pool_recycle=1800,
                                 hide_parameters=True, **options)
    return engine, async_sessionmaker(engine, expire_on_commit=False)
