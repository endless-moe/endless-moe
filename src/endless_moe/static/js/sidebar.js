// Closes the sidebar's Subscriptions list on page load while the sidebar is a popover. The
// markup has it open, for the wide layout, where the sidebar is always shown.
"use strict";

// the breakpoint main.css shows the sidebar beside main from
if (!window.matchMedia("(min-width: 70rem)").matches) {
  document.querySelector(".sidebar-subscriptions")?.removeAttribute("open");
}
