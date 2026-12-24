"""
End-to-end tests that drive the tus upload endpoint the way file_form.js does,
then submit the form with the resulting form_id.
"""

import base64
import json
import shutil
import tempfile

from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django_file_form.django_util import get_upload_path
from django_file_form.models import TemporaryUploadedFile

from .models import Attachment, Document

TEMP_MEDIA_ROOT = tempfile.mkdtemp(prefix="dff-example-test-")


def tus_upload(
    client: Client, form_id: str, field_name: str, filename: str, content: bytes
):
    """Upload ``content`` via the tus protocol, as the JavaScript widget does."""

    def b64(value: str) -> str:
        return base64.b64encode(value.encode()).decode()

    metadata = ",".join(
        [
            f"filename {b64(filename)}",
            f"fieldName {b64(field_name)}",
            f"formId {b64(form_id)}",
        ]
    )
    response = client.post(
        reverse("tus_upload"),
        headers={
            "Tus-Resumable": "1.0.0",
            "Upload-Length": str(len(content)),
            "Upload-Metadata": metadata,
        },
    )
    assert response.status_code == 201, response.content
    location = response["Location"]

    response = client.patch(
        location,
        data=content,
        content_type="application/offset+octet-stream",
        headers={"Tus-Resumable": "1.0.0", "Upload-Offset": "0"},
    )
    assert response.status_code == 204, response.content


def add_attachment(document, filename):
    attachment = Attachment(document=document)
    attachment.file.save(filename, ContentFile(b"content"))
    return attachment


def shown_names(attachments):
    """The hidden input with the saved attachments that are on the page."""
    return json.dumps([attachment.file.name for attachment in attachments])


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class TusFlowTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # The overridden MEDIA_ROOT is empty; the tus endpoint needs the
        # temp upload directory to exist (see UploadsConfig.ready).
        get_upload_path().mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA_ROOT, ignore_errors=True)

    def test_pages_render(self):
        for name in [
            "document_list",
            "document_create",
            "simple_upload",
            "accessibility",
        ]:
            with self.subTest(name=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)

        response = self.client.get(reverse("document_create"))
        self.assertContains(response, 'name="form_id"')
        self.assertContains(response, "initUploadFields")
        self.assertContains(response, "file_form/file_form.js")

    def test_simple_form_with_tus_uploads(self):
        form_id = "11111111-1111-1111-1111-111111111111"
        tus_upload(self.client, form_id, "input_file", "main.txt", b"main")
        tus_upload(self.client, form_id, "other_files", "a.pdf", b"a")
        tus_upload(self.client, form_id, "other_files", "b.pdf", b"b")
        self.assertEqual(TemporaryUploadedFile.objects.count(), 3)

        response = self.client.post(
            reverse("simple_upload"),
            {"description": "hello", "form_id": form_id},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "main.txt")
        self.assertContains(response, "a.pdf")
        self.assertContains(response, "b.pdf")
        # delete_temporary_files() removed the temporary copies.
        self.assertEqual(TemporaryUploadedFile.objects.count(), 0)

    def test_model_form_with_tus_uploads(self):
        form_id = "22222222-2222-2222-2222-222222222222"
        tus_upload(self.client, form_id, "main_file", "report.txt", b"report")
        tus_upload(self.client, form_id, "attachments", "one.txt", b"1")
        tus_upload(self.client, form_id, "attachments", "two.txt", b"2")

        response = self.client.post(
            reverse("document_create"), {"title": "Report", "form_id": form_id}
        )
        document = Document.objects.get()
        self.assertRedirects(response, reverse("document_detail", args=[document.pk]))
        self.assertEqual(document.title, "Report")
        self.assertTrue(document.main_file.name.startswith("documents/report"))
        self.assertEqual(document.main_file.read(), b"report")
        self.assertCountEqual(
            [a.file.read() for a in document.attachments.all()], [b"1", b"2"]
        )
        self.assertEqual(TemporaryUploadedFile.objects.count(), 0)

    def test_model_form_without_javascript(self):
        """A regular multipart post (no tus) still works."""
        response = self.client.post(
            reverse("document_create"),
            {
                "title": "Plain",
                "main_file": SimpleUploadedFile("plain.txt", b"plain"),
                "attachments": [
                    SimpleUploadedFile("x.txt", b"x"),
                    SimpleUploadedFile("y.txt", b"y"),
                ],
            },
        )
        document = Document.objects.get()
        self.assertRedirects(response, reverse("document_detail", args=[document.pk]))
        self.assertEqual(document.attachments.count(), 2)

    def create_document(self):
        self.client.post(
            reverse("document_create"),
            {
                "title": "Report",
                "main_file": SimpleUploadedFile("report.txt", b"report"),
                "attachments": [
                    SimpleUploadedFile("one.txt", b"1"),
                    SimpleUploadedFile("two.txt", b"2"),
                ],
            },
        )
        return Document.objects.get()

    def edit_document(self, document, *, keep, **data):
        """Post the edit form; ``keep`` has the saved files per upload field."""
        for field_name, files in keep.items():
            data[f"{field_name}-uploads"] = json.dumps(
                [{"name": f.name, "size": f.size, "type": "existing"} for f in files]
            )

        # Files are deleted from storage on commit.
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                reverse("document_update", args=[document.pk]),
                {"attachments-shown": shown_names(document.attachments.all()), **data},
            )

    def test_detail_shows_filenames_without_directory(self):
        document = self.create_document()
        response = self.client.get(reverse("document_detail", args=[document.pk]))

        for file in [document.main_file, *(a.file for a in document.attachments.all())]:
            name = file.name.split("/")[-1]
            self.assertContains(response, f'<a href="{file.url}">{name}</a>', html=True)

    def test_edit_form_starts_with_saved_files(self):
        document = self.create_document()
        form = self.client.get(reverse("document_update", args=[document.pk])).context[
            "form"
        ]

        # Newer versions of django-file-form add more keys.
        [main_file] = json.loads(form["main_file-uploads"].value())
        self.assertEqual(main_file["name"], document.main_file.name)
        self.assertEqual(main_file["size"], 6)
        self.assertEqual(main_file["type"], "existing")
        self.assertCountEqual(
            [f["name"] for f in json.loads(form["attachments-uploads"].value())],
            [a.file.name for a in document.attachments.all()],
        )

    def test_edit_keeps_files(self):
        document = self.create_document()
        attachments = list(document.attachments.all())
        response = self.edit_document(
            document,
            title="Renamed",
            keep={
                "main_file": [document.main_file],
                "attachments": [a.file for a in attachments],
            },
        )
        self.assertRedirects(response, reverse("document_detail", args=[document.pk]))

        edited = Document.objects.get()
        self.assertEqual(edited.title, "Renamed")
        self.assertEqual(edited.main_file.name, document.main_file.name)
        self.assertEqual(edited.main_file.read(), b"report")
        self.assertCountEqual(edited.attachments.all(), attachments)
        for attachment in attachments:
            self.assertTrue(attachment.file.storage.exists(attachment.file.name))

    def test_edit_replaces_and_removes_files(self):
        document = self.create_document()
        one, two = document.attachments.order_by("pk")
        form_id = "33333333-3333-3333-3333-333333333333"
        tus_upload(self.client, form_id, "main_file", "new.txt", b"new")
        tus_upload(self.client, form_id, "attachments", "three.txt", b"3")

        self.edit_document(
            document,
            title="Report",
            form_id=form_id,
            keep={"main_file": [], "attachments": [one.file]},
        )

        edited = Document.objects.get()
        self.assertEqual(edited.main_file.read(), b"new")
        self.assertEqual(
            [a.file.read() for a in edited.attachments.order_by("pk")], [b"1", b"3"]
        )
        # The old files are gone from storage too.
        storage = document.main_file.storage
        self.assertFalse(storage.exists(document.main_file.name))
        self.assertFalse(storage.exists(two.file.name))
        self.assertEqual(TemporaryUploadedFile.objects.count(), 0)

    def test_edit_after_a_change_in_another_tab(self):
        document = self.create_document()
        one, two = document.attachments.order_by("pk")
        shown = shown_names([one, two])

        # In the other tab: remove an attachment, add one, replace the main file.
        one_file = one.file
        one.delete()
        three = add_attachment(document, "three.txt")
        other_tab = Document.objects.get()
        other_tab.main_file.save("other.txt", ContentFile(b"other"))
        new_main_file = other_tab.main_file.name

        # This tab still has the old files, and the user removes the second one.
        self.edit_document(
            document,
            title="Renamed",
            keep={"main_file": [document.main_file], "attachments": [one_file]},
            **{"attachments-shown": shown},
        )

        edited = Document.objects.get()
        self.assertEqual(edited.title, "Renamed")
        self.assertEqual(edited.main_file.name, new_main_file)
        self.assertTrue(edited.main_file.storage.exists(new_main_file))
        self.assertEqual(edited.attachments.get(), three)
        self.assertTrue(three.file.storage.exists(three.file.name))
        self.assertFalse(two.file.storage.exists(two.file.name))

    def test_edit_only_removes_attachments_of_the_document(self):
        document = self.create_document()
        other = Document.objects.create(title="Other", main_file="other.txt")
        other_attachment = add_attachment(other, "other.txt")

        for shown in ["", "x", "{}", "[1, null]", shown_names([other_attachment])]:
            with self.subTest(shown=shown):
                response = self.edit_document(
                    document,
                    title="Report",
                    keep={"main_file": [document.main_file], "attachments": []},
                    **{"attachments-shown": shown},
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(Attachment.objects.count(), 3)

    def test_edit_keeps_attachment_with_missing_file(self):
        """The widget doesn't show it, so the user didn't remove it."""
        document = self.create_document()
        one, two = document.attachments.order_by("pk")
        one.file.storage.delete(one.file.name)

        url = reverse("document_update", args=[document.pk])
        form = self.client.get(url).context["form"]
        names = ["form_id", "main_file-uploads", "attachments-uploads"]
        data = {name: form[name].value() for name in [*names, "attachments-shown"]}
        self.assertEqual(data["attachments-shown"], shown_names([two]))

        response = self.client.post(url, {"title": "Report", **data})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(document.attachments.count(), 2)

    def test_edit_requires_main_file(self):
        document = self.create_document()
        response = self.edit_document(
            document, title="Report", keep={"main_file": [], "attachments": []}
        )
        self.assertFormError(
            response.context["form"], "main_file", "This field is required."
        )
        # Nothing is removed when the form is invalid.
        self.assertEqual(Document.objects.get().attachments.count(), 2)
        self.assertTrue(document.main_file.storage.exists(document.main_file.name))

    def test_missing_required_file_shows_error(self):
        response = self.client.post(reverse("document_create"), {"title": "No file"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Document.objects.exists())
        self.assertFormError(
            response.context["form"], "main_file", "This field is required."
        )

    @override_settings(FILE_FORM_MAX_UPLOAD_SIZE=10)
    def test_too_large_file_without_javascript(self):
        too_large = "File is too large. The maximum size is 10\xa0bytes."

        for field_name in ["main_file", "attachments"]:
            with self.subTest(field_name=field_name):
                files = {"main_file": SimpleUploadedFile("ok.txt", b"x" * 10)}
                files[field_name] = SimpleUploadedFile("large.txt", b"x" * 11)
                response = self.client.post(
                    reverse("document_create"), {"title": "Large", **files}
                )
                self.assertFormError(
                    response.context["form"], field_name, f"large.txt: {too_large}"
                )

        self.assertFalse(Document.objects.exists())

    def test_edit_keeps_files_above_a_lower_limit(self):
        document = self.create_document()
        attachments = [a.file for a in document.attachments.all()]

        with override_settings(FILE_FORM_MAX_UPLOAD_SIZE=0):
            self.edit_document(
                document,
                title="Renamed",
                keep={"main_file": [document.main_file], "attachments": attachments},
            )

        edited = Document.objects.get()
        self.assertEqual(edited.title, "Renamed")
        self.assertEqual(edited.attachments.count(), 2)

    def test_accessibility_demo_without_javascript(self):
        response = self.client.post(
            reverse("accessibility"),
            {
                "documents": [
                    SimpleUploadedFile("a.txt", b"a"),
                    SimpleUploadedFile("b.txt", b"b"),
                ]
            },
            follow=True,
        )
        self.assertContains(response, "Received files: a.txt, b.txt")


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT, DEBUG=True)
class DocumentAdminTests(TestCase):
    """With DEBUG on, the admin logs in by itself."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        get_upload_path().mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA_ROOT, ignore_errors=True)

    def test_add_and_change(self):
        form_id = "44444444-4444-4444-4444-444444444444"
        tus_upload(self.client, form_id, "main_file", "report.txt", b"report")
        tus_upload(self.client, form_id, "attachments", "one.txt", b"1")
        tus_upload(self.client, form_id, "attachments", "two.txt", b"2")

        list_url = reverse("admin:uploads_document_changelist")
        response = self.client.post(
            reverse("admin:uploads_document_add"),
            {"title": "Report", "form_id": form_id},
        )
        self.assertRedirects(response, list_url)

        document = Document.objects.get()
        self.assertEqual(document.main_file.read(), b"report")
        one, two = document.attachments.order_by("pk")
        self.assertEqual([one.file.read(), two.file.read()], [b"1", b"2"])
        self.assertEqual(TemporaryUploadedFile.objects.count(), 0)

        # Replace the main file and remove an attachment.
        form_id = "55555555-5555-5555-5555-555555555555"
        tus_upload(self.client, form_id, "main_file", "new.txt", b"new")
        kept = [{"name": one.file.name, "size": 1, "type": "existing"}]

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("admin:uploads_document_change", args=[document.pk]),
                {
                    "title": "Changed",
                    "form_id": form_id,
                    "main_file-uploads": "[]",
                    "attachments-uploads": json.dumps(kept),
                    "attachments-shown": shown_names([one, two]),
                },
            )
        self.assertRedirects(response, list_url)

        changed = Document.objects.get()
        self.assertEqual(changed.title, "Changed")
        self.assertEqual(changed.main_file.read(), b"new")
        self.assertEqual(changed.attachments.get(), one)
        storage = document.main_file.storage
        self.assertFalse(storage.exists(document.main_file.name))
        self.assertFalse(storage.exists(two.file.name))


class DebugAdminLoginTests(TestCase):
    @override_settings(DEBUG=True)
    def test_admin_needs_no_login_in_debug(self):
        response = self.client.get("/admin/")
        self.assertEqual(response.status_code, 200)

    @override_settings(DEBUG=False)
    def test_admin_requires_login_without_debug(self):
        response = self.client.get("/admin/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login/", response["Location"])
