/* Puzzle review (templates/partials/admin-bar.html, admin.py). Upvote or
   downvote the puzzle on screen, then go straight to the next unreviewed one;
   Remove takes a puzzle out of the queue; ↑/↓ reorder it.
   The admin cookie goes along with every request. */
(function () {
  "use strict";
  var bar = document.querySelector(".admin-bar");
  if (!bar) return;
  var msg = document.getElementById("admin-msg");

  function post(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then(function (r) {
      if (!r.ok) throw new Error(r.status === 403 ? "Not logged in as admin. Reload to log in." : "Couldn't save that. Try again.");
      return r.json();
    });
  }

  bar.querySelectorAll("[data-vote]").forEach(function (b) {
    b.addEventListener("click", function () {
      var buttons = bar.querySelectorAll("[data-vote]");
      buttons.forEach(function (x) { x.disabled = true; });
      if (msg) msg.textContent = b.dataset.vote === "up" ? "Queued. Loading the next puzzle…" : "Skipped. Loading the next puzzle…";
      post("/api/admin/review", { n: Number(bar.dataset.n), verdict: b.dataset.vote })
        .then(function (j) { window.location.href = j.next ? "/admin?n=" + j.next : "/admin"; })
        .catch(function (e) {
          buttons.forEach(function (x) { x.disabled = false; });
          if (msg) msg.textContent = e.message;
        });
    });
  });


  // The queue. Each row's play date belongs to its place, not its puzzle,
  // so after a move or removal the dates are dealt out again from the top,
  // and the "Tomorrow:" line (data-queue-slot) shows whichever puzzle now
  // holds that place.
  var queue = document.getElementById("admin-queue");
  var queueMsg = document.getElementById("queue-msg");
  var days = queue ? Array.prototype.map.call(queue.children, function (li) { return li.dataset.plays; }) : [];
  function relabel() {
    var rows = queue.children;
    Array.prototype.forEach.call(rows, function (li, i) {
      li.querySelector(".admin-queue-day").textContent = days[i];
    });
    bar.querySelectorAll("[data-queue-slot]").forEach(function (s) {
      var li = rows[Number(s.dataset.queueSlot)];
      s.textContent = li ? li.querySelector(".admin-queue-puzzle").textContent : "a random puzzle";
    });
  }

  if (queue) {
    var saving = Promise.resolve();
    queue.addEventListener("click", function (e) {
      var b = e.target.closest("[data-move]");
      if (!b) return;
      var li = b.closest("li");
      var before = Array.prototype.slice.call(queue.children);
      if (b.dataset.move === "-1" && li.previousElementSibling) queue.insertBefore(li, li.previousElementSibling);
      else if (b.dataset.move === "1" && li.nextElementSibling) queue.insertBefore(li.nextElementSibling, li);
      else return;
      relabel();
      b.focus();
      var order = Array.prototype.map.call(queue.children, function (x) { return Number(x.dataset.n); });
      if (queueMsg) queueMsg.textContent = "Saving…";
      // One save at a time, in click order, so quick clicks land in order.
      saving = saving.then(function () { return post("/api/admin/queue-order", { order: order }); })
        .then(function () { if (queueMsg) queueMsg.textContent = "Order saved."; })
        .catch(function () {
          before.forEach(function (x) { queue.appendChild(x); });
          relabel();
          if (queueMsg) queueMsg.textContent = "Couldn't save the order (the queue may have changed). Reload the page.";
        });
    });
  }

  var replace = document.getElementById("replace-today");
  if (replace) {
    replace.addEventListener("click", function () {
      if (!window.confirm("Replace today's puzzle with the next one in the queue? Everyone who has played today starts over on the new puzzle.")) return;
      replace.disabled = true;
      fetch("/api/admin/replace-today", { method: "POST" })
        .then(function (r) {
          if (!r.ok) throw new Error(r.status === 409 ? "The queue is empty." : "Couldn't replace it. Try again.");
          window.location.reload();
        })
        .catch(function (e) { replace.disabled = false; if (msg) msg.textContent = e.message; });
    });
  }

  bar.querySelectorAll("[data-unqueue]").forEach(function (b) {
    b.addEventListener("click", function () {
      b.disabled = true;
      post("/api/admin/unqueue", { n: Number(b.dataset.unqueue) })
        .then(function () { b.closest("li").remove(); if (queue) relabel(); })
        .catch(function (e) { b.disabled = false; if (msg) msg.textContent = e.message; });
    });
  });
})();
