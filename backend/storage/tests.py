from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .encryption import (
    DecryptionError,
    decrypt_file,
    encrypt_file,
    protect_file_key,
)
from .models import PendingDeletion, StorageNode, UploadedFile
from .provider_agent_client import ProviderAgentError, auth_headers
from .services import inline_content_type

GB = 1024**3
CONTENT = b"hello shardize"


class FakeProvider:
    """Stands in for a Node Agent and remembers what it was sent."""

    def __init__(self):
        self.stored = {}

    def upload(self, provider_node, file_obj, filename):
        cid = f"Qm{len(self.stored)}"
        self.stored[cid] = file_obj.read()
        return {"success": True, "cid": cid}

    def download(self, provider_node, cid):
        return self.stored[cid]


# The real password hasher is slow on purpose; tests need not wait for it.
@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]
)
class StorageTestCase(TestCase):

    def setUp(self):
        self.consumer = User.objects.create_user("alice", "a@example.com", "pw")
        self.owner = User.objects.create_user("bob", "b@example.com", "pw")
        self.owner.profile.role = "provider"
        self.owner.profile.save()

        self.node = StorageNode.objects.create(
            owner=self.owner,
            display_name="Node",
            allocated_storage=GB,
            available_storage=10 * GB,
            total_storage=100 * GB,
            ipfs_status=True,
            last_heartbeat=timezone.now(),
            agent_api_url="http://192.168.1.5:9001",
        )

        self.provider = FakeProvider()
        for name in ("upload", "download"):
            target = {
                "upload": "storage.services.upload_file_to_provider",
                "download": "storage.services.download_file_from_provider",
            }[name]
            patcher = patch(target, side_effect=getattr(self.provider, name))
            patcher.start()
            self.addCleanup(patcher.stop)

        self.api = self.client_for(self.consumer)

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def upload(self, name="note.txt", content=CONTENT, content_type="text/plain"):
        return self.api.post(
            "/api/files/upload/",
            {"file": SimpleUploadedFile(name, content, content_type)},
        )

    def heartbeat(self, **data):
        return self.client.post(
            "/api/heartbeat/",
            {
                "node_token": self.node.node_token,
                "agent_api_url": "http://192.168.1.5:9001",
                "available_storage": 10 * GB,
                "total_storage": 100 * GB,
                "ipfs_status": "True",
                **data,
            },
        )


class FileApiTests(StorageTestCase):

    def test_round_trip_stores_only_ciphertext(self):
        response = self.upload()

        self.assertEqual(response.status_code, 201)
        self.assertNotIn(CONTENT, b"".join(self.provider.stored.values()))

        file_id = response.data["file"]["id"]
        download = self.api.get(f"/api/files/{file_id}/download/")
        self.assertEqual(download.content, CONTENT)

    def test_usage_totals_follow_upload_and_delete(self):
        file_id = self.upload().data["file"]["id"]

        self.consumer.profile.refresh_from_db()
        self.node.refresh_from_db()
        self.assertEqual(self.consumer.profile.storage_used, len(CONTENT))
        self.assertEqual(self.node.storage_used, len(CONTENT))

        self.api.delete(f"/api/files/{file_id}/delete/")

        self.consumer.profile.refresh_from_db()
        self.node.refresh_from_db()
        self.assertEqual(self.consumer.profile.storage_used, 0)
        self.assertEqual(self.node.storage_used, 0)

    def test_other_users_cannot_reach_a_file(self):
        file_id = self.upload().data["file"]["id"]
        other = self.client_for(self.owner)

        for response in (
            other.get(f"/api/files/{file_id}/"),
            other.get(f"/api/files/{file_id}/download/"),
            other.get(f"/api/files/{file_id}/view/"),
            other.delete(f"/api/files/{file_id}/delete/"),
        ):
            self.assertEqual(response.status_code, 404)

        self.assertTrue(UploadedFile.objects.filter(id=file_id).exists())

    def test_non_ascii_and_quoted_filenames(self):
        for name in ("ફાઇલ.txt", 'a"b.txt'):
            with self.subTest(name=name):
                file_id = self.upload(name=name).data["file"]["id"]
                UploadedFile.objects.filter(id=file_id).update(
                    original_filename=name,
                )
                header = self.api.get(f"/api/files/{file_id}/download/")[
                    "Content-Disposition"
                ]
                self.assertIn(
                    "filename*=utf-8''" if not name.isascii() else r"a\"b.txt",
                    header,
                )

    def test_html_is_not_rendered_when_viewed(self):
        file_id = self.upload("x.html", b"<script>", "text/html").data["file"]["id"]
        response = self.api.get(f"/api/files/{file_id}/view/")

        self.assertTrue(response["Content-Type"].startswith("text/plain"))

    def test_inline_types(self):
        for given, expected in {
            "image/png": "image/png",
            "application/pdf": "application/pdf",
            "image/svg+xml": "text/plain; charset=utf-8",
            "TEXT/HTML; charset=x": "text/plain; charset=utf-8",
            "application/zip": "application/octet-stream",
        }.items():
            self.assertEqual(inline_content_type(given), expected)

    def test_no_provider(self):
        StorageNode.objects.update(
            last_heartbeat=timezone.now() - timedelta(minutes=5),
        )
        self.assertEqual(self.upload().status_code, 503)

    def test_provider_failure_is_reported(self):
        with patch(
            "storage.services.upload_file_to_provider",
            side_effect=ProviderAgentError("down"),
        ):
            response = self.upload()

        self.assertEqual(response.status_code, 502)
        self.assertFalse(UploadedFile.objects.exists())

    def test_failed_save_queues_cleanup(self):
        with patch.object(
            UploadedFile.objects, "create", side_effect=RuntimeError
        ), self.assertRaises(RuntimeError):
            self.upload()

        self.assertEqual(PendingDeletion.objects.get().cid, "Qm0")


class DeletionTests(StorageTestCase):

    def test_deletion_is_sent_until_confirmed(self):
        response = self.upload()
        cid = response.data["file"]["cid"]
        self.assertEqual(self.heartbeat().json()["delete_cids"], [])

        self.api.delete(f"/api/files/{response.data['file']['id']}/delete/")

        self.assertEqual(self.heartbeat().json()["delete_cids"], [cid])
        self.assertEqual(self.heartbeat().json()["delete_cids"], [cid])
        self.assertEqual(
            self.heartbeat(deleted_cids=[cid]).json()["delete_cids"],
            [],
        )
        self.assertFalse(PendingDeletion.objects.exists())

    def test_shared_cid_is_kept(self):
        records = [
            UploadedFile.objects.create(
                owner=self.consumer,
                provider_node=self.node,
                original_filename="old.txt",
                cid="QmShared",
            )
            for _ in range(2)
        ]

        self.api.delete(f"/api/files/{records[0].id}/delete/")
        self.assertEqual(self.heartbeat().json()["delete_cids"], [])

        self.api.delete(f"/api/files/{records[1].id}/delete/")
        self.assertEqual(self.heartbeat().json()["delete_cids"], ["QmShared"])


class HeartbeatTests(StorageTestCase):

    def test_bad_input_is_rejected(self):
        for bad in (
            {"available_storage": "abc"},
            {"total_storage": "-1"},
            {"agent_api_url": "file:///etc/passwd"},
            {"node_uuid": "nope"},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self.heartbeat(**bad).status_code, 400)

    def test_wrong_token(self):
        self.assertEqual(self.heartbeat(node_token="wrong").status_code, 401)


class NodeTokenTests(StorageTestCase):

    url = "/api/provider/node/token/"

    def test_owner_can_read_and_replace(self):
        api = self.client_for(self.owner)
        old = self.node.node_token

        self.assertEqual(api.get(self.url).data["node_token"], old)

        new = api.post(self.url).data["node_token"]
        self.assertNotEqual(new, old)
        self.assertEqual(self.heartbeat().status_code, 401)

        self.node.refresh_from_db()
        self.assertEqual(self.node.node_token, new)
        self.assertEqual(self.heartbeat().status_code, 200)

    def test_token_is_not_exposed_elsewhere(self):
        self.assertEqual(self.api.get(self.url).status_code, 404)
        self.assertEqual(APIClient().get(self.url).status_code, 401)

        node = self.client_for(self.owner).get("/api/provider/node/").data["node"]
        self.assertNotIn("node_token", node)

    def test_backend_sends_token_to_agent(self):
        self.assertEqual(
            auth_headers(self.node),
            {"Authorization": f"Bearer {self.node.node_token}"},
        )


class MasterKeyTests(StorageTestCase):

    def encrypted_with(self, secret):
        with override_settings(ENCRYPTION_MASTER_KEY=secret):
            data, file_key, file_nonce = encrypt_file(CONTENT)
            encrypted_key, key_nonce = protect_file_key(file_key)
        return data, encrypted_key, key_nonce, file_nonce

    def test_legacy_secret_and_rewrap(self):
        data, encrypted_key, key_nonce, file_nonce = self.encrypted_with("old")
        record = UploadedFile.objects.create(
            owner=self.consumer,
            original_filename="old.txt",
            cid="QmOld",
            encrypted_key=encrypted_key,
            key_nonce=key_nonce,
            file_nonce=file_nonce,
            is_encrypted=True,
        )

        with override_settings(
            ENCRYPTION_MASTER_KEY="new", ENCRYPTION_LEGACY_SECRETS=[]
        ):
            with self.assertRaises(DecryptionError):
                decrypt_file(data, encrypted_key, key_nonce, file_nonce)

            with self.assertRaises(CommandError):
                call_command("rewrap_file_keys", stdout=StringIO())

        with override_settings(
            ENCRYPTION_MASTER_KEY="new", ENCRYPTION_LEGACY_SECRETS=["old"]
        ):
            self.assertEqual(
                decrypt_file(data, encrypted_key, key_nonce, file_nonce),
                CONTENT,
            )
            call_command("rewrap_file_keys", stdout=StringIO())

        record.refresh_from_db()

        with override_settings(
            ENCRYPTION_MASTER_KEY="new", ENCRYPTION_LEGACY_SECRETS=[]
        ):
            self.assertEqual(
                decrypt_file(
                    data, record.encrypted_key, record.key_nonce, file_nonce
                ),
                CONTENT,
            )

    def test_tampered_content(self):
        with override_settings(ENCRYPTION_MASTER_KEY="k"):
            data, *rest = self.encrypted_with("k")
            with self.assertRaises(DecryptionError):
                decrypt_file(data[:-1] + bytes([data[-1] ^ 1]), *rest)


class WebTests(StorageTestCase):

    def test_upload_view_delete(self):
        self.client.force_login(self.consumer)

        self.client.post(
            "/consumer/dashboard/",
            {"file": SimpleUploadedFile("n.txt", CONTENT, "text/plain")},
        )
        record = UploadedFile.objects.get()

        self.assertContains(self.client.get("/consumer/dashboard/"), "n.txt")
        self.assertEqual(
            self.client.get(f"/files/{record.id}/view/").content, CONTENT
        )

        url = f"/files/{record.id}/delete/"
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.post(url)
        self.assertFalse(UploadedFile.objects.exists())

    def test_provider_dashboard_shows_token(self):
        self.client.force_login(self.owner)
        self.assertContains(
            self.client.get("/provider/dashboard/"),
            f"NODE_TOKEN={self.node.node_token}",
        )


class RegistrationTests(TestCase):

    def register(self, password):
        return APIClient().post(
            "/api/auth/register/",
            {
                "username": "carol",
                "email": "c@example.com",
                "password": password,
                "password2": password,
            },
        )

    def test_weak_password_is_rejected(self):
        self.assertEqual(self.register("password").status_code, 400)
        self.assertEqual(self.register("tr1cky-Horse-92").status_code, 201)
