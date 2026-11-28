"""Auto-mark must not mark the Host header (and other infrastructure headers).

The owner reported that auto-mark marks the host, which it must not do. Auto-mark wrapped *every* header value,
including `Host`, so the template became `Host: §example.com§` — an attack against a host that
does not exist. `Content-Length`, `Transfer-Encoding`, `Connection` and `Accept-Encoding` are
not injection points either: the HTTP stack recomputes or enforces them, and a marker there
breaks the request.

The helper is pure, so the rule is pinned without a mounted TextArea.
"""

from __future__ import annotations

from pentool.tui.screens.intruder.screen import mark_header_values

REQUEST = [
    "GET /api/users?page=1 HTTP/1.1",
    "Host: example.com",
    "User-Agent: Mozilla/5.0",
    "Content-Length: 17",
    "Transfer-Encoding: chunked",
    "Connection: keep-alive",
    "Accept-Encoding: gzip, deflate",
    "Cookie: session=abc",
    "",
    "page=1",
]


def test_infrastructure_headers_are_left_alone() -> None:
    marked = mark_header_values(REQUEST)

    assert marked[1] == "Host: example.com", "хост маркировать нельзя — это адрес запроса"
    assert marked[3] == "Content-Length: 17"
    assert marked[4] == "Transfer-Encoding: chunked"
    assert marked[5] == "Connection: keep-alive"
    assert marked[6] == "Accept-Encoding: gzip, deflate"


def test_real_header_values_are_marked() -> None:
    marked = mark_header_values(REQUEST)

    assert marked[2] == "User-Agent: §Mozilla/5.0§"


def test_cookie_has_its_own_branch_and_is_not_touched_here() -> None:
    marked = mark_header_values(REQUEST)

    assert marked[7] == "Cookie: session=abc", "куки маркируются отдельной веткой (key=value)"


def test_request_line_and_body_stay_untouched() -> None:
    marked = mark_header_values(REQUEST)

    assert marked[0] == REQUEST[0]
    assert marked[8:] == REQUEST[8:]


def test_already_marked_value_is_not_double_marked() -> None:
    marked = mark_header_values(["GET / HTTP/1.1", "User-Agent: §x§", ""])

    assert marked[1] == "User-Agent: §x§"
