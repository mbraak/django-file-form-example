"""
Browser tests: they use the upload widget (file_form.js) in Chromium against a
live server. The tests in ``tests.py`` only imitate its requests.

Skipped unless the ``browser`` dependency group is installed.
"""

import os
import tempfile
import unittest
from unittest import mock

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings, tag
from django.urls import reverse
from django_file_form.django_util import get_upload_path
from django_file_form.models import TemporaryUploadedFile

from .models import Document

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
class BrowserTests(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        media_root = cls.enterClassContext(
            tempfile.TemporaryDirectory(prefix="dff-example-browser-test-")
        )
        cls.enterClassContext(override_settings(MEDIA_ROOT=media_root))
        get_upload_path().mkdir(parents=True, exist_ok=True)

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
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)

        self.page_errors = []
        self.page.on("pageerror", self.page_errors.append)

    def open(self, url_name):
        self.page.goto(self.live_server_url + reverse(url_name))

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
    def test_failed_upload(self):
        """The server refuses a file that is too large; the widget shows it."""
        self.open("simple_upload")
        self.choose_files("input_file", text_file("large.txt", b"x" * 11))

        row = self.file_row("large.txt")
        expect(row.locator(".dff-error")).to_have_text("Upload failed")
        expect(row.get_by_role("progressbar")).to_have_count(0)
        expect(row.get_by_role("button", name="Delete")).to_have_count(0)
        self.assertFalse(TemporaryUploadedFile.objects.exists())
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
