from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.views.generic import (
    CreateView,
    DetailView,
    FormView,
    ListView,
    UpdateView,
)

from .forms import AccessibilityDemoForm, DocumentForm, S3UploadForm, SimpleUploadForm
from .models import Document, S3Document
from .s3 import list_uploaded_files, s3_uploads_enabled, upload_prefix


class SimpleUploadView(FormView):
    template_name = "uploads/simple_form.html"
    form_class = SimpleUploadForm
    success_url = reverse_lazy("simple_upload")

    def form_valid(self, form):
        summary = form.save()
        names = ", ".join([summary["input_file"], *summary["other_files"]])
        messages.success(
            self.request, f"Received '{summary['description']}' with files: {names}"
        )
        return super().form_valid(form)


class DocumentFormMixin:
    model = Document
    template_name = "uploads/document_form.html"
    form_class = DocumentForm

    def get_success_url(self):
        return reverse_lazy("document_detail", kwargs={"pk": self.object.pk})


class DocumentCreateView(DocumentFormMixin, CreateView):
    pass


class DocumentUpdateView(DocumentFormMixin, UpdateView):
    pass


class DocumentListView(ListView):
    model = Document
    template_name = "uploads/document_list.html"


class DocumentDetailView(DetailView):
    model = Document
    template_name = "uploads/document_detail.html"


class S3UploadView(FormView):
    template_name = "uploads/s3_form.html"
    form_class = S3UploadForm
    success_url = reverse_lazy("s3_demo")

    def dispatch(self, request, *args, **kwargs):
        if not s3_uploads_enabled():
            # Explain how to turn the demo on instead of failing on upload.
            return render(request, "uploads/s3_disabled.html")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        # botocore is an optional dependency; dispatch() has already checked it.
        from botocore.exceptions import BotoCoreError, ClientError

        context = super().get_context_data(**kwargs)
        context["documents"] = S3Document.objects.prefetch_related("attachments")
        context["s3_prefix"] = upload_prefix(S3UploadForm.s3_upload_dir)
        try:
            context["s3_files"] = list_uploaded_files(S3UploadForm.s3_upload_dir)
        except (BotoCoreError, ClientError) as error:
            # E.g. moto_server is not running or the bucket does not exist yet.
            context["s3_error"] = str(error)
        return context

    def post(self, request, *args, **kwargs):
        from botocore.exceptions import ClientError

        try:
            return super().post(request, *args, **kwargs)
        except ClientError as error:
            if error.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
                raise
            # E.g. the form was submitted twice: the first time moved the files.
            messages.error(
                request, "The uploaded files are gone. Please choose them again."
            )
            return redirect("s3_demo")

    def form_valid(self, form):
        document = form.save()
        messages.success(self.request, f"Saved '{document}'")
        return super().form_valid(form)


class AccessibilityDemoView(FormView):
    template_name = "uploads/accessibility.html"
    form_class = AccessibilityDemoForm
    success_url = reverse_lazy("accessibility")

    def form_valid(self, form):
        names = form.save()
        messages.success(self.request, f"Received files: {', '.join(names)}")
        return super().form_valid(form)
