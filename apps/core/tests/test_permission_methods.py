"""Security review (3 Dec 2026): a view that lists permissions per HTTP method must never
serve a method it doesn't list. Before, an unlisted method fell through to "anyone signed
in", which opened handlers a view inherited (PATCH on students/<id>/guardians/ edited the
student without students.edit)."""

import pytest
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework import exceptions

from apps.core.methods import required_for

HTTP = ("get", "post", "put", "patch", "delete")


class _View:
    def __init__(self, required):
        self.permission_required = required


def test_unlisted_methods_are_refused():
    view = _View({"GET": ("students", "view"), "POST": ("students", "create")})
    assert required_for(view, "GET") == ("students", "view")
    assert required_for(view, "HEAD") == ("students", "view")
    assert required_for(view, "OPTIONS") is None
    with pytest.raises(exceptions.MethodNotAllowed):
        required_for(view, "PATCH")
    with pytest.raises(exceptions.MethodNotAllowed):
        required_for(view, "DELETE")


def test_star_and_plain_values_still_work():
    assert required_for(_View({"GET": "a", "*": "b"}), "DELETE") == "b"
    assert required_for(_View(("fees", "view")), "DELETE") == ("fees", "view")
    assert required_for(_View(None), "POST") is None


def _views(patterns):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from _views(pattern.url_patterns)
        elif isinstance(pattern, URLPattern):
            view = getattr(pattern.callback, "view_class", None)
            if view is not None:
                yield str(pattern.pattern), view


def test_every_view_lists_the_methods_it_serves():
    """Keeps the declarations honest: nothing is served by accident, and nothing that should
    work answers 405."""
    undeclared = []
    for route, view in _views(get_resolver().url_patterns):
        required = getattr(view, "permission_required", None)
        if not isinstance(required, dict) or "*" in required:
            continue
        # Handlers a view only inherits are refused with 405 (that's the point); the ones it
        # defines itself must be listed.
        defined_here = {name for name in HTTP if name in vars(view)}
        missing = {name.upper() for name in defined_here} - set(required)
        if missing:
            undeclared.append(f"{view.__module__}.{view.__name__} ({route}): {sorted(missing)}")
    assert undeclared == []
