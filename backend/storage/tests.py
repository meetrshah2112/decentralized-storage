import hashlib
import logging
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .encryption import (
    DecryptionError,
    decrypt_chunk,
    decrypt_file,
    encrypt_chunk,
    protect_file_key,
)
from .models import (
    ChunkReplica,
    FileChunk,
    PendingDeletion,
    StorageNode,
    UploadedFile,
)
from .provider_agent_client import (
    ContentMissing,
    ProviderAgentError,
    auth_headers,
    request_options,
)
from .replication import (
    remove_extra_copies,
    repair_missing_copies,
    reserve_space,
)
from .services import (
    inline_content_type,
    remove_file,
    remove_interrupted_uploads,
)

GB = 1024**3
CONTENT = b"hello shardize"
CHUNK = 10
BIG = bytes(range(35))  # 4 chunks


class FakeNetwork:
    """Stands in for all Node Agents. Like IPFS, it derives CIDs from content."""

    def __init__(self):
        self.stored = {}  # node id -> {cid: data}
        self.down = set()
        self.attempts = []

    def upload(self, provider_node, file_obj, filename):
        self.attempts.append(provider_node.pk)
        if provider_node.pk in self.down:
            raise ProviderAgentError("down")
        data = file_obj.read()
        cid = "b" + hashlib.sha256(data).hexdigest()
        self.stored.setdefault(provider_node.pk, {})[cid] = data
        return {"success": True, "cid": cid}

    def download(self, provider_node, cid):
        self.attempts.append(provider_node.pk)
        if provider_node.pk in self.down:
            raise ProviderAgentError("down")
        try:
            return self.stored[provider_node.pk][cid]
        except KeyError:
            raise ContentMissing("missing") from None

    def everything(self):
        return b"".join(d for node in self.stored.values() for d in node.values())


# The real password hasher is slow on purpose; tests need not wait for it.
@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    CHUNK_SIZE=CHUNK,
    REPLICATION_FACTOR=2,
    REPLICA_GRACE_SECONDS=600,
    REQUIRE_HTTPS=False,
    SECURE_SSL_REDIRECT=False,
)
class StorageTestCase(TestCase):

    node_count = 1

    def setUp(self):
        logging.disable(logging.WARNING)
        self.addCleanup(logging.disable, logging.NOTSET)

        self.consumer = User.objects.create_user("alice", "a@example.com", "pw")
        self.nodes = [self.add_node(i) for i in range(self.node_count)]
        self.node = self.nodes[0]
        self.owner = self.node.owner

        self.network = FakeNetwork()
        for target, fake in {
            "storage.replication.upload_file_to_provider": self.network.upload,
            "storage.replication.download_file_from_provider": self.network.download,
            "storage.services.download_file_from_provider": self.network.download,
        }.items():
            patcher = patch(target, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.api = self.client_for(self.consumer)

    def add_node(self, number):
        owner = User.objects.create_user(f"bob{number}", f"b{number}@example.com", "pw")
        owner.profile.role = "provider"
        owner.profile.save()
        now = timezone.now()

        return StorageNode.objects.create(
            owner=owner,
            display_name=f"Node {number}",
            allocated_storage=GB,
            available_storage=10 * GB,
            total_storage=100 * GB,
            ipfs_status=True,
            last_heartbeat=now,
            last_healthy_at=now,
            agent_api_url=f"http://192.168.1.{number + 5}:9001",
        )

    def lose_node(self, node, **ago):
        """The node stops answering, `ago` after its last heartbeat."""

        self.network.down.add(node.pk)
        seen = timezone.now() - timedelta(**ago)
        StorageNode.objects.filter(pk=node.pk).update(
            last_heartbeat=seen, last_healthy_at=seen
        )

    def return_node(self, node):
        self.network.down.discard(node.pk)
        now = timezone.now()
        StorageNode.objects.filter(pk=node.pk).update(
            last_heartbeat=now, last_healthy_at=now
        )

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def upload(self, name="note.txt", content=CONTENT, content_type="text/plain"):
        return self.api.post(
            "/api/files/upload/",
            {"file": SimpleUploadedFile(name, content, content_type)},
        )

    def upload_big(self):
        response = self.upload(content=BIG)
        self.assertEqual(response.status_code, 201, response.data)
        return UploadedFile.objects.get(pk=response.data["file"]["id"])

    def download(self, record):
        response = self.api.get(f"/api/files/{record.pk}/download/")
        if response.status_code != 200:
            return response.status_code
        return response.getvalue()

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

    def assertUsageMatchesReplicas(self):
        for node in StorageNode.objects.all():
            expected = sum(
                replica.chunk.size
                for replica in node.replicas.select_related("chunk")
            )
            self.assertEqual(node.storage_used, expected, node)


class FileApiTests(StorageTestCase):

    def test_round_trip_stores_only_ciphertext(self):
        response = self.upload()

        self.assertEqual(response.status_code, 201)
        self.assertNotIn(CONTENT[:CHUNK], self.network.everything())

        record = UploadedFile.objects.get()
        self.assertEqual(self.download(record), CONTENT)

    def test_usage_totals_follow_upload_and_delete(self):
        file_id = self.upload().data["file"]["id"]

        self.consumer.profile.refresh_from_db()
        self.assertEqual(self.consumer.profile.storage_used, len(CONTENT))
        self.assertUsageMatchesReplicas()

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
        file_id = self.upload().data["file"]["id"]

        for name, expected in {
            "ફાઇલ.txt": "filename*=utf-8''",
            'a"b.txt': r"a\"b.txt",
        }.items():
            with self.subTest(name=name):
                UploadedFile.objects.filter(id=file_id).update(original_filename=name)
                response = self.api.get(f"/api/files/{file_id}/download/")
                self.assertIn(expected, response["Content-Disposition"])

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
        self.lose_node(self.node, minutes=5)
        self.assertEqual(self.upload().status_code, 503)

    def test_failed_upload_leaves_nothing_behind(self):
        real_upload = self.network.upload

        def fail_on_third(provider_node, file_obj, filename):
            if len(self.network.attempts) >= 2:
                raise ProviderAgentError("disk full")
            return real_upload(provider_node, file_obj, filename)

        with patch(
            "storage.replication.upload_file_to_provider", side_effect=fail_on_third
        ):
            self.assertEqual(self.upload(content=BIG).status_code, 503)

        self.assertFalse(UploadedFile.objects.exists())
        self.assertEqual(PendingDeletion.objects.count(), 2)
        self.assertUsageMatchesReplicas()
        self.consumer.profile.refresh_from_db()
        self.assertEqual(self.consumer.profile.storage_used, 0)

    def test_interrupted_upload_is_hidden_then_removed(self):
        record = self.upload_big()
        UploadedFile.objects.update(status=UploadedFile.UPLOADING)

        self.assertEqual(self.api.get("/api/files/").data["files"], [])
        self.assertEqual(self.download(record), 404)
        self.assertEqual(remove_interrupted_uploads(), 0)

        UploadedFile.objects.update(uploaded_at=timezone.now() - timedelta(days=1))
        self.assertEqual(remove_interrupted_uploads(), 1)
        self.assertUsageMatchesReplicas()


class ChunkingTests(StorageTestCase):

    def test_file_is_split_and_rejoined(self):
        record = self.upload_big()

        self.assertEqual(
            list(record.chunks.values_list("index", "size")),
            [(0, 10), (1, 10), (2, 10), (3, 5)],
        )
        self.assertEqual(self.download(record), BIG)

    def test_exact_multiple_has_no_empty_chunk(self):
        self.upload(content=b"x" * CHUNK * 2)
        self.assertEqual(FileChunk.objects.count(), 2)

    def test_response_length(self):
        record = self.upload_big()
        response = self.api.get(f"/api/files/{record.pk}/download/")
        self.assertEqual(response["Content-Length"], str(len(BIG)))

    def test_missing_chunk_record_is_noticed(self):
        record = self.upload_big()
        record.chunks.filter(index=3).delete()
        self.assertEqual(self.download(record), 502)

    def test_chunks_cannot_be_moved_or_cut_off(self):
        key = AESGCM.generate_key(256)
        data, nonce = encrypt_chunk(key, b"x", 0, 2)

        self.assertEqual(decrypt_chunk(key, data, nonce, 0, 2), b"x")
        for index, total in ((1, 2), (0, 1)):
            with self.assertRaises(DecryptionError):
                decrypt_chunk(key, data, nonce, index, total)


class ReplicationTests(StorageTestCase):

    node_count = 3

    def copies(self, record):
        return self.api.get(f"/api/files/{record.pk}/").data["file"]["copies_available"]

    def test_two_copies_spread_over_all_nodes(self):
        record = self.upload_big()

        for chunk in record.chunks.all():
            self.assertEqual(chunk.replicas.count(), 2)

        used = ChunkReplica.objects.values_list("provider_node", flat=True)
        self.assertEqual(set(used), {node.pk for node in self.nodes})
        self.assertEqual(self.copies(record), 2)
        self.assertUsageMatchesReplicas()

    def test_download_survives_any_single_node(self):
        record = self.upload_big()

        for node in self.nodes:
            for ago in ({"seconds": 0}, {"minutes": 5}):
                with self.subTest(node=node, ago=ago):
                    self.lose_node(node, **ago)
                    self.assertEqual(self.download(record), BIG)
                    self.return_node(node)

    def test_dead_node_costs_one_attempt_per_file(self):
        self.network.down.add(self.nodes[0].pk)

        record = self.upload_big()
        self.assertEqual(self.network.attempts.count(self.nodes[0].pk), 1)
        for chunk in record.chunks.all():
            self.assertEqual(chunk.replicas.count(), 2)

        self.return_node(self.nodes[0])
        self.network.down.add(self.nodes[1].pk)
        self.network.attempts.clear()
        self.assertEqual(self.download(record), BIG)
        self.assertLessEqual(self.network.attempts.count(self.nodes[1].pk), 1)

    def test_clear_error_when_all_copies_are_offline(self):
        record = self.upload_big()
        for node in self.nodes:
            self.lose_node(node, minutes=5)

        self.assertEqual(self.copies(record), 0)
        self.assertEqual(self.download(record), 502)
        self.assertEqual(
            ChunkReplica.objects.count(), 8, "offline copies must not be forgotten"
        )

    def test_damaged_and_missing_copies_are_replaced(self):
        record = self.upload_big()
        chunk = record.chunks.first()

        for damage in ("change", "remove"):
            with self.subTest(damage=damage):
                # The copy that is asked first.
                victim = min(
                    chunk.replicas.select_related("provider_node"),
                    key=lambda replica: replica.provider_node.storage_used,
                ).provider_node
                StorageNode.objects.filter(pk=victim.pk).update(storage_used=0)

                if damage == "change":
                    self.network.stored[victim.pk][chunk.cid] = b"x" * 40
                else:
                    del self.network.stored[victim.pk][chunk.cid]

                self.assertEqual(self.download(record), BIG)
                self.assertFalse(
                    chunk.replicas.filter(provider_node=victim).exists()
                )

                PendingDeletion.objects.all().delete()  # confirmed by the agent
                self.assertEqual(repair_missing_copies(), (1, 0))
                self.assertEqual(chunk.replicas.count(), 2)

    def test_repair_waits_for_grace_period(self):
        self.upload_big()
        self.lose_node(self.nodes[0], minutes=5)
        self.assertEqual(repair_missing_copies(), (0, 0))

    def test_repair_then_trim_when_node_returns(self):
        record = self.upload_big()
        lost = self.nodes[0]
        on_lost = lost.replicas.count()
        self.assertGreater(on_lost, 0)

        self.lose_node(lost, hours=1)
        self.assertEqual(repair_missing_copies(), (on_lost, 0))
        self.assertEqual(repair_missing_copies(), (0, 0))
        self.assertEqual(self.copies(record), 2)
        self.assertEqual(remove_extra_copies(), 0)

        self.return_node(lost)
        self.assertEqual(remove_extra_copies(), on_lost)
        self.assertEqual(self.copies(record), 2)
        self.assertUsageMatchesReplicas()

        # What was removed is deleted by its node, and only that.
        self.assertEqual(PendingDeletion.objects.count(), on_lost)
        self.assertEqual(self.download(record), BIG)

    def test_repair_asks_a_dead_node_only_once(self):
        self.upload_big()
        lost = self.nodes[0]
        self.lose_node(lost, hours=1)
        # Still looks online, so it is asked before the working nodes.
        StorageNode.objects.filter(pk=lost.pk).update(
            last_heartbeat=timezone.now(), storage_used=0
        )
        self.network.attempts.clear()

        self.assertGreater(repair_missing_copies()[0], 0)
        self.assertLessEqual(self.network.attempts.count(lost.pk), 1)

    def test_repair_skips_node_still_deleting_the_chunk(self):
        record = self.upload_big()
        for node in self.nodes:
            for chunk in record.chunks.all():
                if not chunk.replicas.filter(provider_node=node).exists():
                    PendingDeletion.objects.create(provider_node=node, cid=chunk.cid)

        self.lose_node(self.nodes[0], hours=1)
        self.assertEqual(repair_missing_copies(), (0, 0))

    def test_file_deleted_during_repair(self):
        record = self.upload_big()
        self.lose_node(self.nodes[0], hours=1)
        real_download = self.network.download

        def delete_then_download(provider_node, cid):
            data = real_download(provider_node, cid)
            remove_file(record)
            return data

        with patch(
            "storage.replication.download_file_from_provider",
            side_effect=delete_then_download,
        ):
            added, failed = repair_missing_copies()

        self.assertEqual(added, 0)
        self.assertGreater(failed, 0)
        self.assertEqual(sum(n.storage_used for n in StorageNode.objects.all()), 0)

    def test_full_node_is_skipped(self):
        StorageNode.objects.filter(pk=self.nodes[0].pk).update(allocated_storage=14)
        self.upload_big()
        self.assertLessEqual(self.nodes[0].replicas.count(), 1)

        self.assertFalse(reserve_space(self.nodes[0], 14))
        self.assertUsageMatchesReplicas()


class SingleNodeTests(StorageTestCase):

    def test_copies_are_added_when_a_second_node_joins(self):
        record = self.upload_big()
        data = self.api.get("/api/files/").data["files"][0]
        self.assertEqual((data["copies_available"], data["replication_factor"]), (1, 2))
        self.assertEqual(repair_missing_copies(), (0, 0))

        self.add_node(9)
        self.assertEqual(repair_missing_copies(), (4, 0))

        self.lose_node(self.node, hours=1)
        self.assertEqual(self.download(record), BIG)


class OldFileTests(StorageTestCase):
    """Files stored as one object, before chunking."""

    node_count = 2

    def add_old_file(self):
        key, nonce = AESGCM.generate_key(256), b"n" * 12
        encrypted_key, key_nonce = protect_file_key(key)
        self.network.stored[self.node.pk] = {
            "QmOld": AESGCM(key).encrypt(nonce, BIG, None)
        }
        StorageNode.objects.filter(pk=self.node.pk).update(storage_used=len(BIG))

        return UploadedFile.objects.create(
            owner=self.consumer,
            provider_node=self.node,
            original_filename="old.bin",
            cid="QmOld",
            file_size=len(BIG),
            encrypted_key=encrypted_key,
            key_nonce=key_nonce,
            file_nonce=nonce,
            is_encrypted=True,
        )

    def test_still_readable_and_deletable(self):
        record = self.add_old_file()

        self.assertEqual(self.download(record), BIG)
        data = self.api.get("/api/files/").data["files"][0]
        self.assertEqual((data["chunk_count"], data["copies_available"]), (0, 1))
        self.assertEqual(repair_missing_copies(), (0, 0))

        self.api.delete(f"/api/files/{record.pk}/delete/")
        self.assertEqual(PendingDeletion.objects.get().cid, "QmOld")
        self.assertUsageMatchesReplicas()

    def test_conversion(self):
        record = self.add_old_file()
        call_command("convert_old_files", stdout=StringIO())

        record.refresh_from_db()
        self.assertTrue(record.is_chunked)
        self.assertEqual(self.download(record), BIG)
        self.assertEqual(ChunkReplica.objects.count(), 8)
        self.assertEqual(PendingDeletion.objects.get().cid, "QmOld")
        self.assertUsageMatchesReplicas()

    def test_failed_conversion_keeps_the_old_file(self):
        record = self.add_old_file()

        with patch(
            "storage.replication.upload_file_to_provider",
            side_effect=ProviderAgentError("down"),
        ), self.assertRaises(CommandError):
            call_command("convert_old_files", stdout=StringIO(), stderr=StringIO())

        record.refresh_from_db()
        self.assertEqual(self.download(record), BIG)


class DeletionTests(StorageTestCase):

    def test_deletion_is_sent_until_confirmed(self):
        response = self.upload()
        cids = set(FileChunk.objects.values_list("cid", flat=True))
        self.assertEqual(len(cids), 2)
        self.assertEqual(self.heartbeat().json()["delete_cids"], [])

        self.api.delete(f"/api/files/{response.data['file']['id']}/delete/")

        self.assertEqual(set(self.heartbeat().json()["delete_cids"]), cids)
        self.assertEqual(set(self.heartbeat().json()["delete_cids"]), cids)
        self.assertEqual(
            self.heartbeat(deleted_cids=list(cids)).json()["delete_cids"],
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


class HttpsTests(StorageTestCase):

    @override_settings(REQUIRE_HTTPS=True)
    def test_plain_http_is_refused(self):
        self.assertEqual(self.heartbeat().status_code, 403)

        with self.assertRaises(ProviderAgentError):
            request_options(self.node)

        extra = {"node_token": self.node.node_token, "ipfs_status": "True"}
        for url, expected in (
            ("http://192.168.1.5:9001", 400),
            ("https://192.168.1.5:9001", 200),
        ):
            response = self.client.post(
                "/api/heartbeat/", {**extra, "agent_api_url": url}, secure=True
            )
            self.assertEqual(response.status_code, expected)

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_browsers_are_redirected(self):
        self.assertEqual(
            self.client.get("/accounts/login/")["Location"],
            "https://testserver/accounts/login/",
        )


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
            file_key, file_nonce = AESGCM.generate_key(256), b"n" * 12
            data = AESGCM(file_key).encrypt(file_nonce, CONTENT, None)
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
            self.client.get(f"/files/{record.id}/view/").getvalue(), CONTENT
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
