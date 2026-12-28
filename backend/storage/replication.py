"""
Placing copies of chunks on provider nodes and keeping enough of them alive.
"""

import io
import logging
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Count, F, Q
from django.db.models.functions import Greatest
from django.utils import timezone

from .encryption import DecryptionError, decrypt_chunk, recover_file_key
from .models import (
    ChunkReplica,
    FileChunk,
    PendingDeletion,
    StorageNode,
    UploadedFile,
    UserProfile,
)
from .provider_agent_client import (
    ContentMissing,
    ProviderAgentError,
    download_file_from_provider,
    upload_file_to_provider,
)
from .provider_selection import available_nodes, rank_nodes

logger = logging.getLogger(__name__)


# ============================================================
# STORAGE ACCOUNTING
# ============================================================

def reserve_space(node, size):
    """
    Claim space on a node. The check and the update are one statement, so
    simultaneous uploads cannot exceed the allocation together.
    """

    return StorageNode.objects.filter(
        pk=node.pk,
        allocated_storage__gte=F("storage_used") + size,
    ).update(
        storage_used=F("storage_used") + size,
        updated_at=timezone.now(),
    ) == 1


def release_space(node_id, size):
    StorageNode.objects.filter(pk=node_id).update(
        storage_used=Greatest(F("storage_used") - size, 0),
        updated_at=timezone.now(),
    )


def queue_deletion(node_id, cid):
    PendingDeletion.objects.get_or_create(provider_node_id=node_id, cid=cid)


# ============================================================
# STORING
# ============================================================

def place_copies(
    data,
    size,
    count,
    exclude=(),
    chunks_per_node=None,
    cid=None,
    failed_nodes=None,
):
    """
    Upload encrypted data to up to `count` nodes at the same time, moving on
    to other nodes when some fail.

    Nodes that fail are added to `failed_nodes` and tried last, so that a dead
    node costs one timeout per file instead of one per chunk.

    Returns the CID and the nodes that stored it. Their space is reserved.
    """

    failed_nodes = set() if failed_nodes is None else failed_nodes
    candidates = rank_nodes(size, exclude, chunks_per_node)
    candidates.sort(key=lambda node: node.pk in failed_nodes)
    stored = []

    def upload(node):
        try:
            return upload_file_to_provider(
                provider_node=node,
                file_obj=io.BytesIO(data),
                filename="encrypted.bin",  # providers need no real filename
            )["cid"]
        except ProviderAgentError as error:
            return error

    with ThreadPoolExecutor(max_workers=count) as pool:
        while len(stored) < count:
            batch = []

            # Known failures are only worth waiting for as a last resort.
            while (
                candidates
                and len(batch) < count - len(stored)
                and not (candidates[0].pk in failed_nodes and (stored or batch))
            ):
                node = candidates.pop(0)

                if reserve_space(node, size):
                    batch.append(node)

            if not batch:
                break

            for node, result in zip(batch, pool.map(upload, batch)):
                if isinstance(result, ProviderAgentError):
                    logger.warning("Upload to node %s failed: %s", node.pk, result)
                    failed_nodes.add(node.pk)
                    release_space(node.pk, size)
                    continue

                cid = cid or result

                # Copies are addressed by one CID, so a node that computes
                # another one cannot be used for this chunk.
                if result != cid:
                    logger.warning("Node %s returned a different CID", node.pk)
                    failed_nodes.add(node.pk)
                    release_space(node.pk, size)
                    queue_deletion(node.pk, result)
                    continue

                stored.append(node)

    return cid, stored


def discard_copies(nodes, cid, size):
    """Undo place_copies()."""

    for node in nodes:
        release_space(node.pk, size)
        queue_deletion(node.pk, cid)


def record_copies(chunk, nodes):
    ChunkReplica.objects.bulk_create(
        ChunkReplica(chunk=chunk, provider_node=node) for node in nodes
    )

    for node in nodes:
        UserProfile.objects.filter(user=node.owner_id).update(
            storage_contributed=F("storage_contributed") + chunk.size,
            updated_at=timezone.now(),
        )


# ============================================================
# READING
# ============================================================

def fetch_chunk(chunk, file_key, total, failed_nodes=None):
    """
    Get a chunk from any node that has an intact copy.

    Unreachable nodes are added to `failed_nodes` and tried last.

    Returns the encrypted and the decrypted data.
    """

    failed_nodes = set() if failed_nodes is None else failed_nodes

    replicas = list(chunk.replicas.select_related("provider_node"))

    # Working nodes first, the least used of them first. The others are still
    # tried, because a node can be back before its next heartbeat.
    replicas.sort(
        key=lambda replica: (
            replica.provider_node_id in failed_nodes,
            not replica.provider_node.available,
            replica.provider_node.storage_used,
        )
    )

    bad_replicas = []

    for replica in replicas:
        try:
            encrypted = download_file_from_provider(
                provider_node=replica.provider_node,
                cid=chunk.cid,
            )
            data = decrypt_chunk(
                file_key, encrypted, chunk.nonce, chunk.index, total
            )
        except (ContentMissing, DecryptionError) as error:
            logger.warning("Bad copy: %s: %s", replica, error)
            bad_replicas.append(replica)
        except ProviderAgentError as error:
            logger.warning("Copy not reachable: %s: %s", replica, error)
            failed_nodes.add(replica.provider_node_id)
        else:
            # Only now is it certain that the copies themselves were at fault.
            for bad in bad_replicas:
                remove_replica(bad)

            return encrypted, data

    raise ProviderAgentError(
        f"No provider with an intact copy of chunk {chunk.index + 1} of {total} "
        "is reachable. Please try again later."
    )


def remove_replica(replica):
    with transaction.atomic():
        deleted, _ = ChunkReplica.objects.filter(pk=replica.pk).delete()

        if deleted:
            release_space(replica.provider_node_id, replica.chunk.size)
            queue_deletion(replica.provider_node_id, replica.chunk.cid)


# ============================================================
# REPAIR
# ============================================================

def chunks_with_copies_since(seconds):
    """Chunks with `copies` = replicas on nodes that worked recently."""

    since = timezone.now() - timedelta(seconds=seconds)

    return FileChunk.objects.filter(
        file__status=UploadedFile.READY,
        file__cid="",
    ).annotate(
        copies=Count(
            "replicas",
            filter=Q(replicas__provider_node__last_healthy_at__gte=since),
        )
    )


def repair_chunk(chunk, failed_nodes):
    """Create the missing copies of a chunk. Returns how many were added."""

    holders = chunk.replicas.values_list("provider_node_id", flat=True)

    # A node told to delete this content might do so after getting a new copy.
    deleting = PendingDeletion.objects.filter(cid=chunk.cid).values_list(
        "provider_node_id", flat=True
    )

    exclude = {*holders, *deleting}
    missing = chunk.file.replication_factor - chunk.copies

    if not rank_nodes(chunk.size, exclude):
        return 0

    file_key = recover_file_key(chunk.file.encrypted_key, chunk.file.key_nonce)
    total = chunk.file.chunks.count()
    encrypted, _ = fetch_chunk(chunk, file_key, total, failed_nodes)

    per_node = Counter(
        ChunkReplica.objects.filter(chunk__file=chunk.file).values_list(
            "provider_node_id", flat=True
        )
    )

    _, nodes = place_copies(
        encrypted,
        chunk.size,
        missing,
        exclude,
        per_node,
        cid=chunk.cid,
        failed_nodes=failed_nodes,
    )

    try:
        with transaction.atomic():
            # Fails if the file was deleted meanwhile; blocks deletion if not.
            UploadedFile.objects.select_for_update().get(pk=chunk.file_id)
            record_copies(chunk, nodes)
    except Exception:
        discard_copies(nodes, chunk.cid, chunk.size)
        raise

    return len(nodes)


def repair_missing_copies():
    """Replace copies on lost nodes. Returns (added, failed)."""

    added = failed = 0
    failed_nodes = set()

    # Copying needs a source and a different target.
    if available_nodes().count() < 2:
        return added, failed

    chunks = (
        chunks_with_copies_since(settings.REPLICA_GRACE_SECONDS)
        .filter(copies__lt=F("file__replication_factor"))
        .select_related("file")
        .order_by("copies", "pk")
    )

    for chunk in list(chunks):
        try:
            added += repair_chunk(chunk, failed_nodes)
        except (
            ProviderAgentError,
            DecryptionError,
            UploadedFile.DoesNotExist,
        ) as error:
            logger.warning("Could not repair %s: %s", chunk, error)
            failed += 1

    return added, failed


def remove_extra_copies():
    """Free the surplus left when a lost node returns after a repair."""

    removed = 0

    # Counts only nodes that work right now, so enough copies always remain.
    chunks = (
        chunks_with_copies_since(settings.NODE_ONLINE_SECONDS)
        .filter(copies__gt=F("file__replication_factor"))
        .select_related("file")
    )

    for chunk in list(chunks):
        replicas = [
            replica
            for replica in chunk.replicas.select_related("provider_node", "chunk")
            if replica.provider_node.available
        ]
        replicas.sort(key=lambda replica: replica.provider_node.storage_used)

        for replica in replicas[chunk.file.replication_factor:]:
            remove_replica(replica)
            removed += 1

    return removed
