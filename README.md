# django-file-form example

A minimal Django project showing how to use
[django-file-form](https://github.com/mbraak/django-file-form): ajax (tus)
uploads with drag & drop, resumable chunked transfer and a fallback to plain
multipart posts when JavaScript is off.

## Run it

The project uses [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run python manage.py migrate
uv run python manage.py runserver
```

Then open <http://127.0.0.1:8000/>.

| URL                     | What it shows                                                |
| ----------------------- | ------------------------------------------------------------ |
| `/simple/`              | Plain `forms.Form` with a single and a multiple upload field |
| `/documents/new/`       | `ModelForm` that saves a `Document` plus `Attachment` rows   |
| `/documents/<id>/edit/` | The same form, starting with the saved files                 |
| `/`                     | List of saved documents                                      |
| `/accessibility/`       | Demo of the keyboard and screen reader support               |
| `/s3/`                  | Direct browser-to-S3 uploads (optional, see below)           |
| `/admin/`               | Django admin with the upload widget (no login if `DEBUG`)    |

Run the tests with `uv run python manage.py test`. The S3 tests are skipped
unless the `s3` dependency group is installed, and the browser tests unless the
`browser` group is. To run everything:

```sh
uv sync --group s3 --group browser
uv run playwright install chromium
uv run python manage.py test
```

The browser tests (`uploads/test_browser.py`) use the upload widget in Chromium
with [Playwright](https://playwright.dev/python/). Add `--tag browser` to run
only those, or `--exclude-tag browser` to leave them out.

## Optional: direct uploads to S3

With `s3_upload_dir` set on a form, the widget sends files straight from the
browser to an S3 bucket as multipart uploads. Django only signs each part URL
at `/s3upload/`; the file data never passes through it. See `S3UploadForm` in
`uploads/forms.py`.

Saving the form creates an `S3Document`, with an `S3Attachment` per extra file.
The files move from the temporary prefix to their final key with a copy inside
the bucket, so their data still doesn't pass through Django. The page lists the
documents with download links that Django presigns. The bucket stays private,
and the browser downloads straight from S3.

You don't need an AWS account to try it.
[moto](https://docs.getmoto.org/en/latest/docs/server_mode.html) runs a local
S3 server:

```sh
uv sync --group s3
uv run moto_server -p 9000
```

In another shell:

```sh
export AWS_STORAGE_BUCKET_NAME=example
export AWS_S3_ENDPOINT_URL=http://127.0.0.1:9000
export AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test
uv run python manage.py setup_s3_bucket
uv run python manage.py runserver
```

Then open <http://127.0.0.1:8000/s3/>. Without `AWS_STORAGE_BUCKET_NAME` the
page explains how to turn the demo on.

Things to know:

- **CORS.** The browser uploads to a different origin (the bucket), and it has
  to read each part's `ETag` response header. `setup_s3_bucket` sets a CORS
  rule that allows the runserver origins and exposes `ETag`. Pass
  `--origin https://your.site` (repeatable) for other origins. A missing
  `ETag` exposure is the usual cause of failing uploads.
- **moto keeps everything in memory.** After restarting `moto_server`, run
  `setup_s3_bucket` again. Uploaded files are gone, so the links of documents
  that you saved before don't work anymore.
- **Abandoned uploads are not cleaned up.** When a form isn't saved, its files
  stay under `temp_uploads/s3_example/` in the bucket: `delete_unused_files`
  only handles tus uploads. In a real project, expire the temporary prefix with
  a bucket lifecycle rule.
- **The browser sends the keys of the uploaded files.** `S3UploadForm` only
  accepts keys under its own temporary prefix, or a user could take any file in
  the bucket. That prefix is shared by all users here. In a project with
  accounts, use an `s3_upload_dir` per user.
- **A real bucket** works the same way. Leave `AWS_S3_ENDPOINT_URL` unset,
  set `AWS_S3_REGION_NAME`, and use real credentials. Run `setup_s3_bucket`
  once, or add the same CORS rule yourself.

## Linting

The project uses [Ruff](https://docs.astral.sh/ruff/) for linting and
formatting, configured in `pyproject.toml`.

```sh
uv run ruff check .   # lint (add --fix to auto-fix)
uv run ruff format .  # format
```

The GitHub Actions workflow in `.github/workflows/tests.yml` runs both Ruff
and the test suite on every push and pull request.

## How django-file-form is wired in

1. **`example_project/settings.py`**: add `django_file_form` to
   `INSTALLED_APPS`, set `MEDIA_ROOT`, optionally tune the `FILE_FORM_*`
   settings.
2. **`example_project/urls.py`**: `path("", include("django_file_form.urls"))`
   mounts the tus endpoint at `/upload/`.
3. **`uploads/forms.py`**: mix `FileFormMixin` into the form, use
   `UploadedFileField` / `MultipleUploadedFileField`, and call
   `delete_temporary_files()` after a successful save.
4. **`uploads/templates/uploads/base.html`** loads
   `file_form/file_form.css` and `file_form/file_form.js`;
   **`_upload_form.html`** calls `initUploadFields(formElement, options)`.
5. **`uv run python manage.py migrate`** creates the `TemporaryUploadedFile` table.
6. **`uploads/apps.py`** creates `MEDIA_ROOT/temp_uploads/` on startup. The
   tus endpoint writes chunks there but does not create the directory itself.

7. **`UploadSizeLimitMixin`** in `uploads/forms.py` and
   **`uploads/static/uploads/upload_errors.js`** show the maximum file size
   (`FILE_FORM_MAX_UPLOAD_SIZE`) and explain why a file was refused.

Files uploaded through the widget land in `MEDIA_ROOT/temp_uploads/` until the
form is saved. Run `uv run python manage.py delete_unused_files` periodically to clean
up uploads from abandoned forms.
