from django.conf import settings
from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from datetime import timedelta
import uuid
import secrets


class UserProfile(models.Model):

    ROLE_CHOICES = [
        ("consumer", "Storage Consumer"),
        ("provider", "Storage Provider"),
    ]

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="profile",
    )

    role = models.CharField(
        max_length=20,
        choices=ROLE_CHOICES,
        default="consumer",
    )

    storage_used = models.BigIntegerField(default=0)

    storage_contributed = models.BigIntegerField(default=0)

    reputation = models.IntegerField(default=0)

    is_verified_provider = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} ({self.role})"

def generate_node_token():
    return secrets.token_urlsafe(32)

class StorageNode(models.Model):

    STATUS_CHOICES = [
        ("created", "Created"),
        ("configured", "Configured"),
        ("active", "Active"),
        ("offline", "Offline"),
        ("maintenance", "Maintenance"),
    ]

    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="storage_nodes",
    )

    display_name = models.CharField(
        max_length=100,
    )

    node_uuid = models.UUIDField(
        default=uuid.uuid4,
        editable=False,
        unique=True,
    )

    node_token = models.CharField(
    max_length=128,
    unique=True,
    editable=False,
    default=generate_node_token,
    )

    allocated_storage = models.BigIntegerField(
        default=0,
    )

    storage_used = models.BigIntegerField(
        default=0,
    )

    last_heartbeat = models.DateTimeField(
        null=True,
        blank=True,
    )

    # Last heartbeat that also reported a working IPFS node.
    last_healthy_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    is_online = models.BooleanField(
        default=False,
    )

    available_storage = models.BigIntegerField(
        default=0,
    )

    total_storage = models.BigIntegerField(
        default=0,
    )

    operating_system = models.CharField(
        max_length=100,
        blank=True,
    )

    agent_version = models.CharField(
        max_length=20,
        default="0.1.0",
    )

    ipfs_status = models.BooleanField(
        default=False,
    )

    ipfs_peer_id = models.CharField(
        max_length=100,
        blank=True,
    )

    ipfs_version = models.CharField(
        max_length=20,
        blank=True,
    )

    agent_api_url = models.URLField(
        max_length=255,
        blank=True,
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="created",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    def __str__(self):
        return f"{self.display_name} ({self.owner.username})"

    @property
    def online(self):
        if not self.last_heartbeat:
            return False

        return (timezone.now() - self.last_heartbeat) < timedelta(
            seconds=settings.NODE_ONLINE_SECONDS
        )

    @property
    def available(self):
        """Whether files can be fetched from this node right now."""

        return self.online and self.ipfs_status and bool(self.agent_api_url)

    @property
    def available_storage_gb(self):
        return round(
            self.available_storage / (1024**3),
            2,
        )

    @property
    def total_storage_gb(self):
        return round(
            self.total_storage / (1024**3),
            2,
        )

    @property
    def allocated_storage_gb(self):
        return round(
            self.allocated_storage / (1024**3),
            2,
        )

    @property
    def storage_used_gb(self):
        return round(
            self.storage_used / (1024**3),
            2,
        )

    @property
    def storage_used_mb(self):
        return round(
            self.storage_used / (1024 * 1024),
            2,
        )

    @property
    def storage_used_display(self):
        size = self.storage_used

        if size < 1024:
            return f"{size} B"

        if size < 1024 * 1024:
            return f"{round(size / 1024, 2)} KB"

        if size < 1024 * 1024 * 1024:
            return f"{round(size / (1024 * 1024), 2)} MB"

        return f"{round(size / (1024 * 1024 * 1024), 2)} GB"


class UploadedFile(models.Model):
    """
    A stored file. Its content is in `chunks`.

    Files from versions without chunking are one encrypted object instead,
    described by `provider_node`, `cid` and `file_nonce`.
    """

    UPLOADING = "uploading"
    READY = "ready"

    STATUS_CHOICES = [
        (UPLOADING, "Uploading"),
        (READY, "Ready"),
    ]

    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="uploaded_files",
    )

    provider_node = models.ForeignKey(
        StorageNode,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stored_files",
    )

    original_filename = models.CharField(
        max_length=255,
    )

    cid = models.CharField(
        max_length=255,
        blank=True,
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=READY,
    )

    replication_factor = models.PositiveSmallIntegerField(
        default=1,
    )

    file_size = models.BigIntegerField(
        default=0,
    )

    content_type = models.CharField(
        max_length=100,
        blank=True,
    )

    encrypted_key = models.BinaryField(
        null=True,
        blank=True,
    )

    key_nonce = models.BinaryField(
        null=True,
        blank=True,
    )

    file_nonce = models.BinaryField(
        null=True,
        blank=True,
    )

    is_encrypted = models.BooleanField(
        default=False,
    )

    uploaded_at = models.DateTimeField(
        auto_now_add=True,
    )

    def __str__(self):
        return f"{self.original_filename} ({self.owner.username})"

    @property
    def is_chunked(self):
        return not self.cid

    @property
    def file_size_mb(self):
        return round(
            self.file_size / (1024 * 1024),
            2,
        )

    @property
    def gateway_url(self):
        return None


class FileChunk(models.Model):
    """One separately encrypted piece of a file."""

    file = models.ForeignKey(
        UploadedFile,
        on_delete=models.CASCADE,
        related_name="chunks",
    )

    index = models.PositiveIntegerField()

    cid = models.CharField(
        max_length=255,
    )

    # Before encryption.
    size = models.PositiveIntegerField()

    nonce = models.BinaryField()

    class Meta:
        ordering = ["index"]
        constraints = [
            models.UniqueConstraint(
                fields=["file", "index"],
                name="unique_chunk_index",
            ),
        ]

    def __str__(self):
        return f"Chunk {self.index} of file {self.file_id}"


class ChunkReplica(models.Model):
    """A copy of a chunk on one provider node."""

    chunk = models.ForeignKey(
        FileChunk,
        on_delete=models.CASCADE,
        related_name="replicas",
    )

    provider_node = models.ForeignKey(
        StorageNode,
        on_delete=models.CASCADE,
        related_name="replicas",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["chunk", "provider_node"],
                name="unique_chunk_replica",
            ),
        ]

    def __str__(self):
        return f"{self.chunk} on {self.provider_node.display_name}"


class PendingDeletion(models.Model):
    """
    Content a provider still has to remove from its IPFS node.

    Sent to the Node Agent in heartbeat responses and dropped once the agent
    confirms, so deletion also works while the provider is offline.
    """

    provider_node = models.ForeignKey(
        StorageNode,
        on_delete=models.CASCADE,
        related_name="pending_deletions",
    )

    cid = models.CharField(
        max_length=255,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider_node", "cid"],
                name="unique_pending_deletion",
            ),
        ]

    def __str__(self):
        return f"{self.cid} on {self.provider_node.display_name}"
