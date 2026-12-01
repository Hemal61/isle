"""Every model call is recorded and summed for the statistics page."""

from __future__ import annotations

import time

from conftest import TEST_HOSTS, make_test_client

from iclaude.config import Paths, Settings
from iclaude.providers import FakeProvider
from iclaude.providers.base import Completion, Usage
from iclaude.providers.fake import say
from iclaude.runtime import Runtime
from iclaude.server import create_app
from iclaude.storage import Store


def test_store_sums_by_day_chat_model_and_effort(paths: Paths) -> None:
    store = Store(paths)
    chat = store.create_chat("Report")
    now = time.time()
    store.record_call(
        chat.id,
        {
            "ts": now,
            "model": "m1",
            "effort": "high",
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "reasoning_tokens": 5,
            "ttft": 0.5,
            "tokens_per_sec": 40.0,
            "duration": 1.0,
        },
    )
    store.record_call(
        chat.id,
        {
            "ts": now,
            "model": "m2",
            "effort": "low",
            "prompt_tokens": 50,
            "completion_tokens": 10,
            "ttft": 0.3,
            "tokens_per_sec": 60.0,
            "duration": 0.5,
        },
    )
    store.record_call(chat.id, {}, kind="compaction")
    store.record_call(chat.id, {"ts": now - 90 * 86400, "model": "old", "prompt_tokens": 999})
    s = store.stats(30)
    t = s["totals"]
    assert (t["calls"], t["compactions"], t["prompt"], t["completion"], t["reasoning"]) == (2, 1, 150, 30, 5)
    assert abs(t["tps"] - 50.0) < 1e-6 and len(s["by_day"]) == 1
    assert {m["model"] for m in s["by_model"]} == {"m1", "m2", ""}
    assert {e["effort"] for e in s["by_effort"]} == {"high", "low", ""}
    assert s["by_chat"][0]["title"] == "Report"


def test_runs_record_their_model_calls(paths: Paths) -> None:
    settings = Settings()
    settings.agent.sandbox = False
    script = [Completion(text="hi there", usage=Usage(321, 12)), say("again")]
    rt = Runtime(paths, settings, provider=FakeProvider(script), manage_model=False)
    with make_test_client(create_app(rt, allowed_hosts=TEST_HOSTS)) as client:
        cid = client.post("/api/chats", json={}).json()["id"]
        client.patch(f"/api/chats/{cid}", json={"effort": "low"})
        with client.stream("POST", f"/api/chats/{cid}/send", json={"text": "hello"}) as r:
            for _ in r.iter_lines():
                pass
        s = client.get("/api/stats").json()
    assert s["totals"]["calls"] == 1 and s["totals"]["prompt"] == 321
    assert s["by_effort"][0]["effort"] == "low" and s["by_chat"][0]["chat_id"] == cid
