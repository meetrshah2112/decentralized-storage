from datetime import timedelta

from django.contrib.auth.models import User
from django.utils import timezone

from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated, IsAdminUser
from rest_framework.response import Response

from .encryption import DecryptionError
from .provider_agent_client import ProviderAgentError
from .services import (
    NoProviderAvailable,
    file_response,
    remove_file,
    store_file,
)

from .models import (
    StorageNode,
    UploadedFile,
    UserProfile,
    generate_node_token,
)

from .serializers import (
    UserSerializer,
    RegisterSerializer,
    LoginSerializer,
    UploadedFileSerializer,
    FileUploadSerializer,
    StorageNodeSerializer,
)


def error_response(message, status_code):

    return Response(
        {
            "success": False,
            "message": message,
        },
        status=status_code,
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

    try:
        saved_file = store_file(
            request.user,
            serializer.validated_data["file"],
        )

    except NoProviderAvailable as error:
        return error_response(
            str(error),
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    except ProviderAgentError as error:
        return error_response(
            f"File upload failed: {error}",
            status.HTTP_502_BAD_GATEWAY,
        )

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
# FILE DOWNLOAD / VIEW + DECRYPTION
# ============================================================

def serve_file(request, file_id, as_attachment):

    uploaded_file = UploadedFile.objects.filter(
        id=file_id,
        owner=request.user,
    ).first()

    if not uploaded_file:
        return error_response(
            "File not found.",
            status.HTTP_404_NOT_FOUND,
        )

    if not uploaded_file.provider_node:
        return error_response(
            "Provider node is not available.",
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    try:
        return file_response(uploaded_file, as_attachment)

    except ProviderAgentError as error:
        return error_response(
            f"Could not retrieve the file: {error}",
            status.HTTP_502_BAD_GATEWAY,
        )

    except DecryptionError as error:
        return error_response(
            f"Could not decrypt the file: {error}",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_file_download(request, file_id):

    return serve_file(request, file_id, as_attachment=True)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_file_view(request, file_id):

    return serve_file(request, file_id, as_attachment=False)


# ============================================================
# FILE DELETE
# ============================================================

@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def api_file_delete(request, file_id):

    uploaded_file = UploadedFile.objects.filter(
        id=file_id,
        owner=request.user,
    ).first()

    if not uploaded_file:
        return error_response(
            "File not found.",
            status.HTTP_404_NOT_FOUND,
        )

    remove_file(uploaded_file)

    return Response(
        {
            "success": True,
            "message": "File deleted successfully.",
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
# PROVIDER NODE TOKEN
# ============================================================

@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def api_provider_node_token(request):
    """
    GET returns the token the owner's Node Agent needs.
    POST replaces it, which disconnects any agent using the old one.
    """

    node = StorageNode.objects.filter(
        owner=request.user,
    ).first()

    if not node:
        return error_response(
            "No storage node registered.",
            status.HTTP_404_NOT_FOUND,
        )

    if request.method == "POST":
        node.node_token = generate_node_token()
        node.save(
            update_fields=[
                "node_token",
                "updated_at",
            ]
        )

    return Response(
        {
            "success": True,
            "node_token": node.node_token,
        },
        headers={
            "Cache-Control": "no-store",
        },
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
