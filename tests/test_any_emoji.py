"""Custom emoji shortcodes resolve for any Discord emoji name, not only :rh...: ones."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from rosehaven_core import (
    CUSTOM_EMOJI, Plan, PublicationError, Step, custom_emoji_names, render_custom_emojis,
)


def emoji(name, id_, animated=False, available=True):
    return SimpleNamespace(name=name, id=id_, animated=animated, available=available)


def test_names_without_rh_are_detected():
    text = (r"## :MythOSPremium: Premium :rhredrose: <:Kept:1> <a:Also:2> <t:1700000000:R> "
            r"10:30:00 \:plain: :x: https://a.b/c:d:e")
    assert custom_emoji_names(text) == {"MythOSPremium", "rhredrose"}


def test_render_replaces_non_rh_names_and_leaves_markup():
    text = ":MythOSPremium: Tier <:Kept:1>"
    with pytest.raises(PublicationError, match="Custom emoji"):
        render_custom_emojis(text, {})
    out = render_custom_emojis(text, {"MythOSPremium": "<:MythOSPremium:99>"})
    assert out == "<:MythOSPremium:99> Tier <:Kept:1>"
    assert not CUSTOM_EMOJI.search(out)


def test_escaped_colon_text_is_left_alone():
    assert custom_emoji_names(r"\:not_an_emoji:") == set()


def _service(guild_emojis, client_emojis):
    import rosehaven_extension as rx

    guild = SimpleNamespace(emojis=list(guild_emojis))

    async def fetch_emojis():
        return list(guild_emojis)

    guild.fetch_emojis = fetch_emojis
    client = SimpleNamespace(get_guild=lambda _id: guild, emojis=list(guild_emojis) + list(client_emojis))
    svc = SimpleNamespace(client=client, guild_id=1)
    return lambda plan: rx.PublicationService.resolve_custom_emojis(svc, plan)


def _plan(text):
    return Plan(steps=[Step(kind="send", key="k", stage="substantive", content=text)])


def test_resolver_finds_guild_external_and_case_insensitive():
    pytest.importorskip("discord")
    resolve = _service(
        [emoji("rhredrose", 10), emoji("MythOSPremium", 11, animated=True)],
        [emoji("PartnerStar", 20), emoji("rhredrose", 21)],
    )
    markup, issues = asyncio.run(resolve(_plan(":MythOSPremium: :rhredrose: :PartnerStar: :mythospremium:")))
    assert issues == []
    assert markup["MythOSPremium"] == "<a:MythOSPremium:11>"
    assert markup["rhredrose"] == "<:rhredrose:10>"  # Rosehaven's own copy wins
    assert markup["PartnerStar"] == "<:PartnerStar:20>"
    assert markup["mythospremium"] == "<a:MythOSPremium:11>"


def test_resolver_blocks_unknown_names():
    pytest.importorskip("discord")
    resolve = _service([emoji("rhredrose", 10)], [])
    markup, issues = asyncio.run(resolve(_plan(":rhredrose: :Nope:")))
    assert markup == {}
    assert len(issues) == 1 and ":Nope:" in issues[0] and "<:name:id>" in issues[0]
