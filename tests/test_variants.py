import pytest

from lowball.buildsheet import BuildSheet, Drive
from lowball.catalog import Catalog
from lowball.variants import hedged, overlay


@pytest.fixture(scope="module")
def cat():
    return Catalog.load()


BASE = BuildSheet(cpu="i7-12700", ram_gb=32, ram_type="ddr4", drives=[Drive("nvme", 1000)], form_factor="sff")


def test_menu_values_replace_what_they_name(cat):
    s = overlay(BASE, {"CPU": "i7-12th Gen", "RAM": "8GB DDR4", "SSD": "128GB NVME"}, cat)
    # "i7-12th Gen" is a family the title's i7-12700 belongs to: keep the model.
    assert (s.cpu, s.ram_gb, s.ram_type, s.drives) == ("i7-12700", 8.0, "ddr4", [Drive("nvme", 128.0)])
    assert s.form_factor == "sff" and s.evidence["ram_gb"] == "RAM: 8GB DDR4"
    assert BASE.ram_gb == 32  # the base sheet is not modified


def test_another_tier_resolves_as_a_family(cat):
    s = overlay(BASE, {"CPU": "i5-12th Gen"}, cat)
    assert s.cpu == "i5-12th Gen"
    res = cat.resolve(s.cpu)
    assert res.how == "family"
    assert {c.name for c in res.family} >= {"Intel Core i5-12400", "Intel Core i5-12500"}
    # Scored as the slowest part that fits the words: a 35 W T.
    assert res.candidates[0][0].name == "Intel Core i5-12400T"


def test_a_hedged_title_does_not_name_the_menus_cpu(cat):
    # "UP i7-12700" is the best the listing offers; "i7-12th Gen" may be a 12700T.
    assert overlay(BASE, {"CPU": "i7-12th Gen"}, cat, hedged=True).cpu == "i7-12th Gen"
    assert hedged("Dell OptiPlex 3000 SFF Desktop PC UP i7-12700 CPU 32GB DDR4")
    assert hedged("OptiPlex 3060 SFF up to Core i7") and not hedged("OptiPlex 7000 i7-12700 32GB")


def test_unrelated_menus_and_no_disk(cat):
    s = overlay(BASE, {"Color": "Black", "Storage": "No SSD", "Memory": "16 GB"}, cat)
    assert s.drives == [] and s.ram_gb == 16.0 and s.cpu == "i7-12700"
