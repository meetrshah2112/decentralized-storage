"""Run with: python -m unittest tests"""

import io
import unittest
from unittest.mock import Mock, patch

import heartbeat
import ipfs_client
import upload_server

TOKEN = "secret-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class UploadServerTests(unittest.TestCase):

    def setUp(self):
        patcher = patch.object(upload_server, "NODE_TOKEN", TOKEN)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = upload_server.app.test_client()

    def test_requests_without_the_token_are_rejected(self):
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "é"}):
            with self.subTest(headers=headers):
                self.assertEqual(
                    self.client.post("/upload/", headers=headers).status_code, 401
                )
                self.assertEqual(
                    self.client.get("/download/?cid=Qm1", headers=headers).status_code,
                    401,
                )

    def test_an_empty_configured_token_never_matches(self):
        with patch.object(upload_server, "NODE_TOKEN", ""):
            response = self.client.post(
                "/upload/", headers={"Authorization": "Bearer "}
            )
        self.assertEqual(response.status_code, 401)

    def test_authorised_upload_and_download(self):
        with patch.object(
            upload_server, "add_file_to_ipfs", return_value={"Hash": "Qm1"}
        ):
            response = self.client.post(
                "/upload/",
                headers=AUTH,
                data={"file": (io.BytesIO(b"x"), "x")},
            )
        self.assertEqual(response.get_json()["cid"], "Qm1")

        with patch.object(upload_server, "get_file_from_ipfs", return_value=b"x"):
            response = self.client.get("/download/?cid=Qm1", headers=AUTH)
        self.assertEqual(response.data, b"x")

    def test_missing_content_is_a_404(self):
        with patch.object(
            upload_server, "get_file_from_ipfs", side_effect=ipfs_client.NotStored
        ):
            response = self.client.get("/download/?cid=Qm1", headers=AUTH)
        self.assertEqual(response.status_code, 404)

    def test_paths_are_not_accepted_as_cids(self):
        response = self.client.get("/download/?cid=/ipns/example.com", headers=AUTH)
        self.assertEqual(response.status_code, 400)


class HeartbeatDeletionTests(unittest.TestCase):

    def setUp(self):
        heartbeat.deleted_cids.clear()
        self.addCleanup(heartbeat.deleted_cids.clear)

        for name, value in {"get_system_info": {}, "print": None}.items():
            patcher = patch.object(
                heartbeat, name, return_value=value, create=True
            )
            patcher.start()
            self.addCleanup(patcher.stop)

    def beat(self, cids, ok=True):
        response = Mock(ok=ok, status_code=200 if ok else 500, is_redirect=False)
        response.json.return_value = {"delete_cids": cids}
        with patch.object(heartbeat.requests, "post", return_value=response) as post:
            heartbeat.send_heartbeat()
        return post.call_args.kwargs["data"]["deleted_cids"]

    def test_deletes_then_confirms(self):
        with patch.object(heartbeat, "delete_from_ipfs") as delete:
            self.assertEqual(self.beat(["Qm1"]), [])
            delete.assert_called_once_with("Qm1")
            self.assertEqual(self.beat([], ok=False), ["Qm1"])
            self.assertEqual(self.beat([]), ["Qm1"])
            self.assertEqual(self.beat([]), [])

    def test_failed_deletion_is_not_confirmed(self):
        with patch.object(heartbeat, "delete_from_ipfs", side_effect=Exception("x")):
            self.beat(["Qm1"])
        self.assertEqual(self.beat([]), [])


class DeleteFromIpfsTests(unittest.TestCase):

    def test_unexpected_unpin_error_stops_deletion(self):
        with patch.object(
            ipfs_client, "ipfs_command", side_effect=Exception("boom")
        ) as command, self.assertRaises(Exception):
            ipfs_client.delete_from_ipfs("Qm1")
        self.assertEqual(command.call_count, 1)


if __name__ == "__main__":
    unittest.main()
