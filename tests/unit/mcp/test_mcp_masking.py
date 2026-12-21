from pentool.mcp.masking import (
    MAX_ITEM_TEXT,
    clamp,
    clean_item,
    mask_text,
    mask_value,
    truncate,
)


def test_mask_text_cookie_and_authorization_headers():
    text = "Cookie: session=abc\nAuthorization: Bearer xyz"
    assert mask_text(text) == "Cookie: ***\nAuthorization: ***"


def test_mask_text_json_password():
    assert mask_text('{"password": "supersecret"}') == '{"password": "***"}'  # pragma: allowlist secret


def test_mask_text_query_token():
    assert mask_text("https://example.test/?token=abc&x=1") == (
        "https://example.test/?token=***&x=1"
    )


def test_mask_value_nested_dict_and_list():
    value = {
        "user": "alice",
        "api_key": "secret",  # pragma: allowlist secret
        "nested": {"password": "p", "values": ["?token=abc", "plain"]},
    }
    masked = mask_value(value)
    assert masked == {
        "user": "alice",
        "api_key": "***",
        "nested": {"password": "***", "values": ["?token=***", "plain"]},
    }
    assert value["api_key"] == "secret"  # pragma: allowlist secret


def test_truncate():
    text = "a" * 600
    short, cut = truncate(text, MAX_ITEM_TEXT)
    assert short == "a" * 500
    assert cut is True
    assert truncate("short", MAX_ITEM_TEXT) == ("short", False)
    assert truncate(None, MAX_ITEM_TEXT) == (None, False)


def test_clean_item_sets_truncated():
    item = {
        "body": "Authorization: Bearer abc",
        "long": "b" * 600,
        "status": 200,
    }
    cleaned = clean_item(item)
    assert cleaned["body"] == "Authorization: ***"
    assert cleaned["long"] == "b" * 500
    assert cleaned["status"] == 200
    assert cleaned["truncated"] is True
    assert "truncated" not in clean_item({"body": "ok"})


def test_clamp():
    assert clamp("abc", 1, 10, 5) == 5
    assert clamp(99, 1, 10, 5) == 10
    assert clamp(3, 1, 10, 5) == 3
