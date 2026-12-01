"""Service-level onboarding tests against an in-memory stand-in for storage.

These exercise the orchestration that the pure domain tests cannot: the
approved graph assembled from handed-off runs, retry idempotency, superseding a
prior pairing, ordering across a batch, and the persisted read-back.
"""
import types

import pytest

# The API's error types import psycopg_pool; only available in the container.
if "psycopg_pool" not in __import__("sys").modules:
    stub = types.ModuleType("psycopg_pool")
    stub.PoolTimeout = type("PoolTimeout", (Exception,), {})

    class _StubPool:
        def __init__(self, *_args, **_kwargs):
            pass

        def open(self, **_kwargs):
            pass

        def close(self):
            pass

    stub.ConnectionPool = _StubPool
    __import__("sys").modules["psycopg_pool"] = stub

from src.domain import algorithm, transfer  # noqa: E402
from src.domain.contract import Parameters  # noqa: E402
from src.domain.fixture import sample_rows  # noqa: E402
from src.errors import Problem  # noqa: E402
from src.schemas.scales import TransferInput  # noqa: E402
from src.services import metering  # noqa: E402


class FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class FakeConn:
    """Minimal in-memory database that answers the queries metering issues."""

    def __init__(self, handoffs):
        self.handoffs = handoffs  # list of report dicts
        self.scale_rows = []
        self.transfer_rows = []
        self.audit = []

    def execute(self, sql, args=()):
        text = " ".join(sql.split())
        if text.startswith("SELECT pg_advisory_xact_lock"):
            return FakeCursor([{"locked": True}])
        if "JOIN reviews" in text:
            return FakeCursor([{"id": item["id"], "report": item["report"]} for item in self.handoffs])
        if "FROM meter_scales WHERE active" in text and "least" not in text:
            return FakeCursor([row for row in self.scale_rows if row["active"]])
        if "FROM meter_transfers WHERE created_by" in text:
            actor, key = args
            return FakeCursor([row for row in self.transfer_rows
                               if row["created_by"] == actor and row["request_key"] == key])
        if "FROM meter_transfers WHERE id" in text:
            return FakeCursor([row for row in self.transfer_rows if row["id"] == args[0]])
        if "FROM meter_transfers ORDER BY" in text:
            limit, offset = args
            ordered = sorted(self.transfer_rows, key=lambda row: row["created_at"], reverse=True)
            return FakeCursor(ordered[offset:offset + limit])
        if text.startswith("INSERT INTO meter_scales"):
            row = {"id": args[0], "name": args[1], "meter": args[2], "anchor": args[3],
                   "payload": args[4].obj if hasattr(args[4], "obj") else args[4], "active": True,
                   "created_at": f"t{len(self.scale_rows)}", "superseded_at": None}
            self.scale_rows.append(row)
            return FakeCursor([row])
        if text.startswith("INSERT INTO meter_transfers"):
            row = {"id": args[0], "created_by": args[1], "request_key": args[2],
                   "request": args[3].obj if hasattr(args[3], "obj") else args[3],
                   "status": args[4], "decisions": args[5].obj if hasattr(args[5], "obj") else args[5],
                   "warning_lux": args[6], "created_at": f"t{len(self.transfer_rows)}"}
            self.transfer_rows.append(row)
            return FakeCursor([row])
        if text.startswith("UPDATE meter_scales SET active=false"):
            meter, anchor = args[0], args[1]
            changed = []
            for row in self.scale_rows:
                if row["active"] and frozenset((row["meter"], row["anchor"])) == frozenset((meter, anchor)):
                    row["active"] = False
                    row["superseded_at"] = "now"
                    changed.append(row)
            return FakeCursor(changed)
        raise AssertionError(f"Unexpected SQL: {text}")


class FakePool:
    def __init__(self, conn):
        self.conn = conn

    def connection(self):
        outer = self

        class _Ctx:
            def __enter__(self):
                return outer.conn

            def __exit__(self, *exc):
                return False

        return _Ctx()


class JsonValue:
    def __init__(self, obj):
        self.obj = obj


def _json(_value):
    return JsonValue(_value)


@pytest.fixture
def handoffs():
    result = algorithm.evaluate(sample_rows(), Parameters())
    galleries = result["diagnostics"]["galleries"]
    return [{"id": f"run-{gallery}",
             "report": {"diagnostics": {"galleries": {gallery: fitted}}}}
            for gallery, fitted in galleries.items()]


@pytest.fixture
def conn(handoffs):
    return FakeConn(handoffs)


@pytest.fixture(autouse=True)
def wire(monkeypatch, conn):
    import src.services.metering as module
    monkeypatch.setattr(module, "pool", FakePool(conn))
    # jsonb adapters are unavailable without psycopg's type registry here.
    monkeypatch.setattr(module, "audit", types.SimpleNamespace(record=lambda *a, **k: None))
    from src.models import scales as scale_model
    monkeypatch.setattr(scale_model, "Jsonb", _json)
    return conn


def _request(name="tour-1", meter=None, anchor="weaving", lo=18, hi=300, warning=100.0, supersede=False):
    meter = meter or name
    points = [{"meter_lux": lo + (hi - lo) * i / 39, "anchor_lux": lo + (hi - lo) * i / 39}
              for i in range(40)]
    return TransferInput.model_validate({
        "warning_lux": warning, "supersede": supersede,
        "scales": [{"name": name, "meter": meter, "anchor": anchor, "points": points}],
    })


def test_submit_onboards_and_persists_scale(conn):
    data = _request()
    detail = metering.submit(data, "analyst-1", "key-1")
    assert detail["status"] == "accepted"
    assert detail["decisions"][0]["accepted"]
    assert len(conn.scale_rows) == 1
    assert conn.scale_rows[0]["meter"] == "tour-1"
    assert conn.transfer_rows[0]["status"] == "accepted"


def test_retry_returns_same_transfer_without_duplicating(conn):
    data = _request()
    first = metering.submit(data, "analyst-1", "key-1")
    second = metering.submit(data, "analyst-1", "key-1")
    assert first["id"] == second["id"]
    assert len(conn.transfer_rows) == 1
    assert len(conn.scale_rows) == 1


def test_reused_key_with_different_body_conflicts(conn):
    metering.submit(_request(), "analyst-1", "key-1")
    with pytest.raises(Problem) as caught:
        metering.submit(_request(hi=280), "analyst-1", "key-1")
    assert caught.value.status == 409


def test_second_batch_sees_first_accepted_scale(conn):
    # tour-2 can only reach the venue through tour-1, onboarded in batch one.
    metering.submit(_request(name="tour-1", anchor="weaving"), "analyst-1", "a")
    # Without tour-1 as anchor this would be unreachable.
    second = TransferInput.model_validate({
        "warning_lux": 100.0,
        "scales": [{"name": "tour-2", "meter": "tour-2", "anchor": "tour-1",
                    "points": [{"meter_lux": 18 + i, "anchor_lux": 18 + i} for i in range(40)]}],
    })
    detail = metering.submit(second, "analyst-1", "b")
    assert detail["status"] == "accepted"
    assert {row["name"] for row in conn.scale_rows} == {"tour-1", "tour-2"}


def test_duplicate_pairing_requires_supersede(conn):
    from src.models import scales as scale_model
    prior = transfer.fit_scale("tour-1", "tour-1", "weaving",
                               [18 + i for i in range(40)], [18 + i for i in range(40)], 0.005)
    scale_model.insert_scale(conn, prior.name, prior.a, prior.b, transfer.payload(prior), None, None)
    with pytest.raises(Problem) as caught:
        metering.submit(_request(), "analyst-1", "no-supersede")
    assert caught.value.code == "pairing_already_onboarded"
    detail = metering.submit(_request(supersede=True), "analyst-1", "yes-supersede")
    assert detail["status"] == "accepted"
    active = [row for row in conn.scale_rows if row["active"]]
    assert len(active) == 1


def test_duplicate_pairing_within_one_request_rejected(conn):
    data = TransferInput.model_validate({
        "warning_lux": 100.0,
        "scales": [
            {"name": "a", "meter": "tour-1", "anchor": "weaving",
             "points": [{"meter_lux": i, "anchor_lux": i} for i in range(10)]},
            {"name": "b", "meter": "weaving", "anchor": "tour-1",
             "points": [{"meter_lux": i, "anchor_lux": i} for i in range(10)]},
        ],
    })
    with pytest.raises(Problem) as caught:
        metering.submit(data, "analyst-1", "dup")
    assert caught.value.code == "pairing_conflict"


def test_duplicate_name_within_one_request_rejected(conn):
    data = TransferInput.model_validate({
        "warning_lux": 100.0,
        "scales": [
            {"name": "same", "meter": "tour-1", "anchor": "weaving",
             "points": [{"meter_lux": i, "anchor_lux": i} for i in range(10)]},
            {"name": "same", "meter": "tour-2", "anchor": "tools",
             "points": [{"meter_lux": i, "anchor_lux": i} for i in range(10)]},
        ],
    })
    with pytest.raises(Problem) as caught:
        metering.submit(data, "analyst-1", "dup-name")
    assert caught.value.code == "pairing_conflict"


def test_name_cannot_be_reused_for_another_pairing(conn):
    metering.submit(_request(name="tour-1", anchor="weaving"), "analyst-1", "one")
    reused = TransferInput.model_validate({
        "warning_lux": 100.0,
        "scales": [{"name": "tour-1", "meter": "tour-1", "anchor": "tools",
                    "points": [{"meter_lux": 18 + i, "anchor_lux": 18 + i} for i in range(40)]}],
    })
    with pytest.raises(Problem) as caught:
        metering.submit(reused, "analyst-1", "two")
    assert caught.value.code == "scale_name_conflict"


def test_deferred_transfer_reports_blocking_routes(conn):
    from src.models import scales as scale_model
    from tests.test_transfer import linear_scale

    # The borrowed meter is paired with weaving, but an earlier onboarded scale
    # pairs it with tools. The two routes put the same reading on either side
    # of the 100 lux warning line, so onboarding must defer.
    weaving = linear_scale("weaving-scale", "weaving", "reference", hi=100.0)
    tools = linear_scale("tools-scale", "tools", "reference", hi=400.0)
    for scale in (weaving, tools):
        scale_model.insert_scale(conn, scale.name, scale.a, scale.b, transfer.payload(scale), None, None)
    prior = transfer.fit_scale(
        "tour-1-spare", "tour-1", "tools",
        [i for i in range(101)], [300 + i for i in range(101)], 0.005,
    )
    scale_model.insert_scale(conn, prior.name, prior.a, prior.b, transfer.payload(prior), None, None)

    points = [{"meter_lux": float(i), "anchor_lux": float(i)} for i in range(101)]
    data = TransferInput.model_validate({
        "warning_lux": 100.0, "supersede": True,
        "scales": [{"name": "tour-1", "meter": "tour-1", "anchor": "weaving", "points": points}],
    })
    detail = metering.submit(data, "analyst-1", "defer")
    view = detail["decisions"][0]
    assert view["status"] == "deferred"
    assert not view["accepted"]
    assert view["blocking"] is not None
    routes = view["blocking"]["routes"]
    assert len(routes) == 2
    assert {route["meters"][1] for route in routes} == {"weaving", "tools"}
    # The deferred borrowed scale was not persisted.
    assert "tour-1" not in {row["name"] for row in conn.scale_rows}


def test_list_and_detail(conn):
    detail = metering.submit(_request(), "analyst-1", "k")
    listing = metering.list_transfers(10, 0)
    assert listing and listing[0]["id"] == detail["id"]
    fetched = metering.detail(detail["id"])
    assert fetched["decisions"][0]["name"] == "tour-1"


def test_detail_missing(conn):
    import uuid
    with pytest.raises(Problem) as caught:
        metering.detail(uuid.uuid4())
    assert caught.value.status == 404
