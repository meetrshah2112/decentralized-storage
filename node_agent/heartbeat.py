import requests

from config import (
    BACKEND_CA_FILE,
    BACKEND_URL,
    NODE_UUID,
    NODE_TOKEN,
    get_agent_public_url,
)

from ipfs_client import delete_from_ipfs
from utils import get_system_info


# Deleted here but not yet confirmed to the backend.
deleted_cids = set()


def delete_requested(cids):

    for cid in cids:

        try:
            delete_from_ipfs(cid)
            deleted_cids.add(cid)
            print(f"Deleted       : {cid}")

        except Exception as error:
            # The backend asks again with the next heartbeat.
            print(f"Delete failed : {cid} ({error})")


def send_heartbeat():

    url = f"{BACKEND_URL}/api/heartbeat/"

    agent_public_url = get_agent_public_url()

    confirming = list(deleted_cids)

    payload = {
        "node_uuid": NODE_UUID,
        "node_token": NODE_TOKEN,
        "agent_api_url": agent_public_url,
        "deleted_cids": confirming,
        **get_system_info(),
    }

    print()
    print("=" * 60)
    print("Sending heartbeat")
    print("=" * 60)
    print(f"Node UUID     : {NODE_UUID}")
    print(f"Agent URL     : {agent_public_url}")
    print(f"Backend       : {BACKEND_URL}")

    try:

        response = requests.post(
            url,
            data=payload,
            timeout=10,
            verify=BACKEND_CA_FILE or True,
            allow_redirects=False,
        )

        print(f"Status Code   : {response.status_code}")

        if response.is_redirect:
            print("BACKEND_URL must be the backend's https:// address.")
            return

        try:
            result = response.json()

        except ValueError:
            print(
                "Response      :",
                response.text,
            )
            return

        print("Response      :", result.get("message"))

        if response.ok:
            deleted_cids.difference_update(confirming)
            delete_requested(result.get("delete_cids", []))

    except requests.exceptions.RequestException as error:

        print("Heartbeat Failed")
        print(error)
