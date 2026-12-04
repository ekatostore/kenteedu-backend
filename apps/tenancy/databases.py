"""Creating, connecting to and migrating school databases.

Each school database is reached through a Django connection alias (school_<id>) that is
registered at run time: a copy of its server's settings with the database name swapped.
"""

import contextlib
import copy
import io
import logging
import os
from contextlib import contextmanager

import dj_database_url
import psycopg
from django.conf import settings
from django.core.management import call_command
from django.db import connections
from psycopg import sql

from .naming import check_database_name

logger = logging.getLogger(__name__)


class DatabaseError(Exception):
    """Something went wrong creating or migrating a school database."""


def server_settings(server) -> dict:
    """Django DATABASES settings for a server: the platform's own for "DATABASE_URL",
    otherwise parsed from the environment variable the server names."""
    base = copy.deepcopy(connections.settings["default"])
    if server.url_env == "DATABASE_URL":
        return base
    url = os.environ.get(server.url_env)
    if not url:
        raise DatabaseError(f"Set the {server.url_env} environment variable for {server}.")
    parsed = dj_database_url.parse(url)
    for key in ("ENGINE", "NAME", "USER", "PASSWORD", "HOST", "PORT"):
        base[key] = parsed.get(key, "")
    base["OPTIONS"] = parsed.get("OPTIONS") or {}
    return base


# Aliases this module registered, with the database each points at. A restore switches a
# school to a new database: each process notices on its next request (the school's cached
# details name the new database) and points the alias at it. Aliases set up elsewhere (the
# test databases) are left alone.
_registered: dict[str, str] = {}


def register(school) -> str:
    """Make school.alias usable with Django (idempotent). Returns the alias."""
    alias = school.alias
    if alias in connections.settings:
        if _registered.get(alias, school.database_name) == school.database_name:
            return alias
        unregister(school)
    register_alias(alias, school.database_server, check_database_name(school.database_name))
    return alias


def register_alias(alias: str, server, name: str) -> str:
    """A Django connection alias for any database on a server (restores, drills)."""
    config = server_settings(server)
    config["NAME"] = name
    config["CONN_MAX_AGE"] = settings.TENANT_DB_CONN_MAX_AGE
    config["ATOMIC_REQUESTS"] = False
    connections.settings[alias] = config
    settings.DATABASES[alias] = config
    _registered[alias] = name
    return alias


def unregister(school) -> None:
    unregister_alias(school.alias)


def unregister_alias(alias: str) -> None:
    if alias in connections.settings:
        connections[alias].close()
        with contextlib.suppress(AttributeError):  # no connection object in this thread
            del connections[alias]
        del connections.settings[alias]
    settings.DATABASES.pop(alias, None)
    _registered.pop(alias, None)


_LIBPQ_OPTIONS = {"sslmode", "sslrootcert", "sslcert", "sslkey", "application_name"}


def connect(server, name: str | None = None, **kwargs) -> psycopg.Connection:
    """A plain psycopg connection to a database on the server (default: the server's own
    database: for the primary server, the platform database)."""
    config = server_settings(server)
    options = {k: v for k, v in (config.get("OPTIONS") or {}).items() if k in _LIBPQ_OPTIONS}
    return psycopg.connect(
        dbname=name or config.get("NAME") or "postgres",
        user=config.get("USER") or None,
        password=config.get("PASSWORD") or None,
        host=config.get("HOST") or None,
        port=config.get("PORT") or None,
        connect_timeout=10,
        **{**options, **kwargs},
    )


@contextmanager
def _server_connection(server):
    """A plain autocommit connection to the server, for CREATE / DROP DATABASE (which can't
    run inside a transaction)."""
    connection = connect(server, autocommit=True)
    try:
        yield connection
    finally:
        connection.close()


def exists_named(server, name: str) -> bool:
    with _server_connection(server) as connection:
        row = connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", [name]).fetchone()
    return row is not None


def create_named(server, name: str) -> bool:
    """CREATE DATABASE. Returns False if it already existed."""
    if exists_named(server, name):
        return False
    with _server_connection(server) as connection:
        connection.execute(
            sql.SQL("CREATE DATABASE {} ENCODING 'UTF8' TEMPLATE template0").format(
                sql.Identifier(name)
            )
        )
    return True


def drop_named(server, name: str) -> None:
    """Callers check first that no school uses the database (apps.backups.services)."""
    with _server_connection(server) as connection:
        connection.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        )


def database_exists(school) -> bool:
    return exists_named(school.database_server, check_database_name(school.database_name))


def create_database(school) -> bool:
    """CREATE DATABASE for the school. Returns False if it already existed."""
    return create_named(school.database_server, check_database_name(school.database_name))


def drop_database(school) -> None:
    """For tests and deliberate clean-up only. Never called by the app itself."""
    name = check_database_name(school.database_name)
    unregister(school)
    drop_named(school.database_server, name)


def migrate(school, *, log=None) -> str:
    """Bring the school's database up to date. Returns migrate's output."""
    alias = register(school)
    output = io.StringIO()
    try:
        call_command(
            "migrate",
            database=alias,
            interactive=False,
            verbosity=1,
            stdout=output,
            no_color=True,
        )
        _update_default_roles(alias)
    except Exception as error:
        raise DatabaseError(f"Migration failed: {error}") from error
    finally:
        connections[alias].close()
        if log:
            for line in output.getvalue().splitlines():
                if line.strip():
                    log(line.strip())
    return output.getvalue()


def _update_default_roles(alias: str) -> None:
    """After a release's migrations: give the default roles any module added since (e.g.
    Lesson notes for teachers). Never changes what a School Admin set."""
    from apps.access.models import Role

    from .context import use_school_database

    with use_school_database(alias):
        Role.ensure_defaults()


def size_bytes(school) -> int | None:
    return sizes(school.database_server, [school.database_name]).get(school.database_name)


def sizes(server, names: list[str]) -> dict[str, int]:
    """{database: size in bytes} for the ones that exist, in one query."""
    if not names:
        return {}
    try:
        with _server_connection(server) as connection:
            rows = connection.execute(
                "SELECT datname, pg_database_size(datname) FROM pg_database "
                "WHERE datname = ANY(%s)",
                [list(names)],
            ).fetchall()
        return {name: int(size) for name, size in rows}
    except Exception:
        logger.warning("Couldn't read database sizes on %s", server, exc_info=True)
        return {}
