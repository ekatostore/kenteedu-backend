import re
import shutil
from types import SimpleNamespace

from django.core.management.base import BaseCommand, CommandError

from apps.backups import engine, storage
from apps.tenancy import databases
from apps.tenancy.naming import InvalidName, check_database_name
from apps.tenancy.router import PLATFORM_RESTORE_PREFIX

_PLATFORM_NAME = re.compile(r"^[a-z][a-z0-9_]{2,62}$")


class Command(BaseCommand):
    help = "Load a backup into a new database (disaster recovery)."

    def add_arguments(self, parser):
        source = parser.add_mutually_exclusive_group(required=True)
        source.add_argument("--key", help="The backup's name in backup storage")
        source.add_argument("--file", help="A backup file (.kebk) on this computer")
        parser.add_argument(
            "--into", required=True, help="The new database's name, e.g. tenant_northbridge_r9"
        )
        parser.add_argument(
            "--platform", action="store_true", help="It's a platform database backup"
        )
        parser.add_argument(
            "--server-env",
            default="DATABASE_URL",
            help="The environment variable with the server's URL",
        )

    def handle(
        self, *args, key=None, file=None, into, platform=False, server_env="DATABASE_URL", **options
    ):
        if platform:
            if not _PLATFORM_NAME.match(into):
                raise CommandError("Use lowercase letters, digits and _ for the database name.")
        else:
            try:
                check_database_name(into)
            except InvalidName as error:
                raise CommandError(f"{error} Use tenant_ then letters, digits or _.") from error
        server = SimpleNamespace(url_env=server_env, __str__=lambda: server_env)
        if databases.exists_named(server, into):
            raise CommandError(f"The database {into} already exists. Choose another name.")
        alias = f"{PLATFORM_RESTORE_PREFIX}_cli" if platform else "school_restore_cli"
        with engine.workdir() as folder:
            sealed = f"{folder}/download.kebk"
            if key:
                storage.get_storage().get(key, sealed)
            else:
                shutil.copyfile(file, sealed)
            packed = engine.unpack(sealed, folder)
            databases.create_named(server, into)
            databases.register_alias(alias, server, into)
            try:
                manifest = engine.load(packed, alias, log=self.stdout.write)
            except Exception as error:
                databases.unregister_alias(alias)
                databases.drop_named(server, into)
                raise CommandError(f"Restore failed; {into} was removed again: {error}") from error
            databases.unregister_alias(alias)
        self.stdout.write(
            self.style.SUCCESS(
                f"Loaded the backup of {manifest['database']} "
                f"({manifest['created_at']}) into {into}."
            )
        )
        if platform:
            self.stdout.write(
                "Next: point DATABASE_URL at this database (same server, database name "
                f"{into}), redeploy, and check the console."
            )
        else:
            self.stdout.write(
                "Next: in the Django admin (or a shell), set the school's database name to "
                f"{into}, then clear the cache. Its old database is untouched."
            )
