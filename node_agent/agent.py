import sys
import threading
import time

from heartbeat import send_heartbeat

from config import (
    AGENT_CERT_FILE,
    AGENT_KEY_FILE,
    BACKEND_URL,
    NODE_TOKEN,
    HEARTBEAT_INTERVAL,
    get_agent_public_url,
)

from ipfs_client import (
    ipfs_available,
    get_peer_id,
    get_version,
)

from upload_server import run_upload_server


def heartbeat_loop():

    while True:

        # One bad heartbeat must not take the node offline for good.
        try:
            send_heartbeat()

        except Exception as error:
            print(f"Heartbeat error: {error}")

        print("-" * 50)

        time.sleep(
            HEARTBEAT_INTERVAL
        )


def main():

    if not BACKEND_URL or not NODE_TOKEN:
        sys.exit(
            "BACKEND_URL and NODE_TOKEN must be set in node_agent/.env. "
            "Copy them from your Provider dashboard."
        )

    if bool(AGENT_CERT_FILE) != bool(AGENT_KEY_FILE):
        sys.exit("Set both AGENT_CERT_FILE and AGENT_KEY_FILE, or neither.")

    print("=" * 50)
    print("Decentralized Storage Node Agent")
    print("=" * 50)

    print(
        f"Heartbeat every {HEARTBEAT_INTERVAL} seconds"
    )

    print(
        f"Agent API URL : {get_agent_public_url()}"
    )

    print(
        f"IPFS Running  : {ipfs_available()}"
    )

    print(
        f"Peer ID       : {get_peer_id()}"
    )

    print(
        f"IPFS Version  : {get_version()}"
    )

    print()

    server_thread = threading.Thread(
        target=run_upload_server,
        daemon=True,
    )

    server_thread.start()

    heartbeat_loop()


if __name__ == "__main__":
    main()
