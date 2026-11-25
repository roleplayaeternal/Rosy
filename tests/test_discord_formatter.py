from amity_engagement.formatting.discord_formatter import qotd_text


def test_qotd_discord_text_has_only_ping_link_and_opt_out_instruction():
    text = qotd_text(
        "https://x.com/i/web/status/123",
        role_id=725161552382001203,
        opt_out_url="https://discord.com/channels/716097476754407476/1396255362927300711/1396259224547233803",
    )
    assert text == (
        "<@&725161552382001203>\n"
        "https://x.com/i/web/status/123\n"
        "To remove this ping, follow [this link](<https://discord.com/channels/716097476754407476/1396255362927300711/1396259224547233803>) "
        "and double tap the QOTD ping reaction."
    )
    assert "QUESTION OF THE DAY" not in text
