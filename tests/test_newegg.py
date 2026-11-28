from pathlib import Path

from lowball.listing import Listing
from lowball.newegg import item_id, parse_newegg
from lowball.pages import parse_page

FIX = Path(__file__).parent / "fixtures"
M75S = "https://www.newegg.com/p/1VK-0003-1SAR0"
OPTIPLEX = "https://www.newegg.com/dell-optiplex-7010-business-desktops-workstations/p/1VK-0001-6H204"


def test_a_listing_is_the_offer():
    li = parse_newegg((FIX / "real-ne-9SIADFMKW69329.html").read_text(), M75S)
    assert li.item_id == "ne-9SIADFMKW69329"  # the seller's offer, not the product 1VK-0003-1SAR0
    assert item_id(f"{M75S}?Item=9SIADFMKW69329") == "ne-9SIADFMKW69329"
    assert item_id(M75S) == "ne-1VK-0003-1SAR0"
    assert Listing.from_dict(li.to_dict()) == li


def test_the_offer_and_its_seller():
    li = parse_newegg((FIX / "real-ne-9SIADFMKW69329.html").read_text(), M75S)
    assert li.title.startswith("Lenovo ThinkCentre M75s Gen 2 Small Form Desktop -AMD Ryzen 7 PRO 5750G")
    # $0.01 is Newegg's free shipping; the condition is the marketplace title's prefix.
    assert (li.price_usd, li.shipping_usd, li.condition) == (1098.0, 0.0, "Used - Very Good")
    assert (li.seller, li.seller_feedback, li.seller_positive_pct) == ("Discount Computer Depot", 686, None)
    assert li.specifics["Seller rating"] == "4.3/5 (686 reviews)"
    assert (li.specifics["CPU Name"], li.specifics["Memory Capacity"]) == ("AMD Ryzen 7 PRO 5750G", "32GB DDR4")


def test_a_sponsored_listings_price_is_not_the_offers():
    # The OptiPlex page showed another machine's $889 above its own $1,061.99.
    li = parse_page((FIX / "real-ne-9SIAKWUK7F3981.html").read_text(), OPTIPLEX)
    assert (li.item_id, li.price_usd, li.condition) == ("ne-9SIAKWUK7F3981", 1061.99, "Used - Like New")
    assert (li.specifics["Form Factor"], li.specifics["Power Supply"], li.specifics["LAN Speed"]) == (
        "Small Form Factor",
        "300W",
        "10/100/1000Mbps",
    )
