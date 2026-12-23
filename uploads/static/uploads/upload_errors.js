// Returns an onError callback for initUploadFields that says why a file was
// refused, instead of only "Upload failed". Call it before initUploadFields.
//
// The server responds with status 413 when a file is larger than
// FILE_FORM_MAX_UPLOAD_SIZE, before any of its data is sent.
function createUploadErrorHandler(form, tooLargeMessage) {
    // The callback gets the upload, but not the element that shows it.
    const elements = new WeakMap();
    form.addEventListener("addUpload", ({ detail: { element, upload } }) => {
        elements.set(upload, element);
    });

    return function (error, upload) {
        console.error("Upload failed", upload.name, error);

        const status = error.originalResponse?.getStatus();
        const element = elements.get(upload);

        if (status !== 413 || !tooLargeMessage || !element) {
            return;
        }

        element.querySelector(".dff-error").textContent = tooLargeMessage;
        // Read out by screen readers.
        element.closest(".dff-uploader").querySelector(".dff-status").textContent =
            `${upload.name}: ${tooLargeMessage}`;
    };
}
