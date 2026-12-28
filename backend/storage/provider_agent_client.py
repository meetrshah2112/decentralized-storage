import requests


class ProviderAgentError(Exception):
    pass


def auth_headers(provider_node):
    """The node token is shared only by the backend and that node's agent."""

    return {"Authorization": f"Bearer {provider_node.node_token}"}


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
            headers=auth_headers(provider_node),
            timeout=120,
        )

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
            headers=auth_headers(provider_node),
            timeout=120,
        )

        response.raise_for_status()

        result = response.json()

        if not result.get("success"):
            raise ProviderAgentError(result.get("message", "Provider upload failed."))

        return result

    except requests.RequestException as error:
        raise ProviderAgentError(f"Provider Agent upload failed: {error}") from error
