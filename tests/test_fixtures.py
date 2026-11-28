from pathlib import Path

import pytest
from click.testing import CliRunner

from lowball.__main__ import cli
from lowball.fixtures import SessionDataError, check, item_id, name, reduce_page
from lowball.pages import parse_page
from lowball.store import Store

FIX = Path(__file__).parent / "fixtures"
BM = "https://www.backmarket.com/en-us/p/dell-optiplex-3060-sff-core-i7-3-ghz-ssd-2-tb-ram-32gb/b097a693-7e4c-4d2c-aebd-b41ca416ef31"
REAL = {
    "real-item-158307927063.html": "https://www.ebay.com/itm/158307927063",
    "real-item-227601937744.html": "https://www.ebay.com/itm/227601937744",
    "real-item-940122790136.html": "https://www.ebay.com/itm/940122790136",
    "real-backmarket-b097a693.html": f"{BM}?l=10",
    "real-item-960223524570.html": "https://www.ebay.com/itm/960223524570",
    "real-item-820338661588.html": "https://www.ebay.com/itm/820338661588",
    "real-item-137568790210.html": "https://www.ebay.com/itm/137568790210",
    "real-item-398359570128.html": "https://www.ebay.com/itm/398359570128",
    "real-item-178564520233.html": "https://www.ebay.com/itm/178564520233",
    "real-item-235402997448.html": "https://www.ebay.com/itm/235402997448",
    "real-item-128098708931.html": "https://www.ebay.com/itm/128098708931",
    "real-item-128137167964.html": "https://www.ebay.com/itm/128137167964",
    "real-tss-dell-poweredge-r6525-1u-server.html": "https://www.theserverstore.com/dell-poweredge-r6525-1u-server",
    "real-ne-9SIADFMKW69329.html": "https://www.newegg.com/p/1VK-0003-1SAR0?Item=9SIADFMKW69329",
    "real-ne-9SIAKWUK7F3981.html": "https://www.newegg.com/p/1VK-0001-6H204?Item=9SIAKWUK7F3981",
    "real-backmarket-632c9e67.html": "https://www.backmarket.com/en-us/p/lenovo-thinkcentre-m725s-ryzen-5-pro-36-ghz-ssd-256-gb-ram-8gb/632c9e67-1825-494b-a546-9967e5b7ef9d?l=12",
}


@pytest.mark.parametrize("fixture, url", REAL.items())
def test_reducing_keeps_everything_the_parser_reads(fixture, url):
    # Every real fixture came out of `reduce_page` from the raw capture; reducing again changes nothing parsed.
    html = (FIX / fixture).read_text()
    assert parse_page(reduce_page(html, url), url) == parse_page(html, url)
    assert name(item_id(url)) == fixture.removesuffix(".html")


@pytest.mark.parametrize(
    "text",
    [
        "Free 2-4 day delivery Get it between Mon, Nov 30 and Wed, Dec 2 to 12345",
        "Pickup: Free local pickup over 60 mi from 12345",
        "Deliver to Springfield",
        "Update ZIP code",
    ],
)
def test_session_data_is_refused(text):
    with pytest.raises(SessionDataError):
        check(f"<p>{text}</p>")


def test_a_delivery_estimate_keeps_only_its_price():
    page = """<html><head><link rel="canonical" href="https://www.ebay.com/itm/111111111111"/></head><body>
      <h1 class="x-item-title__mainTitle"><span class="ux-textspans">Dell R730</span></h1>
      <div class="ux-labels-values ux-labels-values--shipping"><div class="ux-labels-values__labels">Shipping:</div>
      <div class="ux-labels-values__values"><span class="ux-textspans">Free 2-4 day delivery Get it between Mon,
      Nov 30 and Wed, Dec 2 to 12345</span><span class="ux-textspans">Located in: Austin, Texas</span></div></div>
      </body></html>"""
    url = "https://www.ebay.com/itm/111111111111"
    reduced = reduce_page(page, url)
    assert "12345" not in reduced and "Get it" not in reduced and "Austin" in reduced
    assert parse_page(reduced, url).shipping_usd == 0.0


def test_names():
    assert name("158307927063") == "real-item-158307927063"
    assert name("bm-b097a693-7e4c-4d2c-aebd-b41ca416ef31") == "real-backmarket-b097a693"
    assert item_id(f"{BM}?l=12") == "bm-b097a693-7e4c-4d2c-aebd-b41ca416ef31"
    assert item_id("https://www.ebay.com/itm/Dell-R730/158307927063?hash=x") == "158307927063"


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "lowball.db"
    page = (FIX / "real-backmarket-b097a693.html").read_text()
    Store(path).add("item", parse_page(page, f"{BM}?l=10").to_dict(), {}, html=page)
    return path


def test_cli_writes_a_back_market_fixture_by_url_or_id(db, tmp_path):
    out = tmp_path / "fixtures"
    for item in (f"{BM}?l=10", "bm-b097a693-7e4c-4d2c-aebd-b41ca416ef31"):
        r = CliRunner().invoke(cli, ["fixture", item, "--db", str(db), "--out", str(out)])
        assert r.exit_code == 0, r.output
    written = (out / "real-backmarket-b097a693.html").read_text()
    assert parse_page(written, f"{BM}?l=10") == parse_page(
        (FIX / "real-backmarket-b097a693.html").read_text(), f"{BM}?l=10"
    )
    raw = CliRunner().invoke(cli, ["fixture", BM, "--raw", "--db", str(db), "--out", str(out)])
    assert raw.exit_code == 0 and (out / "item-bm-b097a693-7e4c-4d2c-aebd-b41ca416ef31.html").exists()


def test_cli_refuses_unknown_items_and_session_data(tmp_path):
    db = tmp_path / "lowball.db"
    store = Store(db)
    page = (FIX / "real-backmarket-b097a693.html").read_text().replace("</h1>", " Deliver to 12345</h1>", 1)
    store.add("item", {"item_id": "bm-b097a693-7e4c-4d2c-aebd-b41ca416ef31", "url": BM}, {}, html=page)
    out = tmp_path / "out"
    missing = CliRunner().invoke(cli, ["fixture", "999", "--db", str(db), "--out", str(out)])
    assert missing.exit_code != 0 and "no full capture" in missing.output
    leaky = CliRunner().invoke(cli, ["fixture", BM, "--db", str(db), "--out", str(out)])
    assert leaky.exit_code != 0 and "session data survived" in leaky.output and not out.exists()


def test_cli_finds_a_newegg_offer_by_its_product_url(tmp_path):
    # The extension keys a capture by the offer; a product URL without ?Item= still finds it.
    db = tmp_path / "lowball.db"
    url = "https://www.newegg.com/p/1VK-0003-1SAR0"
    page = (FIX / "real-ne-9SIADFMKW69329.html").read_text()
    Store(db).add("item", parse_page(page, url).to_dict(), {}, html=page)
    out = tmp_path / "out"
    r = CliRunner().invoke(cli, ["fixture", url, "--db", str(db), "--out", str(out)])
    assert r.exit_code == 0, r.output
    assert (out / "real-ne-9SIADFMKW69329.html").exists()
