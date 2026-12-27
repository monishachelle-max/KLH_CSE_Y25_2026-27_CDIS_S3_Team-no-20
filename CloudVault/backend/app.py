"""CloudVault Flask application backed by a private S3 bucket."""

import logging
import os
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from flask import Flask, Response, jsonify, request, send_from_directory, stream_with_context
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
S3_BUCKET_NAME = os.getenv("S3_BUCKET_NAME", "").strip()
AWS_REGION = (os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "").strip()
S3_PREFIX = os.getenv("S3_PREFIX", "cloudvault/").strip("/")
S3_PREFIX = f"{S3_PREFIX}/" if S3_PREFIX else ""
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
ALLOWED_EXTENSIONS = {"csv", "docx", "jpg", "jpeg", "pdf", "png", "txt"}

app = Flask(__name__, static_folder=str(FRONTEND_DIR), static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + 1024 * 1024


class S3ConfigurationError(Exception):
    """Raised when required S3 settings are missing."""


def get_s3_client():
    if not S3_BUCKET_NAME or not AWS_REGION:
        raise S3ConfigurationError("Set S3_BUCKET_NAME and AWS_REGION before using S3.")
    session = boto3.Session(
        profile_name=os.getenv("AWS_PROFILE") or None,
        region_name=AWS_REGION,
    )
    return session.client("s3")


def get_s3_error_response(error):
    logging.warning("CloudVault S3 request failed: %s", error)
    if isinstance(error, NoCredentialsError):
        return jsonify({"error": "No AWS credentials found. Configure a local AWS profile or attach an EC2 IAM role."}), 503
    error_code = ""
    if isinstance(error, ClientError):
        error_code = error.response.get("Error", {}).get("Code", "")
        if error_code in {"403", "AccessDenied", "Forbidden"}:
            operation = error.operation_name
            action_by_operation = {
                "HeadBucket": ["s3:ListBucket"],
                "GetBucketVersioning": ["s3:GetBucketVersioning"],
                "ListObjectsV2": ["s3:ListBucket"],
                "ListObjectVersions": ["s3:ListBucketVersions"],
                "GetObject": ["s3:GetObject"],
                "PutObject": ["s3:PutObject"],
                "DeleteObject": ["s3:DeleteObject"],
                "CopyObject": ["s3:GetObjectVersion", "s3:PutObject"],
            }
            required_actions = action_by_operation.get(operation, ["the S3 action for this operation"])
            return jsonify({
                "error": f"AWS denied {operation}. Required IAM action: {', '.join(required_actions)}.",
                "operation": operation,
                "required_actions": required_actions,
            }), 403
    if error_code in {"404", "NoSuchKey", "NotFound"}:
        return jsonify({"error": "The requested file was not found."}), 404
    return jsonify({"error": "CloudVault could not complete the S3 request."}), 503


def require_versioning(client):
    try:
        versioning = client.get_bucket_versioning(Bucket=S3_BUCKET_NAME)
    except ClientError as error:
        error_code = error.response.get("Error", {}).get("Code", "")
        if error_code in {"403", "AccessDenied", "Forbidden"}:
            return None
        raise
    return versioning.get("Status") == "Enabled"


def versioning_required_response(client):
    enabled = require_versioning(client)
    if enabled is None:
        return jsonify({
            "error": "Missing IAM permission s3:GetBucketVersioning for this bucket. Ask an AWS administrator to add the bucket-level permission.",
        }), 403
    if not enabled:
        return jsonify({"error": "S3 bucket versioning must be enabled before this operation."}), 409
    return None


def object_key(filename):
    safe_name = secure_filename(filename or "")
    if not safe_name or safe_name != filename or "/" in filename or "\\" in filename:
        return None
    return f"{S3_PREFIX}{safe_name}"


def s3_exception(error):
    if isinstance(error, S3ConfigurationError):
        return jsonify({"error": str(error)}), 503
    if isinstance(error, (BotoCoreError, ClientError)):
        return get_s3_error_response(error)
    raise error


@app.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    return jsonify({"error": "The upload request is too large. Maximum file size is 25 MB."}), 413


@app.get("/")
def index():
    """Serve the dashboard entry point."""
    return send_from_directory(FRONTEND_DIR, "index.html")


@app.get("/api/health")
def health():
    """Check S3 access without changing bucket contents."""
    try:
        client = get_s3_client()
        client.head_bucket(Bucket=S3_BUCKET_NAME)
        versioning_enabled = require_versioning(client)
        versioning_status = (
            "permission_denied" if versioning_enabled is None
            else "enabled" if versioning_enabled
            else "disabled"
        )
        return jsonify({
            "status": "ok",
            "storage": "s3",
            "versioning_enabled": versioning_enabled,
            "versioning_status": versioning_status,
            "warning": (
                "S3 is reachable, but the IAM user lacks s3:GetBucketVersioning."
                if versioning_enabled is None else None
            ),
        })
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


@app.get("/api/files")
def list_files():
    """List CloudVault objects only; unrelated bucket objects are ignored."""
    try:
        client = get_s3_client()
        paginator = client.get_paginator("list_objects_v2")
        files = []
        for page in paginator.paginate(Bucket=S3_BUCKET_NAME, Prefix=S3_PREFIX):
            for item in page.get("Contents", []):
                filename = item["Key"][len(S3_PREFIX):]
                if not filename or filename.endswith("/"):
                    continue
                files.append({
                    "filename": filename,
                    "size": item["Size"],
                    "last_modified": item["LastModified"].isoformat(),
                })
        files.sort(key=lambda item: item["last_modified"], reverse=True)
        return jsonify({"files": files})
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


@app.post("/api/upload")
def upload_file():
    """Upload one validated file without setting a public ACL."""
    uploaded_file = request.files.get("file")
    if uploaded_file is None:
        return jsonify({"error": "Choose a file to upload."}), 400

    filename = secure_filename(uploaded_file.filename or "")
    if not filename:
        return jsonify({"error": "The filename is not valid."}), 400
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if extension not in ALLOWED_EXTENSIONS:
        return jsonify({"error": "Allowed file types: PDF, JPG, PNG, DOCX, TXT, and CSV."}), 415

    uploaded_file.stream.seek(0, os.SEEK_END)
    file_size = uploaded_file.stream.tell()
    uploaded_file.stream.seek(0)
    if file_size > MAX_UPLOAD_BYTES:
        return jsonify({"error": "The file is larger than the 25 MB limit."}), 413

    try:
        client = get_s3_client()
        versioning_error = versioning_required_response(client)
        if versioning_error:
            return versioning_error
        client.put_object(
            Bucket=S3_BUCKET_NAME,
            Key=f"{S3_PREFIX}{filename}",
            Body=uploaded_file.stream,
            ContentType="application/octet-stream",
            ServerSideEncryption="AES256",
        )
        return jsonify({"message": "File uploaded to S3.", "filename": filename, "size": file_size}), 201
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


@app.get("/api/download/<filename>")
def download_file(filename):
    """Stream a private S3 object through Flask; no public URL is created."""
    key = object_key(filename)
    if key is None:
        return jsonify({"error": "The filename is not valid."}), 400
    try:
        client = get_s3_client()
        result = client.get_object(Bucket=S3_BUCKET_NAME, Key=key)
        response = Response(
            stream_with_context(result["Body"].iter_chunks(chunk_size=64 * 1024)),
            content_type="application/octet-stream",
        )
        response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        response.headers["Content-Length"] = str(result["ContentLength"])
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


@app.delete("/api/files/<filename>")
def delete_file(filename):
    """Create an S3 delete marker so previous versions remain recoverable."""
    key = object_key(filename)
    if key is None:
        return jsonify({"error": "The filename is not valid."}), 400
    try:
        client = get_s3_client()
        versioning_error = versioning_required_response(client)
        if versioning_error:
            return versioning_error
        client.delete_object(Bucket=S3_BUCKET_NAME, Key=key)
        return jsonify({"message": "File removed from the current file list. Its versions remain in S3."})
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


@app.get("/api/versions/<filename>")
def list_versions(filename):
    key = object_key(filename)
    if key is None:
        return jsonify({"error": "The filename is not valid."}), 400
    try:
        client = get_s3_client()
        versioning_error = versioning_required_response(client)
        if versioning_error:
            return versioning_error
        paginator = client.get_paginator("list_object_versions")
        versions = []
        delete_markers = []
        for page in paginator.paginate(Bucket=S3_BUCKET_NAME, Prefix=key):
            for item in page.get("Versions", []):
                if item["Key"] == key:
                    versions.append({
                        "version_id": item["VersionId"],
                        "last_modified": item["LastModified"].isoformat(),
                        "size": item["Size"],
                        "is_latest": item["IsLatest"],
                    })
            for marker in page.get("DeleteMarkers", []):
                if marker["Key"] == key:
                    delete_markers.append({
                        "version_id": marker["VersionId"],
                        "last_modified": marker["LastModified"].isoformat(),
                        "is_latest": marker["IsLatest"],
                    })
        return jsonify({"filename": filename, "versions": versions, "delete_markers": delete_markers})
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


@app.get("/api/recovery")
def list_recoverable_files():
    """List deleted CloudVault files that still have a recoverable version."""
    try:
        client = get_s3_client()
        versioning_error = versioning_required_response(client)
        if versioning_error:
            return versioning_error
        paginator = client.get_paginator("list_object_versions")
        versions_by_key = {}
        latest_delete_markers = {}
        for page in paginator.paginate(Bucket=S3_BUCKET_NAME, Prefix=S3_PREFIX):
            for item in page.get("Versions", []):
                versions_by_key.setdefault(item["Key"], []).append(item)
            for marker in page.get("DeleteMarkers", []):
                if marker.get("IsLatest"):
                    latest_delete_markers[marker["Key"]] = marker

        recoverable = []
        for key, marker in latest_delete_markers.items():
            previous_versions = versions_by_key.get(key, [])
            if previous_versions:
                recoverable.append({
                    "filename": key[len(S3_PREFIX):],
                    "deleted_at": marker["LastModified"].isoformat(),
                    "version_id": previous_versions[0]["VersionId"],
                })
        recoverable.sort(key=lambda item: item["deleted_at"], reverse=True)
        return jsonify({"files": recoverable})
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


@app.post("/api/versions/<filename>/restore")
def restore_version(filename):
    key = object_key(filename)
    version_id = (request.get_json(silent=True) or {}).get("version_id")
    if key is None or not isinstance(version_id, str) or not version_id:
        return jsonify({"error": "Provide a valid filename and version_id."}), 400
    try:
        client = get_s3_client()
        versioning_error = versioning_required_response(client)
        if versioning_error:
            return versioning_error
        paginator = client.get_paginator("list_object_versions")
        matching_version = any(
            item["Key"] == key and item["VersionId"] == version_id
            for page in paginator.paginate(Bucket=S3_BUCKET_NAME, Prefix=key)
            for item in page.get("Versions", [])
        )
        if not matching_version:
            return jsonify({"error": "That file version was not found."}), 404
        client.copy_object(
            Bucket=S3_BUCKET_NAME,
            Key=key,
            CopySource={"Bucket": S3_BUCKET_NAME, "Key": key, "VersionId": version_id},
            ServerSideEncryption="AES256",
        )
        return jsonify({"message": "Previous version restored as the current file."})
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
