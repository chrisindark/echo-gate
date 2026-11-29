"""Request/task session helpers own the sessions they create."""

from unittest.mock import MagicMock, patch

import pytest

from app.core.database import (
    get_db,
    get_task_db_session,
    set_task_session_factory,
    task_db_session,
)


def test_get_db_rolls_back_on_endpoint_exception():
    events: list[str] = []

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def rollback(self):
            events.append("rollback")

    with patch("app.core.database.SessionLocal", side_effect=lambda: FakeSession()):
        generator = get_db()
        next(generator)
        with pytest.raises(RuntimeError):
            generator.throw(RuntimeError("endpoint failed"))

    assert events == ["rollback"]


def test_task_session_factory_is_explicit_and_resettable():
    session = MagicMock()
    set_task_session_factory(lambda: session)
    try:
        assert get_task_db_session() is session
        with task_db_session() as task_session:
            assert task_session is session
        session.close.assert_called_once()
    finally:
        set_task_session_factory(None)


def test_task_db_session_does_not_close_a_caller_supplied_session():
    session = MagicMock()
    with task_db_session(db_session=session) as task_session:
        assert task_session is session
    session.close.assert_not_called()
