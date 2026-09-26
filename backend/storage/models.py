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

        return (timezone.now() - self.last_heartbeat) < timedelta(seconds=60)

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
        return f"{self.original_filename} - {self.cid}"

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

    uploaded_file = models.ForeignKey(
        UploadedFile,
        on_delete=models.CASCADE,
        related_name="chunks",
    )

    chunk_index = models.PositiveIntegerField()

    cid = models.CharField(
        max_length=255,
    )

    provider_node = models.ForeignKey(
        StorageNode,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stored_chunks",
    )

    chunk_size = models.BigIntegerField(
        default=0,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:

        ordering = [
            "chunk_index",
        ]

        constraints = [
            models.UniqueConstraint(
                fields=[
                    "uploaded_file",
                    "chunk_index",
                ],
                name="unique_file_chunk_index",
            )
        ]

    def __str__(self):

        return (
            f"{self.uploaded_file.original_filename} "
            f"- Chunk {self.chunk_index}"
        )