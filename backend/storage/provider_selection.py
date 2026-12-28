from datetime import timedelta

from django.conf import settings
from django.db.models import F
from django.utils import timezone

from .models import StorageNode


def available_nodes():
    """Nodes that can store and return content right now."""

    now = timezone.now()
    since = now - timedelta(seconds=settings.NODE_ONLINE_SECONDS)

    return (
        StorageNode.objects.filter(
            ipfs_status=True,
            last_heartbeat__gte=since,
        )
        .exclude(agent_api_url="")
        .select_related("owner__profile")
    )


def calculate_provider_score(node):
    allocated_storage = max(node.allocated_storage, 1)
    total_storage = max(node.total_storage, 1)

    allocated_remaining = max(
        node.allocated_storage - node.storage_used,
        0,
    )

    available_storage_score = node.available_storage / total_storage
    allocated_remaining_score = allocated_remaining / allocated_storage
    reputation_score = (
        node.owner.profile.reputation / 100 if node.owner.profile.reputation else 0
    )
    load_score = node.storage_used / allocated_storage

    score = (
        0.40 * available_storage_score
        + 0.35 * allocated_remaining_score
        + 0.15 * reputation_score
        - 0.10 * load_score
    )

    return score


def rank_nodes(size, exclude=(), chunks_per_node=None):
    """
    Nodes with room for `size` bytes, best first.

    Nodes holding fewer chunks of the same file come first, which spreads a
    file over the network. The provider score decides between equals.
    """

    chunks_per_node = chunks_per_node or {}

    nodes = available_nodes().filter(
        available_storage__gte=size,
        allocated_storage__gte=F("storage_used") + size,
    ).exclude(pk__in=exclude)

    return sorted(
        nodes,
        key=lambda node: (
            chunks_per_node.get(node.pk, 0),
            -calculate_provider_score(node),
        ),
    )
