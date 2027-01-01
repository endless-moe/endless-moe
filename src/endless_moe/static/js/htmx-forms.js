// Client side of the htmx forms. Delegated from `document`, so forms added later need no setup.
//
// - shows a message in the form when a submit fails without swapping
// - focuses the first invalid field or error after an error swap
// - focuses the new button when a form such as Subscribe is replaced by its opposite
// - focuses the next button when a form in a `data-focus-list` element removes its own entry
// - on forms with `data-keep-passwords`, puts typed passwords and `data-keep` inputs (such as a
//   recovery email) back after an error swap, since the server never sends them back
// - removes a form's status message once a field changes
// - inserts a new comment into the tree and dispatches a bubbling `comment:inserted` event on its
//   article for comment-tree.js
// - sets the status line of a Markdown field's live preview
"use strict";

// statuses that swap the form's error partial (see form_attrs in macros/htmx.html)
const SWAPPED_ERRORS = [422, 429];

// the swap target's id and the kept inputs' values by input id, from `htmx:before:swap` until
// `htmx:after:swap`. keyed by the request's ctx
const pendingSwaps = new WeakMap();

// for requests whose submit button had the focus: whether it showed a focus ring and its position
// among the buttons of its `data-focus-list`. keyed by the request's ctx
const submitFocus = new WeakMap();

function showUnexpectedError(form) {
  form.querySelector(":scope > .htmx-error")?.remove();
  const message = document.createElement("p");
  message.className = "form-error htmx-error";
  message.setAttribute("role", "alert");
  message.textContent = "Couldn't send. Try again.";
  form.prepend(message);
}

// events of one htmx form submit, in order:
//   htmx:before:request   before the POST is sent
//   htmx:after:request    response received and read (ctx.response.status, ctx.text)
//   htmx:response:error   status 400 or above
//   (with an HX-Redirect header, htmx navigates here and doesn't swap)
//   htmx:before:swap      before the response replaces ctx.target per its hx-status rule
//   htmx:after:swap       with outerHTML, event.target is the new element
// a network failure or timeout fires htmx:error instead of the response events.
// event.detail.ctx is the same object for every event of one request

document.addEventListener("htmx:before:request", (event) => {
  event.target.querySelector(":scope > .htmx-error")?.remove();
  // checked before the request because browsers drop the focus of a disabled button
  const button = event.target.matches("form") && event.target.querySelector("[type=submit]:focus");
  if (button) {
    const buttons = button.closest("[data-focus-list]")?.querySelectorAll("[type=submit]") ?? [];
    submitFocus.set(event.detail.ctx, {
      focusVisible: button.matches(":focus-visible"),
      index: Math.max([...buttons].indexOf(button), 0),
    });
  }
});

// a Markdown field's preview requests aren't from a form. their errors go in its status line
document.addEventListener("htmx:response:error", (event) => {
  if (
    event.target.matches("form") &&
    !SWAPPED_ERRORS.includes(event.detail.ctx.response.status)
  ) {
    showUnexpectedError(event.target);
  }
});

// a status message such as "Saved." is about the fields as they were submitted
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

// for a Markdown field's preview requests (see markdown_field in macros/markdown.html). errors
// don't swap, so the body keeps its last render and this line says why. 422 and 429 responses are
// plain text written for it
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
  // outerHTML replaces the element, so it's looked up again by id after the swap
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

// htmx only keeps the focus on elements with an id. without this, someone using the keyboard would
// start over at the top of the page. the focus stays put if it moved during the request or if the
// listener above set it
document.addEventListener("htmx:after:swap", (event) => {
  const { ctx } = event.detail;
  if (
    submitFocus.has(ctx) &&
    event.target.matches("form, [data-focus-list]") &&
    (document.activeElement === null || document.activeElement === document.body)
  ) {
    // browsers would show the ring after a mouse click too
    const { focusVisible, index } = submitFocus.get(ctx);
    const buttons = event.target.querySelectorAll("[type=submit]");
    const button = buttons[Math.min(index, buttons.length - 1)];
    if (button) {
      button.focus({ focusVisible });
    } else {
      // the list is empty now and only has a message
      event.target.setAttribute("tabindex", "-1");
      event.target.focus({ focusVisible });
    }
  }
});

// a new comment gets a 201, which htmx doesn't swap. the response is the comment's list item and a
// fresh form. a reply goes first among its parent's replies and a top-level comment goes last, so
// each lands next to the form it was written in. a reload shows them oldest first. counts go up by
// one from what the page shows, even if that's stale, so they match the comments on it
document.addEventListener("htmx:after:request", (event) => {
  const form = event.target;
  const { ctx } = event.detail;
  if (ctx.response.status !== 201 || !form.matches(".comment-form")) {
    return;
  }
  const template = document.createElement("template");
  template.innerHTML = ctx.text;
  const newItem = template.content.querySelector("li.comment-tree-item");
  // only direct children, since newItem has its own Reply form
  const freshForm = [...template.content.children].find((child) =>
    child.matches("form.comment-form"),
  );
  const newArticle = newItem.querySelector("article.comment");
  const parent = form.querySelector('input[name="parent"]')?.value;

  if (parent) {
    const parentArticle = document.getElementById(`comment-${parent}`);
    // the response has the comment at depth 0. a reply to it reads this depth for its rail.
    // it's nested even past the nesting cap, where a page load renders it flat after its parent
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

  // a closed post gate hides the comment tree
  const postGate = document.querySelector("#post > .post-content > details.concealed");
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
