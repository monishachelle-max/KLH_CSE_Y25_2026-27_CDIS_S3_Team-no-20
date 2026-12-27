import io
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import app as app_module
from botocore.exceptions import ClientError


class FakeBody:
    def iter_chunks(self, chunk_size):
        yield b"file contents"


class S3ApiTests(unittest.TestCase):
    def setUp(self):
        self.s3 = Mock()
        self.app = app_module.app.test_client()
        self.bucket_patch = patch.object(app_module, "S3_BUCKET_NAME", "test-cloudvault-bucket")
        self.region_patch = patch.object(app_module, "AWS_REGION", "ap-southeast-2")
        self.client_patch = patch.object(app_module, "get_s3_client", return_value=self.s3)
        self.bucket_patch.start()
        self.region_patch.start()
        self.client_patch.start()
        self.addCleanup(self.bucket_patch.stop)
        self.addCleanup(self.region_patch.stop)
        self.addCleanup(self.client_patch.stop)

    def test_health_checks_bucket_and_reports_versioning(self):
        self.s3.get_bucket_versioning.return_value = {"Status": "Enabled"}

        response = self.app.get("/api/health")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["versioning_enabled"])
        self.s3.head_bucket.assert_called_once_with(Bucket="test-cloudvault-bucket")

    def test_health_reports_bucket_online_when_versioning_permission_is_denied(self):
        self.s3.get_bucket_versioning.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "Denied"}},
            "GetBucketVersioning",
        )

        response = self.app.get("/api/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["status"], "ok")
        self.assertEqual(response.json["versioning_status"], "permission_denied")
        self.assertIsNone(response.json["versioning_enabled"])

    def test_list_returns_objects_only_from_cloudvault_prefix(self):
        self.s3.get_paginator.return_value.paginate.return_value = [{
            "Contents": [{
                "Key": "cloudvault/notes.txt",
                "Size": 13,
                "LastModified": datetime(2026, 1, 1, tzinfo=timezone.utc),
            }]
        }]

        response = self.app.get("/api/files")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["files"][0]["filename"], "notes.txt")
        self.s3.get_paginator.return_value.paginate.assert_called_once_with(
            Bucket="test-cloudvault-bucket", Prefix="cloudvault/"
        )

    def test_upload_validates_extension_and_uploads_with_encryption(self):
        self.s3.get_bucket_versioning.return_value = {"Status": "Enabled"}
        response = self.app.post(
            "/api/upload",
            data={"file": (io.BytesIO(b"hello"), "notes.txt")},
            content_type="multipart/form-data",
        )

        self.assertEqual(response.status_code, 201)
        self.s3.put_object.assert_called_once()
        self.assertEqual(self.s3.put_object.call_args.kwargs["Key"], "cloudvault/notes.txt")
        self.assertEqual(self.s3.put_object.call_args.kwargs["ServerSideEncryption"], "AES256")

    def test_upload_rejects_unsupported_extension(self):
        response = self.app.post(
            "/api/upload",
            data={"file": (io.BytesIO(b"payload"), "program.exe")},
            content_type="multipart/form-data",
        )

        self.assertEqual(response.status_code, 415)
        self.s3.put_object.assert_not_called()

    def test_download_streams_private_object(self):
        self.s3.get_object.return_value = {"Body": FakeBody(), "ContentLength": 13}

        response = self.app.get("/api/download/notes.txt")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b"file contents")
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_access_denied_names_the_required_object_permission(self):
        self.s3.get_object.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "Denied"}},
            "GetObject",
        )

        response = self.app.get("/api/download/notes.txt")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json["operation"], "GetObject")
        self.assertEqual(response.json["required_actions"], ["s3:GetObject"])

    def test_delete_uses_versioned_delete_marker(self):
        self.s3.get_bucket_versioning.return_value = {"Status": "Enabled"}

        response = self.app.delete("/api/files/notes.txt")

        self.assertEqual(response.status_code, 200)
        self.s3.delete_object.assert_called_once_with(
            Bucket="test-cloudvault-bucket", Key="cloudvault/notes.txt"
        )

    def test_delete_refuses_when_versioning_is_disabled(self):
        self.s3.get_bucket_versioning.return_value = {}

        response = self.app.delete("/api/files/notes.txt")

        self.assertEqual(response.status_code, 409)
        self.s3.delete_object.assert_not_called()

    def test_delete_explains_missing_versioning_permission(self):
        self.s3.get_bucket_versioning.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "Denied"}},
            "GetBucketVersioning",
        )

        response = self.app.delete("/api/files/notes.txt")

        self.assertEqual(response.status_code, 403)
        self.assertIn("s3:GetBucketVersioning", response.json["error"])
        self.s3.delete_object.assert_not_called()

    def test_version_list_and_restore_use_existing_version(self):
        version = {
            "Key": "cloudvault/notes.txt",
            "VersionId": "version-1",
            "LastModified": datetime(2026, 1, 1, tzinfo=timezone.utc),
            "Size": 13,
            "IsLatest": False,
        }
        self.s3.get_bucket_versioning.return_value = {"Status": "Enabled"}
        self.s3.get_paginator.return_value.paginate.return_value = [{"Versions": [version]}]

        versions_response = self.app.get("/api/versions/notes.txt")
        restore_response = self.app.post(
            "/api/versions/notes.txt/restore",
            json={"version_id": "version-1"},
        )

        self.assertEqual(versions_response.status_code, 200)
        self.assertEqual(versions_response.json["versions"][0]["version_id"], "version-1")
        self.assertEqual(restore_response.status_code, 200)
        self.s3.copy_object.assert_called_once()

    def test_recovery_lists_deleted_files_with_prior_versions(self):
        version = {
            "Key": "cloudvault/notes.txt",
            "VersionId": "version-1",
        }
        marker = {
            "Key": "cloudvault/notes.txt",
            "VersionId": "delete-1",
            "LastModified": datetime(2026, 1, 2, tzinfo=timezone.utc),
            "IsLatest": True,
        }
        self.s3.get_bucket_versioning.return_value = {"Status": "Enabled"}
        self.s3.get_paginator.return_value.paginate.return_value = [{
            "Versions": [version],
            "DeleteMarkers": [marker],
        }]

        response = self.app.get("/api/recovery")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["files"][0]["filename"], "notes.txt")
        self.assertEqual(response.json["files"][0]["version_id"], "version-1")


if __name__ == "__main__":
    unittest.main()