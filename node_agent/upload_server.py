import hmac
import re
from functools import wraps

from flask import Flask, jsonify, request, Response
from cheroot.ssl.builtin import BuiltinSSLAdapter
from cheroot.wsgi import Server

from config import (
    AGENT_CERT_FILE,
    AGENT_HOST,
    AGENT_KEY_FILE,
    AGENT_PORT,
    NODE_TOKEN,
)

from ipfs_client import (
    NotStored,
    ipfs_available,
    get_peer_id,
    get_version,
    add_file_to_ipfs,
    get_file_from_ipfs,
)

app = Flask(__name__)

# The backend sends chunks of 4 MB.
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024


def require_node_token(view):
    """
    Accept only the backend, which knows this node's token.
    """

    @wraps(view)
    def wrapper(*args, **kwargs):
        expected = f"Bearer {NODE_TOKEN}".encode()
        received = request.headers.get("Authorization", "").encode()

        if not NODE_TOKEN or not hmac.compare_digest(received, expected):
            return (
                jsonify(
                    {
                        "success": False,
                        "message": "Invalid or missing node token.",
                    }
                ),
                401,
            )

        return view(*args, **kwargs)

    return wrapper


@app.route("/health/", methods=["GET"])
def health():
    return jsonify(
        {
            "success": True,
            "message": "Node Agent is running.",
            "ipfs_status": ipfs_available(),
            "ipfs_peer_id": get_peer_id(),
            "ipfs_version": get_version(),
        }
    )


@app.route("/upload/", methods=["POST"])
@require_node_token
def upload():
    if "file" not in request.files:
        return (
            jsonify(
                {
                    "success": False,
                    "message": "No file provided.",
                }
            ),
            400,
        )

    uploaded_file = request.files["file"]

    try:
        ipfs_result = add_file_to_ipfs(uploaded_file)

        return jsonify(
            {
                "success": True,
                "message": "File uploaded to provider IPFS.",
                "cid": ipfs_result["Hash"],
                "name": ipfs_result.get("Name", uploaded_file.filename),
                "size": ipfs_result.get("Size"),
            }
        )

    except Exception as error:
        return (
            jsonify(
                {
                    "success": False,
                    "message": str(error),
                }
            ),
            500,
        )


@app.route("/download/", methods=["GET"])
@require_node_token
def download():
    cid = request.args.get("cid")

    if not cid:
        return (
            jsonify(
                {
                    "success": False,
                    "message": "CID is required.",
                }
            ),
            400,
        )

    # Plain CIDs only, not IPNS names or paths.
    if not re.fullmatch(r"[A-Za-z0-9]+", cid):
        return (
            jsonify(
                {
                    "success": False,
                    "message": "Invalid CID.",
                }
            ),
            400,
        )

    try:
        file_content = get_file_from_ipfs(cid)

        return Response(
            file_content,
            mimetype="application/octet-stream",
        )

    except NotStored as error:
        return (
            jsonify(
                {
                    "success": False,
                    "message": str(error),
                }
            ),
            404,
        )

    except Exception as error:
        return (
            jsonify(
                {
                    "success": False,
                    "message": str(error),
                }
            ),
            500,
        )


def run_upload_server():
    server = Server((AGENT_HOST, AGENT_PORT), app)

    if AGENT_CERT_FILE:
        server.ssl_adapter = BuiltinSSLAdapter(AGENT_CERT_FILE, AGENT_KEY_FILE)

    server.start()
