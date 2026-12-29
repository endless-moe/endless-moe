// Submits a `select[data-auto-submit]`'s form once a new value is picked. A pick with the mouse
// or by touch submits on change. A change from the keyboard waits for Enter or for focus to
// leave the select: on Windows, arrow keys on a closed select fire change at each step.
// Delegated from `document`, so selects added later need no setup.
"use strict";

const SELECT = "select[data-auto-submit]";

// selects whose latest change came from the keyboard
const keyed = new WeakSet();

// focus leaves the select while the next page loads, which would submit the form again
let submitting = false;

function submit(select) {
  if (!submitting) {
    submitting = true;
    select.form.requestSubmit();
  }
}

// Back can restore this page from the browser's cache with the flag still set
window.addEventListener("pageshow", () => {
  submitting = false;
});

// the server marks the saved value `selected`, which sets defaultSelected
function changed(select) {
  return !select.selectedOptions[0]?.defaultSelected;
}

document.addEventListener("pointerdown", (event) => {
  if (event.target.matches(SELECT)) {
    keyed.delete(event.target);
  }
});

document.addEventListener("keydown", (event) => {
  const select = event.target;
  if (!select.matches(SELECT)) {
    return;
  }
  if (event.key === "Enter" && changed(select)) {
    event.preventDefault();
    submit(select);
  } else {
    keyed.add(select);
  }
});

document.addEventListener("change", (event) => {
  if (event.target.matches(SELECT) && !keyed.has(event.target)) {
    submit(event.target);
  }
});

document.addEventListener("focusout", (event) => {
  if (event.target.matches(SELECT) && changed(event.target)) {
    submit(event.target);
  }
});
