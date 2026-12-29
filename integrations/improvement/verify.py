"""Run the CLI, worker and recipe tests in disposable, offline installations."""

import asyncio
import json
import random
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from nexus_packs import __version__
from nexus_packs.errors import NexusError
from nexus_packs.gateway import Gateway
from nexus_packs.improve import handoff, policy
from nexus_packs.improve.worker_process import run_worker
from nexus_packs.registry import Registry
from nexus_packs.validation import digest

ROOT = Path(__file__).resolve().parent
PROFILE = "synthetic"


def cli(root, mode, data=None, expected=0):
    body = data if isinstance(data, bytes) else (json.dumps(data) + "\n").encode()
    p = subprocess.run([root / "commission", mode], input=body, capture_output=True, timeout=60)
    assert p.returncode == expected and not p.stderr, (mode, p.returncode, p.stdout)
    assert p.stdout.count(b"\n") == 1 and len(p.stdout) <= 8192
    result = json.loads(p.stdout)
    assert result["format"] == 1 and result["published"] is False
    return result


def install(root):
    root.mkdir(mode=0o700)
    for name in ("commission", "commission.py"):
        shutil.copy(ROOT / name, root / name)
    (root / "venv").symlink_to(sys.prefix, target_is_directory=True)
    assert cli(root, "--init")["outcome"] == "ready"
    return Registry(root / "state")


def request(n, ids=(1, 2, 3), ok=True, ms=20):
    events = [{"event_id": f"synthetic-event-{i}", "ok": ok, "elapsed_ms": ms} for i in ids]
    return {
        "format": 1,
        "job": f"{n:032x}",
        "label": "open-minutes",
        "revision": "1",
        "events": events,
    }


def files(root):
    return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}


async def denied(gateway, name, args):
    try:
        await gateway.invoke(name, args)
    except NexusError:
        return
    raise AssertionError("unexpected access")


async def check_cli(root):
    store = install(root)
    payload = request(1)
    lookup = {"job": payload["job"]}
    before = files(store.home)
    assert cli(root, "--lookup", lookup)["outcome"] == "missing"
    assert cli(root, "--init", expected=1)["outcome"] == "unknown"
    assert files(store.home) == before
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(lambda _: cli(root, "--once", payload), range(4)))
    result = replies[0]
    assert result["outcome"] == "candidate" and replies == [result] * 4
    assert result["benchmark"]["held_out"] == result["benchmark"]["reference_calls"] == 3
    assert result["benchmark"]["invalid_denied"] == 2
    assert result["program"] == {
        "field": "minutes",
        "reduce": "sum",
        "where": [{"field": "state", "equals": "open"}],
    }
    before = files(store.home)
    assert cli(root, "--lookup", lookup) == result
    assert files(store.home) == before
    assert not any(b"synthetic-event-" in body for _, body in before.values())
    assert cli(root, "--once", request(1, ms=21), 2)["reason"] == "job_conflict"
    assert cli(root, "--once", request(2))["worker_job"] == result["worker_job"]
    view = store.view(PROFILE)
    assert (
        not store.packages()
        and not view.operations
        and view.mode == "suggest"
        and not view.worker["auto"]
    )
    with closing(Gateway(store, PROFILE)) as gateway, closing(Gateway(store, "local")) as other:
        job = handoff.inspect(gateway.learner, PROFILE, view, result["worker_job"])
        assert (job["state"], job["calls"], job["attempts"]) == ("candidate", 3, 1)
        assert not gateway.catalog() and not other.catalog()
        name = job["name"]
        fresh = {"rows": [{"state": "open", "minutes": 17}, {"state": "closed", "minutes": 99}]}
        await denied(gateway, name, fresh)
        # Only this disposable test explicitly promotes the reviewed fixture.
        handoff.transition(gateway.learner, PROFILE, view, job["job"], "promote")
        assert await gateway.invoke(name, fresh) == {"value": 17}
        assert not other.catalog()
        await denied(other, name, fresh)
        await denied(gateway, name, {**fresh, "command": "extra"})
        handoff.transition(gateway.learner, PROFILE, view, job["job"], "retire")
        await denied(gateway, name, fresh)
        assert cli(root, "--once", request(3, (4, 5, 6)))["reason"] == "worker_retired"
        assert cli(root, "--lookup", lookup) == result
    return result


def check_validation(root):
    store = install(root)
    data = request(1)
    before = files(store.home)
    invalid = [
        b"{}\n{}\n",
        b"\xff",
        b'{"job":"x","job":"y"}',
        b"x" * 8193,
        [],
        dict(data, profile="local"),
        dict(data, path="/tmp"),
        dict(data, command="extra"),
        dict(data, format=True),
        dict(data, job="../x"),
        dict(data, events=[]),
        request(1, (1, 1, 2)),
        request(1, range(33)),
        request(1, ms=float("nan")),
        request(1, ms=-1),
        request(1, ms=2**31),
        request(1, ms=True),
        request(1, ok=0),
        dict(data, events=[dict(data["events"][0], arguments={})]),
    ]
    for item in invalid:
        assert cli(root, "--once", item, 2)["outcome"] == "rejected"
    assert cli(root, "--lookup", data, 2)["outcome"] == "rejected"
    assert cli(root, "--bad-mode", data, 2)["outcome"] == "rejected"
    assert before == files(store.home)
    assert cli(root, "--once", dict(data, label="another-rule"))["reason"] == "unsupported_rule"
    assert cli(root, "--once", dict(request(2), revision="2"))["reason"] == "unsupported_rule"
    assert cli(root, "--once", request(3, (1,)))["reason"] == "below_threshold"
    assert cli(root, "--once", request(4, (2, 1), ms=21), 2)["reason"] == "event_conflict"
    assert cli(root, "--once", request(5, (1, 3)))["reason"] == "below_threshold"
    assert cli(root, "--once", request(6, (2,)))["outcome"] == "candidate"
    return len(invalid) + 2


def check_interruption(root):
    store = install(root)
    data = request(1)
    with closing(sqlite3.connect(store.home / "delivery.sqlite3")) as db, db:
        db.execute("INSERT INTO deliveries VALUES (?,?,NULL)", (data["job"], digest(data)))
    assert cli(root, "--lookup", {"job": data["job"]}, 1)["reason"] == "reconcile"
    assert cli(root, "--once", data, 1)["reason"] == "reconcile"
    assert cli(root, "--once", request(2), 1)["reason"] == "reservation_pending"
    assert not (store.home / "outcomes.sqlite3").exists()


def check_binding(root):
    store = install(root)
    path = store.home / "fixture" / "policy.json"
    config = policy.load(path)
    ambiguous = [{"arguments": {"rows": [{"x": 1}]}, "expected": {"value": 1}}]
    msg = {"format": 1, "job": "a" * 32, "signal": {}, "examples": ambiguous}
    assert run_worker(config.document["command"], config.pin, msg)["outcome"] == "defer"
    with (path.parent / "infer.py").open("a") as script:
        script.write("\n# modified\n")
    assert cli(root, "--once", request(1))["reason"] == "binding_changed"
    store.bind_worker(PROFILE, None)
    assert cli(root, "--once", request(2))["reason"] == "binding_changed"
    assert not (store.home / "outcomes.sqlite3").exists()


def check_signals(root, previous):
    reasons = []
    for i, data in enumerate([request(1, ok=False), request(1, ms=1200)]):
        directory = root / f"signal-{i}"
        store = install(directory)
        result = cli(directory, "--once", data)
        assert result["outcome"] == "candidate" and result["worker_job"] != previous
        with closing(Gateway(store, PROFILE)) as gateway:
            view = store.view(PROFILE)
            job = handoff.inspect(gateway.learner, PROFILE, view, result["worker_job"])
            reasons.append(job["reason"])
    assert reasons == ["recurring_failure", "expensive"]
    return ["repeated_external", *reasons]


async def recipes(path):
    store = Registry(path)
    store.initialize()
    store.create_profile("other")
    store.configure("local", "suggest", 3)
    names = ["demo.stats", "demo.upper"]
    with closing(Gateway(store, "local")) as gateway, closing(Gateway(store, "other")) as other:
        for index in range(3):
            for name in names:
                await gateway.invoke(name, {"text": "first example"}, trace=f"trace-{index}")
        (plan,) = gateway.learner.report("local")["recipes"]
        assert plan["state"] == "candidate" and plan["steps"] == names and plan["seen"] == 3
        key = plan["name"]
        assert key not in gateway.catalog()
        gateway.learner.promote("local", key, gateway.catalog())
        samples = {"ordinary": [], "batch": [], "recipe": []}
        rng = random.Random(431)
        for index in range(31):
            args = [{"text": f"word {index}"}, {"text": f"item {index}"}]
            expected = [
                {"characters": len(args[0]["text"]), "words": 2, "lines": 1},
                {"text": f"ITEM {index}"},
            ]
            calls = [{"name": n, "arguments": a} for n, a in zip(names, args, strict=True)]
            supplied = {"step_1": args[0], "step_2": args[1]}
            for route in rng.sample(list(samples), 3):
                start = time.perf_counter_ns()
                if route == "ordinary":
                    values = [await gateway.invoke(**call) for call in calls]
                else:
                    batch = (
                        await gateway.batch(calls)
                        if route == "batch"
                        else await gateway.invoke(key, supplied)
                    )
                    assert batch["complete"] and all(row["ok"] for row in batch["results"])
                    values = [row["result"] for row in batch["results"]]
                elapsed = (time.perf_counter_ns() - start) / 1e6
                assert values == expected
                if index:
                    samples[route].append(elapsed)
        assert not other.catalog()
        await denied(other, key, supplied)
        store.revoke("local", [names[0]])
        await denied(gateway, key, supplied)
        assert key not in gateway.catalog()
        store.grant("local", [names[0]], composable=True)
        assert key not in gateway.catalog()
        report = gateway.learner.report("local")["recipes"]
        assert any(p["name"] == key and p["reason"] == "grant_or_schema_changed" for p in report)
        return {
            "checks": plan["benchmark"],
            "other_profile_denied": True,
            "retired_on_revocation": True,
            "in_process_ms": {
                route: {
                    "correct": len(values),
                    "median": round(statistics.median(values), 3),
                    "p95": round(sorted(values)[28], 3),
                }
                for route, values in samples.items()
            },
        }


async def main(root):
    receipt = await check_cli(root / "candidate")
    rejected = check_validation(root / "validation")
    check_interruption(root / "interruption")
    check_binding(root / "binding")
    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "worker": receipt["benchmark"],
        "triggers": check_signals(root, receipt["worker_job"]),
        "invalid_requests_rejected": rejected,
        "concurrent_deliveries": 4,
        "worker_attempts": 1,
        "fresh_value": 17,
        "unknown_not_replayed": True,
        "other_profile_denied": True,
        "pin_change_denied": True,
        "ambiguous_deferred": True,
        "lookup_unchanged": True,
        "retirement_verified": True,
        "recipe": await recipes(root / "read-demo"),
    }


if __name__ == "__main__":
    if not __debug__ or sys.prefix == sys.base_prefix:
        sys.exit("Run with assertions enabled in a private virtual environment.")
    with tempfile.TemporaryDirectory(prefix="packs-replay-") as directory:
        print(json.dumps(asyncio.run(main(Path(directory))), indent=2))
