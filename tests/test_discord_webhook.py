from amity_engagement.services.discord_client import _webhook_payload, _with_wait


def test_qotd_webhook_payload_allows_only_configured_role():
    payload = _webhook_payload("<@&725161552382001203> hello", 725161552382001203)
    assert payload["allowed_mentions"]["parse"] == []
    assert payload["allowed_mentions"]["roles"] == ["725161552382001203"]
    assert "users" not in payload["allowed_mentions"]


def test_art_webhook_payload_suppresses_mentions():
    payload = _webhook_payload("@everyone no ping", None)
    assert payload["allowed_mentions"] == {"parse": []}


def test_webhook_wait_parameter_is_added_without_losing_existing_query():
    url = _with_wait("https://discord.com/api/webhooks/1/token?thread_id=2")
    assert "thread_id=2" in url
    assert "wait=true" in url
