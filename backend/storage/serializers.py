from django.contrib.auth import authenticate
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.urls import reverse

from rest_framework import serializers

from .models import (
    UploadedFile,
    StorageNode,
)
from .services import copies_available, node_names


# ============================================================
# USER
# ============================================================

class UserSerializer(serializers.ModelSerializer):

    role = serializers.SerializerMethodField()
    storage_used = serializers.SerializerMethodField()
    storage_contributed = serializers.SerializerMethodField()
    reputation = serializers.SerializerMethodField()

    class Meta:

        model = User

        fields = [
            "id",
            "username",
            "email",
            "role",
            "storage_used",
            "storage_contributed",
            "reputation",
        ]

    def get_role(self, obj):

        return obj.profile.role

    def get_storage_used(self, obj):

        return obj.profile.storage_used

    def get_storage_contributed(self, obj):

        return obj.profile.storage_contributed

    def get_reputation(self, obj):

        return obj.profile.reputation


# ============================================================
# REGISTER
# ============================================================

class RegisterSerializer(serializers.Serializer):

    username = serializers.CharField()

    email = serializers.EmailField()

    password = serializers.CharField(
        write_only=True
    )

    password2 = serializers.CharField(
        write_only=True
    )

    def validate_username(self, value):

        if User.objects.filter(
            username__iexact=value
        ).exists():

            raise serializers.ValidationError(
                "Username already exists."
            )

        return value

    def validate_email(self, value):

        if User.objects.filter(
            email__iexact=value
        ).exists():

            raise serializers.ValidationError(
                "Email already exists."
            )

        return value

    def validate(self, data):

        if data["password"] != data["password2"]:

            raise serializers.ValidationError(
                {
                    "password": (
                        "Passwords do not match."
                    )
                }
            )

        try:
            validate_password(
                data["password"],
                User(
                    username=data["username"],
                    email=data["email"],
                ),
            )

        except DjangoValidationError as error:

            raise serializers.ValidationError(
                {
                    "password": error.messages
                }
            )

        return data

    def create(self, validated_data):

        user = User.objects.create_user(
            username=validated_data["username"],
            email=validated_data["email"],
            password=validated_data["password"],
        )

        return user


# ============================================================
# LOGIN
# ============================================================

class LoginSerializer(serializers.Serializer):

    username = serializers.CharField()

    password = serializers.CharField(
        write_only=True
    )

    def validate(self, data):

        user = authenticate(
            username=data["username"],
            password=data["password"],
        )

        if not user:

            raise serializers.ValidationError(
                "Invalid username or password."
            )

        data["user"] = user

        return data


# ============================================================
# UPLOADED FILE
# ============================================================

class UploadedFileSerializer(
    serializers.ModelSerializer
):

    file_size_mb = serializers.ReadOnlyField()

    gateway_url = serializers.ReadOnlyField()

    provider_nodes = (
        serializers.SerializerMethodField()
    )

    chunk_count = (
        serializers.SerializerMethodField()
    )

    copies_available = (
        serializers.SerializerMethodField()
    )

    view_url = serializers.SerializerMethodField()

    download_url = serializers.SerializerMethodField()

    class Meta:

        model = UploadedFile

        fields = [
            "id",
            "original_filename",
            "view_url",
            "download_url",
            "cid",
            "file_size",
            "file_size_mb",
            "content_type",
            "gateway_url",
            "provider_nodes",
            "chunk_count",
            "copies_available",
            "replication_factor",
            "uploaded_at",
        ]

    def get_view_url(self, obj):

        request = self.context.get(
            "request"
        )

        url = reverse(
            "api_file_view",
            args=[
                obj.id,
            ],
        )

        if request:

            return request.build_absolute_uri(
                url
            )

        return url

    def get_download_url(self, obj):

        request = self.context.get(
            "request"
        )

        url = reverse(
            "api_file_download",
            args=[
                obj.id,
            ],
        )

        if request:

            return request.build_absolute_uri(
                url
            )

        return url

    def get_provider_nodes(self, obj):

        return node_names(obj)

    def get_chunk_count(self, obj):

        return len(obj.chunks.all())

    def get_copies_available(self, obj):

        return copies_available(obj)


class UploadedFileDetailSerializer(
    UploadedFileSerializer
):
    """Adds where every chunk is stored."""

    chunks = serializers.SerializerMethodField()

    class Meta(UploadedFileSerializer.Meta):

        fields = UploadedFileSerializer.Meta.fields + [
            "chunks",
        ]

    def get_chunks(self, obj):

        return [
            {
                "index": chunk.index,
                "cid": chunk.cid,
                "size": chunk.size,
                "nodes": [
                    {
                        "name": replica.provider_node.display_name,
                        "available": replica.provider_node.available,
                    }
                    for replica in chunk.replicas.all()
                ],
            }
            for chunk in obj.chunks.all()
        ]


# ============================================================
# FILE UPLOAD
# ============================================================

class FileUploadSerializer(
    serializers.Serializer
):

    file = serializers.FileField()


# ============================================================
# STORAGE NODE
# ============================================================

class StorageNodeSerializer(
    serializers.ModelSerializer
):

    online = serializers.ReadOnlyField()

    available_storage_gb = (
        serializers.ReadOnlyField()
    )

    total_storage_gb = (
        serializers.ReadOnlyField()
    )

    allocated_storage_gb = (
        serializers.ReadOnlyField()
    )

    storage_used_gb = (
        serializers.ReadOnlyField()
    )

    storage_used_display = (
        serializers.ReadOnlyField()
    )

    owner_username = (
        serializers.SerializerMethodField()
    )

    class Meta:

        model = StorageNode

        fields = [
            "id",
            "owner_username",
            "display_name",
            "node_uuid",
            "allocated_storage",
            "allocated_storage_gb",
            "storage_used",
            "storage_used_gb",
            "storage_used_display",
            "available_storage",
            "available_storage_gb",
            "total_storage",
            "total_storage_gb",
            "operating_system",
            "agent_version",
            "ipfs_status",
            "ipfs_peer_id",
            "ipfs_version",
            "agent_api_url",
            "last_heartbeat",
            "online",
            "status",
            "created_at",
            "updated_at",
        ]

    def get_owner_username(self, obj):

        return obj.owner.username
