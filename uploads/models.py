from django.db import models

from .s3 import get_document_storage


class Document(models.Model):
    """A document with a single main file and any number of attachments."""

    title = models.CharField(max_length=200)
    main_file = models.FileField(upload_to="documents/")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created"]

    def __str__(self):
        return self.title


class Attachment(models.Model):
    document = models.ForeignKey(
        Document, related_name="attachments", on_delete=models.CASCADE
    )
    file = models.FileField(upload_to="attachments/")

    def __str__(self):
        return self.file.name


class S3Document(models.Model):
    """Like ``Document``, but the files are in the S3 bucket."""

    description = models.CharField(max_length=200)
    main_file = models.FileField(upload_to="documents/", storage=get_document_storage)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created"]

    def __str__(self):
        return self.description


class S3Attachment(models.Model):
    document = models.ForeignKey(
        S3Document, related_name="attachments", on_delete=models.CASCADE
    )
    file = models.FileField(upload_to="attachments/", storage=get_document_storage)

    def __str__(self):
        return self.file.name
