import httpx
import pytest

from lowball.calibrate import Day, Prometheus, host_of, parse, relative, summarize, summarize_queue


def _dump(running_sum, count, fetch_sum=10.0):
    return "\n".join(
        [
            "# HELP buildbarn_builder_build_executor_duration_seconds ...",
            f'buildbarn_builder_build_executor_duration_seconds_sum{{grpc_code="",result="Success",stage="Running"}} {running_sum}',
            f'buildbarn_builder_build_executor_duration_seconds_count{{grpc_code="",result="Success",stage="Running"}} {count}',
            f'buildbarn_builder_build_executor_duration_seconds_sum{{grpc_code="",result="Success",stage="FetchingInputs"}} {fetch_sum}',
            f'buildbarn_builder_build_executor_duration_seconds_count{{grpc_code="",result="Success",stage="FetchingInputs"}} {count}',
            # Failures are excluded: a timed-out test says nothing about speed.
            'buildbarn_builder_build_executor_duration_seconds_sum{grpc_code="",result="NonZeroExitCode",stage="Running"} 9999',
            'buildbarn_builder_build_executor_duration_seconds_count{grpc_code="",result="NonZeroExitCode",stage="Running"} 1',
        ]
    )


def test_parse_success_only():
    w = parse("n1", _dump(350.0, 100))
    assert (w.actions, w.running_s, w.fetching_s, w.uploading_s) == (100, 3.5, 0.1, 0.0)
    assert parse("n1", "# nothing here") is None


def test_host_from_header_or_name():
    assert host_of("tmp", "# node node-1 4.2 3.3\nfoo") == "node-1"
    assert host_of("bignode", "foo") == "bignode"


@pytest.fixture
def two_class_fleet(fleet):
    fleet.anchor.update(hosts=["a1", "a2", "a3"], slots=8)
    fleet.nodes.append({"name": "big", "hosts": ["b1"], "slots": 16})
    return fleet


def test_summarize_fne_and_outliers(two_class_fleet):
    workers = [
        parse("a1", _dump(340.0, 100)),
        parse("a2", _dump(350.0, 100)),
        parse("a3", _dump(500.0, 100)),  # throttling sibling
        parse("b1", _dump(175.0, 100)),
        parse("stranger", _dump(1.0, 100)),  # not in the fleet: ignored
    ]
    by = {c.node: c for c in summarize(workers, two_class_fleet)}
    assert [w.host for w in by["fleet"].outliers] == ["a3"]
    # The anchor's speed comes from its healthy workers only.
    assert by["fleet"].running_s == pytest.approx(3.45)
    assert by["fleet"].fne_as_configured == pytest.approx(1.0)
    # Twice the slots, each ~2x faster.
    assert by["big"].fne_as_configured == pytest.approx(2 * 3.45 / 1.75)


DAY = 86400


def test_relative_uses_same_day_ratios(two_class_fleet):
    # Day 2's workload is 3x heavier for everyone: same-day ratios cancel it.
    daily = {
        "a1": {0: Day(3000.0, 1000, 0.0), DAY: Day(9000.0, 1000, 0.0)},
        "a2": {0: Day(3200.0, 1000, 0.0), DAY: Day(9600.0, 1000, 0.0)},
        "a3": {0: Day(4500.0, 1000, 8 * DAY / 2), DAY: Day(13500.0, 1000, 8 * DAY / 2)},  # sick sibling
        "b1": {0: Day(1600.0, 1000, 0.0), DAY: Day(4800.0, 1000, 0.0)},
        "b2-not-in-fleet": {0: Day(1.0, 1000, 0.0)},
    }
    by = {c.node: c for c in relative(daily, two_class_fleet)}
    fleet_cls, big = by["fleet"], by["big"]
    assert [h.host for h in fleet_cls.outliers] == ["a3"]
    a3 = next(h for h in fleet_cls.hosts if h.host == "a3")
    assert a3.utilisation == pytest.approx(0.5) and a3.days == 2
    # Median anchor host each day is a2 (3.2s, then 9.6s): b1 is 0.5x the time.
    assert big.ratio == pytest.approx(0.5)
    assert big.fne_as_configured == pytest.approx((16 / 8) / 0.5)


def test_relative_skips_thin_days(two_class_fleet):
    daily = {
        "a1": {0: Day(3000.0, 1000, 0.0), DAY: Day(30.0, 10, 0.0)},
        "a2": {0: Day(3000.0, 1000, 0.0), DAY: Day(30.0, 10, 0.0)},
        "b1": {0: Day(1500.0, 1000, 0.0), DAY: Day(1.0, 10, 0.0)},
    }
    big = next(c for c in relative(daily, two_class_fleet) if c.node == "big")
    assert big.hosts[0].days == 1 and big.ratio == pytest.approx(0.5)


def test_summarize_queue():
    count = {"standard": {0: 1000, 3600: 5}, "isolated": {0: 100}}
    wait = {"standard": {0: 1000.0, 3600: 999.0}, "isolated": {0: 9000.0}}
    execute = {"standard": {0: 1000.0}, "isolated": {0: 1000.0}}
    by = {q.cls: q for q in summarize_queue(count, wait, execute)}
    # The 5-action hour is below the busy-hour floor and is ignored.
    assert (by["standard"].actions, by["standard"].queued_share, by["standard"].mean_wait_s) == (1000, 0.5, 1.0)
    assert by["isolated"].queued_share == pytest.approx(0.9) and by["isolated"].mean_wait_s == 90.0


def test_prometheus_range_parses_matrix():
    def handler(request):
        assert request.url.path == "/api/v1/query_range"
        assert request.url.params["step"] == "1d"
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {"result": [{"metric": {"node": "a1"}, "values": [[86400, "3.5"], [172800, "4"]]}]},
            },
        )

    prom = Prometheus("http://prom/", httpx.Client(transport=httpx.MockTransport(handler)))
    assert prom.range("up", 2) == {"a1": {86400: 3.5, 172800: 4.0}}


def test_prometheus_error_is_raised():
    prom = Prometheus(
        "http://prom",
        httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(422, json={"status": "error", "error": "bad"}))
        ),
    )
    with pytest.raises(RuntimeError, match="bad"):
        prom.range("up", 1)
