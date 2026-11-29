"""Offline checks for the safe forum-tag setup workflow."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from rosehaven_core import compile_plan
from scripts.configure_forum_tags import (
    ConfigurationError,
    REQUIRE_TAG_FLAG,
    configure_tags,
    fetch_forum,
    missing_tag_destinations,
    parse_indices,
    save_manifest,
)


def _document():
    return {
        "guild_id": "77",
        "destinations": {
            "forum_one": {"type": "forum", "forum_id": "123", "create_thread": {"name": "Rules", "tag_ids": []}},
            "policy": {"type": "auto", "channel_id": "456", "create_thread": {"name": "Policy", "tag_ids": []}},
            "already": {"type": "forum", "forum_id": "789", "create_thread": {"name": "Already", "tag_ids": ["100"]}},
        },
    }


def test_candidates_only_unconfigured_forum_posts():
    assert list(missing_tag_destinations(_document())) == ["forum_one"]


@pytest.mark.parametrize("text,expected", [("1", [1]), ("1, 2", [1, 2]), ("2 1", [2, 1])])
def test_number_parser(text, expected):
    assert parse_indices(text, 3) == expected


@pytest.mark.parametrize("text", ["", "0", "4", "1,1", "bad", "1,2,3,4,5,6"])
def test_number_parser_rejects_invalid_inputs(text):
    with pytest.raises(ConfigurationError):
        parse_indices(text, 3)


def test_interactive_selection_preserves_manifest_until_saved():
    document = _document()
    original = deepcopy(document)
    metadata = {
        "123": {
            "id": "123", "guild_id": "77", "type": 15, "name": "adverts",
            "flags": REQUIRE_TAG_FLAG,
            "available_tags": [{"name": "Rules", "id": "501"}, {"name": "Promotion", "id": "502"}],
        }
    }
    selected = configure_tags(document, metadata, prompt=lambda _: "1")
    assert selected == {"forum_one": ["501"]}
    assert document == original


def test_interactive_quit_does_not_touch_manifest():
    document = _document()
    metadata = {"123": {"name": "adverts", "flags": REQUIRE_TAG_FLAG,
                        "available_tags": [{"name": "Rules", "id": "501"}]}}
    with pytest.raises(ConfigurationError, match="Canceled"):
        configure_tags(document, metadata, prompt=lambda _: "q")
    assert document["destinations"]["forum_one"]["create_thread"]["tag_ids"] == []


def test_empty_required_forum_tags_explained():
    document = _document()
    metadata = {"123": {"name": "adverts", "flags": REQUIRE_TAG_FLAG, "available_tags": []}}
    with pytest.raises(ConfigurationError, match="Create a suitable tag"):
        configure_tags(document, metadata)


def test_fetch_forum_rejects_other_guild():
    response = SimpleNamespace(status_code=200, json=lambda: {
        "id": "123", "guild_id": "888", "type": 15, "available_tags": []})
    session = SimpleNamespace(get=lambda *a, **kw: response)
    with pytest.raises(ConfigurationError, match="not in the expected"):
        fetch_forum(session, "123", "77")


def test_save_only_changes_requested_tag_ids(tmp_path):
    source = (Path(__file__).resolve().parents[1] / "publication" /
              "rosehaven_publication_full_from_live_policies.json")
    doc = json.loads(source.read_text(encoding="utf-8"))
    tmp = tmp_path / "manifest.json"
    tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    save_manifest(tmp, doc, {"all_ages_servers": ["123456789"]})
    modified = json.loads(tmp.read_text(encoding="utf-8"))
    assert modified["destinations"]["all_ages_servers"]["create_thread"]["tag_ids"] == ["123456789"]
    assert modified["destinations"]["mature_rp_servers"] == doc["destinations"]["mature_rp_servers"]
    assert modified["resources"] == doc["resources"]
    plan = compile_plan(modified, verify_links=False)
    assert not plan.issues and not plan.warnings and plan.message_count == 728


def test_index_lines_split_without_breaking_markdown_links():
    manifest = Path(__file__).resolve().parents[1] / "publication" / "rosehaven_publication_full_from_live_policies.json"
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    plan = compile_plan(doc, verify_links=False)
    indexes = [s for s in plan.steps if s.key.startswith("moderators-administrators.index.")]
    assert len(indexes) == 3  # Preserve existing publisher message keys and ordering
    assert indexes[0].content.startswith("# >")
    headings = [b for r in doc["resources"] if r["id"] == "moderators-administrators"
                for b in r["blocks"] if b["type"] == "heading" and b.get("in_index", True)]
    combined = "\n".join(s.content for s in indexes)
    for heading in headings:
        assert f"{{{{url:moderators-administrators.{heading['id']}}}}}" in combined
    assert not plan.warnings
