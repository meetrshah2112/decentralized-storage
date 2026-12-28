from django.core.management.base import BaseCommand, CommandError

from storage.encryption import (
    DecryptionError,
    protect_file_key,
    recover_file_key,
)
from storage.models import UploadedFile


class Command(BaseCommand):
    help = (
        "Protect every file key with the current ENCRYPTION_MASTER_KEY, so "
        "that old secrets can be removed from ENCRYPTION_LEGACY_SECRETS."
    )

    def handle(self, *args, **options):
        updated = 0
        failed = []

        for record in UploadedFile.objects.filter(is_encrypted=True).iterator():
            try:
                file_key = recover_file_key(
                    record.encrypted_key,
                    record.key_nonce,
                )
            except DecryptionError:
                failed.append(record.pk)
                continue

            record.encrypted_key, record.key_nonce = protect_file_key(file_key)
            record.save(update_fields=["encrypted_key", "key_nonce"])
            updated += 1

        self.stdout.write(f"Updated {updated} file key(s).")

        if failed:
            raise CommandError(
                f"Could not recover the keys of these file ids: {failed}. "
                "They were left unchanged."
            )

        self.stdout.write("ENCRYPTION_LEGACY_SECRETS can now be emptied.")
