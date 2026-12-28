import uuid

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.http import JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse_lazy
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .forms import (
    RegistrationForm,
    StorageNodeForm,
    FileUploadForm,
)
from .models import StorageNode, UploadedFile
from .services import (
    NoProviderAvailable,
    file_response,
    files_with_locations,
    remove_file,
    store_file,
    sync_deletions,
)


class CustomLoginView(LoginView):
    template_name = "registration/login.html"
    redirect_authenticated_user = True

    def get_success_url(self):
        profile = self.request.user.profile

        if profile.role == "provider":
            return reverse_lazy("provider_dashboard")

        return reverse_lazy("consumer_dashboard")


def serve_file(request, file_id, as_attachment):
    uploaded_file = get_object_or_404(
        UploadedFile,
        id=file_id,
        owner=request.user,
        status=UploadedFile.READY,
    )

    try:
        return file_response(uploaded_file, as_attachment)

    except Exception as error:
        messages.error(
            request,
            f"Could not retrieve the file: {error}",
        )
        return redirect("consumer_dashboard")


@login_required
def download_file(request, file_id):
    return serve_file(request, file_id, as_attachment=True)


@login_required
def view_file(request, file_id):
    return serve_file(request, file_id, as_attachment=False)


@login_required
@require_POST
def delete_file(request, file_id):
    uploaded_file = get_object_or_404(
        UploadedFile,
        id=file_id,
        owner=request.user,
        status=UploadedFile.READY,
    )

    remove_file(uploaded_file)

    messages.success(
        request,
        f"{uploaded_file.original_filename} was deleted.",
    )
    return redirect("consumer_dashboard")


@login_required
def become_provider(request):

    profile = request.user.profile

    if profile.role == "provider":
        return redirect("provider_dashboard")

    if request.method == "POST":
        profile.role = "provider"
        profile.save(
            update_fields=[
                "role",
                "updated_at",
            ]
        )

        messages.success(
            request,
            "You are now registered as a storage provider. Please register your storage node.",
        )

        return redirect("register_storage_node")

    return redirect("consumer_dashboard")


def register(request):

    if request.user.is_authenticated:
        return redirect("home")

    if request.method == "POST":
        form = RegistrationForm(request.POST)

        if form.is_valid():
            form.save()

            messages.success(
                request, "Account created successfully. You can now log in."
            )

            return redirect("login")

    else:
        form = RegistrationForm()

    return render(
        request,
        "registration/register.html",
        {"form": form},
    )


@login_required
def home(request):

    if request.user.profile.role == "provider":
        return redirect("provider_dashboard")

    return redirect("consumer_dashboard")

@csrf_exempt
@require_POST
def heartbeat(request):

    if settings.REQUIRE_HTTPS and not request.is_secure():
        return JsonResponse(
            {
                "success": False,
                "message": "HTTPS is required.",
            },
            status=403,
        )

    node_uuid = request.POST.get("node_uuid")
    node_token = request.POST.get("node_token")

    if not node_token:
        return JsonResponse(
            {
                "success": False,
                "message": "Node token is required.",
            },
            status=401,
        )

    try:
        node = StorageNode.objects.get(
            node_token=node_token,
        )

    except StorageNode.DoesNotExist:

        return JsonResponse(
            {
                "success": False,
                "message": "Invalid node token.",
            },
            status=401,
        )

    # The token identifies the registered node.
    # The UUID comes from the Node Agent and is stored automatically.
    if node_uuid:
        try:
            incoming_uuid = uuid.UUID(node_uuid)

            # Protect against another machine attempting to use
            # an already-paired node token.
            if node.node_uuid != incoming_uuid:

                existing_node = StorageNode.objects.filter(
                    node_uuid=incoming_uuid,
                ).exclude(
                    id=node.id,
                ).exists()

                if existing_node:
                    return JsonResponse(
                        {
                            "success": False,
                            "message": "This node UUID is already registered to another node.",
                        },
                        status=409,
                    )

                node.node_uuid = incoming_uuid

        except (ValueError, AttributeError):

            return JsonResponse(
                {
                    "success": False,
                    "message": "Invalid node UUID.",
                },
                status=400,
            )

    agent_api_url = request.POST.get("agent_api_url", "")

    try:
        available_storage = int(request.POST.get("available_storage", 0))
        total_storage = int(request.POST.get("total_storage", 0))

        if available_storage < 0 or total_storage < 0:
            raise ValueError

        if agent_api_url:
            schemes = ["https"] if settings.REQUIRE_HTTPS else ["http", "https"]
            URLValidator(schemes=schemes)(agent_api_url)

    except (ValueError, ValidationError):

        return JsonResponse(
            {
                "success": False,
                "message": "Invalid storage figures or Agent URL.",
            },
            status=400,
        )

    node.available_storage = available_storage
    node.total_storage = total_storage
    node.agent_api_url = agent_api_url

    node.last_heartbeat = timezone.now()
    node.is_online = True

    node.operating_system = request.POST.get(
        "operating_system",
        "",
    )

    node.agent_version = request.POST.get(
        "agent_version",
        "0.1.0",
    )

    node.ipfs_status = (
        request.POST.get("ipfs_status") == "True"
    )

    if node.ipfs_status:
        node.last_healthy_at = node.last_heartbeat

    node.ipfs_peer_id = request.POST.get(
        "ipfs_peer_id",
        "",
    )

    node.ipfs_version = request.POST.get(
        "ipfs_version",
        "",
    )

    node.status = "active"

    # storage_used is left out so that a heartbeat cannot overwrite the total
    # of an upload that finishes at the same moment.
    node.save(
        update_fields=[
            "node_uuid",
            "available_storage",
            "total_storage",
            "agent_api_url",
            "last_heartbeat",
            "last_healthy_at",
            "is_online",
            "operating_system",
            "agent_version",
            "ipfs_status",
            "ipfs_peer_id",
            "ipfs_version",
            "status",
            "updated_at",
        ]
    )

    return JsonResponse(
        {
            "success": True,
            "message": "Heartbeat received.",
            "node_uuid": str(node.node_uuid),
            "agent_api_url": node.agent_api_url,
            "delete_cids": sync_deletions(
                node,
                request.POST.getlist("deleted_cids"),
            ),
        }
    )

@login_required
def consumer_dashboard(request):
    if request.method == "POST":
        form = FileUploadForm(request.POST, request.FILES)

        if form.is_valid():
            try:
                store_file(request.user, form.cleaned_data["file"])

                messages.success(
                    request,
                    "File encrypted and uploaded successfully.",
                )
                return redirect("consumer_dashboard")

            except NoProviderAvailable as error:
                messages.error(request, str(error))
                return redirect("consumer_dashboard")

            except Exception as error:
                messages.error(request, f"File upload failed: {error}")

    else:
        form = FileUploadForm()

    uploaded_files = files_with_locations(request.user)

    return render(
        request,
        "storage/consumer_dashboard.html",
        {
            "form": form,
            "uploaded_files": uploaded_files,
        },
    )


@login_required
def provider_dashboard(request):

    node = StorageNode.objects.filter(owner=request.user).first()

    return render(
        request,
        "storage/provider_dashboard.html",
        {
            "node": node,
            "backend_url": f"{request.scheme}://{request.get_host()}",
        },
    )


@login_required
def register_storage_node(request):

    profile = request.user.profile

    if profile.role != "provider":
        messages.error(request, "Only providers can register storage nodes.")
        return redirect("consumer_dashboard")

    if StorageNode.objects.filter(owner=request.user).exists():
        messages.info(request, "You have already registered a storage node.")
        return redirect("provider_dashboard")

    if request.method == "POST":

        form = StorageNodeForm(request.POST)

        if form.is_valid():

            node = form.save(commit=False)
            node.owner = request.user
            node.save()

            messages.success(
            request,
            "Storage node registered successfully.",
            )

            return redirect("provider_dashboard")

    else:

        form = StorageNodeForm()

    return render(
        request,
        "storage/register_storage_node.html",
        {
            "form": form,
        },
    )
