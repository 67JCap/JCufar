"""KufarSource over a mocked HTTP transport: statuses, redirects, errors."""
import httpx
import pytest

from helpers import fixture_html, make_rule
from sources.base import BlockedError, ParserError, SourceError
from sources.kufar import USER_AGENT, KufarSource

HTML_HEADERS = {"content-type": "text/html; charset=utf-8"}


def source(handler):
    return KufarSource(transport=httpx.MockTransport(handler))


def ok(_request):
    return httpx.Response(200, text=fixture_html(), headers=HTML_HEADERS)


def test_requests_exactly_the_rule_url_with_an_honest_user_agent():
    seen = []

    def handler(request):
        seen.append(request)
        return ok(request)

    rule = make_rule(search_url="https://www.kufar.by/l/r~minsk?query=rtx+3060&cnd=1")
    listings = source(handler).fetch(rule)
    assert len(listings) == 26 and len(seen) == 1
    request = seen[0]
    assert str(request.url) == "https://www.kufar.by/l/r~minsk?query=rtx+3060&cnd=1"
    assert request.headers["user-agent"] == USER_AGENT and "JCufar" in USER_AGENT
    assert "cookie" not in request.headers and "authorization" not in request.headers
    assert request.method == "GET"


def test_cyrillic_page_text_is_decoded_correctly():
    listings = source(ok).fetch(make_rule())
    assert any("Чехл" in item.title for item in listings)


@pytest.mark.parametrize("status", [403, 429])
def test_access_denied_is_reported_as_blocked(status):
    with pytest.raises(BlockedError, match=str(status)):
        source(lambda r: httpx.Response(status, text="no")).fetch(make_rule())


@pytest.mark.parametrize("status, fragment", [(404, "404"), (500, "500"), (502, "502"), (503, "503"), (418, "418")])
def test_other_statuses_are_plain_source_errors(status, fragment):
    with pytest.raises(SourceError, match=fragment) as info:
        source(lambda r: httpx.Response(status, text="x")).fetch(make_rule())
    assert not isinstance(info.value, BlockedError)


def test_captcha_page_with_status_200_is_blocked():
    page = "<html><body>Please solve the captcha to continue</body></html>"
    with pytest.raises(BlockedError):
        source(lambda r: httpx.Response(200, text=page, headers=HTML_HEADERS)).fetch(make_rule())


def test_unexpected_html_is_a_parser_error():
    with pytest.raises(ParserError):
        source(lambda r: httpx.Response(200, text="<html>hello</html>", headers=HTML_HEADERS)).fetch(make_rule())


def test_timeout_and_network_errors_become_source_errors():
    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(SourceError, match="не ответил"):
        source(timeout).fetch(make_rule())
    with pytest.raises(SourceError, match="Ошибка сети"):
        source(refused).fetch(make_rule())


def test_redirect_inside_kufar_is_followed():
    def handler(request):
        if request.url.host == "kufar.by":
            return httpx.Response(301, headers={"location": "https://www.kufar.by/l?query=x"})
        return ok(request)

    assert len(source(handler).fetch(make_rule(search_url="https://kufar.by/l?query=x"))) == 26


def test_redirect_to_another_site_is_refused():
    def handler(request):
        if request.url.host == "www.kufar.by":
            return httpx.Response(302, headers={"location": "http://captive.example/login"})
        return httpx.Response(200, text="<html>wifi login</html>", headers=HTML_HEADERS)

    with pytest.raises(SourceError, match="другой сайт"):
        source(handler).fetch(make_rule())


def test_redirect_loop_is_an_error():
    loop = lambda request: httpx.Response(302, headers={"location": str(request.url)})  # noqa: E731
    with pytest.raises(SourceError, match="перенаправлений"):
        source(loop).fetch(make_rule())


# ----- fetch_description (the ad's own page) -------------------------------
ITEM_URL = "https://www.kufar.by/item/1097000001"


def item_ok(_request):
    return httpx.Response(200, text=fixture_html("item_iphone13.html"), headers=HTML_HEADERS)


def test_fetch_description_requests_the_item_page_with_the_same_politeness():
    seen = []

    def handler(request):
        seen.append(request)
        return item_ok(request)

    text = source(handler).fetch_description(ITEM_URL)
    assert text and "\n" in text and "iPhone 13" in text
    assert str(seen[0].url) == ITEM_URL
    assert seen[0].headers["user-agent"] == USER_AGENT
    assert "cookie" not in seen[0].headers and seen[0].method == "GET"


@pytest.mark.parametrize("status", [403, 429])
def test_fetch_description_access_denied_is_blocked(status):
    with pytest.raises(BlockedError, match=str(status)):
        source(lambda r: httpx.Response(status, text="no")).fetch_description(ITEM_URL)


def test_fetch_description_missing_ad_is_a_plain_source_error():
    with pytest.raises(SourceError, match="404"):
        source(lambda r: httpx.Response(404, text="x")).fetch_description(ITEM_URL)


def test_fetch_description_captcha_page_is_blocked():
    page = "<html><body>Please solve the captcha to continue</body></html>"
    with pytest.raises(BlockedError):
        source(lambda r: httpx.Response(200, text=page, headers=HTML_HEADERS)).fetch_description(ITEM_URL)
