from pathlib import Path

from amity_engagement.utils.state_manager import StateManager


def test_state_transitions_survive_reload(tmp_path: Path):
    path = tmp_path / "state.json"
    state = StateManager(path)
    state.ensure_job("qotd:2026-08-07", prompt_id="q1", content_hash="abc")
    state.update(
        "qotd:2026-08-07",
        status="x_posted",
        x_post_ids=["123"],
    )

    reloaded = StateManager(path)
    job = reloaded.get("qotd:2026-08-07")
    assert job is not None
    assert job["status"] == "x_posted"
    assert job["x_post_ids"] == ["123"]


def test_complete_job_detected(tmp_path: Path):
    state = StateManager(tmp_path / "state.json")
    state.ensure_job("art:2026-08", prompt_id="art-august", content_hash="abc")
    state.update("art:2026-08", status="complete")
    assert state.is_complete("art:2026-08")
