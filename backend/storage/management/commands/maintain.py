import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from storage.replication import remove_extra_copies, repair_missing_copies
from storage.services import remove_interrupted_uploads


class Command(BaseCommand):
    help = (
        "Recreate copies lost with offline providers, remove surplus copies "
        "and clean up interrupted uploads. Keep it running next to the server."
    )

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument(
            "--interval", type=int, default=30, help="Seconds between checks."
        )

    def handle(self, *args, once, interval, **options):
        if once:
            self.run()
            return

        self.stdout.write(f"Checking stored files every {interval} seconds.")

        try:
            while True:
                close_old_connections()

                # A database restart, for example, must not end the worker.
                try:
                    self.run()
                except Exception as error:
                    self.stderr.write(f"Maintenance failed: {error}")

                time.sleep(interval)
        except KeyboardInterrupt:
            self.stdout.write("Stopped.")

    def run(self):
        added, failed = repair_missing_copies()

        results = {
            "copies added": added,
            "chunks not repaired": failed,
            "surplus copies removed": remove_extra_copies(),
            "interrupted uploads removed": remove_interrupted_uploads(),
        }

        for label, count in results.items():
            if count:
                self.stdout.write(f"{count} {label}")
