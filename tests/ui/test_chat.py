"""The core flows in a real browser: load, chat with streaming, tool cards, permissions, sidebar."""

from __future__ import annotations

import json

from playwright.sync_api import Page, Route, expect

from isle.providers.fake import call, say

from .isle_ui_server import TOKEN, IsleServer


def set_mode(page: Page, mode: str) -> None:
    """Pick a permission mode and wait until the server has saved it."""
    with page.expect_response(lambda r: r.request.method == "PATCH" and "/api/chats/" in r.url):
        page.locator("#mode").select_option(mode)


def test_page_loads_offline_with_no_external_requests(isle_server: IsleServer, page: Page) -> None:
    outside: list[str] = []
    local = (isle_server.url, "data:", "blob:")
    page.on("request", lambda r: None if r.url.startswith(local) else outside.append(r.url))
    page.goto(f"{isle_server.url}/#t={TOKEN}")
    expect(page.locator("#input")).to_be_visible()
    page.wait_for_load_state("networkidle")
    assert not outside, f"the page reached outside this Mac: {outside}"
    assert "#t=" not in page.url, "the launch token must be removed from the address"


def test_send_a_message_and_see_the_streamed_reply(isle: Page, isle_server: IsleServer) -> None:
    isle_server.script([say("Hello from the **fake** model.")])
    isle.locator("#input").fill("Hi there")
    isle.locator("#input").press("Enter")
    expect(isle.locator(".msg.user").last).to_contain_text("Hi there")
    reply = isle.locator(".msg.assistant").last
    expect(reply).to_contain_text("Hello from the fake model.")
    expect(reply.locator("strong")).to_have_text("fake")  # markdown rendered, not raw
    expect(isle.locator("#send")).to_be_visible()  # back to idle: stop button hidden again
    expect(isle.locator("#stop")).to_be_hidden()
    expect(isle.locator("#chat-list")).to_contain_text("Hi there")


def test_tool_call_shows_a_card_with_its_diff(isle: Page, isle_server: IsleServer) -> None:
    set_mode(isle, "auto")
    isle_server.script([call("write_file", {"path": "hi.txt", "content": "hello"}), say("Wrote hi.txt.")])
    isle.locator("#input").fill("Please write hi.txt")
    isle.locator("#send").click()
    expect(isle.locator(".msg.assistant").last).to_contain_text("Wrote hi.txt.")
    card = isle.get_by_text("write_file").first
    expect(card).to_be_visible()
    card.click()
    expect(isle.get_by_text("+hello").first).to_be_visible()


def test_ask_mode_asks_before_writing(isle: Page, isle_server: IsleServer) -> None:
    set_mode(isle, "ask")
    isle_server.script([call("write_file", {"path": "a.txt", "content": "x"}), say("Done.")])
    isle.locator("#input").fill("write a.txt")
    isle.locator("#input").press("Enter")
    reply = isle.locator(".msg.assistant").last
    expect(reply).to_contain_text("Allow write_file?")
    expect(isle.get_by_role("button", name="Deny")).to_be_visible()
    expect(reply).not_to_contain_text("Done.")  # nothing happens until the person answers
    isle.get_by_role("button", name="Allow once").click()
    expect(reply).to_contain_text("Done.")
    expect(isle.get_by_role("button", name="Allow once")).to_have_count(0)


def test_deny_stops_the_write(isle: Page, isle_server: IsleServer) -> None:
    set_mode(isle, "ask")
    isle_server.script([call("write_file", {"path": "b.txt", "content": "x"}), say("Okay, I won't.")])
    isle.locator("#input").fill("write b.txt")
    isle.locator("#input").press("Enter")
    isle.get_by_role("button", name="Deny").click()
    expect(isle.locator(".msg.assistant").last).to_contain_text("Okay, I won't.")
    assert isle_server.rt.store.list_chats(), "the chat was saved"


def test_new_chat_and_search(isle: Page, isle_server: IsleServer) -> None:
    isle_server.script([say("first answer")])
    isle.locator("#input").fill("apples and pears")
    isle.locator("#input").press("Enter")
    expect(isle.locator(".msg.assistant").last).to_contain_text("first answer")
    isle.locator("#new-chat").click()
    expect(isle.locator("#empty")).to_be_visible()
    isle.locator("#chat-search").fill("zzz-nothing")
    expect(isle.locator("#chat-list")).to_contain_text("No chats match")
    isle.locator("#chat-search").fill("apples")
    expect(isle.locator("#chat-list")).to_contain_text("apples", ignore_case=True)


def test_settings_opens_and_closes(isle: Page) -> None:
    isle.locator("#open-settings").click()
    dialog = isle.locator("#modal")
    expect(dialog).to_be_visible()
    isle.locator("#modal-close").click()
    expect(dialog).to_be_hidden()


def test_mode_picked_before_the_first_message_sticks(isle: Page, isle_server: IsleServer) -> None:
    """Regression: on a brand-new chat the picker used to snap back to "ask" before saving."""
    set_mode(isle, "readonly")
    expect(isle.locator("#mode")).to_have_value("readonly")
    chat = isle_server.rt.store.list_chats()[0]
    assert chat.mode == "readonly"


def test_effort_picked_before_the_first_message_sticks(isle: Page, isle_server: IsleServer) -> None:
    with isle.expect_response(lambda r: r.request.method == "PATCH" and "/api/chats/" in r.url) as resp:
        isle.locator('#effort-seg [data-v="max"]').click()
    assert resp.value.json()["effort"] == "max"
    expect(isle.locator("#effort")).to_have_value("max")


def test_stop_button_ends_a_long_command(isle: Page, isle_server: IsleServer) -> None:
    set_mode(isle, "auto")
    isle_server.script([call("run_shell", {"command": "sleep 30"}), say("never reached")])
    isle.locator("#input").fill("wait a while")
    isle.locator("#input").press("Enter")
    expect(isle.locator("#stop")).to_be_visible()
    expect(isle.get_by_text("run_shell").first).to_be_visible()
    isle.locator("#stop").click()
    expect(isle.locator("#send")).to_be_visible(timeout=10_000)
    expect(isle.locator(".msg.assistant").last).not_to_contain_text("never reached")


def test_code_block_opens_in_the_artifacts_pane(isle: Page, isle_server: IsleServer) -> None:
    isle_server.script([say("Here you go:\n\n```python\nprint('hi from isle')\n```\n")])
    isle.locator("#input").fill("show code")
    isle.locator("#input").press("Enter")
    reply = isle.locator(".msg.assistant").last
    expect(reply.locator("pre code")).to_contain_text("print('hi from isle')")
    expect(reply.locator("pre code .hljs-built_in, pre code.hljs").first).to_be_attached()  # highlighted
    reply.get_by_role("button", name="Open").click()
    expect(isle.locator("#artifacts")).to_be_visible()
    expect(isle.locator("#art-body")).to_contain_text("hi from isle")
    isle.locator("#art-close").click()
    expect(isle.locator("#artifacts")).to_be_hidden()


def test_keyboard_shortcut_starts_a_new_chat(isle: Page, isle_server: IsleServer) -> None:
    isle_server.script([say("ok")])
    isle.locator("#input").fill("hello")
    isle.locator("#input").press("Enter")
    expect(isle.locator(".msg.assistant").last).to_contain_text("ok")
    isle.keyboard.press("Meta+n")
    expect(isle.locator("#empty")).to_be_visible()
    expect(isle.locator(".msg")).to_have_count(0)


def test_sidebar_hides_and_shows(isle: Page) -> None:
    isle.locator("#collapse-sidebar").click()
    expect(isle.locator("#sidebar")).not_to_be_in_viewport()
    isle.locator("#show-sidebar").click()
    expect(isle.locator("#sidebar")).to_be_in_viewport()


def test_narrow_window_still_usable(isle: Page, isle_server: IsleServer) -> None:
    isle.set_viewport_size({"width": 700, "height": 600})
    isle_server.script([say("small but fine")])
    expect(isle.locator("#input")).to_be_in_viewport()
    isle.locator("#input").fill("hi")
    isle.locator("#send").click()
    expect(isle.locator(".msg.assistant").last).to_contain_text("small but fine")


def test_learning_suggestions_can_be_edited_saved_and_dismissed(isle: Page, isle_server: IsleServer) -> None:
    set_mode(isle, "auto")
    proposals = {
        "memory": [
            {"note": "Prefers short answers.", "scope": "global"},
            {"note": "Ships on Fridays.", "scope": "global"},
        ],
        "skill": None,
    }
    work = [call("search_files", {"glob": f"*{i}*"}) for i in range(4)]
    isle_server.script([*work, say("Looked everywhere."), say(json.dumps(proposals))])
    isle.locator("#input").fill("look around")
    isle.locator("#input").press("Enter")
    panel = isle.locator("#learn-panel")
    expect(panel).to_be_visible()
    expect(panel).to_contain_text("Isle suggests remembering 2 things")
    first = panel.locator(".learn-item").first
    first.locator("textarea").fill("Prefers very short answers.")
    # The panel refreshes itself (for example when the chat reloads after the reply): your edit stays.
    isle.evaluate("loadLearning()")
    expect(panel.locator(".learn-item")).to_have_count(2)
    expect(first.locator("textarea")).to_have_value("Prefers very short answers.")
    first.get_by_role("button", name="Save").click()
    expect(panel.locator(".learn-item")).to_have_count(1)
    expect(isle.locator("#status-line")).to_contain_text("Saved to memory.")
    assert "Prefers very short answers." in isle_server.rt.memory.read(None)
    panel.get_by_role("button", name="Dismiss").click()
    expect(panel).to_be_hidden()
    assert "Ships on Fridays" not in isle_server.rt.memory.read(None)


def test_saved_suggestion_does_not_come_back_from_a_late_refresh(isle: Page, isle_server: IsleServer) -> None:
    """A refresh of the suggestions that started before you pressed Save (the chat reloads when a
    reply ends) must not bring the saved card back when its answer arrives late."""
    set_mode(isle, "auto")
    proposals = {"memory": [{"note": "Deploys go to kestrel.", "scope": "global"}], "skill": None}
    work = [call("search_files", {"glob": f"*late{i}*"}) for i in range(4)]
    isle_server.script([*work, say("Done looking."), say(json.dumps(proposals))])
    isle.locator("#input").fill("look around again")
    isle.locator("#input").press("Enter")
    panel = isle.locator("#learn-panel")
    expect(panel).to_contain_text("Isle suggests remembering this")
    expect(isle.locator("#send")).to_be_visible()  # the reply has finished
    isle.wait_for_load_state("networkidle")
    held: list[Route] = []
    isle.route("**/api/learning?chat_id=*", lambda route: held.append(route))
    isle.evaluate("void loadLearning()")  # a refresh that is still on its way…
    for _ in range(100):
        if held:
            break
        isle.wait_for_timeout(20)
    assert held, "the refresh never started"
    stale = held[0].fetch()  # the server answers now, still listing the suggestion as pending…
    panel.get_by_role("button", name="Save").click()  # …you save it…
    expect(panel).to_be_hidden()
    with isle.expect_response(lambda r: "/api/learning?chat_id=" in r.url):
        held[0].fulfill(response=stale)  # …and only then does that old answer reach the page
    isle.unroute("**/api/learning?chat_id=*")
    isle.wait_for_timeout(100)
    expect(panel).to_be_hidden()
    assert "Deploys go to kestrel." in isle_server.rt.memory.read(None)


def test_learn_button_says_when_there_is_nothing_new(isle: Page, isle_server: IsleServer) -> None:
    isle_server.script([say("Hi!"), say('{"memory": [], "skill": null}')])
    isle.locator("#input").fill("hello")
    isle.locator("#input").press("Enter")
    expect(isle.locator(".msg.assistant").last).to_contain_text("Hi!")
    isle.get_by_role("button", name="What did Isle learn from this chat?").click()
    expect(isle.locator("#status-line")).to_contain_text("Nothing new to remember")
    expect(isle.locator("#learn-panel")).to_be_hidden()


def test_shared_model_popup_asks_and_share_continues(isle: Page, isle_server: IsleServer) -> None:
    """Auto routing meets another app's model (e.g. Pattern Tutor's): the pop-up asks first, and
    "Share it" lets the chat go on with that model."""
    from isle.runtime import Situation

    rt = isle_server.rt
    asked: list[int] = []

    def foreign_once(plan: object, ctx: int) -> Situation | None:
        asked.append(1)
        if len(asked) > 1:
            return None
        return Situation(
            "foreign_model",
            "Pattern Tutor",
            "mlx-community/Qwen3.8-27B-4bit",
            15.2,
            "Pattern Tutor already has Qwen3.8-27B-4bit loaded.",
            [
                {"id": "share", "label": "Share it"},
                {"id": "wait", "label": "Wait"},
                {"id": "cancel", "label": "Cancel"},
            ],
        )

    original = rt.assess_models
    rt.assess_models = foreign_once  # type: ignore[method-assign]
    try:
        isle_server.script([say("Answered with the shared model.")])
        isle.locator("#input").fill("hello")
        isle.locator("#input").press("Enter")
        dialog = isle.locator("#modal")
        expect(dialog).to_contain_text("Pattern Tutor is using this model")
        expect(dialog).to_contain_text("Isle never stops or closes another app")
        dialog.get_by_role("button", name="Share it").click()
        expect(isle.locator(".msg.assistant").last).to_contain_text("Answered with the shared model.")
        expect(dialog).not_to_be_visible()
    finally:
        rt.assess_models = original  # type: ignore[method-assign]
    assert rt.settings.sharing_choices.get("Pattern Tutor") is None  # not remembered unless ticked
