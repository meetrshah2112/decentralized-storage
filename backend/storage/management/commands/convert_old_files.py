from django.core.management.base import BaseCommand, CommandError

from storage.models import UploadedFile
from storage.services import convert_to_chunks


class Command(BaseCommand):
    help = (
        "Split files stored by versions without chunking, so that they get "
        "copies on several providers too. Their provider must be online."
    )

    def handle(self, *args, **options):
        failed = 0

        for record in UploadedFile.objects.exclude(cid=""):
            try:
                convert_to_chunks(record)
                self.stdout.write(f"Converted file {record.pk}")
            except Exception as error:
                failed += 1
                self.stderr.write(f"File {record.pk} left unchanged: {error}")

        if failed:
            raise CommandError(f"{failed} file(s) could not be converted.")
