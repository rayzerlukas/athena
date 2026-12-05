// athena web app: while a crawl job is queued or running, poll its box and swap it in;
// when the job has finished, reload the page once (last crawl, documents). Without
// JavaScript a <noscript> meta refresh does the same.
"use strict";

function poll(box) {
  const seconds = Number(box.dataset.pollSeconds) || 2;
  setTimeout(async () => {
    let fresh = null;
    try {
      const response = await fetch(box.dataset.poll, { headers: { Accept: "text/html" } });
      if (response.ok) {
        const doc = new DOMParser().parseFromString(await response.text(), "text/html");
        fresh = doc.getElementById("job");
      }
    } catch (_) {
      // the web process restarts or the network is gone: try again
    }
    if (fresh === null) {
      poll(box);
    } else if (fresh.dataset.poll) {
      box.replaceWith(fresh);
      poll(fresh);
    } else {
      window.location.reload();
    }
  }, seconds * 1000);
}

document.querySelectorAll("[data-poll]").forEach(poll);
