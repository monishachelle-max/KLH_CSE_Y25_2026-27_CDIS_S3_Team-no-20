import io
import tempfile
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
        self.temp_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_directory.cleanup)
        app_module.app.config["DATABASE"] = f"{self.temp_directory.name}\\cloudvault-test.sqlite3"
        app_module.initialize_database()
        self.admin_id = app_module.create_account("admin", "admin-password-123", "admin")
        self.member_a_id = app_module.create_account("member_a", "member-a-password-123")
        self.member_b_id = app_module.create_account("member_b", "member-b-password-123")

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
        self.login(self.app, "admin", "admin-password-123")

    @staticmethod
    def login(client, username, password):
        response = client.post("/api/login", json={"username": username, "password": password})
        if response.status_code != 200:
            raise AssertionError(f"Login failed for {username}: {response.json}")
        return response

    def member_client(self, username, password):
        client = app_module.app.test_client()
        self.login(client, username, password)
        return client

    def add_file(self, filename="notes.txt", size=13):
        return app_module.register_file_record(
            filename,
            size,
            datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat(),
        )

    def grant(self, file_id, user_id):
        return self.app.post("/api/admin/shares", json={"file_id": file_id, "user_id": user_id})

    def test_login_hashes_password_and_invalid_login_is_rejected(self):
        with app_module.database_connection() as connection:
            stored = connection.execute(
                "SELECT password_hash FROM users WHERE username = 'admin'"
            ).fetchone()["password_hash"]
        self.assertNotEqual(stored, "admin-password-123")
        self.assertTrue(stored.startswith("scrypt:"))
        response = app_module.app.test_client().post(
            "/api/login", json={"username": "admin", "password": "incorrect-password"}
        )
        self.assertEqual(response.status_code, 401)

    def test_unauthenticated_file_apis_are_rejected(self):
        client = app_module.app.test_client()
        self.assertEqual(client.get("/api/files").status_code, 401)
        self.assertEqual(client.post("/api/upload").status_code, 401)
        self.assertEqual(client.get("/api/recovery").status_code, 401)

    def test_s3_client_uses_the_existing_project_profile_and_region(self):
        self.client_patch.stop()
        session = Mock()
        with patch.object(app_module, "S3_BUCKET_NAME", "existing-private-bucket"):
            with patch.object(app_module, "AWS_PROFILE", "cloudvault"):
                with patch.object(app_module, "AWS_REGION", "ap-southeast-2"):
                    with patch.object(
                        app_module.boto3, "Session", return_value=session
                    ) as session_factory:
                        app_module.get_s3_client()

        session_factory.assert_called_once_with(
            profile_name="cloudvault",
            region_name="ap-southeast-2",
        )
        session.client.assert_called_once_with("s3")

    def test_s3_client_explains_missing_bucket_name(self):
        self.client_patch.stop()
        with patch.object(app_module, "S3_BUCKET_NAME", ""):
            with self.assertRaisesRegex(
                app_module.S3ConfigurationError,
                "S3_BUCKET_NAME",
            ):
                app_module.get_s3_client()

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
        self.assertIsInstance(response.json["files"][0]["id"], int)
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
        self.assertEqual(response.json["filename"], "notes.txt")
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

    def test_download_streams_private_object_for_admin(self):
        self.add_file()
        self.s3.get_object.return_value = {"Body": FakeBody(), "ContentLength": 13}

        response = self.app.get("/api/download/notes.txt")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b"file contents")
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_access_denied_names_the_required_object_permission(self):
        self.add_file()
        self.s3.get_object.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "Denied"}},
            "GetObject",
        )

        response = self.app.get("/api/download/notes.txt")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json["operation"], "GetObject")
        self.assertEqual(response.json["required_actions"], ["s3:GetObject"])

    def test_member_can_only_list_and_download_files_shared_with_them(self):
        project_id = self.add_file("Project.pdf", 20)
        report_id = self.add_file("Report.pdf", 30)
        self.assertEqual(self.grant(project_id, self.member_a_id).status_code, 201)
        self.assertEqual(self.grant(report_id, self.member_b_id).status_code, 201)
        member_a = self.member_client("member_a", "member-a-password-123")
        member_b = self.member_client("member_b", "member-b-password-123")
        self.s3.get_object.return_value = {"Body": FakeBody(), "ContentLength": 13}

        response_a = member_a.get("/api/files")
        response_b = member_b.get("/api/files")
        download_a = member_a.get("/api/download/Project.pdf")
        denied_b = member_b.get("/api/download/Project.pdf")

        self.assertEqual([item["filename"] for item in response_a.json["files"]], ["Project.pdf"])
        self.assertEqual([item["filename"] for item in response_b.json["files"]], ["Report.pdf"])
        self.assertEqual(download_a.status_code, 200)
        self.assertEqual(denied_b.status_code, 403)
        self.assertEqual(self.s3.get_object.call_count, 1)

    def test_file_information_and_versions_require_a_grant(self):
        file_id = self.add_file("Project.pdf")
        self.grant(file_id, self.member_a_id)
        member_a = self.member_client("member_a", "member-a-password-123")
        member_b = self.member_client("member_b", "member-b-password-123")

        self.assertEqual(member_a.get("/api/files/Project.pdf").status_code, 200)
        self.assertEqual(member_b.get("/api/files/Project.pdf").status_code, 403)
        self.assertEqual(member_b.get("/api/versions/Project.pdf").status_code, 403)
        self.assertEqual(
            member_b.get("/api/versions/Project.pdf/download?version_id=version-1").status_code,
            403,
        )

    def test_revoking_access_takes_effect_immediately(self):
        file_id = self.add_file("Project.pdf")
        self.assertEqual(self.grant(file_id, self.member_a_id).status_code, 201)
        member_a = self.member_client("member_a", "member-a-password-123")
        self.s3.get_object.return_value = {"Body": FakeBody(), "ContentLength": 13}
        self.assertEqual(member_a.get("/api/download/Project.pdf").status_code, 200)

        revoked = self.app.delete(f"/api/admin/shares/{file_id}/{self.member_a_id}")
        denied = member_a.get("/api/download/Project.pdf")

        self.assertEqual(revoked.status_code, 200)
        self.assertEqual(denied.status_code, 403)

    def test_only_admin_can_change_shares_or_delete_files(self):
        file_id = self.add_file("Project.pdf")
        self.grant(file_id, self.member_a_id)
        member_a = self.member_client("member_a", "member-a-password-123")

        self.assertEqual(
            member_a.post(
                "/api/admin/shares",
                json={"file_id": file_id, "user_id": self.member_b_id},
            ).status_code,
            403,
        )
        self.assertEqual(member_a.delete("/api/files/Project.pdf").status_code, 403)
        self.s3.delete_object.assert_not_called()

    def test_member_cannot_restore_versions(self):
        member_a = self.member_client("member_a", "member-a-password-123")
        response = member_a.post(
            "/api/versions/Project.pdf/restore",
            json={"version_id": "version-1"},
        )
        self.assertEqual(response.status_code, 403)
        self.s3.copy_object.assert_not_called()

    def test_admin_can_create_members_and_grant_access(self):
        response = self.app.post(
            "/api/admin/members",
            json={"username": "new_member", "password": "new-member-password-123"},
        )
        file_id = self.add_file("Report.pdf")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["role"], "member")
        grant = self.grant(file_id, response.json["id"])
        self.assertEqual(grant.status_code, 201)
        self.assertEqual(self.app.get("/api/admin/access").json["files"][0]["members"][0]["username"], "new_member")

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

    def test_version_list_download_and_restore_use_existing_version(self):
        self.add_file()
        version = {
            "Key": "cloudvault/notes.txt",
            "VersionId": "version-1",
            "LastModified": datetime(2026, 1, 1, tzinfo=timezone.utc),
            "Size": 13,
            "IsLatest": False,
        }
        self.s3.get_bucket_versioning.return_value = {"Status": "Enabled"}
        self.s3.get_paginator.return_value.paginate.return_value = [{"Versions": [version]}]
        self.s3.get_object.return_value = {"Body": FakeBody(), "ContentLength": 13}

        versions_response = self.app.get("/api/versions/notes.txt")
        download_response = self.app.get(
            "/api/versions/notes.txt/download?version_id=version-1"
        )
        restore_response = self.app.post(
            "/api/versions/notes.txt/restore",
            json={"version_id": "version-1"},
        )

        self.assertEqual(versions_response.status_code, 200)
        self.assertEqual(versions_response.json["versions"][0]["version_id"], "version-1")
        self.assertEqual(download_response.status_code, 200)
        self.assertEqual(download_response.data, b"file contents")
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
