from django.contrib import admin
from django_file_form.model_admin import FileFormAdmin

from .forms import DocumentForm
from .models import Document


@admin.register(Document)
class DocumentAdmin(FileFormAdmin):
    """
    ``FileFormAdmin`` adds the upload widget to the admin form. The attachments
    are a field of ``DocumentForm`` instead of an inline, so they can be
    uploaded together.
    """

    form = DocumentForm
    list_display = ["title", "main_file", "created"]

    def save_model(self, request, obj, form, change):
        # FileFormAdmin deletes the temporary uploads here, but the attachments
        # are saved after this. DocumentForm deletes them when it's done.
        obj.save()
