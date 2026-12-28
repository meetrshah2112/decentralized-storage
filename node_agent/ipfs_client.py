import json

import requests

IPFS_API = "http://127.0.0.1:5001/api/v0"


def ipfs_available():
    try:
        response = requests.post(
            f"{IPFS_API}/version",
            timeout=5,
        )

        return response.status_code == 200

    except requests.RequestException:
        return False


def get_peer_id():
    try:
        response = requests.post(
            f"{IPFS_API}/id",
            timeout=5,
        )

        if response.status_code != 200:
            return None

        return response.json()["ID"]

    except requests.RequestException:
        return None


def get_version():
    try:
        response = requests.post(
            f"{IPFS_API}/version",
            timeout=5,
        )

        if response.status_code != 200:
            return None

        return response.json()["Version"]

    except requests.RequestException:
        return None


def add_file_to_ipfs(file_storage):
    try:
        response = requests.post(
            f"{IPFS_API}/add",
            files={
                "file": (
                    file_storage.filename,
                    file_storage.stream,
                )
            },
            timeout=120,
        )

        response.raise_for_status()

        return response.json()

    except requests.RequestException as error:
        raise Exception(f"IPFS add failed: {error}")


def get_file_from_ipfs(cid):
    try:
        response = requests.post(
            f"{IPFS_API}/cat",
            params={
                "arg": cid,
            },
            timeout=120,
        )

        response.raise_for_status()

        return response.content

    except requests.RequestException as error:
        raise Exception(f"IPFS cat failed: {error}")


def ipfs_command(command, params):
    response = requests.post(
        f"{IPFS_API}/{command}",
        params=params,
        timeout=120,
    )

    if response.status_code != 200:
        try:
            message = response.json()["Message"]
        except (ValueError, KeyError):
            message = f"status {response.status_code}"

        raise Exception(f"IPFS {command} failed: {message}")

    return response


def delete_from_ipfs(cid):
    """
    Unpin a file and remove its blocks from disk.

    Only this file's blocks are touched. A full garbage collection would also
    clear unrelated cached data from the provider's IPFS node.
    """

    try:
        ipfs_command("pin/rm", {"arg": cid})

    except Exception as error:
        # Already unpinned, for example by an earlier attempt.
        if "not pinned" not in str(error):
            raise

    # Offline, so that missing blocks are not fetched from the network.
    try:
        response = ipfs_command(
            "refs",
            {
                "arg": cid,
                "recursive": "true",
                "unique": "true",
                "offline": "true",
            },
        )
        lines = [json.loads(line) for line in response.text.splitlines() if line]
        blocks = [line["Ref"] for line in lines if line.get("Ref")]

    except Exception as error:
        if "not found" not in str(error):
            raise

        blocks = []

    # The root goes last, so an interrupted deletion can be repeated.
    blocks.append(cid)

    for start in range(0, len(blocks), 100):
        response = ipfs_command(
            "block/rm",
            {
                "arg": blocks[start:start + 100],
                "force": "true",
            },
        )

        for line in response.text.splitlines():
            error = json.loads(line).get("Error") if line else None

            # A block that is still pinned belongs to another file too.
            if error and "pinned" not in error:
                raise Exception(f"IPFS block/rm failed: {error}")
