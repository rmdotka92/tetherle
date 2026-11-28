(function () {
  "use strict";

  // The account page (templates/login.html). Logging in itself happens at
  // login.dharamgames.com; this script only logs out and downloads data.

  // On this page the account icon closes it: back to the page the player came
  // from (same site, not /login itself), else the game.
  const icon = document.getElementById("account-icon");
  if (icon) {
    let back = "/";
    try {
      const ref = new URL(document.referrer);
      if (ref.origin === location.origin && ref.pathname !== "/login") back = ref.pathname + ref.search;
    } catch (e) { /* no referrer */ }
    icon.href = back;
    icon.title = "Close";
    icon.setAttribute("aria-label", "Close account page");
  }

  const toastEl = document.getElementById("login-toast");
  function showToast(message) {
    if (!toastEl) return;
    toastEl.textContent = message;
    toastEl.classList.add("visible");
  }

  // Logs out here, then passes through the login site (`next`), which ends
  // its own session and sends the player back to the game.
  const logoutBtn = document.getElementById("logout-btn");
  if (logoutBtn) {
    logoutBtn.addEventListener("click", async () => {
      logoutBtn.disabled = true;
      let next = "/";
      try {
        const res = await fetch("/api/auth/logout", { method: "POST" });
        const body = await res.json().catch(() => ({}));
        if (res.ok && body.next) next = body.next;
      } catch (e) { /* offline: just reload the game */ }
      window.location.assign(next);
    });
  }

  // Fetched rather than linked, so a refusal (rate limit, logged out on
  // another tab) shows as a toast instead of raw JSON in the browser.
  const exportBtn = document.getElementById("export-btn");
  if (exportBtn) {
    exportBtn.addEventListener("click", async () => {
      exportBtn.disabled = true;
      try {
        const res = await fetch("/api/account/export");
        if (!res.ok) {
          const body = await res.json().catch(() => ({}));
          showToast(body.reason || "Couldn't prepare the download — try again");
          return;
        }
        const match = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "");
        const url = URL.createObjectURL(await res.blob());
        const a = document.createElement("a");
        a.href = url;
        a.download = match ? match[1] : "tetherle-data.json";
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch (e) {
        showToast("Network error — try again");
      } finally {
        exportBtn.disabled = false;
      }
    });
  }
})();
