"""
File operations shared by the web views and the REST API.
"""

from collections import Counter
from datetime import timedelta
from io import BytesIO
from itertools import chain

from django.conf import settings
from django.db import transaction
from django.db.models import F, Sum
from django.db.models.functions import Greatest
from django.http import StreamingHttpResponse
from django.utils import timezone
from django.utils.http import content_disposition_header

from .encryption import (
    decrypt_file,
    encrypt_chunk,
    generate_file_key,
    protect_file_key,
    recover_file_key,
)
from .models import (
    ChunkReplica,
    FileChunk,
    PendingDeletion,
    UploadedFile,
    UserProfile,
)
from .provider_agent_client import (
    ProviderAgentError,
    download_file_from_provider,
)
from .provider_selection import rank_nodes
from .replication import (
    discard_copies,
    fetch_chunk,
    place_copies,
    queue_deletion,
    record_copies,
    release_space,
)

# An upload still unfinished after this long was interrupted by a crash.
STALE_UPLOAD = timedelta(hours=6)


class NoProviderAvailable(Exception):
    pass


# ============================================================
# UPLOAD
# ============================================================

def store_file(owner, uploaded_file):
    """
    Encrypt a file in chunks and store copies of each on several providers.

    One copy is enough to succeed. Missing ones are added by the maintenance
    worker once more providers are online.
    """

    size = uploaded_file.size

    if not rank_nodes(min(size, settings.CHUNK_SIZE)):
        raise NoProviderAvailable(
            "No active provider node with enough storage is available. "
            "Please try again later."
        )

    file_key = generate_file_key()
    encrypted_key, key_nonce = protect_file_key(file_key)

    with transaction.atomic():
        record = UploadedFile.objects.create(
            owner=owner,
            original_filename=uploaded_file.name,
            file_size=size,
            content_type=uploaded_file.content_type or "",
            encrypted_key=encrypted_key,
            key_nonce=key_nonce,
            is_encrypted=True,
            replication_factor=settings.REPLICATION_FACTOR,
            status=UploadedFile.UPLOADING,
        )
        UserProfile.objects.filter(user=owner).update(
            storage_used=F("storage_used") + size,
            updated_at=timezone.now(),
        )

    try:
        store_chunks(record, uploaded_file, size, file_key)

        record.status = UploadedFile.READY
        record.save(update_fields=["status"])
    except Exception:
        remove_file(record)
        raise

    return record


def store_chunks(record, source, size, file_key):
    """Read `source` chunk by chunk, so memory use does not grow with size."""

    total = max(1, -(-size // settings.CHUNK_SIZE))
    chunks_per_node = Counter()
    failed_nodes = set()

    for index in range(total):
        data = source.read(settings.CHUNK_SIZE)
        encrypted, nonce = encrypt_chunk(file_key, data, index, total)

        cid, nodes = place_copies(
            encrypted,
            len(data),
            record.replication_factor,
            chunks_per_node=chunks_per_node,
            failed_nodes=failed_nodes,
        )

        if not nodes:
            raise NoProviderAvailable(
                f"No provider could store chunk {index + 1} of {total}. "
                "Please try again later."
            )

        try:
            with transaction.atomic():
                chunk = FileChunk.objects.create(
                    file=record,
                    index=index,
                    cid=cid,
                    size=len(data),
                    nonce=nonce,
                )
                record_copies(chunk, nodes)
        except Exception:
            discard_copies(nodes, cid, len(data))
            raise

        chunks_per_node.update(node.pk for node in nodes)


# ============================================================
# DOWNLOAD
# ============================================================

def iterate_file(record):
    """Yield the decrypted content piece by piece."""

    if not record.is_chunked:
        yield read_unchunked_file(record)
        return

    file_key = recover_file_key(record.encrypted_key, record.key_nonce)
    chunks = list(record.chunks.all())

    if sum(chunk.size for chunk in chunks) != record.file_size:
        raise ProviderAgentError("Parts of this file are missing.")

    failed_nodes = set()

    for chunk in chunks:
        yield fetch_chunk(chunk, file_key, len(chunks), failed_nodes)[1]


def read_unchunked_file(record):
    """Read a file stored by a version without chunking."""

    if not record.provider_node:
        raise ProviderAgentError("The provider node of this file was removed.")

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


# ============================================================
# DELETE
# ============================================================

def remove_file(record):
    """Delete a file record and have the providers delete the content."""

    with transaction.atomic():
        # Waits for a repair that is adding copies of this file.
        record = (
            UploadedFile.objects.select_for_update()
            .filter(pk=record.pk)
            .first()
        )

        if not record:
            return

        UserProfile.objects.filter(user=record.owner_id).update(
            storage_used=Greatest(F("storage_used") - record.file_size, 0),
            updated_at=timezone.now(),
        )

        remove_chunks(record)

        if record.cid and record.provider_node_id:
            release_space(record.provider_node_id, record.file_size)
            queue_deletion(record.provider_node_id, record.cid)

        record.delete()


def remove_chunks(record):
    replicas = ChunkReplica.objects.filter(chunk__file=record)

    # In a fixed order, so that two deletions cannot block each other.
    usage = (
        replicas.values("provider_node")
        .annotate(size=Sum("chunk__size"))
        .order_by("provider_node")
    )

    for row in list(usage):
        release_space(row["provider_node"], row["size"])

    PendingDeletion.objects.bulk_create(
        [
            PendingDeletion(provider_node_id=node_id, cid=cid)
            for node_id, cid in replicas.values_list(
                "provider_node", "chunk__cid"
            )
        ],
        ignore_conflicts=True,
    )

    record.chunks.all().delete()


def remove_interrupted_uploads():
    """Clean up uploads that were cut off, for example by a server crash."""

    stale = list(
        UploadedFile.objects.filter(
            status=UploadedFile.UPLOADING,
            uploaded_at__lt=timezone.now() - STALE_UPLOAD,
        )
    )

    for record in stale:
        remove_file(record)

    return len(stale)


def sync_deletions(provider_node, confirmed_cids, limit=100):
    """Drop confirmed deletions and return the CIDs still to be deleted."""

    pending = provider_node.pending_deletions

    if confirmed_cids:
        pending.filter(cid__in=confirmed_cids).delete()

    # Unencrypted files from old versions can share one CID.
    used_by_files = UploadedFile.objects.filter(
        provider_node=provider_node,
    ).values("cid")

    used_by_chunks = ChunkReplica.objects.filter(
        provider_node=provider_node,
    ).values("chunk__cid")

    return list(
        pending.exclude(cid__in=used_by_files)
        .exclude(cid__in=used_by_chunks)
        .order_by("created_at")
        .values_list("cid", flat=True)[:limit]
    )


# ============================================================
# FILES FROM OLDER VERSIONS
# ============================================================

def convert_to_chunks(record):
    """Give a file stored as one object chunks and extra copies."""

    source = BytesIO(read_unchunked_file(record))
    size = len(source.getbuffer())

    file_key = generate_file_key()
    encrypted_key, key_nonce = protect_file_key(file_key)

    # Remains of an earlier, interrupted conversion.
    remove_chunks(record)

    # Downloads keep using the old object until `cid` is cleared below.
    record.replication_factor = settings.REPLICATION_FACTOR

    try:
        store_chunks(record, source, size, file_key)

        with transaction.atomic():
            current = UploadedFile.objects.select_for_update().get(pk=record.pk)
            old_node_id, old_cid = current.provider_node_id, current.cid

            current.cid = ""
            current.provider_node = None
            current.file_nonce = None
            current.is_encrypted = True
            current.encrypted_key = encrypted_key
            current.key_nonce = key_nonce
            current.replication_factor = record.replication_factor
            current.save()

            release_space(old_node_id, current.file_size)
            queue_deletion(old_node_id, old_cid)
    except Exception:
        with transaction.atomic():
            remove_chunks(record)
        raise


# ============================================================
# WHERE FILES ARE
# ============================================================

def files_with_locations(owner):
    return (
        UploadedFile.objects.filter(owner=owner, status=UploadedFile.READY)
        .select_related("provider_node")
        .prefetch_related("chunks__replicas__provider_node")
        .order_by("-uploaded_at")
    )


def file_nodes(record):
    """The nodes of each part of a file, as one list per part."""

    if not record.is_chunked:
        return [[record.provider_node] if record.provider_node else []]

    return [
        [replica.provider_node for replica in chunk.replicas.all()]
        for chunk in record.chunks.all()
    ]


def copies_available(record):
    """
    Complete copies that can be downloaded now. The chunk with the fewest
    reachable copies decides, because every chunk is needed.
    """

    return min(
        (sum(node.available for node in nodes) for nodes in file_nodes(record)),
        default=0,
    )


def node_names(record):
    return sorted(
        {node.display_name for nodes in file_nodes(record) for node in nodes}
    )


# ============================================================
# HTTP RESPONSE
# ============================================================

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

    content = iterate_file(record)

    # Fetched before responding, so that an unavailable file gives a proper
    # error message instead of an empty download.
    first_part = next(content)

    response = StreamingHttpResponse(
        chain([first_part], content),
        content_type=content_type,
    )

    # Lets the browser notice when a download stops halfway.
    response["Content-Length"] = record.file_size

    # Escapes quotes and encodes non-ASCII filenames.
    response["Content-Disposition"] = content_disposition_header(
        as_attachment,
        record.original_filename,
    )
    response["X-Content-Type-Options"] = "nosniff"

    return response
