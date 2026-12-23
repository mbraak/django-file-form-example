"""
Django settings for the django-file-form example project.

Only the settings relevant to django-file-form are commented; the rest is the
standard Django scaffold.
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Development-only key. Never use this in production.
SECRET_KEY = "django-insecure-example-key-XV6Uwvpnh5HKmZFxi9_XLz36p34GhCW8jfon"

DEBUG = True

ALLOWED_HOSTS = ["localhost", "127.0.0.1"]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # django-file-form provides the TemporaryUploadedFile model, the tus upload
    # endpoints and the static assets (file_form.js / file_form.css).
    "django_file_form",
    # The example app.
    "uploads",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

if DEBUG:
    # Logs /admin/ visitors in as a superuser, so the admin needs no password.
    MIDDLEWARE.append("uploads.middleware.DebugAdminLoginMiddleware")

ROOT_URLCONF = "example_project.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "example_project.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        # A file instead of the default in-memory test database. In memory, the
        # threads of the live server in the browser tests share one connection,
        # and uploads at the same time disturb each other's transactions.
        "TEST": {"NAME": BASE_DIR / "test_db.sqlite3"},
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"  # noqa: E501
    },
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"

# django-file-form stores uploads under MEDIA_ROOT, so MEDIA_ROOT is required.
MEDIA_ROOT = BASE_DIR / "media"
MEDIA_URL = "media/"

# --- django-file-form settings -------------------------------------------
# Directory (relative to MEDIA_ROOT) for files that are uploaded via tus but
# not yet attached to a saved form. Default: "temp_uploads".
FILE_FORM_UPLOAD_DIR = "temp_uploads"
# Require an authenticated user for the upload endpoints. Default: False.
FILE_FORM_MUST_LOGIN = False
# The tus upload endpoint keeps upload progress in the Django cache.
FILE_FORM_CACHE = "default"
FILE_FORM_CACHE_TIMEOUT = 3600 * 24
# Maximum size of a file in bytes. The tus endpoint refuses larger files; the
# forms in uploads/forms.py show it and also check it without JavaScript.
FILE_FORM_MAX_UPLOAD_SIZE = 10 * 1024 * 1024

# --- Optional: direct uploads to S3 (the /s3/ page) -----------------------
# With an S3 upload dir set on the form, the browser uploads files straight to
# the bucket (multipart, presigned URLs); Django only signs the requests. This
# needs ``uv sync --group s3`` and the settings below, read by
# django-file-form via django-storages. Leave the bucket name empty to turn the
# page off. See the README for running against a local moto server.
AWS_STORAGE_BUCKET_NAME = os.environ.get("AWS_STORAGE_BUCKET_NAME", "")
# Point at a local S3-compatible server; leave unset for AWS itself.
AWS_S3_ENDPOINT_URL = os.environ.get("AWS_S3_ENDPOINT_URL") or None
AWS_S3_REGION_NAME = os.environ.get("AWS_S3_REGION_NAME", "us-east-1")
# Access keys come from AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY in the
# environment; django-file-form looks them up there when not set here.

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
