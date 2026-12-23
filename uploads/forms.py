"""
Two ways of using django-file-form:

* ``SimpleUploadForm`` is a plain ``forms.Form``. The view decides what to do
  with the uploaded files.
* ``DocumentForm`` is a ``ModelForm``, for creating and editing. Its ``save``
  stores the main file on the model and keeps an ``Attachment`` per extra file.

In both cases the form must:

1. Mix in ``FileFormMixin``. It adds the hidden ``form_id`` and ``upload_url``
   inputs the JavaScript widget needs and looks up files that were already
   uploaded via tus when the form is bound.
2. Use ``UploadedFileField`` / ``MultipleUploadedFileField`` instead of
   Django's ``FileField``.
3. Call ``delete_temporary_files()`` after a successful save, so the temporary
   copies in ``MEDIA_ROOT/temp_uploads`` are removed.
"""

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models.fields.files import FieldFile
from django.template.defaultfilters import filesizeformat
from django_file_form.forms import (
    FileFormMixin,
    MultipleUploadedFileField,
    UploadedFileField,
)

from .models import Attachment, Document, S3Attachment, S3Document
from .s3 import copy_object, delete_object, is_uploaded_key


def get_too_large_message():
    max_size = settings.FILE_FORM_MAX_UPLOAD_SIZE
    return f"This file is too large. The maximum size is {filesizeformat(max_size)}."


def validate_upload_size(value):
    """
    Check one or more uploaded files. The tus endpoint already refuses large
    files, but without JavaScript they are part of the form post.
    """
    for file in value if isinstance(value, list) else [value]:
        # Files that are saved already are fine, also if the limit was higher.
        if (
            not isinstance(file, FieldFile)
            and file.size > settings.FILE_FORM_MAX_UPLOAD_SIZE
        ):
            raise ValidationError(
                "%(name)s: %(message)s",
                code="too_large",
                params={"name": file.name, "message": get_too_large_message()},
            )


class UploadSizeLimitMixin:
    """Shows and checks ``FILE_FORM_MAX_UPLOAD_SIZE`` for the upload fields."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        limit = filesizeformat(settings.FILE_FORM_MAX_UPLOAD_SIZE)

        for field in self.fields.values():
            if isinstance(field, UploadedFileField):
                field.validators.append(validate_upload_size)
                field.help_text = f"{field.help_text} Maximum {limit} per file.".strip()

    # For the JavaScript, see upload_errors.js.
    @property
    def too_large_message(self):
        return get_too_large_message()


class SimpleUploadForm(UploadSizeLimitMixin, FileFormMixin, forms.Form):
    description = forms.CharField(max_length=200)
    input_file = UploadedFileField(help_text="A single file.")
    other_files = MultipleUploadedFileField(
        required=False,
        accept="image/*,.pdf",
        help_text="Optional; several files, images or PDFs only.",
    )

    def save(self):
        """Return a summary of what was uploaded, then clean up."""
        summary = {
            "description": self.cleaned_data["description"],
            "input_file": self.cleaned_data["input_file"].name,
            "other_files": [f.name for f in self.cleaned_data["other_files"] or []],
        }
        self.delete_temporary_files()
        return summary


class DocumentForm(UploadSizeLimitMixin, FileFormMixin, forms.ModelForm):
    """
    Creates or edits a document.

    When editing, the widget starts with the saved files. ``ModelForm`` takes
    care of ``main_file``; ``attachments`` is not a model field, so the form
    passes the saved files as initial data and compares them when saving.

    ``shown_attachments`` has the ids of the attachments that were on the page.
    Someone else can add an attachment while the page is open. It isn't in the
    submitted files either, but that doesn't mean that the user removed it.

    The admin uses this form too, see ``DocumentAdmin``.
    """

    attachments = MultipleUploadedFileField(required=False)
    shown_attachments = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = Document
        fields = ["title", "main_file"]
        field_classes = {"main_file": UploadedFileField}

    def __init__(self, *args, instance=None, initial=None, **kwargs):
        if instance and instance.pk:
            # The widget doesn't show files that are missing from storage.
            attachments = [
                attachment
                for attachment in instance.attachments.all()
                if attachment.file.storage.exists(attachment.file.name)
            ]
            initial = {
                "attachments": [attachment.file for attachment in attachments],
                "shown_attachments": ",".join(str(a.pk) for a in attachments),
                **(initial or {}),
            }

        super().__init__(*args, instance=instance, initial=initial, **kwargs)

    @transaction.atomic
    def save(self, commit=True):
        return super().save(commit=commit)

    def _save_m2m(self):
        """
        Runs after the document is saved: in ``save``, or with ``commit=False``
        when the caller calls ``save_m2m``, as the admin does.
        """
        super()._save_m2m()
        self._delete_replaced_main_file(self.instance)
        self._save_attachments(self.instance)
        self.delete_temporary_files()

    def _delete_replaced_main_file(self, document):
        old_file = self.initial.get("main_file")

        if old_file and old_file.name != document.main_file.name:
            delete_file_on_commit(old_file)

    def _save_attachments(self, document):
        # The saved files that the user kept, plus the new uploads.
        files = self.cleaned_data["attachments"] or []
        kept_names = {f.name for f in files if isinstance(f, FieldFile)}

        shown_ids = self.cleaned_data["shown_attachments"].split(",")

        for attachment in document.attachments.exclude(file__in=kept_names):
            if str(attachment.pk) in shown_ids:
                attachment.delete()
                delete_file_on_commit(attachment.file)

        for uploaded_file in files:
            if not isinstance(uploaded_file, FieldFile):
                Attachment.objects.create(document=document, file=uploaded_file)


def delete_file_on_commit(field_file):
    """
    Delete a file from storage; Django keeps it when its row changes or goes.

    Waits for the commit, because deleting a file can't be rolled back.
    """
    storage, name = field_file.storage, field_file.name
    transaction.on_commit(lambda: storage.delete(name))


class S3UploadForm(FileFormMixin, forms.Form):
    """
    Same fields as ``SimpleUploadForm``, but the files go straight to S3.

    Setting ``s3_upload_dir`` switches the widget from tus to S3 multipart
    uploads. Files land in the bucket under
    ``FILE_FORM_UPLOAD_DIR/<s3_upload_dir>/`` and the bound form gets
    ``S3UploadedFileWithId`` objects (django-storages files) for them.
    """

    s3_upload_dir = "s3_example"

    description = forms.CharField(max_length=200)
    input_file = UploadedFileField(help_text="A single file.")
    other_files = MultipleUploadedFileField(
        required=False, help_text="Optional; several files."
    )

    def clean_input_file(self):
        self._check_file(self.cleaned_data["input_file"])
        return self.cleaned_data["input_file"]

    def clean_other_files(self):
        files = self.cleaned_data["other_files"] or []
        for file in files:
            self._check_file(file)
        return files

    def _check_file(self, file):
        # Without JavaScript, the file is part of the form post.
        if isinstance(file, UploadedFile):
            return

        if not getattr(file, "is_s3direct", False) or not is_uploaded_key(
            file.name, self.s3_upload_dir
        ):
            raise ValidationError("This is not a file that you uploaded here.")

    @transaction.atomic
    def save(self):
        """
        Save the files as an ``S3Document``. ``delete_temporary_files()`` only
        removes tus uploads, so this moves the objects to their final key.
        """
        document = S3Document(description=self.cleaned_data["description"])
        self._set_file(document, "main_file", self.cleaned_data["input_file"])
        document.save()

        for file in self.cleaned_data["other_files"]:
            attachment = S3Attachment(document=document)
            self._set_file(attachment, "file", file)
            attachment.save()

        return document

    def _set_file(self, instance, field_name, file):
        if isinstance(file, UploadedFile):
            setattr(instance, field_name, file)
            return

        # Assigning the S3 file itself would download it and upload it again.
        # With a name, Django only stores the name.
        field = instance._meta.get_field(field_name)
        name = field.generate_filename(instance, file.original_name)
        name = field.storage.get_available_name(name, max_length=field.max_length)
        copy_object(file.name, name)
        setattr(instance, field_name, name)

        # After the commit, so the upload is still there when saving fails.
        temporary_key = file.name
        transaction.on_commit(lambda: delete_object(temporary_key))


class AccessibilityDemoForm(UploadSizeLimitMixin, FileFormMixin, forms.Form):
    documents = MultipleUploadedFileField(help_text="One or more files.")

    def save(self):
        names = [f.name for f in self.cleaned_data["documents"]]
        self.delete_temporary_files()
        return names
