from datetime import timedelta
import io
from django.contrib.auth.models import User
from django.http import HttpResponse
from django.utils import timezone
from .chunking import split_data, combine_chunks
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated, IsAdminUser
from rest_framework.response import Response

from .encryption import (
    encrypt_file,
    protect_file_key,
    decrypt_file,
)

from .provider_selection import (
    select_best_provider_node,
    select_provider_node_for_chunk,
)

from .provider_agent_client import (
    upload_file_to_provider,
    download_file_from_provider,
)

from .models import (
    StorageNode,
    UploadedFile,
    FileChunk,
    UserProfile,
)

from .serializers import (
    UserSerializer,
    RegisterSerializer,
    LoginSerializer,
    UploadedFileSerializer,
    FileUploadSerializer,
    StorageNodeSerializer,
)


# ============================================================
# AUTHENTICATION
# ============================================================

@api_view(["POST"])
@permission_classes([AllowAny])
def api_register(request):

    serializer = RegisterSerializer(
        data=request.data,
    )

    if not serializer.is_valid():
        return Response(
            {
                "success": False,
                "errors": serializer.errors,
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    user = serializer.save()

    user_serializer = UserSerializer(user)

    return Response(
        {
            "success": True,
            "message": "Registration successful.",
            "user": user_serializer.data,
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["POST"])
@permission_classes([AllowAny])
def api_login(request):

    serializer = LoginSerializer(
        data=request.data,
    )

    if not serializer.is_valid():
        return Response(
            {
                "success": False,
                "errors": serializer.errors,
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    user = serializer.validated_data["user"]

    token, created = Token.objects.get_or_create(
        user=user,
    )

    user_serializer = UserSerializer(user)

    return Response(
        {
            "success": True,
            "message": "Login successful.",
            "token": token.key,
            "user": user_serializer.data,
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_logout(request):

    Token.objects.filter(
        user=request.user,
    ).delete()

    return Response(
        {
            "success": True,
            "message": "Logged out successfully.",
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_me(request):

    serializer = UserSerializer(
        request.user,
    )

    return Response(
        {
            "success": True,
            "user": serializer.data,
        }
    )


# ============================================================
# PROVIDER SELECTION
# ============================================================

def get_active_provider_node():

    active_since = timezone.now() - timedelta(seconds=60)

    return (
        StorageNode.objects.filter(
            ipfs_status=True,
            last_heartbeat__gte=active_since,
        )
        .exclude(
            agent_api_url="",
        )
        .order_by(
            "-last_heartbeat",
        )
        .first()
    )


# ============================================================
# FILE LIST
# ============================================================

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_file_list(request):

    files = UploadedFile.objects.filter(
        owner=request.user,
    ).order_by("-uploaded_at")

    serializer = UploadedFileSerializer(
        files,
        many=True,
        context={
            "request": request,
        },
    )

    return Response(
        {
            "success": True,
            "count": files.count(),
            "files": serializer.data,
        }
    )


# ============================================================
# FILE UPLOAD
# ============================================================

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_file_upload(request):

    serializer = FileUploadSerializer(
        data=request.data,
    )

    if not serializer.is_valid():
        return Response(
            {
                "success": False,
                "errors": serializer.errors,
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    uploaded_file = serializer.validated_data["file"]
    

    try:

        # ----------------------------------------------------
        # Read original file
        # ----------------------------------------------------

        original_data = uploaded_file.read()

        # ----------------------------------------------------
        # Encrypt file using AES-256-GCM
        # ----------------------------------------------------

        encrypted_data, file_key, file_nonce = encrypt_file(
            original_data
        )

        # ----------------------------------------------------
        # Split encrypted data into chunks
        # ----------------------------------------------------

        chunks = split_data(encrypted_data)

        print(f"Encrypted file size: {len(encrypted_data)} bytes")
        print(f"Number of chunks: {len(chunks)}")
        print(f"Chunk sizes: {[len(chunk) for chunk in chunks]}")

        # ----------------------------------------------------
        # Protect the file encryption key
        # ----------------------------------------------------

        encrypted_key, key_nonce = protect_file_key(
            file_key
        )

        # ----------------------------------------------------
        # Upload encrypted chunks to provider nodes
        # ----------------------------------------------------

        chunk_records = []

        used_provider_ids = set()

        for chunk_index, chunk_data in enumerate(chunks):

            # ------------------------------------------------
            # Select provider for this chunk
            # ------------------------------------------------

            provider_node = select_provider_node_for_chunk(
                chunk_size=len(chunk_data),
                excluded_node_ids=used_provider_ids,
            )

            if not provider_node:

                return Response(
                    {
                        "success": False,
                        "message": (
                            f"No active provider node available "
                            f"for chunk {chunk_index}."
                        ),
                    },
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )

            # ------------------------------------------------
            # Mark provider as used
            # ------------------------------------------------

            used_provider_ids.add(
                provider_node.id
            )

            # ------------------------------------------------
            # Create chunk file
            # ------------------------------------------------

            chunk_file = io.BytesIO(
                chunk_data
            )

            chunk_file.name = (
                f"{uploaded_file.name}.chunk{chunk_index}"
            )

            # ------------------------------------------------
            # Upload chunk
            # ------------------------------------------------

            provider_result = upload_file_to_provider(
                provider_node=provider_node,
                file_obj=chunk_file,
                filename=chunk_file.name,
            )

            chunk_cid = provider_result["cid"]

            # ------------------------------------------------
            # Store chunk metadata temporarily
            # ------------------------------------------------

            chunk_records.append(
                {
                    "chunk_index": chunk_index,
                    "cid": chunk_cid,
                    "size": len(chunk_data),
                    "provider_node": provider_node,
                }
            )

            print(
                f"Uploaded chunk {chunk_index} "
                f"to provider {provider_node.id}: "
                f"{chunk_cid}"
            )

        # ----------------------------------------------------
        # Save metadata
        # ----------------------------------------------------

        cid = chunk_records[0]["cid"]

        saved_file = UploadedFile.objects.create(
            owner=request.user,
            provider_node=chunk_records[0]["provider_node"],
            original_filename=uploaded_file.name,
            cid=cid,
            file_size=uploaded_file.size,
            content_type=uploaded_file.content_type or "",
            encrypted_key=encrypted_key,
            key_nonce=key_nonce,
            file_nonce=file_nonce,
            is_encrypted=True,
        )

        # ----------------------------------------------------
        # Save chunk metadata
        # ----------------------------------------------------

        for chunk_record in chunk_records:

            FileChunk.objects.create(
                uploaded_file=saved_file,
                chunk_index=chunk_record["chunk_index"],
                cid=chunk_record["cid"],
                provider_node=chunk_record["provider_node"],
                chunk_size=chunk_record["size"],
            )

        # ----------------------------------------------------
        # Update consumer storage
        # ----------------------------------------------------

        profile = request.user.profile

        profile.storage_used += uploaded_file.size

        profile.save(
            update_fields=[
                "storage_used",
                "updated_at",
            ]
        )


        # ----------------------------------------------------
        # Update provider storage
        # ----------------------------------------------------

        provider_storage = {}

        for chunk_record in chunk_records:

            provider = chunk_record["provider_node"]

            if provider.id not in provider_storage:
                provider_storage[provider.id] = {
                    "provider": provider,
                    "size": 0,
                }

            provider_storage[provider.id]["size"] += (
                chunk_record["size"]
            )

        for provider_data in provider_storage.values():

            provider = provider_data["provider"]
            chunk_size = provider_data["size"]

            provider.storage_used += chunk_size

            provider.save(
                update_fields=[
                    "storage_used",
                    "updated_at",
                ]
            )

            provider_profile = provider.owner.profile

            provider_profile.storage_contributed += (
                chunk_size
            )

            provider_profile.save(
                update_fields=[
                    "storage_contributed",
                    "updated_at",
                ]
            )

        # ----------------------------------------------------
        # Serialize response
        # ----------------------------------------------------

        response_serializer = UploadedFileSerializer(
            saved_file,
            context={
                "request": request,
            },
        )

        return Response(
            {
                "success": True,
                "message": (
                    "File encrypted and uploaded successfully "
                    "to selected provider node."
                ),
                "file": response_serializer.data,
            },
            status=status.HTTP_201_CREATED,
        )

    except Exception as error:

        return Response(
            {
                "success": False,
                "message": f"IPFS upload failed: {error}",
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


# ============================================================
# FILE DETAIL
# ============================================================

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_file_detail(request, file_id):

    try:

        uploaded_file = UploadedFile.objects.get(
            id=file_id,
            owner=request.user,
        )

    except UploadedFile.DoesNotExist:

        return Response(
            {
                "success": False,
                "message": "File not found.",
            },
            status=status.HTTP_404_NOT_FOUND,
        )

    serializer = UploadedFileSerializer(
        uploaded_file,
        context={
            "request": request,
        },
    )

    return Response(
        {
            "success": True,
            "file": serializer.data,
        }
    )


# ============================================================
# FILE DOWNLOAD + DECRYPTION
# ============================================================

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_file_download(request, file_id):

    try:

        uploaded_file = UploadedFile.objects.get(
            id=file_id,
            owner=request.user,
        )

    except UploadedFile.DoesNotExist:

        return Response(
            {
                "success": False,
                "message": "File not found.",
            },
            status=status.HTTP_404_NOT_FOUND,
        )

    if not uploaded_file.provider_node:

        return Response(
            {
                "success": False,
                "message": "Provider node is not available.",
            },
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    try:

        # ----------------------------------------------------
        # Download all encrypted chunks from provider/IPFS
        # ----------------------------------------------------

        file_chunks = uploaded_file.chunks.order_by(
            "chunk_index"
        )

        chunks = []

        for file_chunk in file_chunks:

            chunk_data = download_file_from_provider(
                provider_node=file_chunk.provider_node,
                cid=file_chunk.cid,
            )

            chunks.append(chunk_data)

            print(
                f"Downloaded chunk {file_chunk.chunk_index}: "
                f"{len(chunk_data)} bytes"
            )

        # ----------------------------------------------------
        # Reconstruct encrypted file
        # ----------------------------------------------------

        file_content = combine_chunks(chunks)

        print(
            f"Reconstructed encrypted file: "
            f"{len(file_content)} bytes"
        )

        # ----------------------------------------------------
        # Decrypt the file
        # ----------------------------------------------------

        if uploaded_file.is_encrypted:

            file_content = decrypt_file(
                encrypted_data=file_content,
                encrypted_key=uploaded_file.encrypted_key,
                key_nonce=uploaded_file.key_nonce,
                file_nonce=uploaded_file.file_nonce,
            )

        # ----------------------------------------------------
        # Return original file
        # ----------------------------------------------------

        response = HttpResponse(
            file_content,
            content_type=(
                uploaded_file.content_type
                or "application/octet-stream"
            ),
        )

        response["Content-Disposition"] = (
            f'attachment; filename="{uploaded_file.original_filename}"'
        )

        return response

    except Exception as error:

        return Response(
            {
                "success": False,
                "message": f"File download failed: {error}",
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


# ============================================================
# FILE VIEW + DECRYPTION
# ============================================================

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_file_view(request, file_id):

    try:

        uploaded_file = UploadedFile.objects.get(
            id=file_id,
            owner=request.user,
        )

    except UploadedFile.DoesNotExist:

        return Response(
            {
                "success": False,
                "message": "File not found.",
            },
            status=status.HTTP_404_NOT_FOUND,
        )

    if not uploaded_file.provider_node:

        return Response(
            {
                "success": False,
                "message": "Provider node is not available.",
            },
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    try:

        # ----------------------------------------------------
        # Download encrypted data from provider/IPFS
        # ----------------------------------------------------

        file_content = download_file_from_provider(
            provider_node=uploaded_file.provider_node,
            cid=uploaded_file.cid,
        )

        # ----------------------------------------------------
        # Decrypt the file
        # ----------------------------------------------------

        if uploaded_file.is_encrypted:

            file_content = decrypt_file(
                encrypted_data=file_content,
                encrypted_key=uploaded_file.encrypted_key,
                key_nonce=uploaded_file.key_nonce,
                file_nonce=uploaded_file.file_nonce,
            )

        # ----------------------------------------------------
        # Return original file for viewing
        # ----------------------------------------------------

        response = HttpResponse(
            file_content,
            content_type=(
                uploaded_file.content_type
                or "application/octet-stream"
            ),
        )

        response["Content-Disposition"] = (
            f'inline; filename="{uploaded_file.original_filename}"'
        )

        return response

    except Exception as error:

        return Response(
            {
                "success": False,
                "message": f"File view failed: {error}",
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


# ============================================================
# FILE DELETE
# ============================================================

@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def api_file_delete(request, file_id):

    try:

        uploaded_file = UploadedFile.objects.get(
            id=file_id,
            owner=request.user,
        )

    except UploadedFile.DoesNotExist:

        return Response(
            {
                "success": False,
                "message": "File not found.",
            },
            status=status.HTTP_404_NOT_FOUND,
        )

    file_size = uploaded_file.file_size

    provider_node = uploaded_file.provider_node

    # --------------------------------------------------------
    # Update consumer storage
    # --------------------------------------------------------

    profile = request.user.profile

    profile.storage_used = max(
        0,
        profile.storage_used - file_size,
    )

    profile.save(
        update_fields=[
            "storage_used",
            "updated_at",
        ]
    )

    # --------------------------------------------------------
    # Update provider storage
    # --------------------------------------------------------

    if provider_node:

        provider_node.storage_used = max(
            0,
            provider_node.storage_used - file_size,
        )

        provider_node.save(
            update_fields=[
                "storage_used",
                "updated_at",
            ]
        )

    uploaded_file.delete()

    return Response(
        {
            "success": True,
            "message": "File record deleted successfully.",
        }
    )


# ============================================================
# BECOME PROVIDER
# ============================================================

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_become_provider(request):

    profile = request.user.profile

    if profile.role == "provider":

        serializer = UserSerializer(
            request.user
        )

        return Response(
            {
                "success": True,
                "message": "User is already a provider.",
                "user": serializer.data,
            }
        )

    profile.role = "provider"

    profile.save(
        update_fields=[
            "role",
            "updated_at",
        ]
    )

    serializer = UserSerializer(
        request.user
    )

    return Response(
        {
            "success": True,
            "message": "User upgraded to storage provider.",
            "user": serializer.data,
        }
    )


# ============================================================
# PROVIDER NODE
# ============================================================

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_provider_node(request):

    node = StorageNode.objects.filter(
        owner=request.user,
    ).first()

    if not node:

        return Response(
            {
                "success": False,
                "message": "No storage node registered.",
            },
            status=status.HTTP_404_NOT_FOUND,
        )

    serializer = StorageNodeSerializer(
        node
    )

    return Response(
        {
            "success": True,
            "node": serializer.data,
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_provider_node_register(request):

    profile = request.user.profile

    if profile.role != "provider":

        return Response(
            {
                "success": False,
                "message": "Only providers can register a storage node.",
            },
            status=status.HTTP_403_FORBIDDEN,
        )

    existing_node = StorageNode.objects.filter(
        owner=request.user,
    ).first()

    if existing_node:

        serializer = StorageNodeSerializer(
            existing_node
        )

        return Response(
            {
                "success": True,
                "message": "Storage node already exists.",
                "node": serializer.data,
            }
        )

    display_name = request.data.get(
        "display_name"
    )

    allocated_storage_gb = request.data.get(
        "allocated_storage_gb"
    )

    if not display_name:

        return Response(
            {
                "success": False,
                "message": "Display name is required.",
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:

        allocated_storage_gb = float(
            allocated_storage_gb
        )

        if allocated_storage_gb <= 0:
            raise ValueError

    except (TypeError, ValueError):

        return Response(
            {
                "success": False,
                "message": (
                    "Allocated storage must be "
                    "a positive number in GB."
                ),
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    allocated_storage_bytes = int(
        allocated_storage_gb
        * 1024
        * 1024
        * 1024
    )

    node = StorageNode.objects.create(
        owner=request.user,
        display_name=display_name,
        allocated_storage=allocated_storage_bytes,
    )

    serializer = StorageNodeSerializer(
        node
    )

    return Response(
        {
            "success": True,
            "message": "Storage node registered successfully.",
            "node": serializer.data,
        },
        status=status.HTTP_201_CREATED,
    )


# ============================================================
# NETWORK STATS
# ============================================================

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_network_stats(request):

    active_since = timezone.now() - timedelta(
        seconds=60
    )

    total_nodes = StorageNode.objects.count()

    online_nodes = StorageNode.objects.filter(
        last_heartbeat__gte=active_since,
    ).count()

    ipfs_connected_nodes = StorageNode.objects.filter(
        ipfs_status=True,
        last_heartbeat__gte=active_since,
    ).count()

    total_files = UploadedFile.objects.count()

    total_storage_used = sum(
        file.file_size
        for file in UploadedFile.objects.all()
    )

    return Response(
        {
            "success": True,
            "stats": {
                "total_nodes": total_nodes,
                "online_nodes": online_nodes,
                "offline_nodes": (
                    total_nodes - online_nodes
                ),
                "ipfs_connected_nodes": (
                    ipfs_connected_nodes
                ),
                "total_files": total_files,
                "total_storage_used": (
                    total_storage_used
                ),
                "total_storage_used_bytes": (
                    total_storage_used
                ),
                "total_storage_used_mb": round(
                    total_storage_used
                    / (1024 * 1024),
                    2,
                ),
            },
        }
    )


# ============================================================
# ADMIN STATS
# ============================================================

@api_view(["GET"])
@permission_classes([IsAdminUser])
def api_admin_stats(request):

    total_users = User.objects.count()

    total_consumers = UserProfile.objects.filter(
        role="consumer",
    ).count()

    total_providers = UserProfile.objects.filter(
        role="provider",
    ).count()

    total_nodes = StorageNode.objects.count()

    total_files = UploadedFile.objects.count()

    total_storage_used = sum(
        file.file_size
        for file in UploadedFile.objects.all()
    )

    return Response(
        {
            "success": True,
            "stats": {
                "total_users": total_users,
                "total_consumers": total_consumers,
                "total_providers": total_providers,
                "total_nodes": total_nodes,
                "total_files": total_files,
                "total_storage_used_bytes": (
                    total_storage_used
                ),
                "total_storage_used_mb": round(
                    total_storage_used
                    / (1024 * 1024),
                    2,
                ),
            },
        }
    )