"""One operator-bound, synthetic Nexus Packs commissioning channel."""

import fcntl
import re
import sqlite3
import sys
from contextlib import closing, nullcontext
from pathlib import Path

from nexus_packs import __version__
from nexus_packs.gateway import Gateway
from nexus_packs.improve import handoff, policy, worker
from nexus_packs.registry import Registry
from nexus_packs.validation import decode, digest, encode, size

HOME = Path(__file__).resolve().parent / "state"
LEDGER = HOME / "delivery.sqlite3"
POLICY = HOME / "fixture" / "policy.json"
PROFILE = "synthetic"
LIMIT = 8192


def receipt(job, outcome, reason=None, **fields):
    result = {"format": 1, "job": job, "outcome": outcome, "published": False, **fields}
    if reason:
        result["reason"] = reason
    size(result, LIMIT - 1)
    return result


def initialize():
    # A fresh installation is the caller boundary. Never adopt an existing registry.
    HOME.mkdir(mode=0o700)
    store = Registry(HOME)
    store.initialize(empty=True)
    store.create_profile(PROFILE)
    store.configure(PROFILE, "suggest", 3)
    policy.example(POLICY.parent)
    doc = decode(POLICY.read_bytes())
    doc["rules"][0]["auto"] = False
    POLICY.write_text(encode(doc), encoding="utf-8")
    store.bind_worker(PROFILE, policy.load(POLICY).settings(False))
    with closing(sqlite3.connect(LEDGER)) as db, db:
        db.executescript("""
            CREATE TABLE binding (pin TEXT NOT NULL);
            CREATE TABLE deliveries (job TEXT PRIMARY KEY, evidence TEXT, response TEXT);
            CREATE TABLE events (identity TEXT PRIMARY KEY, evidence TEXT);
        """)
        db.execute("INSERT INTO binding VALUES (?)", (digest(store.view(PROFILE).worker),))
    return receipt(None, "ready")


def valid(request):
    if request.keys() != {"format", "job", "label", "revision", "events"}:
        return False
    if type(request["format"]) is not int or request["format"] != 1:
        return False
    if not isinstance(request["label"], str) or not re.fullmatch(
        "[a-z][a-z0-9-]{0,47}", request["label"]
    ):
        return False
    handoff.revision(request["revision"])
    events = request["events"]
    if not isinstance(events, list) or not 1 <= len(events) <= 32:
        return False
    seen = set()
    for event in events:
        if not isinstance(event, dict) or event.keys() != {
            "event_id",
            "ok",
            "elapsed_ms",
        }:
            return False
        key, duration = event["event_id"], event["elapsed_ms"]
        if not isinstance(key, str) or not re.fullmatch("[a-zA-Z0-9._-]{1,96}", key) or key in seen:
            return False
        if (
            type(event["ok"]) is not bool
            or type(duration) not in (int, float)
            or not 0 <= duration < 2**31
        ):
            return False
        seen.add(key)
    return True


def commission(db, request):
    job = request["job"]
    if (request["label"], request["revision"]) != ("open-minutes", "1"):
        return receipt(job, "defer", "unsupported_rule")
    store = Registry(HOME)
    view = store.view(PROFILE)
    (pin,) = db.execute("SELECT pin FROM binding").fetchone()
    if (
        digest(view.worker) != pin
        or view.operations
        or view.mode != "suggest"
        or view.threshold != 3
    ):
        return receipt(job, "defer", "binding_changed")
    config = policy.load(POLICY)
    if not view.worker or config.fingerprint != view.worker["policy"]:
        return receipt(job, "defer", "binding_changed")

    # Check *all* IDs before recording even one observation in Packs. Retain hashes only.
    events = [dict(e, kind="script", label="open-minutes", revision="1") for e in request["events"]]
    rows = [(digest(e["event_id"]), digest(e)) for e in events]
    for key, fingerprint in rows:
        previous = db.execute("SELECT evidence FROM events WHERE identity=?", (key,)).fetchone()
        if previous and previous[0] != fingerprint:
            return receipt(job, "rejected", "event_conflict")
    db.executemany("INSERT OR IGNORE INTO events VALUES (?,?)", rows)
    # Persist the reservation before worker startup. Interrupted claims require reconciliation.
    db.commit()
    with closing(Gateway(store, PROFILE)) as gateway:
        for event in events:
            gateway.learner.external(
                PROFILE, event, {}, threshold=view.threshold, worker=view.worker
            )
        worker.consume(gateway, config, once=True)
        current = store.view(PROFILE)
        if digest(current.worker) != pin or current.operations or gateway.catalog():
            return receipt(job, "defer", "binding_changed")
        jobs = handoff.inspect(gateway.learner, PROFILE, current)["jobs"]
        matches = [row for row in jobs if row["current"] and row["label"] == "open-minutes"]
        if not matches:
            return receipt(job, "defer", "below_threshold")
        (row,) = matches
        if row["state"] != "candidate":
            return receipt(job, "defer", "worker_" + row["state"])
        detail = handoff.inspect(gateway.learner, PROFILE, current, row["job"])
        return receipt(
            job,
            "candidate",
            worker_job=row["job"],
            program=detail["program"],
            benchmark=detail["benchmark"],
        )


def deliver(request, lookup):
    job = request["job"]
    if HOME.is_symlink() or HOME.stat().st_mode & 0o077 or LEDGER.is_symlink():
        return receipt(job, "unknown", "private_state_required")
    mode = "ro" if lookup else "rw"
    with (
        nullcontext() if lookup else LEDGER.open("rb") as lock,
        closing(sqlite3.connect(LEDGER.as_uri() + "?mode=" + mode, uri=True)) as db,
        db,
    ):
        if not lookup:
            # Queue concurrent commissions. Read-only lookups can observe a pending claim.
            fcntl.flock(lock, fcntl.LOCK_EX)
            db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT evidence,response FROM deliveries WHERE job=?", (job,)).fetchone()
        if row:
            if not lookup and digest(request) != row[0]:
                return receipt(job, "rejected", "job_conflict")
            return decode(row[1], LIMIT) if row[1] else receipt(job, "unknown", "reconcile")
        if lookup:
            return receipt(job, "missing", "no_receipt")
        if db.execute("SELECT 1 FROM deliveries WHERE response IS NULL LIMIT 1").fetchone():
            return receipt(job, "unknown", "reservation_pending")
        db.execute("INSERT INTO deliveries VALUES (?,?,NULL)", (job, digest(request)))
        result = commission(db, request)
        db.execute("UPDATE deliveries SET response=? WHERE job=?", (encode(result), job))
        return result


def main():
    job = None
    try:
        if __version__ != "1.1.0":
            return receipt(None, "unknown", "version_mismatch")
        if sys.argv[1:] == ["--init"]:
            return initialize()
        if sys.argv[1:] not in (["--lookup"], ["--once"]):
            return receipt(None, "rejected", "invalid_mode")
        lookup = sys.argv[1] == "--lookup"
        raw = sys.stdin.buffer.read(LIMIT + 1)
        if len(raw) > LIMIT or b"\n" in raw.removesuffix(b"\n"):
            return receipt(None, "rejected", "invalid_request")
        request = decode(raw.decode("utf-8"), LIMIT)
        key = request.get("job") if isinstance(request, dict) else None
        if isinstance(key, str) and re.fullmatch("[0-9a-f]{32}", key):
            job = key
        if not job or not (request.keys() == {"job"} if lookup else valid(request)):
            return receipt(job, "rejected", "invalid_request")
    except (ValueError, RecursionError):
        return receipt(job, "rejected", "invalid_request")
    except Exception:
        return receipt(job, "unknown", "check_installation")
    try:
        return deliver(request, lookup)
    except Exception:
        # No exception text, paths, event contents or operator details cross the boundary.
        return receipt(job, "unknown", "reconcile")


if __name__ == "__main__":
    output = main()
    print(encode(output))
    sys.exit({"rejected": 2, "unknown": 1}.get(output["outcome"], 0))
