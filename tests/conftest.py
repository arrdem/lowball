import math

import pytest

from lowball.buildsheet import Fleet
from lowball.catalog import Catalog
from lowball.names import normalize


def _cpu(name, cores, gcc, sd=0.05, power=None, year=2016):
    return name, {
        "name": name,
        "cores": cores,
        "threads": cores * 2,
        "year": year,
        "gcc": {"mu": math.log(gcc), "sd": sd, "n": 10, "basis": "cint2017"},
        "power": power,
    }


@pytest.fixture
def catalog():
    cpus = dict(
        (normalize(k), v)
        for k, v in [
            _cpu("Intel Xeon E5-2680 v3", 12, 40.0, power=[[2, 60.0, 260.0]]),
            _cpu("Intel Xeon E5-2690 v3", 12, 44.0),
            _cpu("Intel Xeon E5-2680 v4", 14, 46.0),
            _cpu("AMD EPYC 7551P", 32, 100.0),
            _cpu("AMD Ryzen 7 5800X", 8, 50.0, sd=0.1, year=2021),
        ]
    )
    bundle = {
        "cpus": cpus,
        "bridge_2006_to_2017": {"mu": -2.0, "sd": 0.04, "n": 10},
        "power_model": {
            "2016": {
                "idle_per_chip": {"mu": math.log(30), "sd": 0.2, "n": 9},
                "delta_per_core": {"mu": math.log(8), "sd": 0.2, "n": 9},
            }
        },
    }
    extras = {
        "proxy": [
            {
                "name": "AMD Ryzen 7 5700G",
                "of": "AMD Ryzen 7 5800X",
                "cores": 8,
                "threads": 16,
                "scale": 0.9,
                "sd": 0.05,
                "tdp_w": 65,
            },
        ]
    }
    return Catalog.from_data(bundle, extras, "test")


@pytest.fixture
def fleet():
    return Fleet.from_data(
        {
            "anchor": "fleet",
            "economics": {"usd_per_kwh": 0.10, "duty_cycle": 0.5, "horizon_years": 3},
            "slotting": {
                "threads_per_slot": 2,
                "gib_per_slot": 4.0,
                "os_reserve_gib": 2.0,
                "socket_efficiency": 0.9,
                "socket_efficiency_sd": 0.0,
                "smt_yield": 0.16,
            },
            "power": {
                "idle_bias": 1.0,
                "idle_bias_sd": 0.0,
                "load_bias": 1.0,
                "load_bias_sd": 0.0,
                "watts_per_dimm": 0.0,
                "watts_per_hdd": 6.0,
                "watts_per_ssd": 2.0,
                "tdp_load_factor": 1.0,
                "desktop_platform_w": 20.0,
            },
            "topup": {
                "ssd_usd": 40.0,
                "nic_usd": 30.0,
                "ram_usd_per_gb": {"ddr4": 1.0, "ddr4-rdimm": 0.5, "ddr5": 17.0, "unknown": 1.0},
            },
            "node": [
                {
                    "name": "fleet",
                    "cpu": "AMD Ryzen 7 5700G",
                    "sockets": 1,
                    "ram_gib": 32,
                    "slots": 8,
                    "nic_gbps": 2.5,
                    "watts_idle": 30,
                    "watts_load": 100,
                }
            ],
            "benchmark": [
                {
                    "name": "epyc",
                    "label": "an EPYC box",
                    "cpu": "AMD EPYC 7551P",
                    "ram_gb": 256,
                    "ram_type": "ddr4",
                    "price_usd": 500.0,
                },
            ],
        },
        "test",
    )
