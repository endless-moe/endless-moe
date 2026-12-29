// The `<tag-input>` element, which turns a form's tags textarea (see tag_field in macros/tags.html)
// into chips and a text field with suggestions. The browser starts it whenever one is added to the
// page.
//
// The textarea is hidden but still submitted. Its value is rewritten after every change, with one
// tag per line and the text left in the field last.
//
// Some of the server's tag rules are repeated here to color tags and explain problems early. The
// server checks every tag again.
"use strict";

// built by TagList.input_data in models/listed_tag.py. missing if the page has no tag list
const tagListData = JSON.parse(document.getElementById("tag-list-data")?.textContent ?? "null");
const listedTags = new Map(tagListData?.tags.map((tag) => [tag.path, tag]));

// the same line breaks and whitespace as Python's splitlines and split
const LINE_BREAK = /\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]/;
const TAG_WHITESPACE = /[\p{White_Space}\x1c-\x1f]+/u;

// has to match normalize_tags in services/tags.py, which cleans up tags again on submit
function normalizeTag(text) {
  const folded = text.normalize("NFKC").toLowerCase().replaceAll("_", " ");
  const parts = folded
    .split(".")
    .map((part) => part.split(TAG_WHITESPACE).filter(Boolean).join(" "));
  if (parts[0] === "spoilers") {
    parts[0] = "spoiler";
  }
  return parts.join(".");
}

function tagRoot(tag) {
  return tag.split(".", 1)[0];
}

function isConcealingTag(tag) {
  return ["spoiler", "nsfw"].includes(tagRoot(tag));
}

// the listed tag for `tag` itself or for its closest listed parent
function closestListedTag(tag) {
  const parts = tag.split(".");
  for (let end = parts.length; end > 0; end--) {
    const listed = listedTags.get(parts.slice(0, end).join("."));
    if (listed) {
      return listed;
    }
  }
  return undefined;
}

// null if neither the tag nor its parents have a hue
function hueOf(tag) {
  return closestListedTag(tag)?.hue ?? null;
}

// why the server would refuse a new tag, as `{message, warning}`. null if it wouldn't. a warning is
// for users who can add the tag anyway. `kind` is the element's data-kind
function problemOf(tag, kind) {
  if (isConcealingTag(tag)) {
    return null;
  }
  if (kind === "comment") {
    return { message: "Comments can only have spoiler and NSFW tags.", warning: false };
  }
  const unlisted = `Tag "${tag}" isn't on the tag list.`;
  // reserved, so it's refused for everyone
  if (tagRoot(tag) === "domain") {
    return { message: unlisted, warning: false };
  }
  const closest = closestListedTag(tag);
  let message;
  if (!closest || closest.blocked === "retired") {
    message = unlisted;
  } else if (closest.path !== tag && !closest.any_subtag) {
    message = `"${closest.path}" has no sub-tag "${tag.slice(closest.path.length + 1)}".`;
  } else if (closest.blocked === "mod_only") {
    return { message: `Only moderators can add the tag "${tag}".`, warning: false };
  } else {
    return null;
  }
  return tagListData.any_tag
    ? { message: `${message} It can still be added.`, warning: true }
    : { message, warning: false };
}

// the CSS class with a tag's color. null if it has no color. only posts color listed tags
function colorClassOf(tag, kind) {
  if (isConcealingTag(tag)) {
    return `tag-${tagRoot(tag)}`;
  }
  return kind !== "comment" && hueOf(tag) !== null ? `tag-hue-${hueOf(tag)}` : null;
}

// the parent of a partly typed tag with its ".", if /tags/suggest can have sub-tags for it. null
// for any other text
function fetchablePrefix(text, kind) {
  if (!text.includes(".")) {
    return null;
  }
  if (isConcealingTag(text)) {
    return `${tagRoot(text)}.`;
  }
  const parent = closestListedTag(text.slice(0, text.lastIndexOf(".")));
  return kind !== "comment" && parent?.any_subtag && !parent.blocked ? `${parent.path}.` : null;
}

// the tags to suggest, in order. `text` is what's typed, already normalized. `tags` are the chips.
// `titles` are the series titles from data-titles. `fetched` are the last tags from the server,
// filtered again here because they can be for an earlier text. `picked` is the tag that was just
// added, or null
function suggestTags({ kind, text, tags, titles, fetched, picked }) {
  if (tags.length >= tagListData.max_count) {
    return [];
  }
  const titlePrefix = `${tagListData.title_parent}.`;
  const addedTitles = tags
    .filter((tag) => tag.startsWith(titlePrefix))
    .map((tag) => tag.slice(titlePrefix.length))
    // a chip can be "series." after a refused form or a paste
    .filter(Boolean);
  const knownTitles = [...titles, ...addedTitles];
  const concealing = ["spoiler", "nsfw", ...knownTitles.map((title) => `spoiler.${title}`)];
  const listed = kind === "comment" ? [] : tagListData.tags;
  const paths = listed.map((tag) => tag.path);

  let found;
  if (text === "") {
    const subtags = picked ? paths.filter((path) => path.startsWith(`${picked}.`)) : [];
    found = [...subtags, ...paths.filter((path) => !path.includes(".")), ...concealing];
  } else {
    if (text.startsWith("nsfw.")) {
      concealing.push(...knownTitles.map((title) => `nsfw.${title}`));
    }
    const prefix = fetchablePrefix(text, kind);
    // after a prefix, the rest can be anywhere in the sub-tag, as on the server
    const matches = (tag) =>
      prefix === null
        ? tag.includes(text)
        : tag.startsWith(prefix) && tag.slice(prefix.length).includes(text.slice(prefix.length));
    const containing = listed.filter(
      ({ path, description }) =>
        matches(path) || description?.normalize("NFKC").toLowerCase().includes(text),
    );
    found = [
      ...paths.filter((path) => path.startsWith(text)),
      ...containing.map((tag) => tag.path),
      ...concealing.filter(matches),
      ...(prefix === null ? [] : fetched.filter(matches)),
    ];
  }
  return [...new Set(found)].filter(
    (tag) =>
      !tags.includes(tag) &&
      !closestListedTag(tag)?.blocked &&
      // "spoiler." is longer than "series.", so a long title may not fit after it
      tag.length <= tagListData.max_length,
  );
}

// results of /tags/suggest by normalized text, shared by every field on the page
const fetchedTags = new Map();

// returns an empty list if the request fails, e.g. over the rate limit
async function fetchTags(text, signal) {
  try {
    const response = await fetch(`/tags/suggest?q=${encodeURIComponent(text)}`, { signal });
    if (!response.ok) {
      return [];
    }
    const { tags } = await response.json();
    fetchedTags.set(text, tags);
    return tags;
  } catch {
    return [];
  }
}

// Enter that confirms an input method's candidate. Safari ends the composition before the keydown,
// which then has the key code 229
function isComposing(event) {
  return event.isComposing || event.keyCode === 229;
}

class TagInput extends HTMLElement {
  connectedCallback() {
    // also runs when the element is moved
    if (this.input) {
      return;
    }
    this.textarea = this.querySelector("textarea");
    this.saved = this.listAttribute("saved");
    this.pinned = this.listAttribute("pinned");
    this.titles = this.listAttribute("titles");
    this.announcements = [];
    // whether the list should be open. an empty list stays hidden
    this.listOpen = false;
    this.suggestions = [];
    // the highlighted suggestion's tag
    this.highlighted = null;
    // the tag that was just added, whose sub-tags are suggested first
    this.picked = null;
    this.fetched = [];

    this.chips = document.createElement("ul");
    this.chips.className = "post-tags tag-input-chips";
    this.problems = document.createElement("ul");
    this.problems.className = "tag-input-problems";
    this.limit = document.createElement("p");
    this.limit.className = "tag-input-limit";
    this.limit.textContent = `At most ${tagListData.max_count} tags.`;
    this.limit.hidden = true;
    this.input = this.createField();
    this.list = this.createList();
    this.status = document.createElement("span");
    this.status.className = "visually-hidden";
    this.status.setAttribute("role", "status");

    this.textarea.hidden = true;
    this.append(this.input, this.list, this.chips, this.problems, this.limit, this.status);
    this.rebuild();

    this.input.addEventListener("input", () => {
      if (!this.input.value.trim()) {
        this.updateLimit();
      }
      this.sync();
      this.highlighted = null;
      this.picked = null;
      this.openList();
    });
    // htmx-forms.js focuses the field of a refused form. the list would cover the fields above it,
    // which can have errors too
    let skipFocus = this.input.hasAttribute("aria-invalid");
    this.input.addEventListener("focus", () => {
      if (!skipFocus) {
        this.openList();
      }
      skipFocus = false;
    });
    this.input.addEventListener("click", () => this.openList());
    this.input.addEventListener("blur", () => this.closeList());
    // keeps the focus in the field
    this.list.addEventListener("mousedown", (event) => event.preventDefault());
    this.list.addEventListener("click", (event) => {
      const option = event.target.closest("li");
      if (option) {
        this.pick(option.dataset.tag);
      }
    });
    this.input.addEventListener("keydown", (event) => this.onFieldKeydown(event));
    this.input.addEventListener("paste", (event) => this.onPaste(event));
    this.chips.addEventListener("click", (event) => {
      const button = event.target.closest("button");
      if (button) {
        this.removeChip(button);
      }
    });
    this.chips.addEventListener("keydown", (event) => {
      if (event.key === "Backspace" || event.key === "Delete") {
        event.preventDefault();
        // holding Backspace to clear the field would otherwise go on to remove every chip
        if (!event.repeat) {
          this.removeChip(event.target);
        }
      }
    });
  }

  listAttribute(name) {
    return this.dataset[name]?.split("\n") ?? [];
  }

  // takes over the textarea's id and error state, so the label and the focus after a refused form
  // go to the text field
  createField() {
    const field = document.createElement("input");
    field.type = "text";
    field.className = "form-input";
    field.autocomplete = "off";
    field.autocapitalize = "none";
    field.spellcheck = false;
    field.enterKeyHint = "done";
    field.maxLength = tagListData.max_length;
    field.id = this.textarea.id;
    this.textarea.removeAttribute("id");
    // hidden by CSS, since the chips show which tags are pinned
    const pinnedHint = this.parentElement.querySelector(".tag-hint-pinned")?.id;
    const described = this.textarea.getAttribute("aria-describedby").split(" ");
    field.setAttribute("aria-describedby", described.filter((id) => id !== pinnedHint).join(" "));
    this.textarea.removeAttribute("aria-describedby");
    if (this.textarea.hasAttribute("aria-invalid")) {
      field.setAttribute("aria-invalid", this.textarea.getAttribute("aria-invalid"));
      this.textarea.removeAttribute("aria-invalid");
    }
    field.setAttribute("role", "combobox");
    field.setAttribute("aria-autocomplete", "list");
    field.setAttribute("aria-expanded", "false");
    field.setAttribute("aria-controls", `${field.id}-list`);
    return field;
  }

  createList() {
    const list = document.createElement("ul");
    list.id = `${this.input.id}-list`;
    list.className = "tag-suggestions";
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", "Suggested tags");
    list.hidden = true;
    return list;
  }

  get tags() {
    return [...this.chips.children].map((chip) => chip.dataset.tag);
  }

  // makes the chips match the textarea. a refused form can have more than the limit
  rebuild() {
    const tags = this.textarea.value.split(LINE_BREAK).map(normalizeTag).filter(Boolean);
    this.chips.replaceChildren(...[...new Set(tags)].map((tag) => this.createChip(tag)));
    this.input.value = "";
    // a refused form already has the server's message
    this.limit.hidden = true;
    this.showProblems();
    this.syncedValue = this.textarea.value;
    this.closeList();
  }

  sync() {
    const lines = this.tags;
    if (this.input.value.trim()) {
      lines.push(this.input.value);
    }
    this.textarea.value = lines.join("\n");
    this.syncedValue = this.textarea.value;
  }

  // the browser can restore the textarea's text after the chips were built
  restore() {
    if (this.textarea.value !== this.syncedValue) {
      this.rebuild();
    }
  }

  // tags the post or comment already has are always accepted
  problem(tag) {
    return this.saved.includes(tag) ? null : problemOf(tag, this.dataset.kind);
  }

  createChip(tag) {
    const chip = document.createElement("li");
    chip.dataset.tag = tag;
    const colorClass = colorClassOf(tag, this.dataset.kind);
    if (colorClass) {
      chip.classList.add(colorClass);
    }
    const problem = this.problem(tag);
    if (problem) {
      chip.classList.add(problem.warning ? "tag-warning" : "tag-invalid");
      const mark = document.createElement("strong");
      mark.textContent = "!";
      chip.append(mark);
    }
    const text = document.createElement("span");
    text.className = "tag-input-text";
    text.textContent = tag;
    chip.append(text);
    if (this.pinned.includes(tag)) {
      const label = document.createElement("i");
      label.textContent = "added by a moderator";
      chip.append(label);
    } else {
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("aria-label", `Remove ${tag}`);
      button.textContent = "×";
      chip.append(button);
    }
    return chip;
  }

  showProblems() {
    const items = this.tags
      .map((tag) => this.problem(tag))
      .filter(Boolean)
      .map(({ message, warning }) => {
        const item = document.createElement("li");
        item.className = warning ? "tag-problem-warning" : "tag-problem-error";
        item.textContent = message;
        return item;
      });
    this.problems.replaceChildren(...items);
  }

  // shows the limit message if there are too many chips
  updateLimit() {
    this.limit.hidden = this.tags.length <= tagListData.max_count;
  }

  // returns whether the tag was added. shows the limit message if there's no room for it.
  // `overLimit` adds it anyway
  addTag(text, { overLimit = false } = {}) {
    const tag = normalizeTag(text);
    this.updateLimit();
    if (tag === "" || this.tags.includes(tag)) {
      return false;
    }
    if (!overLimit && this.tags.length >= tagListData.max_count) {
      this.limit.hidden = false;
      this.announce(this.limit.textContent);
      return false;
    }
    this.chips.append(this.createChip(tag));
    this.updateLimit();
    this.showProblems();
    this.sync();
    const problem = this.problem(tag);
    this.announce(`Added ${tag}.${problem ? ` ${problem.message}` : ""}`);
    return true;
  }

  removeTag(tag) {
    const chip = [...this.chips.children].find((child) => child.dataset.tag === tag);
    if (!chip) {
      return;
    }
    chip.remove();
    this.updateLimit();
    this.showProblems();
    this.sync();
    this.announce(`Removed ${tag}.`);
  }

  removeChip(button) {
    this.removeTag(button.closest("li").dataset.tag);
    this.input.focus();
  }

  // messages from the same moment are read together, e.g. after pasting several tags
  announce(message) {
    this.announcements.push(message);
    clearTimeout(this.announceTimer);
    this.announceTimer = setTimeout(() => {
      this.status.textContent = this.announcements.join(" ");
      this.announcements = [];
    }, 100);
  }

  // also updates a list that's already open
  openList() {
    this.listOpen = true;
    // CSS limits the list's height to this
    const spaceAbove = this.input.getBoundingClientRect().top;
    this.list.style.setProperty("--space-above", `${spaceAbove}px`);
    this.loadSuggestions();
    this.showSuggestions();
    if (this.highlighted === null) {
      this.list.scrollTop = 0;
    }
  }

  closeList() {
    this.listOpen = false;
    this.highlighted = null;
    this.picked = null;
    this.cancelFetch();
    this.showSuggestions();
  }

  cancelFetch() {
    clearTimeout(this.fetchTimer);
    this.fetchController?.abort();
  }

  // the previous result is used until the new one arrives
  loadSuggestions() {
    this.cancelFetch();
    const text = normalizeTag(this.input.value);
    const full = this.tags.length >= tagListData.max_count;
    if (full || fetchablePrefix(text, this.dataset.kind) === null) {
      return;
    }
    const known = fetchedTags.get(text);
    if (known) {
      this.fetched = known;
      return;
    }
    this.fetchTimer = setTimeout(async () => {
      const controller = new AbortController();
      this.fetchController = controller;
      const tags = await fetchTags(text, controller.signal);
      if (!controller.signal.aborted) {
        this.fetched = tags;
        this.showSuggestions();
      }
    }, 250);
  }

  showSuggestions() {
    const previous = this.suggestions;
    this.suggestions = this.listOpen
      ? suggestTags({
          kind: this.dataset.kind,
          text: normalizeTag(this.input.value),
          tags: this.tags,
          titles: this.titles,
          fetched: this.fetched,
          picked: this.picked,
        })
      : [];
    if (this.suggestions.join("\n") !== previous.join("\n")) {
      this.list.replaceChildren(...this.suggestions.map((tag, i) => this.createOption(tag, i)));
      this.announceCount();
    }
    const count = this.suggestions.length;
    this.list.hidden = count === 0;
    this.input.setAttribute("aria-expanded", String(count > 0));
    this.showHighlight();
  }

  createOption(tag, index) {
    const option = document.createElement("li");
    option.id = `${this.input.id}-option-${index}`;
    option.dataset.tag = tag;
    option.setAttribute("role", "option");
    const name = document.createElement("span");
    name.className = "tag-suggestion-name";
    const colorClass = colorClassOf(tag, this.dataset.kind);
    if (colorClass) {
      name.classList.add(colorClass);
    }
    name.textContent = tag;
    option.append(name);
    const description = listedTags.get(tag)?.description;
    if (description) {
      const text = document.createElement("span");
      text.className = "tag-suggestion-description";
      text.textContent = description;
      // the space separates them for screen readers
      option.append(" ", text);
    }
    return option;
  }

  // waits until typing stops
  announceCount() {
    clearTimeout(this.countTimer);
    const count = this.suggestions.length;
    if (count > 0) {
      this.countTimer = setTimeout(
        () => this.announce(`${count} suggestion${count === 1 ? "" : "s"}`),
        500,
      );
    }
  }

  showHighlight() {
    let highlighted = null;
    for (const option of this.list.children) {
      const selected = option.dataset.tag === this.highlighted;
      option.setAttribute("aria-selected", String(selected));
      if (selected) {
        highlighted = option;
      }
    }
    if (highlighted) {
      this.input.setAttribute("aria-activedescendant", highlighted.id);
      highlighted.scrollIntoView({ block: "nearest" });
    } else {
      this.highlighted = null;
      this.input.removeAttribute("aria-activedescendant");
    }
  }

  // `step` is 1 for down and -1 for up. wraps around at both ends
  moveHighlight(step) {
    const count = this.suggestions.length;
    const current = this.suggestions.indexOf(this.highlighted);
    const next = current === -1 && step === -1 ? count - 1 : (current + step + count) % count;
    this.highlighted = this.suggestions[next];
    this.showHighlight();
  }

  // a tag that accepts any sub-tag only fills in its prefix, so the sub-tag can be typed
  pick(tag) {
    if (listedTags.get(tag)?.any_subtag) {
      this.input.value = `${tag}.`;
      this.sync();
      this.highlighted = null;
      this.picked = null;
      this.openList();
      return;
    }
    if (!this.addTag(tag)) {
      return;
    }
    for (const parent of this.tags) {
      const replaced = tag.startsWith(`${parent}.`) && listedTags.has(parent);
      if (replaced && !this.saved.includes(parent)) {
        this.removeTag(parent);
      }
    }
    this.finishAdding(tag);
  }

  // clears the field. the list stays open only if it has sub-tags of the new tag
  finishAdding(tag) {
    this.input.value = "";
    this.sync();
    this.highlighted = null;
    this.picked = tag;
    this.openList();
    const isSubtag = (other) => listedTags.has(other) && other.startsWith(`${tag}.`);
    if (!this.suggestions.some(isSubtag)) {
      this.closeList();
    }
  }

  onFieldKeydown(event) {
    if (isComposing(event)) {
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      if (this.highlighted !== null) {
        this.pick(this.highlighted);
        return;
      }
      const tag = normalizeTag(this.input.value);
      // the sub-tag is still missing, e.g. after picking "series"
      if (tag.endsWith(".")) {
        return;
      }
      this.addTag(tag);
      // over the limit, the text stays
      if (tag === "" || this.tags.includes(tag)) {
        this.finishAdding(tag);
      }
    } else if (event.key === "ArrowDown" && this.list.hidden) {
      event.preventDefault();
      this.openList();
    } else if ((event.key === "ArrowDown" || event.key === "ArrowUp") && !this.list.hidden) {
      event.preventDefault();
      this.moveHighlight(event.key === "ArrowDown" ? 1 : -1);
    } else if (event.key === "Escape") {
      if (!this.list.hidden) {
        event.preventDefault();
        event.stopPropagation();
      }
      this.closeList();
    } else if (event.key === "Backspace" && this.input.value === "" && !event.repeat) {
      const button = [...this.chips.querySelectorAll("button")].at(-1);
      if (button) {
        event.preventDefault();
        button.focus();
      }
    }
  }

  onPaste(event) {
    const text = event.clipboardData.getData("text/plain");
    if (!LINE_BREAK.test(text)) {
      return;
    }
    event.preventDefault();
    for (const line of text.split(LINE_BREAK)) {
      // all of them, so that the user picks which to remove. the server refuses too many
      this.addTag(line, { overLimit: true });
    }
    if (!this.limit.hidden) {
      this.announce(this.limit.textContent);
    }
    this.openList();
  }
}

// CSS shows the hints for chips once the element is defined, so it isn't defined without the data
if (tagListData) {
  customElements.define("tag-input", TagInput);
}

window.addEventListener("pageshow", () => {
  for (const element of document.querySelectorAll("tag-input:defined")) {
    element.restore();
  }
});
