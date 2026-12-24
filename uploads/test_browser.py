"""
Browser tests: they use the upload widget (file_form.js) in Chromium against a
live server. The tests in ``tests.py`` only imitate its requests.

Skipped unless the ``browser`` dependency group is installed. The S3 test also
needs the ``s3`` group.
"""

import os
import tempfile
import unittest
from io import StringIO
from unittest import mock

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.test import override_settings, tag
from django.urls import reverse
from django_file_form.django_util import get_upload_path
from django_file_form.models import TemporaryUploadedFile

from .models import Attachment, Document, S3Document
from .test_s3 import HAS_S3_EXTRAS, S3_SETTINGS, use_s3_storage

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    HAS_PLAYWRIGHT = False
else:
    HAS_PLAYWRIGHT = True


def text_file(name: str, content: bytes = b"content"):
    return {"name": name, "mimeType": "text/plain", "buffer": content}


@tag("browser")
@unittest.skipUnless(HAS_PLAYWRIGHT, "the browser dependency group is not installed")
class BrowserTestCase(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        # Playwright's sync API runs an event loop in this thread, which makes
        # Django refuse to use the ORM here.
        cls.enterClassContext(
            mock.patch.dict(os.environ, {"DJANGO_ALLOW_ASYNC_UNSAFE": "true"})
        )
        super().setUpClass()

        playwright = cls.enterClassContext(sync_playwright())
        cls.browser = playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        # A new directory for each test, so Django doesn't have to rename files.
        media_root = self.enterContext(
            tempfile.TemporaryDirectory(prefix="dff-example-browser-test-")
        )
        self.enterContext(override_settings(MEDIA_ROOT=media_root))
        get_upload_path().mkdir(parents=True)

        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)

        self.page_errors = []
        self.page.on("pageerror", self.page_errors.append)

    def open(self, url_name, *args):
        self.page.goto(self.live_server_url + reverse(url_name, args=args))

    def create_document(self):
        document = Document(title="Report")
        document.main_file.save("report.txt", ContentFile(b"report"))
        for name in ["one.txt", "two.txt"]:
            attachment = Attachment(document=document)
            attachment.file.save(name, ContentFile(name.encode()))
        return document

    def choose_files(self, field_name, *files):
        self.page.locator(f'input[type="file"][name="{field_name}"]').set_input_files(
            list(files)
        )

    def file_row(self, filename):
        return self.page.locator(".dff-file").filter(has_text=filename)

    def expect_uploaded(self, filename):
        expect(
            self.file_row(filename).get_by_role("button", name="Delete")
        ).to_be_visible()

    def assert_no_page_errors(self):
        self.assertEqual([str(error) for error in self.page_errors], [])


class BrowserTests(BrowserTestCase):
    @override_settings(FILE_FORM_MAX_UPLOAD_SIZE=10 * 1024 * 1024)
    def test_upload_and_submit(self):
        # Larger than the widget's chunk size (2.5 MB), so it takes two requests.
        content = bytes(range(256)) * 12_000
        patch_requests = []
        self.page.on(
            "request",
            lambda request: (
                patch_requests.append(request) if request.method == "PATCH" else None
            ),
        )

        self.open("document_create")
        self.page.get_by_label("Title").fill("Report")
        self.choose_files("main_file", text_file("report.txt", content))
        self.expect_uploaded("report.txt")
        self.assertEqual(len(patch_requests), 2)

        self.choose_files("attachments", text_file("one.txt"), text_file("two.txt"))
        self.expect_uploaded("one.txt")
        self.expect_uploaded("two.txt")

        # The files are on the server before the form is submitted.
        self.assertEqual(TemporaryUploadedFile.objects.count(), 3)

        self.page.get_by_role("button", name="Save document").click()
        expect(self.page.get_by_role("heading", name="Report")).to_be_visible()

        document = Document.objects.get()
        with document.main_file.open() as main_file:
            self.assertEqual(main_file.read(), content)
        self.assertEqual(document.attachments.count(), 2)
        self.assertEqual(TemporaryUploadedFile.objects.count(), 0)
        self.assert_no_page_errors()

    def test_delete_upload(self):
        self.open("simple_upload")
        self.page.get_by_label("Description").fill("hello")
        self.choose_files("input_file", text_file("main.txt"))
        self.choose_files(
            "other_files",
            {"name": "keep.pdf", "mimeType": "application/pdf", "buffer": b"keep"},
            {"name": "remove.pdf", "mimeType": "application/pdf", "buffer": b"remove"},
        )
        for filename in ["main.txt", "keep.pdf", "remove.pdf"]:
            self.expect_uploaded(filename)

        self.file_row("remove.pdf").get_by_role("button", name="Delete").click()
        expect(self.file_row("remove.pdf")).to_have_count(0)
        self.assertCountEqual(
            TemporaryUploadedFile.objects.values_list("original_filename", flat=True),
            ["main.txt", "keep.pdf"],
        )

        self.page.get_by_role("button", name="Upload", exact=True).click()
        expect(self.page.locator(".messages")).to_have_text(
            "Received 'hello' with files: main.txt, keep.pdf"
        )
        self.assert_no_page_errors()

    @override_settings(FILE_FORM_MAX_UPLOAD_SIZE=10)
    def test_too_large_upload(self):
        """The server refuses a file that is too large; the widget says why."""
        self.open("simple_upload")
        expect(self.page.get_by_text("Maximum 10 bytes per file.")).to_have_count(2)
        self.choose_files("input_file", text_file("large.txt", b"x" * 11))

        row = self.file_row("large.txt")
        message = "File is too large. The maximum size is 10 bytes."
        expect(row.locator(".dff-error")).to_have_text(message)
        expect(self.page.locator(".dff-status").first).to_have_text(
            f"large.txt: {message}"
        )
        expect(row.get_by_role("progressbar")).to_have_count(0)
        expect(row.get_by_role("button", name="Delete")).to_have_count(0)
        self.assertFalse(TemporaryUploadedFile.objects.exists())
        self.assert_no_page_errors()

    def test_failed_upload(self):
        """Another error doesn't say that the file is too large."""
        self.page.route("**/upload/", lambda route: route.fulfill(status=400))
        self.open("simple_upload")
        self.choose_files("input_file", text_file("main.txt"))

        expect(self.file_row("main.txt").locator(".dff-error")).to_have_text(
            "Upload failed"
        )
        self.assert_no_page_errors()

    def test_uploads_survive_a_validation_error(self):
        self.open("document_create")
        # Passes the browser's required check, but Django strips the spaces.
        self.page.get_by_label("Title").fill("   ")
        self.choose_files("main_file", text_file("report.txt", b"report"))
        self.expect_uploaded("report.txt")

        self.page.get_by_role("button", name="Save document").click()
        expect(self.page.locator(".errorlist")).to_have_text("This field is required.")
        self.expect_uploaded("report.txt")

        # Submit again without choosing the file again.
        self.page.get_by_label("Title").fill("Report")
        self.page.get_by_role("button", name="Save document").click()
        expect(self.page.get_by_role("heading", name="Report")).to_be_visible()

        with Document.objects.get().main_file.open() as main_file:
            self.assertEqual(main_file.read(), b"report")
        self.assert_no_page_errors()

    def test_edit_document(self):
        document = self.create_document()
        storage = document.main_file.storage
        one, two = document.attachments.order_by("pk")

        self.open("document_detail", document.pk)
        self.page.get_by_role("link", name="Edit").click()
        for filename in ["report.txt", "one.txt", "two.txt"]:
            self.expect_uploaded(filename)

        self.file_row("two.txt").get_by_role("button", name="Delete").click()
        expect(self.file_row("two.txt")).to_have_count(0)
        self.choose_files("main_file", text_file("new.txt", b"new"))
        self.expect_uploaded("new.txt")
        expect(self.file_row("report.txt")).to_have_count(0)
        self.choose_files("attachments", text_file("three.txt", b"three"))
        self.expect_uploaded("three.txt")

        # The changes survive a validation error, and nothing is saved yet.
        self.page.get_by_label("Title").fill("   ")
        self.page.get_by_role("button", name="Save document").click()
        expect(self.page.locator(".errorlist")).to_have_text("This field is required.")
        for filename in ["new.txt", "one.txt", "three.txt"]:
            self.expect_uploaded(filename)
        expect(self.page.locator(".dff-file")).to_have_count(3)
        self.assertTrue(storage.exists(document.main_file.name))
        self.assertTrue(storage.exists(two.file.name))

        self.page.get_by_label("Title").fill("Changed")
        self.page.get_by_role("button", name="Save document").click()
        expect(self.page.get_by_role("heading", name="Changed")).to_be_visible()

        edited = Document.objects.get()
        with edited.main_file.open() as main_file:
            self.assertEqual(main_file.read(), b"new")
        kept, added = edited.attachments.order_by("pk")
        self.assertEqual(kept, one)
        self.assertTrue(storage.exists(one.file.name))
        with added.file.open() as added_file:
            self.assertEqual(added_file.read(), b"three")

        # The replaced and the deleted file are gone from storage.
        self.assertFalse(storage.exists(document.main_file.name))
        self.assertFalse(storage.exists(two.file.name))
        self.assertEqual(TemporaryUploadedFile.objects.count(), 0)
        self.assert_no_page_errors()

    def check_two_tabs(self, url_name, button):
        """Saving an old page keeps the attachments added in another tab."""
        document = self.create_document()
        first_tab = self.page
        self.open(url_name, document.pk)
        self.expect_uploaded("two.txt")

        self.page = self.browser.new_page()
        self.open(url_name, document.pk)
        self.choose_files("attachments", text_file("three.txt"))
        self.expect_uploaded("three.txt")
        self.page.get_by_role("button", name=button, exact=True).click()
        self.page.wait_for_url(lambda url: not url.endswith(("/edit/", "/change/")))
        self.page.close()
        self.assertEqual(document.attachments.count(), 3)

        # Also after a validation error, which renders the page again.
        self.page = first_tab
        self.file_row("two.txt").get_by_role("button", name="Delete").click()
        expect(self.file_row("two.txt")).to_have_count(0)
        self.page.get_by_label("Title").fill("   ")
        self.page.get_by_role("button", name=button, exact=True).click()
        expect(self.page.locator(".errorlist")).to_have_text("This field is required.")
        self.expect_uploaded("one.txt")
        self.page.get_by_label("Title").fill("Changed")
        self.page.get_by_role("button", name=button, exact=True).click()
        self.page.wait_for_url(lambda url: not url.endswith(("/edit/", "/change/")))

        document.refresh_from_db()
        self.assertEqual(document.title, "Changed")
        names = [a.file.name for a in document.attachments.order_by("pk")]
        self.assertEqual(names, ["attachments/one.txt", "attachments/three.txt"])
        self.assert_no_page_errors()

    def test_edit_document_in_two_tabs(self):
        self.check_two_tabs("document_update", "Save document")

    @override_settings(DEBUG=True)
    def test_admin_in_two_tabs(self):
        self.check_two_tabs("admin:uploads_document_change", "Save")

    def test_edit_document_without_javascript(self):
        """Saved files are kept when the widget can't list them."""
        document = self.create_document()
        attachments = list(document.attachments.order_by("pk"))

        context = self.browser.new_context(java_script_enabled=False)
        self.addCleanup(context.close)
        self.page = context.new_page()

        self.open("document_update", document.pk)
        expect(self.page.locator(".dff-file")).to_have_count(0)
        self.page.get_by_label("Title").fill("Changed")
        self.page.get_by_role("button", name="Save document").click()
        expect(self.page.get_by_role("heading", name="Changed")).to_be_visible()

        edited = Document.objects.get()
        with edited.main_file.open() as main_file:
            self.assertEqual(main_file.read(), b"report")
        self.assertEqual(list(edited.attachments.order_by("pk")), attachments)
        for attachment in attachments:
            self.assertTrue(attachment.file.storage.exists(attachment.file.name))

    @override_settings(DEBUG=True)
    def test_admin(self):
        """With DEBUG on, the admin logs in by itself."""
        document = self.create_document()
        storage = document.main_file.storage
        one, two = document.attachments.order_by("pk")

        self.open("admin:uploads_document_change", document.pk)
        for filename in ["report.txt", "one.txt", "two.txt"]:
            self.expect_uploaded(filename)

        self.file_row("two.txt").get_by_role("button", name="Delete").click()
        expect(self.file_row("two.txt")).to_have_count(0)
        self.choose_files("main_file", text_file("new.txt", b"new"))
        self.expect_uploaded("new.txt")
        self.choose_files("attachments", text_file("three.txt", b"three"))
        self.expect_uploaded("three.txt")

        self.page.get_by_role("button", name="Save", exact=True).click()
        expect(self.page.locator(".messagelist .success")).to_contain_text(
            "was changed successfully"
        )

        changed = Document.objects.get()
        with changed.main_file.open() as main_file:
            self.assertEqual(main_file.read(), b"new")
        kept, added = changed.attachments.order_by("pk")
        self.assertEqual(kept, one)
        with added.file.open() as added_file:
            self.assertEqual(added_file.read(), b"three")
        self.assertFalse(storage.exists(document.main_file.name))
        self.assertFalse(storage.exists(two.file.name))
        self.assertEqual(TemporaryUploadedFile.objects.count(), 0)
        self.assert_no_page_errors()


@unittest.skipUnless(HAS_S3_EXTRAS, "the s3 dependency group is not installed")
class S3BrowserTests(BrowserTestCase):
    """The browser uploads straight to a local S3 server."""

    def setUp(self):
        super().setUp()

        from moto.server import ThreadedMotoServer

        server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
        server.start()
        self.addCleanup(server.stop)
        host, port = server.get_host_and_port()
        self.s3_url = f"http://{host}:{port}"

        self.enterContext(
            override_settings(**{**S3_SETTINGS, "AWS_S3_ENDPOINT_URL": self.s3_url})
        )
        call_command(
            "setup_s3_bucket", "--origin", self.live_server_url, stdout=StringIO()
        )
        use_s3_storage(self)

    def test_upload_and_save(self):
        # Larger than a part (5 MB), so it takes two requests.
        content = bytes(range(256)) * 24_000
        put_urls = []
        self.page.on(
            "request",
            lambda request: (
                put_urls.append(request.url) if request.method == "PUT" else None
            ),
        )

        self.open("s3_demo")
        self.page.get_by_label("Description").fill("Report")
        self.choose_files("input_file", text_file("report.txt", content))
        self.expect_uploaded("report.txt")
        self.choose_files("other_files", text_file("one.txt", b"one"))
        self.expect_uploaded("one.txt")

        # Two parts and one part, straight to S3.
        self.assertEqual(len(put_urls), 3)
        for url in put_urls:
            self.assertTrue(url.startswith(self.s3_url))

        self.page.get_by_role("button", name="Upload", exact=True).click()
        expect(self.page.locator(".messages")).to_have_text("Saved 'Report'")
        expect(self.page.get_by_text("No temporary uploads.")).to_be_visible()

        link = self.page.get_by_role("link", name="report.txt", exact=True)
        response = self.page.request.get(link.get_attribute("href"))
        self.assertEqual(response.status, 200)
        self.assertEqual(response.body(), content)

        document = S3Document.objects.get()
        self.assertEqual(document.attachments.get().file.name, "attachments/one.txt")
        self.assert_no_page_errors()
