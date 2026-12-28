import os
import platform
import psutil

from ipfs_client import (
    ipfs_available,
    get_peer_id,
    get_version,
)


def get_system_info():
    # Measure the drive that holds the IPFS data.
    ipfs_path = os.path.expanduser(os.getenv("IPFS_PATH") or "~/.ipfs")
    disk = psutil.disk_usage(
        ipfs_path if os.path.exists(ipfs_path) else os.path.expanduser("~")
    )

    is_ipfs_running = ipfs_available()

    return {
        "available_storage": disk.free,
        "total_storage": disk.total,
        "operating_system": platform.system(),
        "agent_version": "0.1.0",
        "ipfs_status": is_ipfs_running,
        "ipfs_peer_id": get_peer_id() if is_ipfs_running else "",
        "ipfs_version": get_version() if is_ipfs_running else "",
    }
