"""Which school database the current request or task works with.

The router (apps.tenancy.router) reads this. Code that works on a school's data runs inside
`use_school_database(alias)`; everything else uses the platform database ("default").
Context variables keep this separate per thread and per async task.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import transaction

_current_alias: ContextVar[str | None] = ContextVar("current_school_database", default=None)
# The optional modules switched on for the school in hand (None: not known here, e.g. a test
# working on the database directly).
_current_modules: ContextVar[frozenset | None] = ContextVar("current_school_modules", default=None)


def current_school_database() -> str | None:
    return _current_alias.get()


@contextmanager
def use_school_database(alias: str) -> Iterator[str]:
    token = _current_alias.set(alias)
    try:
        yield alias
    finally:
        _current_alias.reset(token)


def current_modules() -> frozenset | None:
    return _current_modules.get()


@contextmanager
def use_modules(modules) -> Iterator[None]:
    token = _current_modules.set(frozenset(modules or ()))
    try:
        yield None
    finally:
        _current_modules.reset(token)


@contextmanager
def use_platform_database() -> Iterator[None]:
    """Work on the platform database even inside a school's request or job (platform
    billing: its message log and audit events belong to the console)."""
    token = _current_alias.set(None)
    try:
        yield None
    finally:
        _current_alias.reset(token)


def database_alias() -> str:
    """The database the current code writes to: the school's, or the platform's."""
    return _current_alias.get() or "default"


def atomic(**kwargs):
    """transaction.atomic() on the current database. Plain transaction.atomic() always means
    the platform database, so code that writes school data must use this instead."""
    return transaction.atomic(using=database_alias(), **kwargs)


def on_commit(func: Callable[[], None]) -> None:
    """transaction.on_commit() for the current database (e.g. to queue a job after the
    school's rows are saved)."""
    transaction.on_commit(func, using=database_alias())
