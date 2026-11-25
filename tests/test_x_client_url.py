from amity_engagement.services.x_client import XClientService


def _client(username: str = "") -> XClientService:
    return XClientService(
        api_key="a",
        api_secret="b",
        access_token="c",
        access_token_secret="d",
        username=username,
    )


def test_post_url_without_username_uses_generic_x_url():
    assert _client().post_url("123") == "https://x.com/i/web/status/123"


def test_post_url_with_username_uses_profile_url():
    assert _client("@Example").post_url("123") == "https://x.com/Example/status/123"
