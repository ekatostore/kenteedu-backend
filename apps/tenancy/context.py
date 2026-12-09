from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import transaction

_current_alias: ContextVar[str | None] = ContextVar("current_school_database", default=None)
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
    token = _current_alias.set(None)
    try:
        yield None
    finally:
        _current_alias.reset(token)


def database_alias() -> str:
    return _current_alias.get() or "default"


def atomic(**kwargs):
    return transaction.atomic(using=database_alias(), **kwargs)


def on_commit(func: Callable[[], None]) -> None:
    transaction.on_commit(func, using=database_alias())
