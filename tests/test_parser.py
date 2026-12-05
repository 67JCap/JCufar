"""Parser tests on the sanitized fixture made from a real saved Kufar search page."""
import json

import pytest

from helpers import fixture_ads, fixture_html, item_page, page_with, raw_ad
from sources.base import BlockedError, ParserError
from sources.kufar import MAX_DESCRIPTION_LENGTH, parse_ad, parse_description, parse_listings


@pytest.fixture(scope="module")
def listings():
    return parse_listings(fixture_html())


def by_id(listings, ad_id):
    return next(item for item in listings if item.ad_id == ad_id)


def test_all_ads_of_the_page_are_parsed_in_page_order(listings):
    assert len(listings) == len(fixture_ads()) == 26
    assert [i.ad_id for i in listings] == [a["ad_id"] for a in fixture_ads()]


def test_first_ad_fields(listings):
    ad = by_id(listings, 1097124438)
    assert ad.title == "IPhone13"
    assert ad.price_minor == 65000            # 650.00 BYN in minor units
    assert ad.currency == "BYN"
    assert ad.region == "Брестская область, Брест"
    assert ad.published_at.isoformat() == "2026-11-25T11:47:46+00:00"
    assert ad.details == "Б/у · iPhone 13 · 128 ГБ"


def test_url_is_not_doubled_and_is_canonical(listings):
    """The old parser glued BASE_URL in front of the already absolute ad_link."""
    for item in listings:
        assert item.url == f"https://www.kufar.by/item/{item.ad_id}"
        assert item.url.count("https://") == 1


def test_region_is_filled_from_ad_parameters_list(listings):
    """ad_parameters is a LIST; the old parser expected a dict and always said 'Не указано'."""
    assert all(item.region != "Не указано" for item in listings)
    assert by_id(listings, 1097644309).region == "Минск, Ленинский"


def test_zero_price_means_no_price(listings):
    assert by_id(listings, 1095908150).price_minor is None
    assert sum(1 for i in listings if i.price_minor is None) == 2


def test_small_prices_are_kept(listings):
    cases = [i for i in listings if i.price_minor and i.price_minor < 10000]
    assert cases, "fixture should contain cheap accessories"
    assert all(i.price_minor > 0 for i in cases)


def test_accessory_and_parts_ads_are_parsed(listings):
    assert by_id(listings, 1095059658).details == "Новое · Чехлы, кейсы"
    assert "запчасти" in by_id(listings, 1091364392).details


def test_company_ads_are_marked(listings):
    assert any(i.details and i.details.endswith("магазин") for i in listings)


def test_no_duplicates(listings):
    ids = [i.ad_id for i in listings]
    assert len(ids) == len(set(ids))


def test_seller_data_never_reaches_the_listing(listings):
    for item in listings:
        assert "TEST SELLER" not in repr(item)
        assert not hasattr(item, "account_id") and not hasattr(item, "account_parameters")
        assert not hasattr(item, "phone_hidden")


# ----- parse_ad edge cases --------------------------------------------------
def test_dict_form_of_ad_parameters_is_tolerated():
    ad = raw_ad(5, "x", ad_parameters={"region": {"vl": "Минск"}, "area": {"vl": "Центральный"}})
    assert parse_ad(ad).region == "Минск, Центральный"


def test_region_equal_to_area_is_not_repeated():
    ad = raw_ad(5, "x", region="Минск", area="Минск")
    assert parse_ad(ad).region == "Минск"


def test_missing_region_is_reported_as_not_specified():
    assert parse_ad(raw_ad(5, "x", ad_parameters=[])).region == "Не указано"


@pytest.mark.parametrize("price", ["abc", "", "12.5", "-100", None, "0", 0, True])
def test_unusable_prices_become_none(price):
    assert parse_ad(raw_ad(5, "x", price_byn=price)).price_minor is None


def test_integer_price_is_accepted():
    assert parse_ad(raw_ad(5, "x", price_byn=12345)).price_minor == 12345


def test_relative_and_foreign_links():
    assert parse_ad(raw_ad(7, "x", ad_link="/item/7?searchId=abc")).url == "https://www.kufar.by/item/7"
    assert parse_ad(raw_ad(7, "x", ad_link="https://evil.example/item/7")).url == "https://www.kufar.by/item/7"
    assert parse_ad(raw_ad(7, "x", ad_link="http://www.kufar.by/item/7")).url == "https://www.kufar.by/item/7"
    assert parse_ad(raw_ad(7, "x", ad_link=None)).url == "https://www.kufar.by/item/7"


def test_title_is_cleaned_and_truncated():
    assert parse_ad(raw_ad(1, "  iPhone \n 13\t Pro  ")).title == "iPhone 13 Pro"
    assert len(parse_ad(raw_ad(1, "x" * 1000)).title) == 300


@pytest.mark.parametrize("ad", [None, [], "text", {}, {"ad_id": "abc", "subject": "x"}, {"ad_id": 5, "subject": "  "}])
def test_unusable_ads_are_skipped(ad):
    assert parse_ad(ad) is None


def test_list_id_is_used_when_ad_id_is_missing():
    ad = raw_ad(9, "x")
    del ad["ad_id"]
    assert parse_ad(ad).ad_id == 9


def test_bad_time_is_ignored():
    assert parse_ad(raw_ad(1, "x", list_time="yesterday")).published_at is None
    assert parse_ad(raw_ad(1, "x", list_time=None)).published_at is None
    assert parse_ad(raw_ad(1, "x", list_time="2026-11-28T10:00:00")).published_at.tzinfo is not None


# ----- whole-page behaviour -------------------------------------------------
def test_duplicates_on_the_page_are_dropped():
    html = page_with([raw_ad(1, "a"), raw_ad(1, "a again"), raw_ad(2, "b")])
    assert [i.ad_id for i in parse_listings(html)] == [1, 2]


def test_legitimate_empty_result():
    assert parse_listings(page_with([], total=0)) == []


def test_empty_list_with_nonzero_total_is_an_error():
    with pytest.raises(ParserError, match="пуст"):
        parse_listings(page_with([], total=17))


def test_mostly_garbage_page_is_an_error():
    html = page_with([raw_ad(1, "ok"), {"ad_id": None}, {"x": 1}, "junk"])
    with pytest.raises(ParserError, match="непонятных"):
        parse_listings(html)


def test_few_bad_ads_are_tolerated():
    html = page_with([raw_ad(1, "a"), raw_ad(2, "b"), raw_ad(3, "c"), {"x": 1}])
    assert len(parse_listings(html)) == 3


def test_page_without_next_data():
    with pytest.raises(ParserError, match="__NEXT_DATA__"):
        parse_listings("<html><body>hello</body></html>")


def test_captcha_page_is_reported_as_blocked():
    with pytest.raises(BlockedError, match="captcha"):
        parse_listings("<html><body><div class='g-recaptcha'>captcha</div></body></html>")


def test_broken_json_and_wrong_structure():
    with pytest.raises(ParserError, match="JSON"):
        parse_listings('<script id="__NEXT_DATA__" type="application/json">{not json</script>')
    with pytest.raises(ParserError, match="listing"):
        parse_listings('<script id="__NEXT_DATA__" type="application/json">{"props": {}}</script>')
    with pytest.raises(ParserError, match="listing.ads"):
        data = {"props": {"initialState": {"listing": {"ads": "oops"}}}}
        parse_listings(f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>')


# ----- item page description (/item/<id>) ---------------------------------
ITEM_TEXT = (
    "Продаю iPhone 13 128 ГБ, тёмная ночь.\n"
    "Состояние хорошее, без царапин и вмятин.\n"
    "Аккумулятор 87%, работает без нареканий.\n"
    "В комплекте коробка и кабель."
)


def test_item_page_description_is_parsed_and_flattened_to_one_line():
    """The real description carries line breaks; the output keeps one entry per line."""
    assert parse_description(fixture_html("item_iphone13.html")) == ITEM_TEXT


def test_description_falls_back_to_body_then_initial_body():
    assert parse_description(item_page(body="Текст из body")) == "Текст из body"
    assert parse_description(item_page(initial_body="Текст из initial")) == "Текст из initial"


def test_blank_description_field_falls_through_to_the_next_one():
    assert parse_description(item_page(description="   \n ", body="запасной")) == "запасной"


def test_description_is_truncated_to_the_limit():
    text = parse_description(item_page(description="о" * (MAX_DESCRIPTION_LENGTH + 400)))
    assert len(text) == MAX_DESCRIPTION_LENGTH


def test_item_without_any_description_returns_none():
    assert parse_description(item_page()) is None


def test_readable_page_without_the_ad_block_returns_none():
    """A search page (or any other page) is not an error - there is simply no description."""
    assert parse_description(page_with([raw_ad(1, "x")])) is None


def test_item_page_without_next_data_is_an_error():
    with pytest.raises(ParserError, match="__NEXT_DATA__"):
        parse_description("<html><body>hello</body></html>")


def test_captcha_item_page_is_blocked():
    with pytest.raises(BlockedError, match="captcha"):
        parse_description("<html><body><div class='g-recaptcha'>captcha</div></body></html>")


def test_item_description_never_carries_seller_data():
    text = parse_description(fixture_html("item_iphone13.html"))
    assert "TEST SELLER" not in text and "example.invalid" not in text


def test_next_data_script_with_other_attribute_order():
    data = {"props": {"initialState": {"listing": {"ads": [raw_ad(3, "z")], "total": 1}}}}
    html = f'<script type="application/json" id="__NEXT_DATA__">{json.dumps(data, ensure_ascii=False)}</script>'
    assert [i.ad_id for i in parse_listings(html)] == [3]
