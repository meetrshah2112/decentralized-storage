"""
File operations shared by the web views and the REST API.
"""

import io

from django.db import transaction
from django.db.models import F
from django.db.models.functions import Greatest
from django.http import HttpResponse
from django.utils import timezone
from django.utils.http import content_disposition_header

from .encryption import decrypt_file, encrypt_file, protect_file_key
from .models import PendingDeletion, StorageNode, UploadedFile, UserProfile
from .provider_agent_client import (
    download_file_from_provider,
    upload_file_to_provider,
)
from .provider_selection import select_best_provider_node


class NoProviderAvailable(Exception):
    pass


def store_file(owner, uploaded_file):
    """Encrypt a file, store it on a provider and record it."""

    provider_node = select_best_provider_node(uploaded_file.size)

    if not provider_node:
        raise NoProviderAvailable(
            "No active provider node with enough storage is available. "
            "Please try again later."
        )

    encrypted_data, file_key, file_nonce = encrypt_file(uploaded_file.read())
    encrypted_key, key_nonce = protect_file_key(file_key)

    cid = upload_file_to_provider(
        provider_node=provider_node,
        file_obj=io.BytesIO(encrypted_data),
        filename="encrypted.bin",  # the provider needs no real filename
    )["cid"]

    size = uploaded_file.size

    try:
        with transaction.atomic():
            record = UploadedFile.objects.create(
                owner=owner,
                provider_node=provider_node,
                original_filename=uploaded_file.name,
                cid=cid,
                file_size=size,
                content_type=uploaded_file.content_type or "",
                encrypted_key=encrypted_key,
                key_nonce=key_nonce,
                file_nonce=file_nonce,
                is_encrypted=True,
            )

            now = timezone.now()

            # F() keeps the totals right when uploads overlap.
            UserProfile.objects.filter(user=owner).update(
                storage_used=F("storage_used") + size,
                updated_at=now,
            )
            StorageNode.objects.filter(pk=provider_node.pk).update(
                storage_used=F("storage_used") + size,
                updated_at=now,
            )
            UserProfile.objects.filter(user=provider_node.owner_id).update(
                storage_contributed=F("storage_contributed") + size,
                updated_at=now,
            )
    except Exception:
        # Without a record nobody can use the content, so don't leave it there.
        queue_deletion(provider_node, cid)
        raise

    return record


def read_file(record):
    """Fetch a file from its provider and decrypt it."""

    content = download_file_from_provider(
        provider_node=record.provider_node,
        cid=record.cid,
    )

    if record.is_encrypted:
        content = decrypt_file(
            encrypted_data=content,
            encrypted_key=record.encrypted_key,
            key_nonce=record.key_nonce,
            file_nonce=record.file_nonce,
        )

    return content


def remove_file(record):
    """Delete a file record and have its provider delete the content."""

    size = record.file_size
    provider_node = record.provider_node

    with transaction.atomic():
        deleted, _ = UploadedFile.objects.filter(pk=record.pk).delete()

        if not deleted:
            return

        now = timezone.now()

        UserProfile.objects.filter(user=record.owner_id).update(
            storage_used=Greatest(F("storage_used") - size, 0),
            updated_at=now,
        )

        if provider_node:
            StorageNode.objects.filter(pk=provider_node.pk).update(
                storage_used=Greatest(F("storage_used") - size, 0),
                updated_at=now,
            )
            queue_deletion(provider_node, record.cid)


def queue_deletion(provider_node, cid):
    PendingDeletion.objects.get_or_create(provider_node=provider_node, cid=cid)


def sync_deletions(provider_node, confirmed_cids, limit=100):
    """Drop confirmed deletions and return the CIDs still to be deleted."""

    pending = provider_node.pending_deletions

    if confirmed_cids:
        pending.filter(cid__in=confirmed_cids).delete()

    # Unencrypted files from old versions can share one CID.
    still_used = UploadedFile.objects.filter(
        provider_node=provider_node,
    ).values("cid")

    return list(
        pending.exclude(cid__in=still_used)
        .order_by("created_at")
        .values_list("cid", flat=True)[:limit]
    )


def inline_content_type(content_type):
    """
    Choose a type that is safe to open in the browser.

    An uploaded HTML or SVG file could otherwise run scripts with access to
    the signed-in user's session, so those are shown as plain text.
    """

    base_type = content_type.split(";")[0].strip().lower()

    if base_type == "application/pdf" or (
        base_type.startswith(("image/", "audio/", "video/"))
        and base_type != "image/svg+xml"
    ):
        return base_type

    if (
        base_type.startswith("text/")
        or base_type.endswith(("+xml", "/xml", "json"))
    ):
        return "text/plain; charset=utf-8"

    return "application/octet-stream"


def file_response(record, as_attachment):
    content_type = record.content_type or "application/octet-stream"

    if not as_attachment:
        content_type = inline_content_type(content_type)

    response = HttpResponse(read_file(record), content_type=content_type)

    # Escapes quotes and encodes non-ASCII filenames.
    response["Content-Disposition"] = content_disposition_header(
        as_attachment,
        record.original_filename,
    )
    response["X-Content-Type-Options"] = "nosniff"

    return response
