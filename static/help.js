/* The "How to play" dialog (templates/partials/help.html): the ? button opens
   it; the close button, Esc (native) or a click on the dimmed backdrop close it.

   Pages: one section per page in a sideways strip (.help-pages) that snaps
   page by page, so swiping right-to-left (or a trackpad scroll) turns pages
   natively. The dots, Back / Next and the arrow keys scroll the same strip,
   and the current page is read back from the scroll position, so all of them
   stay in step. Next reads "Let's play" on the last page and closes the
   dialog. Every opening starts again from page 1.

   First visit: on the game page (body[data-help-hint]) it opens by itself the
   first time a player visits in this browser, since most players never press
   ?. Opening it (either way) is remembered in localStorage, so it never pops
   up again. If storage is blocked we can't remember, so we don't auto-open at
   all rather than pop it up on every visit; the ? button stays highlighted. */
(function () {
  "use strict";
  var dialog = document.getElementById("help");
  var open = document.getElementById("help-open");
  if (!dialog || !open || !dialog.showModal) return;

  var strip = document.getElementById("help-pages");
  var pages = strip ? strip.querySelectorAll(".help-page") : [];
  var dotsBox = document.getElementById("help-dots");
  var back = document.getElementById("help-back");
  var next = document.getElementById("help-next");
  var current = 0;
  var dots = [];
  var target = null;   // page a Back / Next / dot scroll is heading to
  var settleTimer;

  function pageCount() { return pages.length; }
  function goTo(i, instant) {
    i = Math.max(0, Math.min(pageCount() - 1, i));
    target = instant ? null : i;
    strip.scrollTo({ left: i * strip.clientWidth, behavior: instant ? "instant" : "auto" });
    setCurrent(i);
    if (instant) setInert(i);
  }
  function setCurrent(i) {
    current = i;
    var last = i === pageCount() - 1;
    // Hidden on page 1 but still taking its place (visibility, not [hidden]:
    // the site-wide [hidden] rule would remove it and shift the row).
    back.classList.toggle("is-off", i === 0);
    back.disabled = i === 0;
    next.textContent = last ? "Let's play" : "Next";
    for (var k = 0; k < dots.length; k++) {
      dots[k].setAttribute("aria-current", k === i ? "true" : "false");
    }
  }
  // Only the visible page is in the tab order / reading order. Applied once a
  // scroll has settled, not mid-swipe, so it never interrupts the gesture.
  function setInert(i) {
    for (var p = 0; p < pages.length; p++) {
      if (p === i) pages[p].removeAttribute("inert");
      else pages[p].setAttribute("inert", "");
    }
  }

  if (strip && pages.length) {
    for (var d = 0; d < pages.length; d++) {
      var dot = document.createElement("button");
      dot.type = "button";
      var title = pages[d].querySelector("h3");
      dot.setAttribute("aria-label", "Page " + (d + 1) + (title ? ": " + title.textContent : ""));
      dot.addEventListener("click", goTo.bind(null, d, false));
      dotsBox.appendChild(dot);
      dots.push(dot);
    }
    back.addEventListener("click", function () { goTo(current - 1); });
    next.addEventListener("click", function () {
      if (current === pageCount() - 1) dialog.close();
      else goTo(current + 1);
    });
    // A swipe: follow it live, at most once per frame, so the dots and the
    // Next / Let's play label change as soon as a page is more than halfway in.
    var ticking = false;
    strip.addEventListener("scroll", function () {
      if (ticking) return;
      ticking = true;
      requestAnimationFrame(function () {
        ticking = false;
        var i = Math.round(strip.scrollLeft / strip.clientWidth);
        // A button-driven scroll passes through the old page on its way;
        // don't flick the dots back and forth, just wait for it to arrive.
        if (target !== null) {
          if (Math.abs(strip.scrollLeft - target * strip.clientWidth) < 2) target = null;
        } else if (i !== current) {
          setCurrent(i);
        }
      });
      clearTimeout(settleTimer);
      settleTimer = setTimeout(function () { target = null; setInert(current); }, 150);
    }, { passive: true });
    // The player grabbing the strip overrides any button-driven scroll.
    strip.addEventListener("pointerdown", function () { target = null; });
    strip.addEventListener("wheel", function () { target = null; }, { passive: true });
    dialog.addEventListener("keydown", function (e) {
      if (e.key === "ArrowRight") { e.preventDefault(); goTo(current + 1); }
      else if (e.key === "ArrowLeft") { e.preventDefault(); goTo(current - 1); }
    });
    setCurrent(0);
    setInert(0);
  }

  var KEY = "tetherle-help-seen";
  function markSeen() {
    open.classList.remove("nudge");
    try { localStorage.setItem(KEY, "1"); } catch (e) {}
  }
  function show() {
    markSeen();
    if (dialog.open) return;
    dialog.showModal();
    if (strip && pages.length) {
      goTo(0, true);
      next.focus();
    }
  }
  open.addEventListener("click", show);
  document.getElementById("help-close").addEventListener("click", function () {
    dialog.close();
  });
  // A click on the backdrop lands on the <dialog> element itself.
  dialog.addEventListener("click", function (e) {
    if (e.target === dialog) dialog.close();
  });
  dialog.addEventListener("close", function () {
    open.focus();
  });

  if (document.body.hasAttribute("data-help-hint")) {
    var seen = false, storage = true;
    try { seen = localStorage.getItem(KEY) === "1"; } catch (e) { storage = false; }
    if (!seen) {
      open.classList.add("nudge");
      if (storage) show();
    }
  }
})();
