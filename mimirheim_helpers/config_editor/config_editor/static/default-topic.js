// Shows which topic a program uses while a topic field is empty, below that
// field (render_topic_hint, templates/owner.html). The text follows the values
// on the page, such as a changed prefix or device name, before they are saved.
//
// The naming rules are not here. The program sends a template per field, for
// example "{mqtt.topic_prefix}/input/pv/{pv_arrays.*}/forecast", which it
// derives with its own code (mimirheim_shared ADR-0017). A placeholder is the
// path of a setting, in which "*" is the entry that the field is in. This
// script only replaces the placeholders. It never changes a field.
(function () {
  function controlNamed(name) {
    return document.querySelector('[name="' + CSS.escape(name) + '"]');
  }

  // Returns the value of one placeholder, or null if it has none.
  function placeholderValue(placeholder, fieldName) {
    var own = fieldName.split(".");
    var parts = placeholder.split(".").map(function (part, i) {
      return part === "*" ? own[i] : part;
    });
    if (placeholder.endsWith("*")) return entryName.decode(parts[parts.length - 1]);
    var control = controlNamed(parts.join("."));
    if (!control) return null;
    if (control.value) return control.value;
    // The program uses its default for an empty field. An older program keeps
    // the value with which the page was opened (mimirheim_shared ADR-0018).
    var whenEmpty = control.getAttribute("data-when-empty");
    return (whenEmpty === null ? control.defaultValue : whenEmpty) || null;
  }

  function show(hint, text, topic) {
    hint.querySelector("span").textContent = text;
    hint.querySelector("code").textContent = topic;
    hint.hidden = false;
  }

  function update(hint) {
    var list = hint.closest(".field-collection");
    // For a list of topics, the Add button has the name of the field.
    var ownsList = list && hint.parentElement === list;
    var controls = ownsList
      ? list.querySelectorAll(":scope > [data-entries] input[name]")
      : hint.parentElement.querySelectorAll("input[name]");
    var fieldName = ownsList
      ? list.querySelector(":scope > [data-add-entry]").getAttribute("data-collection-name")
      : controls[0].name;

    if (Array.prototype.some.call(controls, function (control) { return control.value !== ""; })) {
      hint.hidden = true;
      return;
    }

    // Only for an older program, which keeps the topic. A renamed entry is a
    // new entry for the program, without saved topics.
    var saved = hint.getAttribute("data-saved-topic");
    if (saved && fieldName === hint.getAttribute("data-topic-field")) {
      show(hint, "This program is too old to remove the topic in the file:", saved);
      return;
    }

    var missing = null;
    var topic = hint.getAttribute("data-default-topic").replace(/\{([^}]+)\}/g, function (_, placeholder) {
      var value = placeholderValue(placeholder, fieldName);
      if (value === null) missing = placeholder;
      return value;
    });
    if (missing) {
      show(hint, "While this field is empty, the topic depends on a setting without a value:", missing);
    } else {
      show(hint, "While this field is empty, the topic is:", topic);
    }
  }

  function updateAll() {
    document.querySelectorAll("[data-default-topic]").forEach(update);
  }

  // "change" and "click" also cover renamed, added and removed entries. The
  // handlers for those are in owner.html and run first, because that script
  // comes before this one.
  ["input", "change", "click"].forEach(function (type) {
    document.addEventListener(type, updateAll);
  });
  updateAll();
})();
