// Client side of the comment tree. Delegated from `document`.
//
// Kept in step with the articles' data attributes:
// - the "N replies" count a collapsed comment shows in its header, from
//   `data-comment-descendants`
// - a Hide replies / Show replies button in the actions row of a comment with nested replies,
//   from `data-comment-replies`
//
// After htmx changes the tree:
// - a new comment (the `comment:inserted` event from htmx-forms.js) adds one to every
//   ancestor's count
// - a swapped-in `.comment-itself` (an edit or a moderation action) gets its article's count
//   and button back
//
// Controls that need JS: Expand all and Collapse replies beside the comment count (hidden in the
// markup, shown here once the tree has comments), and the Hide/Show replies buttons.
//
// A link to a comment on this page (`#comment-<slug>`, such as from the post log), a history
// step to one, and a page load with one in the URL open the comment and every collapsed comment
// above it.
"use strict";

// the details of the comment's direct replies
function directReplies(article) {
  return article.querySelectorAll(
    ":scope > .comment-tree-replies > li > article > .comment-itself",
  );
}

// Show replies when every direct reply is closed, else Hide replies
function labelRepliesToggle(article) {
  const button = article.querySelector(
    ":scope > .comment-itself > .actions > .comment-replies-toggle",
  );
  if (!button) {
    return;
  }
  const allClosed = [...directReplies(article)].every((details) => !details.open);
  button.textContent = allClosed ? "Show replies" : "Hide replies";
}

// puts, updates or removes the count at the end of the comment's header and the replies button
// in its actions row
function refreshComment(article) {
  const itself = article.querySelector(":scope > .comment-itself");
  const summary = itself.querySelector(":scope > summary");
  const descendants = Number(article.dataset.commentDescendants);
  let count = summary.querySelector(":scope > .comment-collapsed-count");
  if (descendants === 0) {
    count?.remove();
  } else {
    if (!count) {
      count = document.createElement("span");
      count.className = "comment-collapsed-count";
      summary.append(count);
    }
    count.textContent = `${descendants} ${descendants === 1 ? "reply" : "replies"}`;
  }

  let actions = itself.querySelector(":scope > .actions");
  let button = actions?.querySelector(":scope > .comment-replies-toggle");
  if (Number(article.dataset.commentReplies) === 0) {
    button?.remove();
    return;
  }
  if (!actions) {
    actions = document.createElement("div");
    actions.className = "actions";
    itself.append(actions);
  }
  if (!button) {
    button = document.createElement("button");
    button.type = "button";
    button.className = "comment-replies-toggle";
    const permalink = actions.querySelector(":scope > .permalink");
    if (permalink) {
      permalink.after(button);
    } else {
      actions.prepend(button);
    }
  }
  labelRepliesToggle(article);
}

// opens the comment and the comments it is nested under
function openComment(article) {
  while (article) {
    article.querySelector(":scope > .comment-itself").open = true;
    article = article.parentElement.closest("article.comment");
  }
}

// the comment article a fragment names, if it is on the page
function fragmentComment(hash) {
  if (!hash.startsWith("#comment-")) {
    return null;
  }
  return document.getElementById(decodeURIComponent(hash.slice(1)))?.closest("article.comment");
}

if (document.querySelector(".comment-tree article.comment")) {
  for (const controls of document.querySelectorAll(".comment-tree-controls")) {
    controls.hidden = false;
  }
}
for (const article of document.querySelectorAll("article.comment")) {
  refreshComment(article);
}

// the browser scrolls to the fragment before this runs, and can't scroll into a closed details
const loadTarget = fragmentComment(location.hash);
if (loadTarget) {
  openComment(loadTarget);
  loadTarget.scrollIntoView();
}

document.addEventListener("click", (event) => {
  // before the browser scrolls to the target; clicking a link to the current fragment doesn't
  // fire hashchange
  const link = event.target.closest("a[href]");
  if (link && link.pathname === location.pathname && link.search === location.search) {
    const target = fragmentComment(link.hash);
    if (target) {
      openComment(target);
    }
    return;
  }
  const action = event.target.closest("[data-tree-action]");
  if (action) {
    const all = document.querySelectorAll("article.comment > .comment-itself");
    for (const details of all) {
      // collapse-replies keeps top-level comments open
      details.open =
        action.dataset.treeAction === "expand" ||
        details.parentElement.dataset.commentDepth === "0";
    }
    return;
  }
  const button = event.target.closest(".comment-replies-toggle");
  if (button) {
    const article = button.closest("article.comment");
    const open = button.textContent === "Show replies";
    for (const details of directReplies(article)) {
      details.open = open;
    }
    labelRepliesToggle(article);
  }
});

// toggle doesn't bubble; a reply opening or closing relabels its parent's button
document.addEventListener(
  "toggle",
  (event) => {
    if (event.target.matches(".comment-itself")) {
      const parent = event.target.parentElement.parentElement.closest("article.comment");
      if (parent) {
        labelRepliesToggle(parent);
      }
    }
  },
  true,
);

window.addEventListener("hashchange", () => {
  const target = fragmentComment(location.hash);
  if (target) {
    openComment(target);
    target.scrollIntoView();
  }
});

document.addEventListener("comment:inserted", (event) => {
  // the post's first comment shows them
  for (const controls of document.querySelectorAll(".comment-tree-controls")) {
    controls.hidden = false;
  }
  let ancestor = event.target.parentElement.closest("article.comment");
  // the first ancestor is the parent, which may have gained its first reply and so its button
  while (ancestor) {
    ancestor.dataset.commentDescendants = Number(ancestor.dataset.commentDescendants) + 1;
    refreshComment(ancestor);
    ancestor = ancestor.parentElement.closest("article.comment");
  }
});

// with outerHTML, event.target is the new element
document.addEventListener("htmx:after:swap", (event) => {
  if (event.target.matches?.(".comment-itself")) {
    refreshComment(event.target.closest("article.comment"));
  }
});
