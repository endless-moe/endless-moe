// Client side of the htmx forms: an inline message for responses that don't swap, focus
// after an error swap, typed passwords and `data-keep` inputs (such as a recovery email) kept
// across an error swap on forms with `data-keep-passwords` (the server never sends them back),
// a form's status message removed once its fields change, new comments inserted into the tree
// (each dispatches a bubbling `comment:inserted` event on its article, for comment-tree.js),
// and the status line of a Markdown field's live preview. Delegated from `document`, so forms
// added later don't need setup.
"use strict";

// statuses that swap the form's error partial (see form_attrs in macros/htmx.html)
const SWAPPED_ERRORS = [422, 429];

// per request (htmx's ctx): the swap target's id and the kept inputs' values by input id, from
// `htmx:before:swap` until `htmx:after:swap`
const pendingSwaps = new WeakMap();

function showUnexpectedError(form) {
  form.querySelector(":scope > .htmx-error")?.remove();
  const message = document.createElement("p");
  message.className = "form-error htmx-error";
  message.setAttribute("role", "alert");
  message.textContent = "Couldn't send. Try again.";
  form.prepend(message);
}

// One htmx form submit, in event order (the listeners below use these):
//   htmx:before:request   before the POST is sent, with the HX-Request header
//   htmx:after:request    response received and read (ctx.response.status, ctx.text)
//   htmx:response:error   status 400 or above
//   then HX-Redirect, if present: htmx navigates and swaps nothing
//   htmx:before:swap      before the response replaces ctx.target per its hx-status rule
//   htmx:after:swap       after; with outerHTML, event.target is the new element
// A network failure or timeout fires htmx:error instead of the response events.
// event.detail.ctx is the same object for every event of one request.

document.addEventListener("htmx:before:request", (event) => {
  event.target.querySelector(":scope > .htmx-error")?.remove();
});

// form submits only: a Markdown field's preview requests report in its status line instead
document.addEventListener("htmx:response:error", (event) => {
  if (
    event.target.matches("form") &&
    !SWAPPED_ERRORS.includes(event.detail.ctx.response.status)
  ) {
    showUnexpectedError(event.target);
  }
});

// editing a field removes the form's status message, such as "Saved."
// clears the server's response to the fields as they were submitted
document.addEventListener("input", (event) => {
  event.target.form?.querySelector(':scope > [role="status"]')?.remove();
});

// network failure or timeout
document.addEventListener("htmx:error", (event) => {
  if (event.target.matches("form")) {
    showUnexpectedError(event.target);
  } else if (event.target.matches("textarea[data-preview-status]")) {
    showPreviewStatus(event.target, "Preview unavailable.");
  }
});

// A Markdown field's preview request (see markdown_field in macros/markdown.html). A success
// has swapped the preview body and clears the status line. Errors don't swap: the body keeps
// its last render, and the line says why. 422 and 429 bodies are plain text written for it.
function showPreviewStatus(textarea, message) {
  const status = document.getElementById(textarea.dataset.previewStatus);
  status.textContent = message;
  status.hidden = message === "";
}

document.addEventListener("htmx:after:request", (event) => {
  const textarea = event.target;
  if (!textarea.matches("textarea[data-preview-status]")) {
    return;
  }
  const { status } = event.detail.ctx.response;
  if (status < 300) {
    showPreviewStatus(textarea, "");
  } else if (status === 422 || status === 429) {
    showPreviewStatus(textarea, event.detail.ctx.text);
  } else {
    showPreviewStatus(textarea, "Preview unavailable.");
  }
});

document.addEventListener("htmx:before:swap", (event) => {
  const { ctx } = event.detail;
  if (!SWAPPED_ERRORS.includes(ctx.response.status)) {
    return;
  }
  const kept = new Map();
  if (event.target.matches("form[data-keep-passwords]")) {
    const inputs = event.target.querySelectorAll('input[type="password"], input[data-keep]');
    for (const input of inputs) {
      kept.set(input.id, input.value);
    }
  }
  // every swap target has an id; outerHTML replaces the element, so it's re-queried after
  pendingSwaps.set(ctx, { id: ctx.target.id, kept });
});

document.addEventListener("htmx:after:swap", (event) => {
  const { ctx } = event.detail;
  const pending = pendingSwaps.get(ctx);
  if (!pending) {
    return;
  }
  pendingSwaps.delete(ctx);
  const swapped = document.getElementById(pending.id);
  if (!swapped) {
    return;
  }
  for (const [inputId, value] of pending.kept) {
    const input = swapped.querySelector(`#${CSS.escape(inputId)}`);
    if (input) {
      input.value = value;
    }
  }
  const invalid =
    swapped.querySelector('[aria-invalid="true"]') ?? swapped.querySelector(".form-error");
  if (invalid) {
    if (!invalid.matches("input, select, textarea, button")) {
      invalid.setAttribute("tabindex", "-1");
    }
    invalid.focus();
  }
});

// A new comment (201, not swapped): the response is the comment's list item and a fresh form.
// A reply goes first among its parent's replies, a top-level comment last in the tree, so
// each lands next to the form it was written in; a reload shows them oldest first. Counts
// are the page's plus one: the page may be stale, and stays consistent with itself.
document.addEventListener("htmx:after:request", (event) => {
  const form = event.target;
  const { ctx } = event.detail;
  if (ctx.response.status !== 201 || !form.matches(".comment-form")) {
    return;
  }
  const template = document.createElement("template");
  template.innerHTML = ctx.text;
  const newItem = template.content.querySelector("li.comment-tree-item");
  // a direct child: newItem holds its own Reply form
  const freshForm = [...template.content.children].find((child) =>
    child.matches("form.comment-form"),
  );
  const newArticle = newItem.querySelector("article.comment");
  const parent = form.querySelector('input[name="parent"]')?.value;

  if (parent) {
    const parentArticle = document.getElementById(`comment-${parent}`);
    // nested even past the nesting cap, where a page load renders it flat after its parent
    // the response renders the comment at depth 0; a reply to it reads its depth for the rail
    const depth = Number(parentArticle.dataset.commentDepth) + 1;
    newArticle.dataset.commentDepth = depth;
    let replies = parentArticle.querySelector(":scope > ol.comment-tree-replies");
    if (!replies) {
      replies = document.createElement("ol");
      // rail-K: K is the depth of the comments the list holds, mod 6
      replies.className = `comment-tree-replies rail-${depth % 6}`;
      parentArticle.append(replies);
    }
    replies.prepend(newItem);
    parentArticle.dataset.commentReplies = Number(parentArticle.dataset.commentReplies) + 1;
    form.closest("details").open = false;
  } else {
    const section = form.closest(".comments");
    let tree = section.querySelector(":scope > ol.comment-tree");
    if (!tree) {
      tree = document.createElement("ol");
      tree.className = "comment-tree";
      form.before(tree);
    }
    tree.append(newItem);
  }

  // a closed post gate hides the tree; opening it shows the new comment
  const postGate = document.querySelector("#post > details.concealed");
  if (postGate) {
    postGate.open = true;
  }

  form.replaceWith(freshForm);
  htmx.process(newItem);
  htmx.process(freshForm);
  newArticle.dispatchEvent(new CustomEvent("comment:inserted", { bubbles: true }));

  const heading = document.querySelector(".comments-heading > h2[data-comment-count]");
  const count = Number(heading.dataset.commentCount) + 1;
  heading.dataset.commentCount = count;
  const newCount = heading.dataset.commentNew;
  heading.textContent =
    `${count} comment${count === 1 ? "" : "s"}` + (newCount ? ` (${newCount} new)` : "");

  newArticle.setAttribute("tabindex", "-1");
  newArticle.focus();
  newArticle.scrollIntoView({ block: "nearest" });
});
