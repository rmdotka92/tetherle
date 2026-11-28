(function () {
  "use strict";

  const form = document.getElementById("contact-form");
  if (!form) return;
  const toastEl = document.getElementById("contact-toast");
  const successEl = document.getElementById("contact-success");

  function showToast(message) {
    toastEl.textContent = message;
    toastEl.classList.add("visible");
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = form.querySelector('button[type="submit"]');
    btn.disabled = true;
    toastEl.classList.remove("visible");
    try {
      const res = await fetch("/api/contact", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: form.name.value,
          email: form.email.value,
          message: form.message.value,
          website: form.website.value,
        }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        showToast(body.reason || "Your message couldn't be sent — please email us instead.");
        return;
      }
      form.hidden = true;
      successEl.hidden = false;
    } catch (err) {
      showToast("Network error — please try again, or email us instead.");
    } finally {
      btn.disabled = false;
    }
  });
})();
