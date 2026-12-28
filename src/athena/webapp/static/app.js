// athena web app. Every page works without this script.
//
// While a job is queued or running, poll its line and swap it in; when the job has
// finished, reload the page once. Without JavaScript a <noscript> meta refresh does the
// same.
//
// The server stops the polling itself (no data-poll on the box) when a job has waited
// too long for the worker. Here: stop when the job is gone (404), wait longer after
// errors and on long jobs, so a forgotten tab doesn't poll at full speed for hours.
"use strict";

const SLOW_AFTER_MS = 10 * 60 * 1000;
const SLOW_SECONDS = 15;
const MAX_ERROR_SECONDS = 60;
const started = Date.now();

function poll(box, errors = 0) {
  const base = Number(box.dataset.pollSeconds) || 2;
  const normal = Date.now() - started > SLOW_AFTER_MS ? SLOW_SECONDS : base;
  const seconds = errors ? Math.min(normal * 2 ** errors, MAX_ERROR_SECONDS) : normal;
  setTimeout(async () => {
    let response = null;
    try {
      response = await fetch(box.dataset.poll, { headers: { Accept: "text/html" } });
    } catch (_) {
      // the web process restarts or the network is gone: try again later
    }
    if (response !== null && response.status === 404) {
      box.removeAttribute("aria-busy");
      return; // the job is gone: nothing left to show
    }
    if (response === null || !response.ok) {
      poll(box, errors + 1);
      return;
    }
    const doc = new DOMParser().parseFromString(await response.text(), "text/html");
    const fresh = doc.getElementById("job");
    if (fresh === null) {
      poll(box, errors + 1);
    } else if (fresh.dataset.poll) {
      box.replaceWith(fresh);
      poll(fresh);
    } else {
      // without the query (?done=…): the message of the last form must not come back
      window.location.replace(window.location.pathname);
    }
  }, seconds * 1000);
}

document.querySelectorAll("[data-poll]").forEach((box) => poll(box));

// The message of the last form (?done=…) must not come back on a reload.
if (new URLSearchParams(location.search).has("done")) {
  history.replaceState(null, "", location.pathname);
}

// Settings: save on change (without JavaScript there is a button). For a select shortly
// after it, since arrow keys step through its values; leaving the page before that still
// saves. After saving, the focus returns to the field.
const FOCUS = "athena-focus";
document.querySelectorAll("form[data-autosave]").forEach((form) => {
  let timer;
  form.addEventListener("change", (event) => {
    clearTimeout(timer);
    const save = () => {
      timer = undefined;
      sessionStorage.setItem(FOCUS, event.target.id);
      form.requestSubmit();
    };
    if (event.target.tagName === "SELECT") timer = setTimeout(save, 400);
    else save();
  });
  window.addEventListener("pagehide", () => {
    if (timer === undefined) return;
    clearTimeout(timer);
    navigator.sendBeacon(form.action, new URLSearchParams(new FormData(form)));
  });
  const id = sessionStorage.getItem(FOCUS);
  sessionStorage.removeItem(FOCUS);
  if (id) document.getElementById(id)?.focus();
});

// Semester: show the clicked sheet without loading the page.
const pick = document.getElementById("pick");
document.querySelectorAll(".map a").forEach((link) => {
  link.addEventListener("click", (event) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey) return;
    event.preventDefault();
    document.querySelector(".map a[aria-current]")?.removeAttribute("aria-current");
    link.setAttribute("aria-current", "true");
    pick.querySelector("svg").replaceWith(link.querySelector("svg").cloneNode(true));
    pick.querySelectorAll("[data-show]").forEach((part) => {
      part.textContent = link.dataset[part.dataset.show];
    });
    history.replaceState(null, "", link.href);
  });
});

// Copy buttons. The clipboard needs HTTPS or localhost; elsewhere (http://umbrel.local)
// the text is selected instead, ready for Ctrl+C.
document.querySelectorAll("[data-copy]").forEach((button) => {
  const text = document.getElementById(button.dataset.copy);
  button.hidden = false;
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text.textContent);
      button.textContent = "Copied";
    } catch (_) {
      window.getSelection().selectAllChildren(text);
      button.textContent = "Selected";
    }
  });
});
