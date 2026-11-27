/*
 * Confirmation before submitting irreversible forms (WCAG 3.3.4).
 *
 * A form with data-confirm="<modal id>" opens that modal
 * instead of submitting; the modal button with data-confirm-submit submits
 * the form. If the modal contains [data-confirm-summary], it is filled with
 * the choices of the form: each checked input or selected option with a
 * data-summary attribute (or its label) becomes a list item.
 *
 * The modal can be a Bootstrap modal (bootstrap_italia and dashboard themes)
 * or a native <dialog>.
 *
 * Progressive enhancement: without JavaScript the form is submitted directly.
 */
(function () {
  "use strict";

  var hasBootstrap = typeof bootstrap !== "undefined" && bootstrap.Modal;

  // Same show/hide interface for both kinds of modal.
  var modalFor = function (element) {
    if (element.tagName === "DIALOG" && typeof element.showModal === "function") {
      return {
        show: function () { element.showModal(); },
        hide: function () { element.close(); }
      };
    }
    if (hasBootstrap) {
      return bootstrap.Modal.getOrCreateInstance(element);
    }
    return null;
  };

  var summaryItems = function (form) {
    var items = [];
    form.querySelectorAll("input:checked[data-summary]").forEach(function (input) {
      items.push(input.dataset.summary);
    });
    form.querySelectorAll("select").forEach(function (select) {
      var option = select.options[select.selectedIndex];
      if (option && option.value) {
        items.push(option.dataset.summary || option.textContent.trim());
      }
    });
    return items;
  };

  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    var modalElement = document.getElementById(form.dataset.confirm);
    if (!modalElement) {
      return;
    }
    var modal = modalFor(modalElement);
    if (!modal) {
      return;
    }
    var summary = modalElement.querySelector("[data-confirm-summary]");
    var empty = modalElement.querySelector("[data-confirm-empty]");
    var confirmButton = modalElement.querySelector("[data-confirm-submit]");

    form.addEventListener("submit", function (event) {
      if (form.dataset.confirmed === "1") {
        return;
      }
      event.preventDefault();
      if (summary) {
        var items = summaryItems(form);
        summary.innerHTML = "";
        items.forEach(function (text) {
          var li = document.createElement("li");
          li.textContent = text;
          summary.appendChild(li);
        });
        summary.hidden = items.length === 0;
        if (empty) {
          empty.hidden = items.length > 0;
        }
        if (confirmButton) {
          confirmButton.disabled = items.length === 0;
        }
      }
      modal.show();
    });

    if (confirmButton) {
      confirmButton.addEventListener("click", function () {
        form.dataset.confirmed = "1";
        modal.hide();
        form.requestSubmit ? form.requestSubmit() : form.submit();
      });
    }
  });
})();
