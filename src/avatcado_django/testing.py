"""Offline test support scoped to the current thread or asynchronous task."""

from collections.abc import Iterator
from contextlib import contextmanager

from avatcado.testing import FakeTransport

from .clients import _fake


@contextmanager
def fake_avatcado() -> Iterator[FakeTransport]:
    """Queue synthetic replies for sync or async clients and verify all were consumed."""
    transport = FakeTransport()
    token = _fake.set(transport)
    try:
        yield transport
        transport.assert_done()
    finally:
        _fake.reset(token)
