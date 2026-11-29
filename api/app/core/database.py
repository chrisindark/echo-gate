import logging
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import TypeAlias

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import config

logger = logging.getLogger(__name__)

SQLALCHEMY_DATABASE_URL = config.DATABASE_URL
SQLALCHEMY_DATABASE_URL_READ = config.DATABASE_URL_READ

DB_POOL_SIZE = config.DB_POOL_SIZE
DB_MAX_OVERFLOW = config.DB_MAX_OVERFLOW
DB_POOL_TIMEOUT = config.DB_POOL_TIMEOUT
DB_POOL_RECYCLE = config.DB_POOL_RECYCLE
DB_POOL_PRE_PING = config.DB_POOL_PRE_PING


def _create_db_engine(url: str):
    if url.startswith("sqlite"):
        return create_engine(url, pool_pre_ping=DB_POOL_PRE_PING)
    connect_args = {}
    if not url.startswith("sqlite"):
        connect_args = {"connect_timeout": 5}
    return create_engine(
        url,
        pool_size=DB_POOL_SIZE,
        max_overflow=DB_MAX_OVERFLOW,
        pool_timeout=DB_POOL_TIMEOUT,
        pool_recycle=DB_POOL_RECYCLE,
        pool_pre_ping=DB_POOL_PRE_PING,
        connect_args=connect_args,
    )


engine = _create_db_engine(SQLALCHEMY_DATABASE_URL)

# Reuse the primary pool when no dedicated read replica is configured.
read_engine = (
    engine
    if SQLALCHEMY_DATABASE_URL_READ == SQLALCHEMY_DATABASE_URL
    else _create_db_engine(SQLALCHEMY_DATABASE_URL_READ)
)

SessionFactory: TypeAlias = sessionmaker[Session] | Callable[[], Session]

SessionLocal: sessionmaker[Session] = sessionmaker(
    autocommit=False, autoflush=False, bind=engine, expire_on_commit=False
)

SessionLocalRead: sessionmaker[Session] = sessionmaker(
    autocommit=False, autoflush=False, bind=read_engine, expire_on_commit=False
)


class Base(DeclarativeBase):
    pass


@event.listens_for(engine, "checkout")
def receive_checkout(dbapi_connection, connection_record, connection_proxy):
    """Fired when a pooled connection is checked out for a request or task."""
    logger.debug("Database connection checked out from pool.")


@event.listens_for(engine, "checkin")
def receive_checkin(dbapi_connection, connection_record):
    """Fired when a connection is returned to the pool for reuse."""
    logger.debug("Database connection returned to pool.")


@event.listens_for(engine, "invalidate")
def receive_invalidate(dbapi_connection, connection_record, exception):
    """Fired when a connection encounters a fatal error and is discarded."""
    logger.error("Database connection invalidated due to error: %s", exception)


@event.listens_for(engine, "close")
def receive_close(dbapi_connection, connection_record):
    """Fired when a connection is closed during pool cleanup, recycle, or shutdown."""
    logger.debug("Database connection closed by pool.")


def _attach_engine_events(target_engine) -> None:
    if not event.contains(target_engine, "checkout", receive_checkout):
        event.listen(target_engine, "checkout", receive_checkout)
    if not event.contains(target_engine, "checkin", receive_checkin):
        event.listen(target_engine, "checkin", receive_checkin)
    if not event.contains(target_engine, "invalidate", receive_invalidate):
        event.listen(target_engine, "invalidate", receive_invalidate)
    if not event.contains(target_engine, "close", receive_close):
        event.listen(target_engine, "close", receive_close)


def reload_db_engine() -> None:
    """Recreate engine and rebind SessionLocal after config changes (e.g. after loading env files)."""
    global \
        SQLALCHEMY_DATABASE_URL, \
        SQLALCHEMY_DATABASE_URL_READ, \
        engine, \
        read_engine, \
        SessionLocal, \
        SessionLocalRead
    SQLALCHEMY_DATABASE_URL = config.DATABASE_URL
    SQLALCHEMY_DATABASE_URL_READ = config.DATABASE_URL_READ

    try:
        engine.dispose()
    except Exception:
        pass
    if read_engine is not engine:
        try:
            read_engine.dispose()
        except Exception:
            pass

    engine = _create_db_engine(SQLALCHEMY_DATABASE_URL)
    read_engine = (
        engine
        if SQLALCHEMY_DATABASE_URL_READ == SQLALCHEMY_DATABASE_URL
        else _create_db_engine(SQLALCHEMY_DATABASE_URL_READ)
    )

    SessionLocal.configure(bind=engine)
    SessionLocalRead.configure(bind=read_engine)

    _attach_engine_events(engine)
    if read_engine is not engine:
        _attach_engine_events(read_engine)


def get_db():
    with SessionLocal() as db:
        try:
            yield db
        except Exception:
            # A failed endpoint must not leave an open transaction holding a
            # pooled connection until the session context manager exits.
            db.rollback()
            raise


_task_session_factory: Callable[[], Session] | None = None


def set_task_session_factory(factory: Callable[[], Session] | None) -> None:
    """Override how background tasks obtain a session (tests, cloud overlays).

    Explicit registration replaces the previous reach into
    ``sys.modules["app.main"].app.dependency_overrides``, which leaked the
    override generator and coupled task code to the HTTP app.
    """
    global _task_session_factory
    _task_session_factory = factory


def get_task_db_session() -> Session:
    """Return a fresh session for a background/Celery task."""
    if _task_session_factory is not None:
        return _task_session_factory()
    return SessionLocal()


@contextmanager
def task_db_session(
    db_session: Session | None = None,
) -> Generator[Session]:
    """Run a background task with a session in system (cross-tenant) RLS mode.

    Sessions created here are always closed. A caller-supplied session is left
    open: its owner is responsible for its lifetime.
    """
    from app.core.rls import system_rls_context

    is_external = db_session is not None
    with system_rls_context():
        session = db_session if is_external else get_task_db_session()
        try:
            yield session
        finally:
            if not is_external:
                session.close()
