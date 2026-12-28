import requests

from django.conf import settings

# Seconds to connect (short, so another copy can be tried) and to respond.
TIMEOUT = (5, 60)


class ProviderAgentError(Exception):
    pass


class ContentMissing(ProviderAgentError):
    """The node works but no longer has the content."""


def auth_headers(provider_node):
    """The node token is shared only by the backend and that node's agent."""

    return {"Authorization": f"Bearer {provider_node.node_token}"}


def request_options(provider_node):
    if settings.REQUIRE_HTTPS and not provider_node.agent_api_url.startswith(
        "https://"
    ):
        raise ProviderAgentError("The provider node does not use HTTPS.")

    return {
        "headers": auth_headers(provider_node),
        "timeout": TIMEOUT,
        "verify": settings.AGENT_CA_FILE or True,
        # A redirect could lead away from the registered agent.
        "allow_redirects": False,
    }


def download_file_from_provider(provider_node, cid):
    if not provider_node.agent_api_url:
        raise ProviderAgentError("Provider node does not have an agent API URL.")

    download_url = f"{provider_node.agent_api_url.rstrip('/')}/download/"

    try:
        response = requests.get(
            download_url,
            params={
                "cid": cid,
            },
            **request_options(provider_node),
        )

        if response.status_code == 404:
            raise ContentMissing("The provider node no longer has this content.")

        response.raise_for_status()

        return response.content

    except requests.RequestException as error:
        raise ProviderAgentError(f"Provider Agent download failed: {error}") from error


def upload_file_to_provider(provider_node, file_obj, filename):
    if not provider_node.agent_api_url:
        raise ProviderAgentError("Selected provider node does not have an agent API URL.")

    upload_url = f"{provider_node.agent_api_url.rstrip('/')}/upload/"

    try:
        files = {
            "file": (
                filename,
                file_obj,
            )
        }

        data = {
            "node_uuid": str(provider_node.node_uuid),
        }

        response = requests.post(
            upload_url,
            files=files,
            data=data,
            **request_options(provider_node),
        )

        response.raise_for_status()

        result = response.json()

        if not result.get("success") or not result.get("cid"):
            raise ProviderAgentError(result.get("message", "Provider upload failed."))

        return result

    except requests.RequestException as error:
        raise ProviderAgentError(f"Provider Agent upload failed: {error}") from error
