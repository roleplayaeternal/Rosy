import pytest

from amity_engagement.config import _parse_user_ids


def test_parse_user_ids_accepts_configured_allowlist():
    ids = _parse_user_ids("1196364781297348732,101444219532513280")
    assert ids == frozenset({1196364781297348732, 101444219532513280})


def test_parse_user_ids_rejects_empty_allowlist():
    with pytest.raises(ValueError):
        _parse_user_ids("  ")


def test_parse_user_ids_rejects_non_numeric_value():
    with pytest.raises(ValueError):
        _parse_user_ids("1196364781297348732,not-a-user")

from amity_engagement.config import _parse_snowflake


def test_parse_snowflake_accepts_role_id():
    assert _parse_snowflake("725161552382001203", "ROLE") == 725161552382001203


def test_parse_snowflake_rejects_non_numeric_value():
    with pytest.raises(ValueError):
        _parse_snowflake("role", "ROLE")


def test_x_qotd_community_id_parser():
    from amity_engagement.config import _parse_x_id

    assert _parse_x_id("1895324792867479797", "X_QOTD_COMMUNITY_ID") == "1895324792867479797"
