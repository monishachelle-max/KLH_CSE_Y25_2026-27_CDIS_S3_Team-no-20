"""CloudVault Flask application backed by a private S3 bucket."""

import logging
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from flask import Flask, Response, jsonify, request, send_from_directory, session, stream_with_context
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
S3_BUCKET_NAME = os.getenv("S3_BUCKET_NAME", "").strip()
AWS_REGION = (os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "ap-southeast-2").strip()
AWS_PROFILE = (os.getenv("AWS_PROFILE") or "cloudvault").strip()
S3_PREFIX = os.getenv("S3_PREFIX", "cloudvault/").strip("/")
S3_PREFIX = f"{S3_PREFIX}/" if S3_PREFIX else ""
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
ALLOWED_EXTENSIONS = {"csv", "docx", "jpg", "jpeg", "pdf", "png", "txt"}
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.@-]{3,80}$")

app = Flask(__name__, static_folder=str(FRONTEND_DIR), static_url_path="")
app.config.update(
    DATABASE=os.getenv("CLOUDVAULT_DATABASE", str(PROJECT_ROOT / "instance" / "cloudvault.sqlite3")),
    SECRET_KEY=os.getenv("CLOUDVAULT_SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("CLOUDVAULT_COOKIE_SECURE", "").lower() in {"1", "true", "yes"},
    MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES + 1024 * 1024,
)


class S3ConfigurationError(Exception):
    """Raised when required S3 settings are missing."""


@contextmanager
def database_connection():
    database_path = Path(app.config["DATABASE"])
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_database():
    """Create the schema without discarding existing users, files, or shares."""
    with database_connection() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin', 'member')),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL UNIQUE,
                s3_key TEXT NOT NULL UNIQUE,
                size INTEGER NOT NULL DEFAULT 0,
                last_modified TEXT NOT NULL,
                is_deleted INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS file_permissions (
                file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                granted_by INTEGER NOT NULL REFERENCES users(id),
                granted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (file_id, user_id)
            );
            CREATE INDEX IF NOT EXISTS idx_file_permissions_user
                ON file_permissions(user_id, file_id);
            """
        )

        admin_username = os.getenv("CLOUDVAULT_ADMIN_USERNAME", "").strip()
        admin_password = os.getenv("CLOUDVAULT_ADMIN_PASSWORD", "")
        if bool(admin_username) != bool(admin_password):
            raise RuntimeError(
                "Set both CLOUDVAULT_ADMIN_USERNAME and CLOUDVAULT_ADMIN_PASSWORD to bootstrap the first admin."
            )
        if admin_username:
            if not USERNAME_PATTERN.fullmatch(admin_username):
                raise RuntimeError("CLOUDVAULT_ADMIN_USERNAME must be 3-80 letters, digits, or . _ @ - characters.")
            if len(admin_password) < 12:
                raise RuntimeError("CLOUDVAULT_ADMIN_PASSWORD must contain at least 12 characters.")
            has_admin = connection.execute(
                "SELECT 1 FROM users WHERE role = 'admin' LIMIT 1"
            ).fetchone()
            if not has_admin:
                connection.execute(
                    "INSERT INTO users (username, password_hash, role) VALUES (?, ?, 'admin')",
                    (admin_username, generate_password_hash(admin_password)),
                )


def create_account(username, password, role="member"):
    if not isinstance(username, str):
        raise ValueError("Enter a valid username.")
    username = username.strip()
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("Username must be 3-80 letters, digits, or . _ @ - characters.")
    if not isinstance(password, str) or len(password) < 12:
        raise ValueError("Password must contain at least 12 characters.")
    if role not in {"admin", "member"}:
        raise ValueError("A valid user role is required.")
    with database_connection() as connection:
        cursor = connection.execute(
            "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
            (username, generate_password_hash(password), role),
        )
        return cursor.lastrowid


def get_current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    with database_connection() as connection:
        user = connection.execute(
            "SELECT id, username, role FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    if user is None:
        session.clear()
    return user


def require_roles(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = get_current_user()
            if user is None:
                return jsonify({"error": "Authentication required. Please log in."}), 401
            if roles and user["role"] not in roles:
                return jsonify({"error": "Access denied. You do not have permission to perform this action."}), 403
            return view(*args, **kwargs)

        return wrapped

    return decorator


def get_s3_client():
    if not S3_BUCKET_NAME:
        raise S3ConfigurationError("Set S3_BUCKET_NAME to your existing private bucket before using S3.")
    if not AWS_REGION:
        raise S3ConfigurationError("Set AWS_REGION before using S3.")
    session_profile = boto3.Session(
        profile_name=AWS_PROFILE or None,
        region_name=AWS_REGION,
    )
    return session_profile.client("s3")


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
    if error_code in {"404", "NoSuchKey", "NotFound", "NoSuchVersion"}:
        return jsonify({"error": "The requested file or version was not found."}), 404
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


def file_record(filename):
    with database_connection() as connection:
        return connection.execute(
            "SELECT id, filename, s3_key, size, last_modified, is_deleted FROM files WHERE filename = ?",
            (filename,),
        ).fetchone()


def register_file_record(filename, size, last_modified):
    key = object_key(filename)
    if key is None:
        return None
    with database_connection() as connection:
        connection.execute(
            """
            INSERT INTO files (filename, s3_key, size, last_modified, is_deleted)
            VALUES (?, ?, ?, ?, 0)
            ON CONFLICT(filename) DO UPDATE SET
                s3_key = excluded.s3_key,
                size = excluded.size,
                last_modified = excluded.last_modified,
                is_deleted = 0
            """,
            (filename, key, int(size), last_modified),
        )
        record = connection.execute("SELECT id FROM files WHERE filename = ?", (filename,)).fetchone()
        return record["id"]


def can_access_file(user, record):
    if user["role"] == "admin":
        return True
    with database_connection() as connection:
        return connection.execute(
            "SELECT 1 FROM file_permissions WHERE file_id = ? AND user_id = ?",
            (record["id"], user["id"]),
        ).fetchone() is not None


def authorized_file_or_response(user, filename):
    if object_key(filename) is None:
        return None, (jsonify({"error": "The filename is not valid."}), 400)
    record = file_record(filename)
    if record is None:
        return None, (jsonify({"error": "The requested file was not found."}), 404)
    if not can_access_file(user, record):
        return None, (jsonify({"error": "Access denied. This file has not been shared with your account."}), 403)
    return record, None


@app.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    return jsonify({"error": "The upload request is too large. Maximum file size is 25 MB."}), 413


@app.get("/")
def index():
    """Serve the dashboard entry point."""
    return send_from_directory(FRONTEND_DIR, "index.html")


@app.get("/api/session")
def session_info():
    user = get_current_user()
    if user is None:
        return jsonify({"error": "Authentication required. Please log in."}), 401
    return jsonify({"user": {"id": user["id"], "username": user["username"], "role": user["role"]}})


@app.post("/api/login")
def login():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    username = data.get("username")
    password = data.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        return jsonify({"error": "Enter your username and password."}), 400
    with database_connection() as connection:
        user = connection.execute(
            "SELECT id, username, password_hash, role FROM users WHERE username = ? COLLATE NOCASE",
            (username.strip(),),
        ).fetchone()
    if user is None or not check_password_hash(user["password_hash"], password):
        return jsonify({"error": "Invalid username or password."}), 401
    session.clear()
    session["user_id"] = user["id"]
    return jsonify({"user": {"id": user["id"], "username": user["username"], "role": user["role"]}})


@app.post("/api/logout")
@require_roles("admin", "member")
def logout():
    session.clear()
    return jsonify({"message": "You have been logged out."})


@app.get("/api/health")
@require_roles("admin")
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
@require_roles("admin", "member")
def list_files():
    """Admins see current S3 objects; members see only explicitly shared files."""
    user = get_current_user()
    if user["role"] == "member":
        with database_connection() as connection:
            files = connection.execute(
                """
                SELECT f.id, f.filename, f.size, f.last_modified
                FROM files f
                JOIN file_permissions p ON p.file_id = f.id
                WHERE p.user_id = ? AND f.is_deleted = 0
                ORDER BY f.last_modified DESC
                """,
                (user["id"],),
            ).fetchall()
        return jsonify({"files": [dict(item) for item in files]})

    try:
        client = get_s3_client()
        paginator = client.get_paginator("list_objects_v2")
        files = []
        for page in paginator.paginate(Bucket=S3_BUCKET_NAME, Prefix=S3_PREFIX):
            for item in page.get("Contents", []):
                filename = item["Key"][len(S3_PREFIX):]
                if not filename or filename.endswith("/") or object_key(filename) is None:
                    continue
                last_modified = item["LastModified"].isoformat()
                file_id = register_file_record(filename, item["Size"], last_modified)
                files.append({
                    "id": file_id,
                    "filename": filename,
                    "size": item["Size"],
                    "last_modified": last_modified,
                })
        files.sort(key=lambda item: item["last_modified"], reverse=True)
        return jsonify({"files": files})
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


@app.get("/api/files/<filename>")
@require_roles("admin", "member")
def file_information(filename):
    user = get_current_user()
    record, error_response = authorized_file_or_response(user, filename)
    if error_response:
        return error_response
    return jsonify({
        "file": {
            "id": record["id"],
            "filename": record["filename"],
            "size": record["size"],
            "last_modified": record["last_modified"],
        }
    })


@app.post("/api/upload")
@require_roles("admin")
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
        last_modified = datetime.now(timezone.utc).isoformat()
        file_id = register_file_record(filename, file_size, last_modified)
        return jsonify({
            "message": "File uploaded to S3.",
            "id": file_id,
            "filename": filename,
            "size": file_size,
        }), 201
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


def s3_download_response(client, key, filename, version_id=None):
    request_args = {"Bucket": S3_BUCKET_NAME, "Key": key}
    if version_id is not None:
        request_args["VersionId"] = version_id
    result = client.get_object(**request_args)
    response = Response(
        stream_with_context(result["Body"].iter_chunks(chunk_size=64 * 1024)),
        content_type="application/octet-stream",
    )
    response.headers["Content-Disposition"] = f'attachment; filename="{secure_filename(filename)}"'
    response.headers["Content-Length"] = str(result["ContentLength"])
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/download/<filename>")
@require_roles("admin", "member")
def download_file(filename):
    """Stream an authorized private S3 object through Flask."""
    user = get_current_user()
    record, error_response = authorized_file_or_response(user, filename)
    if error_response:
        return error_response
    try:
        return s3_download_response(get_s3_client(), record["s3_key"], filename)
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


@app.get("/api/versions/<filename>/download")
@require_roles("admin", "member")
def download_version(filename):
    user = get_current_user()
    record, error_response = authorized_file_or_response(user, filename)
    if error_response:
        return error_response
    version_id = request.args.get("version_id", "")
    if not version_id:
        return jsonify({"error": "Provide a valid version_id."}), 400
    try:
        return s3_download_response(get_s3_client(), record["s3_key"], filename, version_id)
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


@app.delete("/api/files/<filename>")
@require_roles("admin")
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
        with database_connection() as connection:
            connection.execute("UPDATE files SET is_deleted = 1 WHERE filename = ?", (filename,))
        return jsonify({"message": "File removed from the current file list. Its versions remain in S3."})
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


@app.get("/api/versions/<filename>")
@require_roles("admin", "member")
def list_versions(filename):
    user = get_current_user()
    record, error_response = authorized_file_or_response(user, filename)
    if error_response:
        return error_response
    try:
        client = get_s3_client()
        versioning_error = versioning_required_response(client)
        if versioning_error:
            return versioning_error
        paginator = client.get_paginator("list_object_versions")
        versions = []
        delete_markers = []
        for page in paginator.paginate(Bucket=S3_BUCKET_NAME, Prefix=record["s3_key"]):
            for item in page.get("Versions", []):
                if item["Key"] == record["s3_key"]:
                    versions.append({
                        "version_id": item["VersionId"],
                        "last_modified": item["LastModified"].isoformat(),
                        "size": item["Size"],
                        "is_latest": item["IsLatest"],
                    })
            for marker in page.get("DeleteMarkers", []):
                if marker["Key"] == record["s3_key"]:
                    delete_markers.append({
                        "version_id": marker["VersionId"],
                        "last_modified": marker["LastModified"].isoformat(),
                        "is_latest": marker["IsLatest"],
                    })
        return jsonify({"filename": filename, "versions": versions, "delete_markers": delete_markers})
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


@app.get("/api/recovery")
@require_roles("admin")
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
@require_roles("admin")
def restore_version(filename):
    key = object_key(filename)
    data = request.get_json(silent=True)
    version_id = data.get("version_id") if isinstance(data, dict) else None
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
        with database_connection() as connection:
            connection.execute("UPDATE files SET is_deleted = 0 WHERE filename = ?", (filename,))
        return jsonify({"message": "Previous version restored as the current file."})
    except (S3ConfigurationError, BotoCoreError, ClientError) as error:
        return s3_exception(error)


@app.get("/api/admin/access")
@require_roles("admin")
def admin_access_management():
    with database_connection() as connection:
        members = connection.execute(
            "SELECT id, username FROM users WHERE role = 'member' ORDER BY username COLLATE NOCASE"
        ).fetchall()
        files = connection.execute(
            """
            SELECT f.id, f.filename, f.size, f.last_modified,
                   u.id AS user_id, u.username
            FROM files f
            LEFT JOIN file_permissions p ON p.file_id = f.id
            LEFT JOIN users u ON u.id = p.user_id
            WHERE f.is_deleted = 0
            ORDER BY f.filename COLLATE NOCASE, u.username COLLATE NOCASE
            """
        ).fetchall()
    files_by_id = {}
    for row in files:
        record = files_by_id.setdefault(row["id"], {
            "id": row["id"],
            "filename": row["filename"],
            "size": row["size"],
            "last_modified": row["last_modified"],
            "members": [],
        })
        if row["user_id"] is not None:
            record["members"].append({"id": row["user_id"], "username": row["username"]})
    return jsonify({"files": list(files_by_id.values()), "members": [dict(row) for row in members]})


@app.post("/api/admin/members")
@require_roles("admin")
def admin_create_member():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    try:
        member_id = create_account(data.get("username"), data.get("password"), "member")
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except sqlite3.IntegrityError:
        return jsonify({"error": "That username is already registered."}), 409
    return jsonify({"id": member_id, "username": data["username"].strip(), "role": "member"}), 201


@app.post("/api/admin/shares")
@require_roles("admin")
def grant_file_access():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    file_id = data.get("file_id")
    user_id = data.get("user_id")
    if type(file_id) is not int or type(user_id) is not int:
        return jsonify({"error": "Select a valid file and member."}), 400
    admin = get_current_user()
    with database_connection() as connection:
        file_row = connection.execute(
            "SELECT id FROM files WHERE id = ? AND is_deleted = 0", (file_id,)
        ).fetchone()
        member = connection.execute(
            "SELECT id FROM users WHERE id = ? AND role = 'member'", (user_id,)
        ).fetchone()
        if file_row is None or member is None:
            return jsonify({"error": "Select an existing file and registered member."}), 404
        try:
            connection.execute(
                "INSERT INTO file_permissions (file_id, user_id, granted_by) VALUES (?, ?, ?)",
                (file_id, user_id, admin["id"]),
            )
        except sqlite3.IntegrityError:
            return jsonify({"error": "This member already has access to the selected file."}), 409
    return jsonify({"message": "File access granted."}), 201


@app.delete("/api/admin/shares/<int:file_id>/<int:user_id>")
@require_roles("admin")
def revoke_file_access(file_id, user_id):
    with database_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM file_permissions WHERE file_id = ? AND user_id = ?",
            (file_id, user_id),
        )
        if cursor.rowcount == 0:
            return jsonify({"error": "That file permission was not found."}), 404
    return jsonify({"message": "File access revoked."})


initialize_database()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
