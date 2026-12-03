// Turns the #body textarea into a CKEditor 5 rich-text editor (loaded from the CKEditor CDN).
// If the CDN is unreachable the plain textarea still works and the server sanitizes the HTML.
document.addEventListener("DOMContentLoaded", () => {
  const textarea = document.getElementById("body");
  if (!textarea || typeof ClassicEditor === "undefined") return;
  const token = document.querySelector('meta[name="csrf-token"]').content;

  // Sends pasted / dropped / chosen images to our own /admin/upload endpoint.
  class UploadAdapter {
    constructor(loader) {
      this.loader = loader;
    }
    upload() {
      return this.loader.file.then(
        (file) =>
          new Promise((resolve, reject) => {
            const data = new FormData();
            data.append("upload", file);
            fetch("/admin/upload", {
              method: "POST",
              body: data,
              headers: { "X-CSRF-Token": token },
              credentials: "same-origin",
            })
              .then((response) => response.json().then((json) => ({ ok: response.ok, json })))
              .then(({ ok, json }) =>
                ok && json.url
                  ? resolve({ default: json.url })
                  : reject((json.error && json.error.message) || "Upload failed.")
              )
              .catch(() => reject("Upload failed."));
          })
      );
    }
    abort() {}
  }
  function uploadPlugin(editor) {
    editor.plugins.get("FileRepository").createUploadAdapter = (loader) => new UploadAdapter(loader);
  }

  ClassicEditor.create(textarea, {
    extraPlugins: [uploadPlugin],
    toolbar: [
      "heading", "|", "bold", "italic", "link", "|",
      "bulletedList", "numberedList", "blockQuote", "insertTable", "uploadImage", "|", "undo", "redo",
    ],
    heading: {
      options: [
        { model: "paragraph", title: "Paragraph", class: "ck-heading_paragraph" },
        { model: "heading2", view: "h2", title: "Heading", class: "ck-heading_heading2" },
        { model: "heading3", view: "h3", title: "Subheading", class: "ck-heading_heading3" },
      ],
    },
  })
    .then((editor) => {
      textarea.form.addEventListener("submit", () => editor.updateSourceElement());
    })
    .catch((error) => console.error("CKEditor failed to start:", error));
});
