"""Helpers for the optional direct-to-S3 upload demo."""

import posixpath
from importlib.util import find_spec

from django.conf import settings
from django.core.files.storage import default_storage

# Browser origins that may upload to the bucket: the runserver addresses.
DEFAULT_CORS_ORIGINS = ["http://127.0.0.1:8000", "http://localhost:8000"]


def s3_uploads_enabled() -> bool:
    """True when the S3 extras are installed and a bucket is configured."""
    return bool(settings.AWS_STORAGE_BUCKET_NAME) and all(
        find_spec(name) is not None for name in ("boto3", "storages")
    )


def upload_prefix(s3_upload_dir: str) -> str:
    """The key prefix django-file-form uploads to: ``temp_uploads/<dir>/``."""
    upload_dir = getattr(settings, "FILE_FORM_UPLOAD_DIR", "temp_uploads")
    return f"{upload_dir}/{s3_upload_dir}/"


def get_s3_client():
    """
    A boto3 S3 client and the bucket name, from the django-storages settings.

    ``S3Boto3Storage`` reads ``AWS_STORAGE_BUCKET_NAME``, ``AWS_S3_ENDPOINT_URL``,
    ``AWS_S3_REGION_NAME``, credentials, etc., the same settings
    django-file-form's S3 upload views use.
    """
    from storages.backends.s3boto3 import S3Boto3Storage

    storage = S3Boto3Storage()
    return storage.connection.meta.client, storage.bucket_name


def get_document_storage():
    """
    Where ``S3Document`` and ``S3Attachment`` keep their files. Falls back to the
    default storage when S3 is off, so the models also load without the extras.
    """
    if not s3_uploads_enabled():
        return default_storage

    from storages.backends.s3boto3 import S3Boto3Storage

    # django-storages overwrites a file with the same name by default. The
    # download links are presigned and valid for 5 minutes.
    return S3Boto3Storage(file_overwrite=False, querystring_expire=300)


def is_uploaded_key(key: str, s3_upload_dir: str) -> bool:
    """
    Whether ``key`` is an upload for ``s3_upload_dir``. The browser sends the
    keys, so without this check a user could take any object in the bucket.
    """
    return posixpath.normpath(key) == key and key.startswith(
        upload_prefix(s3_upload_dir)
    )


def copy_object(source_key: str, target_key: str) -> None:
    """Copy within the bucket; the data doesn't pass through Django."""
    client, bucket = get_s3_client()
    client.copy({"Bucket": bucket, "Key": source_key}, bucket, target_key)


def delete_object(key: str) -> None:
    client, bucket = get_s3_client()
    client.delete_object(Bucket=bucket, Key=key)


def list_uploaded_files(s3_upload_dir: str, limit: int = 50) -> list[dict]:
    """
    The objects the widget uploaded for ``s3_upload_dir``, newest first.

    The bucket is private, so each file gets a short-lived presigned download
    URL that Django signs. The browser fetches the file straight from S3, just
    as it uploaded it.
    """
    client, bucket = get_s3_client()
    prefix = upload_prefix(s3_upload_dir)
    response = client.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1000)
    objects = sorted(
        response.get("Contents", []), key=lambda o: o["LastModified"], reverse=True
    )

    return [
        {
            "name": obj["Key"].removeprefix(prefix),
            "key": obj["Key"],
            "size": obj["Size"],
            "last_modified": obj["LastModified"],
            "url": client.generate_presigned_url(
                "get_object",
                Params={"Bucket": bucket, "Key": obj["Key"]},
                ExpiresIn=300,
            ),
        }
        for obj in objects[:limit]
    ]


def cors_configuration(origins: list[str]) -> dict:
    """
    The CORS rule the browser needs for multipart uploads.

    The widget PUTs each part to a presigned URL on the bucket's host, then
    reads the part's ``ETag`` response header to complete the upload, so
    ``ETag`` must be exposed to JavaScript.
    """
    return {
        "CORSRules": [
            {
                "AllowedOrigins": origins,
                "AllowedMethods": ["GET", "PUT", "POST", "DELETE"],
                "AllowedHeaders": ["*"],
                "ExposeHeaders": ["ETag"],
                "MaxAgeSeconds": 3600,
            }
        ]
    }
