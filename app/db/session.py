from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import settings


class Base(DeclarativeBase):
    pass


if not settings.database_url.startswith("postgresql"):
    raise RuntimeError(
        "PostgreSQL is required. Set DATABASE_URL to "
        "postgresql+psycopg://user:password@host:5432/database"
    )

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
    pool_timeout=30,
    pool_recycle=1800,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
