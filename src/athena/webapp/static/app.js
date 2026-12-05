// athena web app: while a crawl job is queued or running, poll its box and swap it in;
// when the job has finished, reload the page once (last crawl, documents). Without
// JavaScript a <noscript> meta refresh does the same.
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
