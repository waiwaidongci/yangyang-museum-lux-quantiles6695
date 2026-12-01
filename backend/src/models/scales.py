from uuid import uuid4

from psycopg.types.json import Jsonb


SCALE_SUMMARY = "id, name, meter, anchor, active, created_at, superseded_at"
TRANSFER_SUMMARY = "id, status, warning_lux, request_key, created_at"


def active_scales(conn):
    return conn.execute(
        "SELECT * FROM meter_scales WHERE active ORDER BY created_at, id"
    ).fetchall()


def insert_scale(conn, name, meter, anchor, data, actor_id, request_key):
    return conn.execute(
        f"""INSERT INTO meter_scales(id,name,meter,anchor,payload,created_by,request_key)
        VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING {SCALE_SUMMARY}""",
        (uuid4(), name, meter, anchor, Jsonb(data), actor_id, request_key),
    ).fetchone()


def supersede_pairing(conn, meter, anchor):
    return conn.execute(
        """UPDATE meter_scales SET active=false, superseded_at=now()
        WHERE active AND least(meter, anchor)=least(%s,%s) AND greatest(meter, anchor)=greatest(%s,%s)
        RETURNING id""",
        (meter, anchor, meter, anchor),
    ).fetchall()


def transfer_by_key(conn, actor, key):
    return conn.execute(
        f"SELECT * FROM meter_transfers WHERE created_by=%s AND request_key=%s", (actor, key),
    ).fetchone()


def insert_transfer(conn, actor_id, key, request, status, decisions, warning):
    return conn.execute(
        """INSERT INTO meter_transfers(id,created_by,request_key,request,status,decisions,warning_lux)
        VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (uuid4(), actor_id, key, Jsonb(request), status, Jsonb(decisions), warning),
    ).fetchone()


def retrieve_transfer(conn, transfer_id):
    return conn.execute("SELECT * FROM meter_transfers WHERE id=%s", (transfer_id,)).fetchone()


def latest_transfers(conn, limit, offset):
    return conn.execute(
        f"SELECT {TRANSFER_SUMMARY} FROM meter_transfers ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()
