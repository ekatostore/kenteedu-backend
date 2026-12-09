from collections.abc import Iterator
from contextlib import contextmanager

from . import databases
from .context import use_modules, use_school_database
from .models import School


@contextmanager
def school_scope(school_pk: int) -> Iterator[School]:
    from config.monitoring import tag_school

    school = School.objects.select_related("database_server").get(pk=school_pk)
    tag_school(school.slug)
    with (
        use_school_database(databases.register(school)),
        use_modules(school.allowed_modules or ()),
    ):
        yield school
