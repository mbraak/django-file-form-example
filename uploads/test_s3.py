"""
Tests for the direct-to-S3 demo, against moto's in-process S3 mock.

They drive django-file-form's /s3upload/ endpoints the way file_form.js does.
Only the part upload itself is done with boto3 here: in the browser that is a
PUT to the presigned URL straight to the bucket, which never reaches Django.

Skipped unless the ``s3`` dependency group is installed.
"""

import json
import unittest
from importlib.util import find_spec
from io import StringIO
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from .models import S3Attachment, S3Document
from .s3 import DEFAULT_CORS_ORIGINS, copy_object, get_document_storage

HAS_S3_EXTRAS = all(find_spec(n) for n in ("boto3", "storages", "moto"))

if HAS_S3_EXTRAS:
    import boto3
    from moto import mock_aws

BUCKET = "test-bucket"
S3_SETTINGS = {
    "AWS_STORAGE_BUCKET_NAME": BUCKET,
    "AWS_S3_ENDPOINT_URL": None,
    "AWS_S3_REGION_NAME": "us-east-1",
    "AWS_ACCESS_KEY_ID": "testing",
    "AWS_SECRET_ACCESS_KEY": "testing",
}


def use_s3_storage(test_case):
    """
    Use the S3 settings of the test for the models. Django chose their storage
    when it started, and then S3 was probably off.
    """
    for model, field_name in [(S3Document, "main_file"), (S3Attachment, "file")]:
        field = model._meta.get_field(field_name)
        test_case.enterContext(
            mock.patch.object(field, "storage", get_document_storage())
        )


@unittest.skipUnless(HAS_S3_EXTRAS, "the s3 dependency group is not installed")
@override_settings(**S3_SETTINGS)
class S3UploadTests(TestCase):
    def setUp(self):
        mock = mock_aws()
        mock.start()
        self.addCleanup(mock.stop)

        self.s3 = boto3.client("s3", region_name="us-east-1")
        call_command("setup_s3_bucket", stdout=StringIO())
        use_s3_storage(self)

    def keys(self):
        objects = self.s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])
        return sorted(o["Key"] for o in objects)

    def read(self, field_file):
        """Read the object directly, without django-storages."""
        response = self.s3.get_object(Bucket=BUCKET, Key=field_file.name)
        return response["Body"].read()

    def submit(self, main, others=(), description="hello"):
        # The files are moved when the transaction is committed.
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                reverse("s3_demo"),
                {
                    "description": description,
                    "form_id": "33333333-3333-3333-3333-333333333333",
                    "input_file-uploads": json.dumps([main]),
                    "other_files-uploads": json.dumps(list(others)),
                },
                follow=True,
            )

    def s3_upload(self, filename: str, content: bytes) -> dict:
        """Upload ``content`` like file_form.js does; return its ``-uploads`` entry."""
        response = self.client.post(
            reverse("s3_upload"),
            {
                "filename": filename,
                "contentType": "text/plain",
                "s3UploadDir": "s3_example",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        key, upload_id = response.json()["key"], response.json()["uploadId"]
        self.assertEqual(key, f"temp_uploads/s3_example/{filename}")

        response = self.client.get(
            reverse("sign_part_upload", args=[upload_id, 1]), {"key": key}
        )
        self.assertIn(upload_id, response.json()["url"])

        # The browser PUTs the part to the presigned URL; do it with boto3.
        part = self.s3.upload_part(
            Bucket=BUCKET, Key=key, UploadId=upload_id, PartNumber=1, Body=content
        )

        response = self.client.post(
            reverse("complete_multipart_upload", args=[upload_id]) + f"?key={key}",
            {"parts": [{"ETag": part["ETag"], "PartNumber": 1}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

        return {
            "id": upload_id,
            "name": key,
            "original_name": filename,
            "size": len(content),
            "type": "s3",
        }

    def test_page_uses_s3_endpoint(self):
        response = self.client.get(reverse("s3_demo"))
        self.assertContains(response, 'name="s3_upload_dir" value="s3_example"')
        self.assertContains(
            response, f'name="upload_url" value="{reverse("s3_upload")}"'
        )

    def test_setup_command_sets_cors(self):
        rule = self.s3.get_bucket_cors(Bucket=BUCKET)["CORSRules"][0]
        self.assertEqual(rule["AllowedOrigins"], DEFAULT_CORS_ORIGINS)
        self.assertEqual(rule["ExposeHeaders"], ["ETag"])

        # Running it again (as after a moto restart) is fine.
        call_command(
            "setup_s3_bucket", "--origin=http://example.test", stdout=StringIO()
        )
        rule = self.s3.get_bucket_cors(Bucket=BUCKET)["CORSRules"][0]
        self.assertEqual(rule["AllowedOrigins"], ["http://example.test"])

    def test_save_moves_the_files(self):
        main = self.s3_upload("main.txt", b"main")
        others = [self.s3_upload("a.txt", b"aa"), self.s3_upload("b.txt", b"bbb")]

        response = self.submit(main, others)
        self.assertContains(response, "Saved &#x27;hello&#x27;")

        document = S3Document.objects.get()
        self.assertEqual(self.read(document.main_file), b"main")
        self.assertEqual(
            [self.read(a.file) for a in document.attachments.order_by("pk")],
            [b"aa", b"bbb"],
        )
        # Nothing is left under the temporary prefix.
        self.assertEqual(
            self.keys(),
            ["attachments/a.txt", "attachments/b.txt", "documents/main.txt"],
        )
        self.assertRegex(document.main_file.url, r"[?&](X-Amz-)?Signature=")
        self.assertContains(response, f'href="{escape(document.main_file.url)[:40]}')

    def test_save_does_not_overwrite_a_file_with_the_same_name(self):
        self.submit(self.s3_upload("same.txt", b"first"), description="first")
        self.submit(self.s3_upload("same.txt", b"second"), description="second")

        for description in ["first", "second"]:
            document = S3Document.objects.get(description=description)
            self.assertEqual(self.read(document.main_file), description.encode())

    def test_only_accepts_uploads_of_this_form(self):
        upload = self.s3_upload("main.txt", b"main")
        self.submit(upload, description="other user")
        saved_key = S3Document.objects.get().main_file.name
        upload = self.s3_upload("main.txt", b"main")

        for name in [
            saved_key,
            f"temp_uploads/s3_example/../../{saved_key}",
            f"temp_uploads/s3_example_2/../../{saved_key}",
        ]:
            # An object with exactly this key, because S3 allows dots in a key.
            self.s3.put_object(Bucket=BUCKET, Key=name, Body=b"main")
            keys = self.keys()

            for field_name, main, others in [
                ("input_file", {**upload, "name": name}, []),
                ("other_files", upload, [{**upload, "name": name}]),
            ]:
                with self.subTest(name=name, field_name=field_name):
                    response = self.submit(main, others)
                    self.assertFormError(
                        response.context["form"],
                        field_name,
                        "This is not a file that you uploaded here.",
                    )
                    self.assertEqual(self.keys(), keys)

        self.assertEqual(S3Document.objects.count(), 1)

    def test_does_not_accept_a_placeholder(self):
        response = self.submit(
            {"type": "placeholder", "id": "1", "name": "x.txt", "size": 1}
        )
        self.assertFormError(
            response.context["form"],
            "input_file",
            "This is not a file that you uploaded here.",
        )

    def test_submit_twice(self):
        main = self.s3_upload("main.txt", b"main")
        self.submit(main)
        response = self.submit(main)

        form = response.context["form"]
        self.assertFormError(
            form,
            "input_file",
            "main.txt: File is no longer available. Please upload it again.",
        )
        # The widget doesn't show the missing file as uploaded.
        self.assertEqual(form["input_file-uploads"].value(), "[]")
        self.assertEqual(S3Document.objects.count(), 1)
        self.assertEqual(self.read(S3Document.objects.get().main_file), b"main")

    def test_upload_disappears_while_saving(self):
        """E.g. a double click: both requests find the file, one moves it."""
        main = self.s3_upload("main.txt", b"main")

        def delete_and_copy(source_key, target_key):
            self.s3.delete_object(Bucket=BUCKET, Key=source_key)
            copy_object(source_key, target_key)

        with mock.patch("uploads.forms.copy_object", delete_and_copy):
            response = self.submit(main)

        self.assertContains(response, "The uploaded files are gone.")
        self.assertFalse(S3Document.objects.exists())

    def test_uploads_are_kept_when_saving_fails(self):
        main = self.s3_upload("main.txt", b"main")

        with (
            mock.patch.object(S3Document, "save", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            self.submit(main)

        self.assertIn(main["name"], self.keys())

    def test_save_without_javascript(self):
        response = self.client.post(
            reverse("s3_demo"),
            {
                "description": "hello",
                "input_file": SimpleUploadedFile("main.txt", b"main"),
                "other_files": [SimpleUploadedFile("a.txt", b"aa")],
            },
        )
        self.assertRedirects(response, reverse("s3_demo"))
        document = S3Document.objects.get()
        self.assertEqual(self.read(document.main_file), b"main")
        self.assertEqual(self.read(document.attachments.get().file), b"aa")

    def test_same_filename_gets_a_new_key(self):
        first = self.s3_upload("same.txt", b"1")
        response = self.client.post(
            reverse("s3_upload"),
            {"filename": "same.txt", "contentType": "", "s3UploadDir": "s3_example"},
            content_type="application/json",
        )
        self.assertNotEqual(response.json()["key"], first["name"])

    def test_missing_required_file_shows_error(self):
        response = self.client.post(reverse("s3_demo"), {"description": "x"})
        self.assertFormError(
            response.context["form"], "input_file", "This field is required."
        )

    def test_file_list_is_empty_at_first(self):
        response = self.client.get(reverse("s3_demo"))
        self.assertContains(response, "No temporary uploads.")

    def test_file_list_shows_uploads_with_presigned_links(self):
        self.s3_upload("old.txt", b"old")
        self.s3_upload("new.txt", b"newer")
        # Objects outside the demo's prefix are not listed.
        self.s3.put_object(Bucket=BUCKET, Key="elsewhere/other.txt", Body=b"x")

        response = self.client.get(reverse("s3_demo"))
        files = response.context["s3_files"]
        self.assertEqual({f["name"] for f in files}, {"old.txt", "new.txt"})
        self.assertEqual(
            [f["last_modified"] for f in files],
            sorted((f["last_modified"] for f in files), reverse=True),
        )
        self.assertContains(response, "temp_uploads/s3_example/")
        self.assertContains(response, "5\xa0bytes")
        self.assertNotContains(response, "other.txt")

        new = next(f for f in files if f["name"] == "new.txt")
        self.assertIn("/temp_uploads/s3_example/new.txt?", new["url"])
        self.assertRegex(new["url"], r"[?&](X-Amz-)?Signature=")
        self.assertContains(response, f'href="{escape(new["url"])}"')

    def test_file_list_reports_s3_errors(self):
        self.s3.delete_bucket_cors(Bucket=BUCKET)
        self.s3.delete_bucket(Bucket=BUCKET)

        response = self.client.get(reverse("s3_demo"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Could not list the bucket")
        self.assertContains(response, "NoSuchBucket")


@override_settings(AWS_STORAGE_BUCKET_NAME="")
class S3DisabledTests(TestCase):
    def test_page_explains_how_to_enable(self):
        response = self.client.get(reverse("s3_demo"))
        self.assertContains(response, "S3 uploads are turned off")
        self.assertNotContains(response, "initUploadFields")
