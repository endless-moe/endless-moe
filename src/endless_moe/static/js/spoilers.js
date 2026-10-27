// Reveals `.spoiler` elements on click, tap, Enter or Space. Delegated from `document`, so
// content added later needs no setup. The first activation of a hidden spoiler only reveals:
// a link inside it is followed on the next click.
"use strict";

// main.css reveals a focused spoiler only on pages without this script
document.documentElement.classList.add("spoilers-js");

document.addEventListener("click", (event) => {
  const spoiler = event.target.closest(".spoiler:not(.revealed)");
  if (spoiler) {
    event.preventDefault();
    spoiler.classList.add("revealed");
  }
});

document.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" && event.key !== " ") {
    return;
  }
  const spoiler = event.target.closest(".spoiler:not(.revealed)");
  if (spoiler) {
    // stops Space scrolling the page
    event.preventDefault();
    spoiler.classList.add("revealed");
  }
});
