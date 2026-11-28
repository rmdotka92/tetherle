/* Dark / light toggle. The site is dark by default; light applies only
   when the visitor picks it, and the choice is saved. The saved choice is stamped on <html> before first paint
   by the tiny inline script in _head.html; this file just wires the button
   and keeps its icon in sync. Stored per-browser. */
(function () {
  "use strict";
  var KEY = "ld_theme";
  var root = document.documentElement;
  var btn = document.getElementById("theme-toggle");
  var SUN = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"></circle>' +
    '<path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"></path></svg>';
  var MOON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"></path></svg>';

  function effectiveTheme() {
    return root.dataset.theme === "light" ? "light" : "dark";
  }

  function setTheme(theme) {
    root.dataset.theme = theme;
    try {
      localStorage.setItem(KEY, theme);
    } catch (e) {
      /* private mode — the choice just won't persist */
    }
    render();
  }

  function render() {
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = effectiveTheme() === "dark" ? "#0B2027" : "#EAF3F2";
    if (!btn) return;
    var dark = effectiveTheme() === "dark";
    // Icon shows the mode you would switch TO.
    btn.innerHTML = dark ? SUN : MOON;
    btn.setAttribute("aria-label", dark ? "Switch to light mode" : "Switch to dark mode");
  }

  if (btn) {
    btn.addEventListener("click", function () {
      setTheme(effectiveTheme() === "dark" ? "light" : "dark");
    });
  }

  render();
})();
