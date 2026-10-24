"""What an error report never carries: addresses, tokens, credentials,
cookies, bodies, query strings."""

import pytest

from splent_io.splent_feature_observability.scrub import (
    EMAIL,
    REMOVED,
    TOKEN,
    scrub_breadcrumb,
    scrub_event,
    scrub_path,
    scrub_text,
)

A_TOKEN = "Zq3vK8_x-2LmN9pQrS7tUvWxYz01aBcD"


@pytest.mark.parametrize(
    "given, expected",
    [
        (
            "Duplicate entry 'ada@example.org' for key",
            f"Duplicate entry '{EMAIL}' for key",
        ),
        (f"/reset/{A_TOKEN}", f"/reset/{TOKEN}"),
        ("Authorization: Bearer abc.def-123", f"Authorization: Bearer {REMOVED}"),
        (
            "GET https://zenodo.org/api/records?access_token=secret&q=1 failed",
            f"GET https://zenodo.org/api/records?{REMOVED} failed",
        ),
        (
            "dataset/my-feature-model-collection-2024",
            "dataset/my-feature-model-collection-2024",
        ),
        ("doi 10.5281/zenodo.23626373", "doi 10.5281/zenodo.23626373"),
        ("id 123456789012345678901234", "id 123456789012345678901234"),
    ],
)
def test_text(given, expected):
    assert scrub_text(given) == expected


def test_text_is_bounded():
    assert len(scrub_text("x " * 5000, 100)) == 100


def test_a_path_loses_its_query_and_its_tokens():
    assert scrub_path(f"https://hub.org/confirm/{A_TOKEN}?next=/x#top") == (
        f"https://hub.org/confirm/{TOKEN}"
    )


def test_an_event_keeps_what_finds_the_bug_and_nothing_about_the_visitor():
    event = {
        "server_name": "web-1",
        "user": {"id": 7, "email": "ada@example.org", "ip_address": "203.0.113.9"},
        "request": {
            "url": f"https://hub.org/reset/{A_TOKEN}",
            "method": "POST",
            "query_string": "token=abc",
            "cookies": {"session": "s"},
            "data": {"password": "hunter2"},
            "env": {"REMOTE_ADDR": "203.0.113.9"},
            "headers": {
                "Cookie": "session=s",
                "Authorization": "Bearer t",
                "User-Agent": "Firefox",
                "Content-Type": "text/html",
                "X-Request-ID": "req-0001",
            },
        },
        "exception": {
            "values": [
                {
                    "type": "IntegrityError",
                    "value": "Duplicate entry 'ada@example.org'",
                    "stacktrace": {"frames": [{"function": "f", "vars": {"pw": "x"}}]},
                }
            ]
        },
        "logentry": {"message": "Failed for %s", "params": ["ada@example.org"]},
        "extra": {"api_key": "k", "dataset_id": 3},
        "breadcrumbs": {
            "values": [
                {
                    "message": "mail to ada@example.org",
                    "data": {"url": "https://x.org/a?token=1", "body": "secret"},
                }
            ]
        },
    }

    clean = scrub_event(event)

    assert "server_name" not in clean
    assert clean["user"] == {"id": 7}
    assert clean["request"] == {
        "url": f"https://hub.org/reset/{TOKEN}",
        "method": "POST",
        "headers": {"Content-Type": "text/html", "X-Request-ID": "req-0001"},
    }
    (value,) = clean["exception"]["values"]
    assert value["value"] == f"Duplicate entry '{EMAIL}'"
    assert "vars" not in value["stacktrace"]["frames"][0]
    assert clean["logentry"]["params"] == [EMAIL]
    assert clean["extra"] == {"api_key": REMOVED, "dataset_id": 3}
    (crumb,) = clean["breadcrumbs"]["values"]
    assert crumb["message"] == f"mail to {EMAIL}"
    assert crumb["data"] == {"url": "https://x.org/a"}


def test_an_event_without_a_request_or_a_user_is_left_as_it_is():
    assert scrub_event({"message": "boom"}) == {"message": "boom"}


def test_a_breadcrumb_that_is_not_a_dict_passes():
    assert scrub_breadcrumb(None) is None
