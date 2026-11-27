/*
 * Minimal and accessible rich text editor for the diary (Quill 2).
 *
 * Progressive enhancement: without JavaScript the plain <textarea> is used.
 * With JavaScript, Quill replaces it and, on submit, writes its HTML back
 * into the textarea. The server sanitizes the text anyway (services.sanitize_log).
 *
 * Accessibility: the editor area is a labelled multi-line textbox, toolbar
 * buttons expose their state with aria-pressed, and Tab moves the focus out
 * of the editor (no keyboard trap) instead of inserting a tab character.
 */
(function () {
  "use strict";

  if (typeof Quill === "undefined") {
    return;
  }

  // Let Tab / Shift+Tab move the focus, as in any form field.
  var focusOnTab = function () { return true; };
  var keyboardBindings = {
    tab: { key: "Tab", handler: focusOnTab },
    "remove tab": { key: "Tab", shiftKey: true, handler: focusOnTab },
    indent: { key: "Tab", handler: focusOnTab },
    outdent: { key: "Tab", shiftKey: true, handler: focusOnTab },
    "indent code-block": { key: "Tab", handler: focusOnTab },
    "outdent code-block": { key: "Tab", shiftKey: true, handler: focusOnTab }
  };

  document.querySelectorAll("[data-log-editor]").forEach(function (wrapper) {
    var textarea = document.getElementById(wrapper.dataset.textarea);
    var toolbar = wrapper.querySelector("[role=toolbar]");
    var area = wrapper.querySelector("[data-log-area]");

    var quill = new Quill(area, {
      theme: "snow",
      formats: ["bold", "italic", "underline", "list"],
      modules: { toolbar: toolbar, keyboard: { bindings: keyboardBindings } }
    });

    // The stored text is sanitized HTML (only minimal formatting).
    if (textarea.value.trim()) {
      quill.clipboard.dangerouslyPasteHTML(textarea.value);
    }

    var root = quill.root;
    root.setAttribute("role", "textbox");
    root.setAttribute("aria-multiline", "true");
    root.setAttribute("aria-labelledby", wrapper.dataset.labelledby);
    root.setAttribute("aria-describedby", textarea.getAttribute("aria-describedby"));

    // Keep aria-pressed in sync with the format at the cursor.
    var buttons = toolbar.querySelectorAll("button");
    var syncToolbar = function () {
      var format = quill.getFormat();
      buttons.forEach(function (button) {
        var name = (button.className.match(/ql-(\w+)/) || [])[1];
        var active = button.value ? format[name] === button.value : Boolean(format[name]);
        button.setAttribute("aria-pressed", active ? "true" : "false");
      });
    };
    quill.on("editor-change", syncToolbar);
    syncToolbar();

    // Show the editor, hide the textarea, and copy the HTML back on submit.
    textarea.hidden = true;
    wrapper.hidden = false;
    textarea.form.addEventListener("submit", function () {
      textarea.value = quill.getText().trim() ? quill.getSemanticHTML() : "";
    });
  });
})();
