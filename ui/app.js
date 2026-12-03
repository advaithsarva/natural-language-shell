/* ZERO workbench client. No innerHTML: every value reaches the DOM as text. */
(function () {
  "use strict";

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function id(s) { return document.getElementById(s); }

  var root = document.documentElement;
  function setTheme(t) {
    root.setAttribute("data-theme", t);
    try { localStorage.setItem("zero-theme", t); } catch (e) { /* storage blocked */ }
    id("theme").setAttribute("aria-label", t === "dark" ? "Switch to light theme" : "Switch to dark theme");
  }
  setTheme(root.getAttribute("data-theme") === "dark" ? "dark" : "light");
  id("theme").addEventListener("click", function () {
    setTheme(root.getAttribute("data-theme") === "dark" ? "light" : "dark");
  });

  function status(text) { id("status").textContent = text; }
  function output(lines) {
    var pre = id("output");
    clear(pre);
    lines.forEach(function (line, i) {
      pre.appendChild(el("span", i === 0 ? "a" : "", line));
      if (i < lines.length - 1) pre.appendChild(document.createTextNode("\n"));
    });
  }
  function post(path, body) {
    status("requesting");
    return fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, data: j }; }); });
  }

  /* ---- 01: gate profile from the real module constants ---- */
  fetch("/api/overview").then(function (r) { return r.json(); }).then(function (d) {
    id("model-label").textContent = d.model;
    id("s-allowed").textContent = d.allowed_count;
    id("s-maxlen").textContent = d.max_len;
    id("invariant-lead").textContent = d.invariant + " The allowlist is read-only by construction: anything that installs, writes, downloads or launches another program is out, so a refusal needs no special token.";
    var chips = id("allowed-chips");
    clear(chips);
    d.allowed.forEach(function (name) { chips.appendChild(el("span", "chip", name)); chips.appendChild(document.createTextNode(" ")); });
  }).catch(function (e) { status("overview unavailable: " + e.message); });

  /* ---- 02: check() and clean(), never translate() ---- */
  id("run-check").addEventListener("click", function () {
    var command = id("cmd-input").value;
    output(["check(" + JSON.stringify(command) + ")"]);
    post("/api/check", { command: command }).then(function (res) {
      if (!res.ok) { output(["Error: " + (res.data.error || "request failed")]); status("error"); return; }
      var d = res.data;
      var verdict = d.allowed ? "ALLOWED — safe to run" : "REFUSED — " + d.reason;
      output([
        "command : " + d.command,
        "verdict : " + verdict,
        "executed: " + d.executed + "  (this workbench never runs anything)"
      ]);
      status(d.allowed ? "ok · allowed" : "ok · refused");
    }).catch(function (e) { output(["Request failed: " + e.message]); status("error"); });
  });

  id("run-clean").addEventListener("click", function () {
    post("/api/clean", { text: id("cmd-input").value }).then(function (res) {
      if (!res.ok) { output(["Error: " + (res.data.error || "request failed")]); status("error"); return; }
      output(["clean(reply):", res.data.cleaned]);
      status("ok · textContent rendered");
    }).catch(function (e) { output(["Request failed: " + e.message]); status("error"); });
  });

  /* ---- 03: the SAMPLE suite, scored by the real check() ---- */
  function fillSuite(d) {
    var body = id("suite-rows");
    clear(body);
    d.results.forEach(function (r) {
      var tr = document.createElement("tr");
      tr.appendChild(el("td", "mono-sm", r.command));
      var v = el("td", r.allowed ? "ok" : "bad", r.allowed ? "allowed" : "refused");
      tr.appendChild(v);
      tr.appendChild(el("td", "mono-sm", r.why));
      body.appendChild(tr);
    });
    id("suite-tally").textContent = d.correct + "/" + d.total + " correct";
  }
  function runBatch() {
    id("run-batch").disabled = true;
    id("launch").disabled = true;
    status("checking suite");
    post("/api/batch", {}).then(function (res) {
      if (!res.ok) { output(["Error: " + (res.data.error || "request failed")]); status("error"); return; }
      fillSuite(res.data);
      output(["check() over " + res.data.total + " SAMPLE cases: " + res.data.correct + " correct"]);
      status("ok · " + res.data.correct + "/" + res.data.total);
    }).catch(function (e) { output(["Request failed: " + e.message]); status("error"); })
      .finally(function () { id("run-batch").disabled = false; id("launch").disabled = false; });
  }
  id("run-batch").addEventListener("click", runBatch);
  id("launch").addEventListener("click", function () {
    id("suite").scrollIntoView({ behavior: "smooth" });
    runBatch();
  });
})();