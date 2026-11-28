/* Tetherle play page. The server owns the game (daily.py, game.py): every
   guess and the pour are requests, and each answer carries the whole new
   state, which this file draws. The answers never reach the page before the
   game is over; the colours, the pour's locked letters and what fell away
   all come from the server.

   The tether (internally still "pour": the API, the state and the element
   ids) is animated by runPour: a cable runs from Word 2's current row to the
   chosen Word 1 row across the gap between the boards; the row's non-green
   tiles are the gondolas, sliding off the end of their row, riding the cable
   and sliding along Word 2's row into place. Green tiles stay put; tiles Word
   2 lacks come unhooked at the far end and drop away. */
(function () {
  "use strict";

  let state = JSON.parse(document.getElementById("state").textContent);
  const $ = (id) => document.getElementById(id);
  const RANK = { absent: 1, present: 2, correct: 3 };
  const LEN = 5;
  const REDUCED = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // What's on screen but not on the server: the row being typed, the pour
  // picker, and the pour animation's progress.
  let buf = ["", "", "", "", ""];
  let ui = "play"; // play | pick | confirm
  let pick = -1;
  let busy = false; // a request is out
  let anim = null; // {pending: [cols], emptied: [cols], keys: {}} while pouring
  let reveal = null; // {g, r}: the row to flip on the next draw
  let pop = null; // a column to pop on the next draw
  let note = ""; // what the pour did, for the hint line
  let animToken = 0;
  let msgTimer = 0;

  // Puzzle events are for the daily puzzle only (dharamgames events.md).
  const track = (name, data) => state.mode === "daily" && window.cwTrack && window.cwTrack(name, data);

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function msg(text, kind, ms) {
    const m = $("msg");
    m.textContent = text || "";
    m.className = "msg" + (kind ? " " + kind : "");
    clearTimeout(msgTimer);
    if (text && ms) msgTimer = setTimeout(() => msg(""), ms);
  }

  const lockedCols = () => Object.keys(state.locked || {}).map(Number);
  const isLocked = (i) => state.locked && state.locked[String(i)] !== undefined;
  const typingRow = () => state.guesses[state.active].length;
  const solvedBoard = (g) => {
    const gs = state.guesses[g];
    return gs.length > 0 && state.results[g][gs.length - 1].every((x) => x === "correct");
  };

  // The row being typed starts with the poured letters in place.
  function resetBuf() {
    buf = ["", "", "", "", ""];
    lockedCols().forEach((c) => (buf[c] = state.locked[String(c)]));
  }

  function shake() {
    const row = document.querySelector(`#rows${state.active} .row[data-r="${typingRow()}"]`);
    if (!row) return;
    row.classList.remove("shake");
    void row.offsetWidth;
    row.classList.add("shake");
  }

  // --- drawing ------------------------------------------------------------- //

  function drawBoards() {
    const p = state.pour;
    for (let g = 0; g < 2; g++) {
      const gs = state.guesses[g], rs = state.results[g];
      let html = "";
      for (let r = 0; r < state.max_rows[g]; r++) {
        let cls = "row";
        if (g === 0 && p && p.from === r) cls += " poured";
        if (anim && p && ((g === 0 && p.from === r) || (g === 1 && p.to === r))) cls += " tether-end";
        if (g === 0 && (ui === "pick" || ui === "confirm") && r < gs.length) {
          cls += state.pour_cols[r].length ? " pickable" : " nopick";
          if (ui === "confirm" && pick === r) cls += " picked";
        }
        html += `<div class="${cls}" data-g="${g}" data-r="${r}">`;
        for (let i = 0; i < LEN; i++) {
          let letter = "", tc = "tile";
          if (r < gs.length) {
            letter = gs[r][i];
            tc += " " + rs[r][i];
            const green = rs[r][i] === "correct";
            if (g === 0 && (ui === "pick" || (ui === "confirm" && pick === r))) tc += green ? " stay" : " will-pour";
            if (g === 0 && anim && p && p.from === r && anim.emptied.includes(i)) tc += " emptied";
            if (g === 0 && anim && p && p.from === r && green) tc += " keeps";
            if (reveal && reveal.g === g && reveal.r === r) tc += " flip";
            if (g === 1 && p && p.to === r && p.locked[String(i)] !== undefined) tc += " carried";
          } else if (g === state.active && r === gs.length && !state.over) {
            letter = buf[i];
            if (letter) tc += " filled";
            if (isLocked(i)) {
              tc += " locked";
              if (anim && anim.pending.includes(i)) tc += " pending";
              if (pop === i) tc += " pop";
            }
          }
          html += `<div class="${tc}" style="--i:${i}">${letter}</div>`;
        }
        html += "</div>";
      }
      $("rows" + g).innerHTML = html;
      $("board" + g).classList.toggle("idle", g > state.active);
      const meta = $("meta" + g);
      if (g > state.active && !state.guesses[1].length) meta.textContent = "waiting";
      else if (solvedBoard(g)) meta.textContent = "solved in " + gs.length;
      else meta.textContent = gs.length + " / " + state.max_rows[g];
      const ready = g === 1 && !anim && state.can_pour;
      if (ready) { meta.textContent += " 🚡"; meta.title = "The tether is ready"; } else meta.removeAttribute("title");
      meta.classList.toggle("ready", ready);
    }
    reveal = null;
    pop = null;
  }

  function drawPour() {
    const box = $("pour");
    const tb = $("pour-btn"), ok = $("pour-ok"), cb = $("pour-cancel"), hint = $("pour-hint");
    box.hidden = state.over;
    if (state.over) return;
    const ready = state.can_pour;
    box.classList.toggle("dim", state.active === 0 && !state.pour);
    const st = $("pour-status");
    st.textContent = state.pour ? "Used" : state.active === 0 ? "After Word 1"
      : state.guesses[1].length < state.pour_after ? "From row " + (state.pour_after + 1) : "Ready!";
    st.classList.toggle("ready", ready && !anim);
    let step = 0;
    if (state.pour && !anim) step = 4;
    else if (anim) step = 3;
    else if (ui === "confirm") step = 2;
    else if (ui === "pick" || ready) step = 1;
    document.querySelectorAll("#pour-steps li").forEach((li) => {
      const n = Number(li.dataset.step);
      li.classList.toggle("on", n === step);
      li.classList.toggle("done", n < step);
    });
    tb.classList.toggle("ready", ready && ui === "play" && !anim);
    tb.classList.toggle("big", ready);
    if (anim) {
      tb.hidden = ok.hidden = cb.hidden = true;
      hint.textContent = "Tethering…";
      return;
    }
    tb.hidden = ui !== "play";
    ok.hidden = ui !== "confirm";
    cb.hidden = ui === "play";
    tb.disabled = !ready || busy;
    tb.textContent = state.pour ? "Tether used" : ready ? "🚡 Tether a row!" : "Tether locked";
    if (ui === "pick") {
      hint.textContent = "Tap a Word 1 row. The outlined letters ride the tether.";
    } else if (ui === "confirm") {
      const w = state.guesses[0][pick];
      const letters = [...new Set(state.pour_cols[pick].map((i) => w[i].toUpperCase()))];
      hint.textContent = "Send " + letters.join(", ") + " across to Word 2?";
      ok.textContent = "🚡 Tether row " + (pick + 1) + "!";
    } else if (state.pour && lockedCols().length) {
      hint.textContent = (note ? note + " " : "") + "Fill in the rest.";
    } else if (state.pour) {
      hint.textContent = note || "Tether used.";
    } else if (state.active === 1) {
      hint.textContent = ready ? "Tap Tether, then pick a Word 1 row." : "Play " + state.pour_after + " rows of Word 2 first.";
    } else {
      hint.textContent = "Any Word 1 row can be tethered later.";
    }
  }

  function keyStates() {
    const m = {}, g = state.active;
    const add = (l, st) => { if (!m[l] || RANK[st] > RANK[m[l]]) m[l] = st; };
    state.guesses[g].forEach((w, r) => state.results[g][r].forEach((st, i) => add(w[i], st)));
    if (g === 1 && state.pour) {
      const keys = anim ? anim.keys : state.pour.keys;
      Object.keys(keys).forEach((l) => add(l, keys[l]));
    }
    return m;
  }

  function drawKeyboard() {
    const ks = keyStates();
    const rows = ["qwertyuiop", "asdfghjkl", "*zxcvbnm<"];
    $("kb").hidden = state.over;
    $("kb").innerHTML = rows.map((row) => '<div class="krow">' + row.split("").map((k) => {
      if (k === "*") return '<button class="key wide" type="button" data-k="ENTER">Enter</button>';
      if (k === "<") return '<button class="key wide" type="button" data-k="BACK" aria-label="Backspace">&#9003;</button>';
      return `<button class="key ${ks[k] || ""}" type="button" data-k="${k.toUpperCase()}">${k}</button>`;
    }).join("") + "</div>").join("");
  }

  function draw() {
    drawBoards();
    drawPour();
    drawKeyboard();
    if (state.over) finish();
  }

  // --- requests ----------------------------------------------------------- //

  function query() {
    if (state.mode === "review") return "?n=" + state.n;
    if (state.mode === "practice") return "?practice=1";
    return "?day=" + state.date;
  }

  function send(url, body) {
    busy = true;
    return fetch(url + query(), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : undefined,
    })
      .then((r) => r.json().then((j) => {
        // The grace period is over: on to today's puzzle.
        if (r.status === 410) {
          window.location.reload();
          return new Promise(() => {});
        }
        if (!r.ok) throw new Error(j.reason || "Something went wrong — try again");
        return j;
      }))
      .finally(() => { busy = false; });
  }

  const REASONS = {
    over: "This game is over",
    length: "Fill all five letters",
    not_word: "Not in the word list",
    locked: "Keep the tethered letters where they are",
    not_ready: "The tether isn't ready yet",
    bad_row: "Pick one of your Word 1 rows",
    all_green: "Every letter in that row is green, so nothing would ride the tether",
  };

  // --- typing -------------------------------------------------------------- //

  function type(k) {
    const i = buf.findIndex((c, idx) => !isLocked(idx) && c === "");
    if (i >= 0) { buf[i] = k.toLowerCase(); drawBoards(); }
  }

  function back() {
    for (let i = LEN - 1; i >= 0; i--) {
      if (!isLocked(i) && buf[i] !== "") { buf[i] = ""; drawBoards(); return; }
    }
  }

  function submit() {
    if (state.over || ui !== "play" || busy) return;
    if (buf.some((c) => !c)) { shake(); msg("Fill all five letters", "bad", 1800); return; }
    const word = buf.join("");
    const board = state.active, row = typingRow();
    const wasStarted = state.started;
    send("/api/daily/guess", { word })
      .then(({ result, state: next }) => {
        if (!result.ok) {
          state = next;
          shake();
          msg(result.reason === "not_word" && lockedCols().length
            ? "Not in the word list. Pick a real word that fits the locked letters."
            : REASONS[result.reason] || "That doesn't work", "bad", 2600);
          return;
        }
        state = next;
        if (!wasStarted) track("puzzle-started", { puzzle: 1 });
        reveal = { g: board, r: row };
        note = "";
        resetBuf();
        if (state.over) {
          msg("");
          if (result.first_finish) {
            track("puzzle-finished", {
              puzzle: 1, result: state.won ? "solved" : "lost",
              guesses: state.guesses[0].length + state.guesses[1].length,
            });
          }
        } else if (board === 0 && state.active === 1) {
          msg("Word 1 solved! One tether unlocked.", "ok", 3500);
          setTimeout(maybePourIntro, 1100);
        } else {
          msg("");
        }
        endedNow = state.over;
        draw();
      })
      .catch((err) => msg(err.message, "bad"));
  }

  function press(k) {
    if (state.over || anim) return;
    if (ui !== "play") { if (k === "ESC") cancelPick(); return; }
    if (k === "ENTER") submit();
    else if (k === "BACK") back();
    else if (/^[A-Z]$/.test(k)) type(k);
  }

  // --- the pour ------------------------------------------------------------ //

  function startPick() {
    if (!state.can_pour || busy) return;
    ui = "pick";
    msg("");
    draw();
  }

  function cancelPick() {
    ui = "play";
    pick = -1;
    draw();
  }

  function choose(r) {
    if (ui !== "pick" && ui !== "confirm") return;
    if (r >= state.guesses[0].length) return;
    if (!state.pour_cols[r].length) { msg(REASONS.all_green, "bad", 2400); return; }
    pick = r;
    ui = "confirm";
    msg("");
    draw();
  }

  function confirmPour() {
    if (ui !== "confirm" || busy) return;
    const row = pick;
    send("/api/daily/pour", { row })
      .then(({ result, state: next }) => {
        ui = "play";
        pick = -1;
        state = next;
        if (!result.ok) {
          msg(REASONS[result.reason] || "That didn't work", "bad", 2600);
          draw();
          return;
        }
        note = (result.kept.length ? "Locked in: " + result.kept.join(", ").toUpperCase() + "." : "Nothing carried.") +
          (result.out.length ? " Not in Word 2: " + result.out.join(", ").toUpperCase() + "." : "");
        // Keep anything already typed around the locked letters.
        const typed = buf.slice();
        resetBuf();
        typed.forEach((c, i) => { if (c && !isLocked(i)) buf[i] = c; });
        if (REDUCED) { draw(); return; }
        anim = { pending: lockedCols(), emptied: [], keys: {} };
        draw();
        runPour();
      })
      .catch((err) => { ui = "play"; pick = -1; msg(err.message, "bad"); draw(); });
  }

  // Which Word 2 column each tethered letter lands in, as the server worked it
  // out: the leftmost free locked column holding that letter; -1 falls away.
  function assignment() {
    const p = state.pour, w = state.guesses[0][p.from], res = state.results[0][p.from];
    const used = {};
    return p.src_cols.map((i) => {
      let dest = -1;
      for (let j = 0; j < LEN; j++) {
        if (!used[j] && p.locked[String(j)] === w[i]) { dest = j; used[j] = true; break; }
      }
      return { src: i, letter: w[i], dest, state: res[i] };
    });
  }

  function cleanupPour() {
    document.body.classList.remove("pouring");
    $("scrim").classList.remove("on");
    $("scrim").hidden = true;
    $("pour-caption").hidden = true;
  }

  function finishPour(token) {
    if (token !== animToken) return;
    anim = null;
    $("flyers").innerHTML = "";
    cleanupPour();
    draw();
  }

  // The cable, as a polyline the cabins ride along (coordinates inside
  // #boards): level just above the Word 1 row, a sagging span across the gap
  // between the boards, level again above the Word 2 row. `at(d)` is the
  // point d pixels along it, `dist(x)` how far along x is.
  function cablePath(x0, xA, yA, xB, yB, x1, sag) {
    const pts = [[x0, yA]];
    for (let x = x0 + 2; x < xA; x += 2) pts.push([x, yA]);
    const span = Math.max(1, xB - xA);
    for (let i = 0; i <= 40; i++) {
      const t = i / 40;
      pts.push([xA + span * t, yA + (yB - yA) * t + sag * 4 * t * (1 - t)]);
    }
    for (let x = xB + 2; x <= x1; x += 2) pts.push([x, yB]);
    const len = [0];
    for (let i = 1; i < pts.length; i++) {
      len.push(len[i - 1] + Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]));
    }
    const at = (d) => {
      d = Math.max(0, Math.min(len[len.length - 1], d));
      let i = 1;
      while (i < len.length - 1 && len[i] < d) i++;
      const f = (d - len[i - 1]) / Math.max(1e-6, len[i] - len[i - 1]);
      return [pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * f, pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * f];
    };
    const dist = (x) => {
      let i = 1;
      while (i < pts.length - 1 && pts[i][0] < x) i++;
      const f = (x - pts[i - 1][0]) / Math.max(1e-6, pts[i][0] - pts[i - 1][0]);
      return len[i - 1] + (len[i] - len[i - 1]) * Math.max(0, Math.min(1, f));
    };
    return { pts, total: len[len.length - 1], at, dist };
  }

  function runPour() {
    const token = ++animToken, p = state.pour, scrim = $("scrim"), fly = $("flyers");
    const assign = assignment();
    const b = $("boards").getBoundingClientRect();
    const box = (e) => { const r = e.getBoundingClientRect(); return { l: r.left - b.left, t: r.top - b.top, r: r.right - b.left, w: r.width, h: r.height }; };
    const rowEl = (g, r) => document.querySelector(`#rows${g} .row[data-r="${r}"]`);
    const tileEl = (g, r, i) => rowEl(g, r).children[i];
    const src = box(rowEl(0, p.from)), dst = box(rowEl(1, p.to));
    const size = tileEl(0, p.from, 0).offsetWidth;
    const tileX = (g, r, i) => { const q = box(tileEl(g, r, i)); return q.l + q.w / 2; };

    // The cable spans the gap: from the end of the Word 1 row (A) to the
    // start of the Word 2 row (B), `hang` above the rows' top edge, so a tile
    // hooked on at A sits exactly level with its row. The level stretches
    // either side are the rows themselves: tiles slide along them unhooked.
    const hang = Math.round(size * 0.32);
    const xA = src.r + 3, yA = src.t - hang, xB = dst.l - 3, yB = dst.t - hang;
    const sag = Math.min(size * 0.5, 6 + Math.abs(yB - yA) * 0.1);
    const cab = cablePath(src.l - size, xA, yA, xB, yB, dst.r + size, sag);

    document.body.classList.add("pouring");
    [rowEl(0, p.from), rowEl(1, p.to)].forEach((e) => e.classList.add("tether-end"));
    scrim.hidden = false;
    const nPour = assign.length, nStay = LEN - nPour, cap = $("pour-caption");
    cap.textContent = nStay > 0
      ? "Only the " + nPour + " non-green letter" + (nPour > 1 ? "s ride" : " rides") + " the tether. The " + nStay +
        " green letter" + (nStay > 1 ? "s stay" : " stays") + " in Word 1."
      : "No green letters in this row, so all 5 ride the tether.";
    cap.hidden = false;

    // The cable draws itself from the Word 2 row back to the Word 1 row.
    const NS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(NS, "svg");
    const line = document.createElementNS(NS, "polyline");
    const span = cab.pts.filter((q) => q[0] >= xA - 0.5 && q[0] <= xB + 0.5).reverse();
    line.setAttribute("class", "cable");
    line.setAttribute("points", span.map((q) => q[0].toFixed(1) + "," + q[1].toFixed(1)).join(" "));
    const spanLen = cab.dist(xB) - cab.dist(xA);
    line.style.strokeDasharray = line.style.strokeDashoffset = String(Math.ceil(spanLen) + 2);
    svg.appendChild(line);
    const pylons = [[xA, yA], [xB, yB]].map(([x, y]) => {
      const c = document.createElementNS(NS, "circle");
      c.setAttribute("class", "pylon");
      c.setAttribute("cx", x); c.setAttribute("cy", y); c.setAttribute("r", 5);
      svg.appendChild(c);
      return c;
    });
    fly.innerHTML = "";
    fly.appendChild(svg);
    requestAnimationFrame(() => requestAnimationFrame(() => {
      scrim.classList.add("on");
      line.style.strokeDashoffset = "0";
    }));
    setTimeout(() => pylons[1].classList.add("on"), 150);
    setTimeout(() => pylons[0].classList.add("on"), 650);

    const T_GO = 1000, v = Math.max(200, size * 5.5) / 1000, ACC = 260; // ms, px per ms, ease-in ms
    // Each carried tile becomes a gondola where it sits; the green ones stay put.
    const cars = assign.map((a) => {
      const e = el("div", "car loose " + a.state);
      const wheel = el("div", "wheel"), hanger = el("div", "hanger"), cabin = el("div", "cabin", a.letter);
      cabin.style.width = cabin.style.height = size + "px";
      cabin.style.left = -size / 2 + "px";
      cabin.style.top = hanger.style.height = hang + "px";
      cabin.style.fontSize = size * 0.56 + "px";
      e.append(wheel, hanger, cabin);
      e.style.opacity = "0";
      fly.appendChild(e);
      const d0 = cab.dist(tileX(0, p.from, a.src));
      const kept = a.dest >= 0;
      const dEnd = kept ? cab.dist(tileX(1, p.to, a.dest)) : cab.dist(xB);
      return { a, e, d0, dEnd, kept, phase: "wait", wait: 0, stopAt: 0, fall: null };
    });
    // The tile nearest the cable leaves first; each one after it waits, so
    // only one gondola hangs on the (short, often steep) span at a time.
    const gapD = Math.max(size * 1.5, spanLen + size * 1.1);
    cars.slice().sort((x, y) => y.d0 - x.d0).forEach((c, k, all) => {
      c.wait = k ? all[k - 1].wait + Math.max(0, gapD - (all[k - 1].d0 - c.d0)) / v : 0;
    });
    // Tiles that don't move: Word 1's greens, and Word 2 tiles already
    // locked in. A gondola sliding along a row hops over them.
    const greens = [0, 1, 2, 3, 4].filter((i) => !p.src_cols.includes(i)).map((i) => tileX(0, p.from, i));
    const dstX = [0, 1, 2, 3, 4].map((i) => tileX(1, p.to, i));
    const hop = (x) => {
      const fixed = x < xA ? greens
        : x > xB ? lockedCols().filter((i) => !anim.pending.includes(i)).map((i) => dstX[i]) : [];
      let h = 0;
      fixed.forEach((gx) => {
        const q = Math.max(0, 1 - Math.abs(x - gx) / (size * 1.05));
        h = Math.max(h, q * q * (3 - 2 * q));
      });
      return h * size * 0.75;
    };
    const place = (c, d, ang) => {
      const [x, y] = cab.at(d), onSpan = x > xA && x < xB;
      c.e.classList.toggle("loose", !onSpan);
      c.e.style.transform = `translate(${x}px,${y - hop(x)}px) rotate(${onSpan ? ang : 0}deg)`;
    };
    const ride = (t) => (t < ACC ? (v * t * t) / (2 * ACC) : v * (t - ACC / 2));
    const t0 = performance.now();
    let left = cars.length;

    function frame(now) {
      if (token !== animToken) return;
      const t = now - t0;
      cars.forEach((c) => {
        if (c.phase === "done") return;
        if (c.phase === "wait") {
          if (t < T_GO - 250) return;
          if (c.e.style.opacity === "0") {
            // Swap the tile for its gondola, which lifts off a touch.
            c.e.style.opacity = "1";
            c.e.classList.add("moving");
            anim.emptied.push(c.a.src);
            const st = tileEl(0, p.from, c.a.src);
            if (st) st.classList.add("emptied");
            place(c, c.d0, 0);
          }
          if (t >= T_GO + c.wait) c.phase = "ride";
          return;
        }
        if (c.phase === "ride") {
          const tr = t - T_GO - c.wait, d = c.d0 + ride(tr);
          if (d < c.dEnd) { place(c, d, -3); return; }
          if (c.kept) {
            // Arrived at its column: it locks in green.
            c.phase = "done";
            c.e.remove();
            left--;
            anim.pending = anim.pending.filter((col) => col !== c.a.dest);
            anim.keys[c.a.letter] = "correct";
            pop = c.a.dest;
            drawBoards();
            drawKeyboard();
            return;
          }
          // Not in Word 2: it comes unhooked where the cable meets the row.
          c.phase = "drop";
          c.stopAt = t;
          c.e.classList.add("dead", "loose");
          const [x, y] = cab.at(c.dEnd);
          c.fall = { x, y };
        }
        if (c.phase === "drop") {
          const since = t - c.stopAt, s = since / 1000, y = c.fall.y + 0.5 * 2600 * s * s;
          c.e.style.transform = `translate(${c.fall.x}px,${y}px) rotate(${since / 12}deg)`;
          c.e.style.opacity = String(Math.max(0, 1 - since / 520));
          if (since >= 520) {
            c.phase = "done";
            c.e.remove();
            left--;
            if (p.keys[c.a.letter] === "absent") { anim.keys[c.a.letter] = "absent"; drawKeyboard(); }
          }
        }
      });
      if (left > 0) { requestAnimationFrame(frame); return; }
      setTimeout(() => {
        if (token !== animToken) return;
        line.style.opacity = "0";
        pylons.forEach((c) => c.classList.remove("on"));
        scrim.classList.remove("on");
        setTimeout(() => finishPour(token), 500);
      }, 350);
    }
    requestAnimationFrame(frame);
  }

  // The pour explainer pops up by itself the first two times Word 1 is solved.
  function maybePourIntro() {
    if (state.over) return;
    let n = 0;
    try { n = Number(localStorage.getItem("tetherle-pour-intro") || 0); } catch (e) { return; }
    if (n >= 2) return;
    try { localStorage.setItem("tetherle-pour-intro", String(n + 1)); } catch (e) {}
    openDialog("pour-help");
  }

  function openDialog(id) {
    const d = $(id);
    if (d && d.showModal && !d.open) d.showModal();
  }

  // --- the result ---------------------------------------------------------- //

  function label() {
    if (state.mode === "daily") return "#" + state.number;
    if (state.mode === "review") return "review #" + state.n;
    return "practice";
  }

  function shareText() {
    const sq = { correct: "🟩", present: "🟨", absent: "⬛" };
    const p = state.pour;
    const lines = ["Tetherle " + label() + (p ? " 🚡" : "")];
    for (let g = 0; g < 2; g++) {
      const gs = state.guesses[g];
      if (g === 1 && !gs.length) { lines.push("Word 2 not reached"); break; }
      lines.push("Word " + (g + 1) + " " + (solvedBoard(g) ? gs.length : "X") + "/" + state.max_rows[g]);
      state.results[g].forEach((res, r) => {
        let l = res.map((x) => sq[x]).join("");
        if (p && ((g === 0 && p.from === r) || (g === 1 && p.to === r))) l += " 🚡";
        lines.push(l);
      });
    }
    lines.push("tetherle.com");
    return lines.join("\n");
  }

  function summary() {
    const p = state.pour;
    const n = state.guesses[0].length + state.guesses[1].length;
    if (state.won) {
      return "In " + n + " guesses, " + (p ? "tethering Word 1 row " + (p.from + 1) + " to Word 2 row " + (p.to + 1) + "."
        : "without the tether.");
    }
    return solvedBoard(0) ? "Word 1 solved, but Word 2 got away." : "Word 1 got away.";
  }

  function shareBox(box) {
    const ta = el("textarea");
    ta.readOnly = true;
    ta.value = shareText();
    ta.rows = ta.value.split("\n").length;
    ta.setAttribute("aria-label", "Your result");
    box.appendChild(ta);
    const b = el("button", "primary", "Share");
    b.type = "button";
    // The OS share sheet where there is one (it must run inside the click),
    // else copy.
    b.onclick = async () => {
      track("share", { puzzle: 1 });
      if (navigator.share) {
        try { await navigator.share({ text: ta.value }); return; }
        catch (x) { if (x && x.name === "AbortError") return; }
      }
      const fallback = () => { ta.focus(); ta.select(); b.textContent = "Selected, now copy it"; };
      try { navigator.clipboard.writeText(ta.value).then(() => (b.textContent = "Copied to clipboard!"), fallback); }
      catch (x) { fallback(); }
    };
    box.appendChild(b);
  }

  function answerWords(box) {
    if (!state.answers) return;
    const wrap = el("div", "answer-words");
    state.answers.forEach((w, g) => {
      if (!w) return;
      const d = el("div");
      d.appendChild(el("span", "", "Word " + (g + 1)));
      const b = el("b");
      w.split("").forEach((c) => b.appendChild(el("i", "", c)));
      d.appendChild(b);
      wrap.appendChild(d);
    });
    box.appendChild(wrap);
  }

  function countdown(box) {
    const line = el("p", "countdown");
    line.appendChild(el("span", "countdown-label", "Next Tetherle in"));
    const clock = el("span", "countdown-clock");
    line.appendChild(clock);
    box.appendChild(line);
    const ends = Date.now() + state.seconds_until_reset * 1000;
    (function tick() {
      const left = Math.max(0, Math.round((ends - Date.now()) / 1000));
      if (left === 0) return window.location.reload();
      const hh = String(Math.floor(left / 3600)).padStart(2, "0");
      const mm = String(Math.floor((left % 3600) / 60)).padStart(2, "0");
      const ss = String(left % 60).padStart(2, "0");
      clock.textContent = hh + ":" + mm + ":" + ss;
      setTimeout(tick, 1000);
    })();
  }

  function whatsNext(box) {
    if (state.mode === "practice") {
      const b = el("button", "btn-fun", "New practice game");
      b.type = "button";
      b.onclick = newPractice;
      box.appendChild(b);
      return;
    }
    if (state.mode !== "daily") return;
    if (state.new_puzzle_ready) {
      const line = el("p", "countdown");
      const a = el("a", "", "Play today's Tetherle");
      a.href = "/";
      line.appendChild(a);
      box.appendChild(line);
      return;
    }
    countdown(box);
    const more = el("p", "end-line");
    const a = el("a", "", "Play a practice game");
    a.href = "/practice";
    more.append("Can't wait? ", a, ".");
    box.appendChild(more);
  }

  function showStats(box) {
    if (state.mode !== "daily") return;
    fetch("/api/daily/stats?day=" + state.date)
      .then((r) => r.json())
      .then((st) => {
        if (st.better_than_pct != null || st.tied_top_pct != null) {
          const p = el("p", "stats-compare");
          const players = " of " + (state.new_puzzle_ready ? "yesterday's" : "today's") + " players so far.";
          if (st.tied_top_pct != null) p.append("Top score! Matched by ", el("b", "", st.tied_top_pct + "%"), players);
          else p.append("You did better than ", el("b", "", st.better_than_pct + "%"), players);
          box.prepend(p);
        }
        if (!st.logged_in) {
          if (st.auth_enabled) {
            const p = el("p", "stats-login");
            p.innerHTML = '<a href="/login">Log in or create a free account</a> to keep your streak and stats.';
            box.appendChild(p);
          }
          return;
        }
        const row = el("div", "stats");
        [[st.played, "Played"], [st.solve_pct + "%", "Solved"],
         [st.current_streak, "Streak"], [st.best_streak, "Best"]].forEach(([v, l]) => {
          const c = el("div");
          c.appendChild(el("b", "", String(v)));
          c.appendChild(el("span", "", l));
          row.appendChild(c);
        });
        box.appendChild(row);
      })
      .catch(() => {});
  }

  function openResult() {
    const d = $("result");
    if (!d) return;
    const body = $("result-body");
    body.innerHTML = "";
    $("result-title").textContent = state.won ? "Both words solved" : "Out of tries";
    body.appendChild(el("p", "answer-line", summary()));
    answerWords(body);
    shareBox(body);
    const more = el("p", "dg-more", "More daily puzzles at ");
    const hub = el("a", "", "dharamgames.com");
    hub.href = "https://dharamgames.com/?utm_source=tetherle&utm_medium=result";
    more.appendChild(hub);
    body.appendChild(more);
    showStats(body);
    if (d.showModal && !d.open) d.showModal();
  }

  let endedNow = false; // the game ended just now, not before a reload
  let finished = false;
  function finish() {
    if (finished) return;
    finished = true;
    const e = $("end");
    e.hidden = false;
    e.innerHTML = "";
    const h = el("h2", "", state.won ? "Both words solved" : "Out of tries");
    h.style.color = state.won ? "var(--ok)" : "var(--bad)";
    e.appendChild(h);
    e.appendChild(el("p", "end-line", summary()));
    answerWords(e);
    const b = el("button", "primary", "See your result");
    b.type = "button";
    b.onclick = openResult;
    e.appendChild(b);
    whatsNext(e);
    // The pop-up opens by itself only when the game ends in front of the
    // player (a win waits for the fireworks); after a reload the button does.
    if (endedNow) {
      endedNow = false;
      if (state.won) triggerFireworks();
      setTimeout(openResult, state.won ? 1400 : 900);
    }
  }

  // Win celebration, the same as Halfle's: a few bursts of CSS-animated dots.
  const FIREWORK_COLORS = ["var(--correct)", "var(--present)", "var(--own)"];
  function spawnBurst(xPct, yPct) {
    const ox = (xPct / 100) * window.innerWidth, oy = (yPct / 100) * window.innerHeight;
    for (let i = 0; i < 18; i++) {
      const angle = (Math.PI * 2 * i) / 18 + Math.random() * 0.4, dist = 90 + Math.random() * 90;
      const p = el("div", "firework-particle");
      p.style.left = ox + "px";
      p.style.top = oy + "px";
      p.style.background = FIREWORK_COLORS[i % FIREWORK_COLORS.length];
      p.style.setProperty("--dx", Math.cos(angle) * dist + "px");
      p.style.setProperty("--dy", Math.sin(angle) * dist + "px");
      p.addEventListener("animationend", () => p.remove(), { once: true });
      document.body.appendChild(p);
    }
  }
  function triggerFireworks() {
    if (REDUCED) return;
    [[18, 22], [82, 18], [50, 12], [32, 42], [68, 38], [50, 55], [15, 50], [85, 48], [25, 15], [75, 28]]
      .forEach(([x, y], i) => setTimeout(() => spawnBurst(x, y), i * 330));
  }

  // --- practice ------------------------------------------------------------ //

  function askConfirm(title, text, okLabel) {
    const d = $("confirm");
    if (!d || !d.showModal) return Promise.resolve(window.confirm(text));
    $("confirm-title").textContent = title;
    $("confirm-text").textContent = text;
    $("confirm-ok").textContent = okLabel;
    return new Promise((resolve) => {
      let answer = false;
      const done = (yes) => { answer = yes; d.close(); };
      $("confirm-ok").onclick = () => done(true);
      $("confirm-cancel").onclick = () => done(false);
      $("confirm-close").onclick = () => done(false);
      d.onclick = (ev) => { if (ev.target === d) done(false); };
      d.addEventListener("close", () => resolve(answer), { once: true });
      d.showModal();
      $("confirm-ok").focus();
    });
  }

  async function newPractice() {
    if (busy || anim) return;
    if (state.started && !state.over &&
        !(await askConfirm("New practice game?", "This one isn't finished. Start a new pair anyway?", "New game"))) return;
    busy = true;
    fetch("/api/practice/new", { method: "POST" })
      .then((r) => { if (!r.ok) throw new Error("Something went wrong — try again"); return r.json(); })
      .then((next) => {
        state = next;
        ui = "play"; pick = -1; note = ""; finished = false;
        $("end").hidden = true;
        const d = $("result");
        if (d && d.open) d.close();
        resetBuf();
        msg("New pair. Good luck!", "ok", 2000);
        draw();
      })
      .catch((err) => msg(err.message, "bad"))
      .finally(() => { busy = false; });
  }

  // --- wiring -------------------------------------------------------------- //

  const anyDialogOpen = () => [...document.querySelectorAll("dialog")].some((d) => d.open);
  // Enter on a focused button presses that button, unless letters were typed
  // since it got focus: a closed dialog hands focus back to the ? button, and
  // the player's Enter is meant for their word.
  let typedSinceFocus = false;
  document.addEventListener("focusin", () => { typedSinceFocus = false; });
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || anyDialogOpen()) return;
    if (e.target && /^(INPUT|TEXTAREA)$/.test(e.target.tagName)) return;
    if (e.key === "Escape") { press("ESC"); return; }
    if (e.key === "Enter") {
      const a = document.activeElement;
      if (a && a.tagName === "BUTTON" && !typedSinceFocus) return;
      e.preventDefault();
      press("ENTER");
      return;
    }
    if (e.key === "Backspace") { typedSinceFocus = true; press("BACK"); return; }
    if (/^[a-zA-Z]$/.test(e.key)) { typedSinceFocus = true; press(e.key.toUpperCase()); }
  });
  $("kb").addEventListener("mousedown", (e) => e.preventDefault());
  $("kb").addEventListener("click", (e) => { const b = e.target.closest("[data-k]"); if (b) press(b.dataset.k); });
  $("rows0").addEventListener("click", (e) => { const r = e.target.closest(".row"); if (r) choose(Number(r.dataset.r)); });
  $("pour-btn").addEventListener("click", (e) => { e.currentTarget.blur(); startPick(); });
  $("pour-cancel").addEventListener("click", (e) => { e.currentTarget.blur(); cancelPick(); });
  $("pour-ok").addEventListener("click", (e) => { e.currentTarget.blur(); confirmPour(); });
  $("pour-what").addEventListener("click", (e) => { e.currentTarget.blur(); openDialog("pour-help"); });
  if ($("new-practice")) $("new-practice").addEventListener("click", newPractice);
  document.querySelectorAll("dialog").forEach((d) => {
    // A click on the backdrop lands on the <dialog> element itself.
    if (d.id !== "help" && d.id !== "confirm") d.addEventListener("click", (ev) => { if (ev.target === d) d.close(); });
  });
  document.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () => $(b.dataset.close).close()));

  resetBuf();
  draw();
})();
