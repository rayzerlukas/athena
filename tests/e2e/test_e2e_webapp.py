"""End-to-end: the web app's "Jetzt crawlen" form queues a job the worker runs (#88).

Talks to the running stack as a browser would: the CSRF cookie and token from the
dashboard, a same-origin `Origin` header, 303 after the POST.
"""

import re

import httpx
from conftest import WEB_URL, sql, wait_for_job


def csrf_token(http: httpx.Client) -> str:
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', http.get("/").text)
    assert match
    return match.group(1)


def test_crawl_now_from_the_dashboard(indexed):
    env = indexed["env"]
    with httpx.Client(base_url=WEB_URL) as http:
        page = http.get("/")
        assert page.status_code == 200 and "Jetzt crawlen" in page.text

        refused = http.post("/crawl", data={"csrf_token": csrf_token(http)})  # no Origin
        assert refused.status_code == 403

        before = int(sql("SELECT coalesce(max(id), 0) FROM jobs", env))
        response = http.post(
            "/crawl", data={"csrf_token": csrf_token(http)}, headers={"Origin": WEB_URL}
        )
        assert response.status_code == 303, response.text
        assert response.headers["location"] == "/?done=crawl_requested"
        job_id = int(sql(f"SELECT id FROM jobs WHERE kind = 'crawl' AND id > {before}", env))
        requested = f"action = 'job_requested' AND entity_id = '{job_id}'"
        assert sql(f"SELECT source FROM events WHERE {requested}", env) == "web"

        job = wait_for_job(job_id, env)
        assert job["state"] == "done", job
        assert job["result"]["note"] == "no_credentials", job  # nothing came from ILIAS

        fragment = http.get(f"/jobs/{job_id}").text
        assert "Crawl abgeschlossen" in fragment and "data-poll" not in fragment
        assert "Crawl abgeschlossen" in http.get("/").text  # shown for an hour
