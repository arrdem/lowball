from pathlib import Path

from lowball.catalog import Catalog
from lowball.listing import Listing
from lowball.pages import parse_page
from lowball.tss import item_id, parse_tss

FIX = Path(__file__).parent / "fixtures"
URL = "https://www.theserverstore.com/dell-poweredge-r6525-1u-server"
PAGE = (FIX / "real-tss-dell-poweredge-r6525-1u-server.html").read_text()


def test_a_listing_is_the_product():
    assert item_id(URL) == item_id(f"{URL}?utm_source=x") == "tss-dell-poweredge-r6525-1u-server"
    assert item_id("https://www.theserverstore.com/servers/dell.html") is None


def test_each_processor_option_is_a_configuration_at_base_plus_its_price():
    li = parse_tss(PAGE, URL)
    assert li.title == "Dell PowerEdge R6525 10 Bay (4x NVMe) SFF 1U AMD EPYC Server"
    assert [(v.options["Processor"], v.price_usd) for v in li.variations] == [
        ("2x AMD EPYC 7V12 2.4GHz 64 Core Processors", 8099.0),  # $6,799 base + $1,300
        ("2x AMD EPYC 74F3 3.2GHz 24 Core Processors", 8199.0),
        ("2x AMD EPYC 7543 2.8GHz 32 Core Processors", 8199.0),
    ]
    # "No Processor Installed" is the default: no configuration chosen, so no headline price.
    assert (li.selected_variation, li.price_usd) == (None, None)
    assert li.specifics["Memory"] == "No Memory Installed (Memory Selection Required)"
    assert (li.condition, li.seller, li.specifics["MPN"]) == (
        "Refurbished Condition",
        "The Server Store",
        "R6525-10SFF",
    )
    assert Listing.from_dict(li.to_dict()) == li
    assert parse_page(PAGE, URL).item_id == "tss-dell-poweredge-r6525-1u-server"


def test_lettered_epycs_resolve():
    cat = Catalog.load()
    for text, part in [
        ("2x AMD EPYC 7V12 2.4GHz 64 Core Processors", "AMD EPYC 7V12"),
        ("2x AMD EPYC 74F3 3.2GHz 24 Core Processors", "AMD EPYC 74F3"),
        ("AMD EPYC 7F52", "AMD EPYC 7F52"),
        ("EPYC 7H12", "AMD EPYC 7H12"),
    ]:
        r = cat.resolve(text)
        assert r.ok and r.candidates[0][0].name == part, text


def test_zen5_desktop_and_mobile_parts_resolve():
    cat = Catalog.load()
    for text, part in [
        ("AMD Ryzen 5 9600X", "AMD Ryzen 5 9600X"),
        ("Ryzen 9 9950X3D", "AMD Ryzen 9 9950X3D"),
        ("AMD Ryzen AI Max+ 395 with Radeon 8060S", "AMD Ryzen AI Max+ 395"),
        ("Ryzen AI 9 HX 370", "AMD Ryzen AI 9 HX 370"),
        ("Threadripper 9970X", "AMD Ryzen Threadripper 9970X"),
        ("Threadripper PRO 9975WX", "AMD Ryzen Threadripper PRO 9975WX"),
    ]:
        r = cat.resolve(text)
        assert r.ok and r.candidates[0][0].name == part, text
