"""Request-local progress callbacks, shared by text and image providers."""
from contextlib import contextmanager
from contextvars import ContextVar

_callback = ContextVar("mark_progress", default=None)


def report(stage, message):
    callback = _callback.get()
    if callback:
        callback(stage, message)


@contextmanager
def track(callback):
    token = _callback.set(callback)
    try:
        yield
    finally:
        _callback.reset(token)
