import time

from sqlalchemy import BigInteger, Integer, MetaData, Table
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def unix_now() -> int:
    return int(time.time())


ID = BigInteger().with_variant(BIGINT(unsigned=True), "mysql").with_variant(Integer(), "sqlite")
UNIX_TIME = BigInteger().with_variant(BIGINT(unsigned=True), "mysql")


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    })

    @classmethod
    def __table_cls__(cls, *args, **kwargs):
        return Table(*args, mysql_engine="InnoDB", mysql_charset="utf8mb4", **kwargs)


class TimestampMixin:
    added_at: Mapped[int] = mapped_column(UNIX_TIME, nullable=False, default=unix_now)
    updated_at: Mapped[int] = mapped_column(
        UNIX_TIME, nullable=False, default=unix_now, onupdate=unix_now
    )
