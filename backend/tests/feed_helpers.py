""""Run now" queues the feed; the worker runs it (review RA12-2). Tests ask for the run through
the API, then run the worker's claim the way it would."""

from app import feeds


def run_now(client, headers, feed_id: int) -> dict:
    r = client.post("/api/integrations/feeds/run", headers=headers, json={"id": feed_id})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "queued", r.text
    state = client.app.state
    done = [x for x in feeds.run_due_feeds(state.pool, state.settings) if x["feed_id"] == feed_id]
    assert len(done) == 1, done
    return done[0]
