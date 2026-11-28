from pathlib import Path

import pytest

from lowball.listing import (
    Listing,
    _count,
    _description,
    _money,
    item_id,
    lot_size,
    parse_item,
    parse_search,
    sheet_from_title,
)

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
    assert "- Dual 750W power supplies" in item.description.splitlines()


def test_description_scrubs_chrome_and_keeps_tables():
    html = """<html><body><header><nav>Home | Store</nav></header><script>var a=1</script>
      <img src="hero.jpg" alt="banner"><h2>OptiPlex</h2>
      <table><tr><th>CPU</th><td>i7-13700</td></tr><tr><th>RAM</th><td>8 GB DDR5</td></tr></table>
      <footer>Returns policy</footer></body></html>"""
    d = _description(html)
    assert "| CPU | i7-13700 |" in d and "| RAM | 8 GB DDR5 |" in d
    assert not any(w in d for w in ("Home", "var a", "hero.jpg", "Returns policy"))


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


def test_sheet_from_title_reads_ram_type():
    s = sheet_from_title("Dell OptiPlex 7010 Tower Plus i7-13700 8GB DDR5 WiFi 512GB SSD")
    assert (s.ram_gb, s.ram_type) == (8.0, "ddr5")
    r = sheet_from_title("Dell R730 2x E5-2680 v4 256GB DDR4 ECC REG")
    assert (r.ram_type, r.ram_registered) == ("ddr4", True)


def test_real_item_page():
    """A live eBay page (reduced; see the fixture's header comment)."""
    li = parse_item((FIX / "real-item-158307927063.html").read_text())
    assert li.item_id == "158307927063"
    assert li.title.startswith("Dell Precision 3460 SFF i7-14700 32GB DDR5")
    assert (li.price_usd, li.shipping_usd) == (949.0, 0.0)
    assert (li.seller, li.seller_feedback, li.seller_positive_pct) == ("WeOfferValue", 1330, 100.0)
    assert li.specifics["Processor"] == "i7-14700"
    assert li.specifics["RAM Size"] == "32GB"  # the specifics section wins over the summary's "32 GB"
    assert li.specifics["Condition"] == "Used"
    assert li.specifics["Seller Notes"] == "“Used - Tested - NO Built-in Wifi”"
    assert not any(k.lower().startswith(("shipping", "delivery", "returns")) for k in li.specifics)


def test_multi_variation_page():
    # A real 36-configuration listing. JSON-LD and the price box both carry the
    # cheapest configuration ($324.99, an i3 with 8 GB), not the i7-12700 32 GB
    # its title advertises, so with nothing selected the listing has no price.
    html = (FIX / "real-item-227601937744.html").read_text()
    li = parse_item(html)
    assert (li.item_id, li.price_usd, li.selected_variation) == ("227601937744", None, None)
    assert len(li.variations) == 36
    cheapest, dearest = li.variations[0], li.variations[-1]
    assert (cheapest.options, cheapest.price_usd) == (
        {"CPU": "i3-12th Gen", "RAM": "8GB DDR4", "SSD": "128GB NVME"},
        324.99,
    )
    assert (dearest.id, dearest.label, dearest.price_usd) == (
        "526783551162",
        "i7-12th Gen · 32GB DDR4 · 1TB NVME",
        639.99,
    )
    assert not any(v.out_of_stock for v in li.variations)
    # A `var=` in the URL is the selected configuration, and sets the price.
    picked = parse_item(html, url="https://www.ebay.com/itm/227601937744?var=526783551162")
    assert (picked.selected_variation, picked.price_usd) == ("526783551162", 639.99)
    assert Listing.from_dict(li.to_dict()) == li


def test_search_card_price_range_is_no_price():
    html = """<ul><li class="s-card"><a class="su-link" href="https://www.ebay.com/itm/227601937744">
      <div class="s-card__title">Dell OptiPlex 3000 SFF Desktop PC UP i7-12700 CPU 32GB DDR4 1TB NVME</div></a>
      <span class="s-card__price">$324.99 to $639.99</span></li></ul>"""
    [card] = parse_search(html)
    assert (card.price_usd, card.price_range) == (None, (324.99, 639.99))


def test_real_item_page_naming_only_a_cpu_family():
    li = parse_item((FIX / "real-item-940122790136.html").read_text())
    assert li.title.startswith("Dell OptiPlex 7090 SFF DESKTOP PC i7-10th 32GB DDR4")
    assert (li.price_usd, li.seller, li.seller_feedback, li.seller_positive_pct) == (639.0, "CeedoTech", 3665, 99.8)
    assert (li.specifics["Processor"], li.specifics["RAM Size"]) == ("i7-10th", "32 GB")


def test_condition_is_the_value_not_its_label():
    # The live page's condition block puts "Condition:" first; the value is in x-item-condition-text.
    li = parse_item((FIX / "real-item-227601937744.html").read_text())
    assert li.condition == "Used"


def test_pickup_rows_are_not_specifics():
    html = """<div class="ux-labels-values"><div class="ux-labels-values__labels">Pickup:</div>
      <div class="ux-labels-values__values">Free local pickup over 60 mi from 12345</div></div>
      <div class="ux-labels-values"><div class="ux-labels-values__labels">Brand:</div>
      <div class="ux-labels-values__values">Dell</div></div>"""
    li = parse_item(html, url="https://www.ebay.com/itm/123456789012")
    assert li.specifics == {"Brand": "Dell"}


@pytest.mark.parametrize(
    "title, n",
    [
        ("Lot of 24 HP ProLiant DL360 Gen9 1U Servers Dual Xeon E5-2620 v3 8SFF", 24),
        ("5 units Dell OptiPlex 7050 SFF i5", 5),
        ("HP Elitedesk 800 G4 (Qty 10)", 10),
        ("Set of 2 HP Z440", 2),
        ("Dell R730 2x Xeon E5-2680 v4 128GB", 1),  # sockets, not a lot
        ("Dell 1U Servers", 1),
        ("Supermicro 2U 4 nodes X10DRT", 1),  # one multi-node chassis
    ],
)
def test_lot_size(title, n):
    assert lot_size(title) == n


def test_a_lot_is_priced_per_unit():
    li = parse_item((FIX / "real-item-820338661588.html").read_text())
    assert (li.lot_size, li.price_usd, li.lot_price_usd) == (24, 104.17, 2499.98)
    assert Listing.from_dict(li.to_dict()) == li


def test_expandable_specifics_read_once():
    li = parse_item((FIX / "real-item-178564520233.html").read_text())
    notes = li.specifics["Seller Notes"]
    assert notes.startswith("“This item has been refurbished") and notes.endswith("carefully!”")
    assert "Read more" not in notes and "Read Less" not in notes
