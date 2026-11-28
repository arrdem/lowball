from pathlib import Path

from lowball.backmarket import item_id, parse_backmarket, product_url
from lowball.catalog import Catalog
from lowball.listing import Listing
from lowball.pages import parse_page

FIX = Path(__file__).parent / "fixtures"
URL = "https://www.backmarket.com/en-us/p/dell-optiplex-3060-sff-core-i7-3-ghz-ssd-2-tb-ram-32gb/b097a693-7e4c-4d2c-aebd-b41ca416ef31"
PAGE = (FIX / "real-backmarket-b097a693.html").read_text()


def test_a_listing_is_a_product():
    assert item_id(f"{URL}?l=10&utm_source=x") == item_id(URL) == "bm-b097a693-7e4c-4d2c-aebd-b41ca416ef31"
    assert product_url(f"{URL}?utm_source=x&l=11") == URL
    assert product_url(URL, "12") == f"{URL}?l=12"
    assert item_id("https://www.backmarket.com/en-us/l/desktops/123") is None


def test_grades_are_variations():
    li = parse_backmarket(PAGE)
    assert [(v.id, v.label, v.price_usd, v.url) for v in li.variations] == [
        ("12", "Fair", 718.60, f"{URL}?l=12"),
        ("11", "Good", 718.60, f"{URL}?l=11"),
        ("10", "Excellent", 740.26, f"{URL}?l=10"),
    ]
    # Saved without `?l=`: the grade on screen is the one priced as the page's offer.
    assert (li.selected_variation, li.price_usd) == ("10", 740.26)
    picked = parse_backmarket(PAGE, f"{URL}?l=12")
    assert (picked.selected_variation, picked.price_usd) == ("12", 718.60)
    assert Listing.from_dict(li.to_dict()) == li


def test_the_cpu_model_is_in_the_specs_not_the_title():
    li = parse_backmarket(PAGE, f"{URL}?l=10")
    assert li.title == "Dell OptiPlex 3060 SFF Core i7 3 GHz - SSD 2 TB RAM 32GB"
    assert (li.specifics["Processor"], li.specifics["Memory (GB)"], li.specifics["Model"]) == (
        "Core i7-8700",
        "32 GB",
        "OptiPlex 3060 SFF",
    )
    assert li.description.startswith("Seller comments:") and "Intel i7-8700 3.2GHz" in li.description
    assert (li.seller, li.condition, li.shipping_usd) == ("Back Market", "Refurbished Condition", 0.0)
    # A title-only "Core i7" is sharpened by the one model the page names.
    assert Catalog.load().sharpen("Core i7", li.prompt_text()) == "Intel Core i7-8700"


def test_pages_dispatch_by_host():
    assert parse_page(PAGE, f"{URL}?l=10").item_id == "bm-b097a693-7e4c-4d2c-aebd-b41ca416ef31"
    assert parse_page((FIX / "synthetic-item.html").read_text(), "https://www.ebay.com/itm/123456789012").item_id == (
        "123456789012"
    )


M725S = "https://www.backmarket.com/en-us/p/lenovo-thinkcentre-m725s-ryzen-5-pro-36-ghz-ssd-256-gb-ram-8gb/632c9e67-1825-494b-a546-9967e5b7ef9d"


def test_sold_out_grades_are_named_and_unpriced():
    li = parse_backmarket((FIX / "real-backmarket-632c9e67.html").read_text(), f"{M725S}?l=12")
    assert [(v.label, v.price_usd, v.out_of_stock) for v in li.variations] == [
        ("Fair", 120.0, False),
        ("Good", None, True),
        ("Excellent", None, True),
    ]
    assert (li.selected_variation, li.price_usd, li.specifics["Processor"]) == ("12", 120.0, "Ryzen 5 PRO 2400G")
    # A title-only "Ryzen 5 PRO" is sharpened to the PRO part the specs spell out, not the plain 2400G.
    assert Catalog.load().sharpen("Ryzen 5 PRO", li.prompt_text()) == "AMD Ryzen 5 PRO 2400G"
