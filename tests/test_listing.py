from pathlib import Path

import pytest

from lowball.listing import _count, _money, item_id, parse_item, parse_search, sheet_from_title

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def item():
    return parse_item(
        (FIX / "synthetic-item.html").read_text(),
        description_html=(FIX / "synthetic-item.desc.html").read_text(),
    )


def test_item_fields(item):
    assert item.item_id == "123456789012"
    assert item.url.endswith("/123456789012")
    assert item.title == "Dell PowerEdge R730 2x E5-2680 V4 2.4GHz 28-Cores 128GB RAM H730"
    assert item.price_usd == 349.99
    assert item.shipping_usd == 59.0
    assert item.condition == "Used"
    assert (item.seller, item.seller_feedback, item.seller_positive_pct) == ("serverpartsdeals", 18342, 99.6)
    assert item.specifics == {
        "Processor Model": "Intel Xeon E5-2680 v4",
        "Number of Processors": "2",
        "RAM Size": "128 GB",
        "Form Factor": "2U",
    }


def test_description_is_visible_text_only(item):
    assert "var x" not in item.description and "color:red" not in item.description
    assert "No hard drives included. No rails." in item.description
    assert "Dual 750W power supplies" in item.description.splitlines()


def test_prompt_text_sections(item):
    text = item.prompt_text()
    assert text.startswith("TITLE: Dell PowerEdge R730")
    assert "ITEM SPECIFICS:\nProcessor Model: Intel Xeon E5-2680 v4" in text
    assert "\nDESCRIPTION:\n" in text


def test_item_falls_back_without_json_ld():
    html = """<html><head><meta property="og:title" content="Some Server"></head><body>
      <div class="x-price-primary"><span>US $1,234.50</span></div></body></html>"""
    li = parse_item(html, url="https://www.ebay.com/itm/987654321098")
    assert (li.title, li.price_usd, li.item_id) == ("Some Server", 1234.5, "987654321098")
    assert li.seller_feedback is None


def test_search_cards():
    cards = {c.item_id: c for c in parse_search((FIX / "synthetic-search.html").read_text())}
    assert set(cards) == {"111111111111", "222222222222", "333333333333", "444444444444"}
    r730 = cards["111111111111"]
    assert r730.title == "Dell R730 2x Xeon E5-2680 v4 128GB RAM 2U Server"
    assert r730.url == "https://www.ebay.com/itm/111111111111"
    assert (r730.price_usd, r730.shipping_usd, r730.seller_feedback, r730.seller_positive_pct) == (
        349.99,
        59.0,
        18342,
        99.6,
    )
    assert cards["222222222222"].shipping_usd == 0.0
    assert (cards["333333333333"].seller_feedback, cards["333333333333"].seller_positive_pct) == (1200, 99.9)
    assert cards["444444444444"].shipping_usd is None


@pytest.mark.parametrize(
    "title, sockets, ram",
    [
        ("Dell R730 2x Xeon E5-2680 v4 128GB RAM 2U", 2, 128.0),
        ("Dell R620 Dual E5-2670 v2 64GB DDR3 1U", 2, 64.0),
        ("Supermicro EPYC 7551P 256GB DDR4 ECC REG", None, 256.0),
        ("HP Z440 E5-1650 v3 480GB SSD", None, None),  # a disk size is not RAM
    ],
)
def test_sheet_from_title(title, sockets, ram):
    s = sheet_from_title(title)
    assert (s.cpu_count, s.ram_gb) == (sockets, ram)


def test_helpers():
    assert _money("Free shipping") == 0.0
    assert _money("+$1,059.00 shipping") == 1059.0
    assert _money("See details") is None
    assert (_count("12K"), _count("1.2M"), _count("1,234")) == (12000, 1200000, 1234)
    assert item_id("https://www.ebay.com/itm/Some-Title/123456789012?x=1") == "123456789012"


def test_sheet_from_title_reads_ssds():
    s = sheet_from_title("Dell Optiplex 7010 i7-13700 32GB DDR5 2TB SSD Windows 11 Pro")
    assert [(d.kind, d.size_gb) for d in s.drives] == [("ssd", 2000.0)]
    assert [d.kind for d in sheet_from_title("M75q Gen 2 16GB RAM 512GB NVMe").drives] == ["nvme"]
    assert sheet_from_title("Dell R730 2x E5-2680 v4 128GB RAM").drives == []
