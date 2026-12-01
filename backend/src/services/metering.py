"""Onboard borrowed touring meters onto the venue scale.

The approved graph is rebuilt on every request from two sources:

* the per-gallery scales handed off by approved runs (``获批标尺``), and
* the borrowed scales onboarded by earlier requests.

Onboarding is serialised with a transaction-scoped advisory lock so that several
batches submitted at once do not all read the same stale graph: each later batch
is evaluated against everything committed before it. A request key makes a
retry return the original transfer instead of onboarding the scales again.
"""
import logging

from src.database import pool
from src.domain import transfer
from src.errors import Problem
from src.models import audit, runs, scales

logger = logging.getLogger(__name__)

ONBOARD_LOCK = 71929


def _handoff_graph(conn):
    """Scales handed off by approved runs, newest approval winning per gallery."""
    by_pair = {}
    for report in runs.approved_reports(conn):
        diagnostics = (report.get("report") or {}).get("diagnostics") or {}
        galleries = diagnostics.get("galleries") or {}
        for gallery, fitted in galleries.items():
            try:
                scale = transfer.from_handoff(f"{report['id']}:{gallery}", gallery, fitted)
            except (KeyError, TypeError):
                logger.warning("Approved run %s has an unreadable scale for %s", report["id"], gallery)
                continue
            # Reports are ordered oldest first, so later approvals overwrite.
            by_pair[frozenset((scale.a, scale.b))] = scale
    return list(by_pair.values())


def _onboarded_graph(conn):
    """Borrowed scales onboarded by earlier transfers."""
    return [transfer.load(row["payload"]) for row in scales.active_scales(conn)]


def _candidates(data):
    return [
        transfer.scale_from_points(
            scale.name, scale.meter, scale.anchor,
            [point.model_dump() for point in scale.points], data.tail_floor,
        )
        for scale in data.scales
    ]


def _request_payload(data):
    return {
        "warning_lux": data.warning_lux,
        "tail_floor": data.tail_floor,
        "supersede": data.supersede,
        "scales": [
            {
                "name": scale.name, "meter": scale.meter, "anchor": scale.anchor,
                "points": [point.model_dump() for point in scale.points],
            }
            for scale in data.scales
        ],
    }


def _status(views):
    for view in views:
        if not view["accepted"]:
            return view["status"]
    return transfer.ACCEPTED


def _detail(row):
    return {
        "id": row["id"], "status": row["status"], "warning_lux": row["warning_lux"],
        "request_key": row["request_key"], "created_at": row["created_at"],
        "decisions": row["decisions"],
    }


def submit(data, actor_id, key):
    if not data.pairs_are_distinct():
        raise Problem(422, "pairing_conflict", "Each meter pairing may appear only once per request.")
    request = _request_payload(data)
    with pool.connection() as conn:
        # Serialise onboarding so later batches see earlier committed scales.
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ONBOARD_LOCK,))
        if key is not None:
            existing = scales.transfer_by_key(conn, actor_id, key)
            if existing is not None:
                if existing["request"] != request:
                    raise Problem(409, "request_key_conflict", "Use a different idempotency key for this transfer.")
                return _detail(existing)
        base = transfer.base_graph(_handoff_graph(conn), _onboarded_graph(conn))
        by_name = {scale.name: frozenset((scale.a, scale.b)) for scale in base}
        for candidate in data.scales:
            pair = frozenset((candidate.meter, candidate.anchor))
            if candidate.name in by_name and by_name[candidate.name] != pair:
                raise Problem(409, "scale_name_conflict", f"Scale name {candidate.name!r} already names another pairing.")
        if not data.supersede:
            active = set(by_name.values())
            for candidate in data.scales:
                if frozenset((candidate.meter, candidate.anchor)) in active:
                    raise Problem(
                        409, "pairing_already_onboarded",
                        f"{candidate.meter}/{candidate.anchor} already has a scale; set supersede to replace it.",
                    )
        try:
            candidates = _candidates(data)
            accepted, views = transfer.plan(base, candidates, data.warning_lux, supersede=data.supersede)
        except ValueError as error:
            raise Problem(422, "invalid_pairing", str(error)) from None
        for candidate in accepted:
            if data.supersede:
                scales.supersede_pairing(conn, candidate.a, candidate.b)
            scales.insert_scale(
                conn, candidate.name, candidate.a, candidate.b,
                transfer.payload(candidate), actor_id, key,
            )
        row = scales.insert_transfer(conn, actor_id, key, request, _status(views), views, data.warning_lux)
        audit.record(conn, actor_id, "meter.transfer", row["id"], {
            "status": row["status"],
            "accepted": [candidate.name for candidate in accepted],
        })
    return _detail(row)


def detail(transfer_id):
    with pool.connection() as conn:
        row = scales.retrieve_transfer(conn, transfer_id)
    if row is None:
        raise Problem(404, "transfer_missing", "Meter transfer was not found.")
    return _detail(row)


def list_transfers(limit, offset):
    with pool.connection() as conn:
        rows = scales.latest_transfers(conn, limit, offset)
    return [
        {"id": row["id"], "status": row["status"], "warning_lux": row["warning_lux"],
         "request_key": row["request_key"], "created_at": row["created_at"]}
        for row in rows
    ]
