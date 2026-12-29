"""Compare installed packs with operator-selected definitions. No execution or grants.

Run python -m nexus.source_check --help for the administrative interface.
The command never imports a tool module or installs software.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import tool_catalog as catalog
from . import tool_policy
from .env import get_setting
from .source_contracts import ContractError, contracts, require_complete
from .source_fetch import (
    MAX_CONFIG,
    SourceError,
    decode,
    digest,
    fetch,
    public_url,
    read_file,
)

DEFAULT_CONFIG = "/etc/nexus-sources.json"
KINDS = {"openapi", "google", "mcp", "document", "routes"}
MAX_SNAPSHOT = 64 * 1024 * 1024
# Keep room for a pair of full revisions, names and review metadata.
MAX_INVENTORY = 30 * 1024 * 1024
INTERVAL = 24 * 60 * 60
# An observation made with older validation rules must be checked again.
# A reviewed source baseline is independent of this revision.
CHECK_REVISION = 2


def _check(valid, label="invalid_config"):
    if not valid:
        raise SourceError(label)


def _local_file(config, value):
    _check(isinstance(value, str) and bool(value) and "\0" not in value)
    path = Path(value)
    return path if path.is_absolute() else config.parent / path


def configuration(path: Path) -> tuple[Path, list[dict]]:
    raw = decode(read_file(path, MAX_CONFIG))
    _check(
        set(raw) == {"format", "state", "sources"}
        and type(raw["format"]) is int
        and raw["format"] == 1
    )
    state = _local_file(path, raw["state"])
    _check(state.is_absolute() and state != state.parent)
    sources = raw["sources"]
    _check(isinstance(sources, list) and len(sources) <= 128)
    seen = set()
    for source in sources:
        _check(isinstance(source, dict) and {"id", "kind", "pack"} <= source.keys())
        _check(not source.keys() - {"id", "kind", "pack", "file", "url", "seed"})
        name = source["id"]
        _check(
            isinstance(name, str)
            and re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name)
            and name not in seen
            and name != "catalogue"
        )
        seen.add(name)
        _check(
            isinstance(source["pack"], str)
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,126}", source["pack"])
        )
        _check(isinstance(source["kind"], str) and source["kind"] in KINDS)
        _check(("file" in source) != ("url" in source))
        if "url" in source:
            public_url(source["url"])
        for field in ("file", "seed"):
            if field in source:
                source[field] = str(_local_file(path, source[field]))
    return state, sources


def _module_files(pack):
    spec = importlib.util.find_spec(pack)
    _check(spec is not None and spec.submodule_search_locations, "package_unavailable")

    files = {}
    for i, folder in enumerate(spec.submodule_search_locations):
        root = Path(folder)
        for path in sorted(root.rglob("*.py")):
            relative = path.relative_to(root)
            if "tests" in relative.parts or relative.name.startswith("test_"):
                continue
            _check(not path.is_symlink(), "linked_module")
            files[(str(i) + "/" if i else "") + str(relative)] = hashlib.sha256(
                read_file(path)
            ).hexdigest()
    _check(files, "package_empty")
    return files


def _native(packs):
    _check(packs and len(set(packs)) == len(packs), "empty_or_duplicate_packages")
    # Do not allow a dotted import to execute the parent module during find_spec.
    _check(
        all(re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", name) for name in packs),
        "unsupported_package_name",
    )
    tools = catalog.get_catalog(refresh=True)
    _check(tools and not catalog.get_catalog_problems(), "catalogue_incomplete")
    visible = {
        op.name for op in catalog.discoverable_specs(tools.values(), catalog=tools)
    }
    result = {}
    for pack in packs:
        files = _module_files(pack)
        if (
            pack.startswith("nexus_tools_google_")
            and pack != "nexus_tools_google_common"
        ):
            files["shared"] = digest(_module_files("nexus_tools_google_common"))
        rows = {}
        routes = {}
        for name, op in tools.items():
            root, _, module = op.module.partition(".")
            if root != pack:
                continue
            target = module.replace(".", "/")
            source = next(
                (
                    files[f]
                    for f in (target + ".py", target + "/__init__.py")
                    if f in files
                ),
                None,
            )
            # Only link explicit method and path declarations. A similar name
            # is insufficient evidence that a provider operation is wrapped.
            match = re.match(
                r"^(GET|HEAD|POST|DELETE|PATCH|PUT) (/[A-Za-z0-9_./{}:-]*)",
                op.description,
            )
            if match and op.alias_of is None and name in visible:
                routes.setdefault(digest(match.group().rstrip(".")), []).append(name)
            rows[name] = {
                "signature": digest(op.signature),
                "description": digest([op.description, op.examples]),
                "effect": digest([op.tool_class, op.class_inferred]),
                "route": digest([op.alias_of, op.module]),
                "visible": digest(name in visible),
                "batch": digest(tool_policy.is_batch_read(name, op)),
                "module": source or digest(None),
            }
        _check(rows, "empty_package")
        result["pack:" + pack] = {
            "pack": pack,
            "kind": "native",
            "binding": digest(pack),
            "code": digest(files),
            "route_index": {k: sorted(v) for k, v in routes.items()},
            "rows": rows,
            "visible": sum(n in visible for n in rows),
        }
    _check(
        sum(len(v["rows"]) for v in result.values()) == len(tools), "unmapped_operation"
    )
    return result


def _source(source, seed=False):
    kind = source["kind"]
    location = source.get("seed") if seed else None
    if location or "file" in source:
        body = read_file(Path(location or source["file"]))
    else:
        body = fetch(source["url"])
    if kind == "document":
        _check(bool(body.strip()), "empty_document")
        rows = {"document": {"content": hashlib.sha256(body).hexdigest()}}
    elif kind == "routes":
        # An operator can explicitly ask for method/path comparison if a
        # published API description is not a usable, complete OpenAPI schema.
        # Treat any change to shared definitions as a separate review signal.
        obj = decode(body)
        paths = obj.pop("paths", None)
        _check(isinstance(paths, dict) and paths, "invalid_route_inventory")
        rows = {}
        methods = {
            "get",
            "put",
            "post",
            "delete",
            "patch",
            "options",
            "head",
            "trace",
            "query",
        }
        for route, entry in paths.items():
            _check(
                isinstance(entry, dict)
                and route.startswith("/")
                and route.isprintable()
                and not any(x.isspace() for x in route)
                and len(route) <= 2048
                and methods.intersection(entry)
                and isinstance(entry.get("parameters", []), list)
                and all(
                    k in methods
                    or k in {"summary", "description", "parameters", "servers"}
                    or k.startswith("x-")
                    for k in entry
                ),
                "invalid_route_inventory",
            )
            inherited = {k: v for k, v in entry.items() if k not in methods}
            inherited_hash = digest(inherited)
            for verb in methods.intersection(entry):
                operation = entry[verb]
                _check(
                    isinstance(operation, dict) and operation and len(rows) < 10000,
                    "invalid_route_inventory",
                )
                rows[verb.upper() + " " + route] = {
                    "definition": digest(operation),
                    "path": inherited_hash,
                }
        _check(bool(rows), "empty_route_inventory")
        require_complete(obj, len(rows))
        rows["@shared"] = {"metadata": digest(obj)}
    else:
        rows = contracts(kind, decode(body))
    return {
        "pack": source["pack"],
        "kind": kind,
        "rows": rows,
        "binding": digest({k: v for k, v in source.items() if k != "seed"}),
    }


def _load_one(source, seed):
    try:
        return _source(source, seed), None
    except SourceError as exc:
        return None, str(exc)
    except (
        ContractError,
        ValueError,
        UnicodeError,
        RecursionError,
        TypeError,
        OverflowError,
    ):
        return None, "invalid_contract"
    except OSError:
        return None, "unavailable"
    except Exception:
        # Upstream messages can contain URLs, response text or schema values.
        return None, "source_check_failed"


def _charge(remaining, value):
    """Bound accumulated state while collecting, before building a full JSON string."""
    encoder = json.JSONEncoder(
        separators=(",", ":"), allow_nan=False, ensure_ascii=True
    )
    for chunk in encoder.iterencode(value):
        remaining -= len(chunk)
        if remaining < 0:
            raise SourceError("inventory_limit")
    return remaining


def snapshot(sources, seed=False):
    packs = catalog.get_tool_package_names()
    state = _native(packs)
    issues = {}
    remaining = _charge(MAX_INVENTORY, state)
    # Hold at most four uncharged responses. Stop contacting further sources
    # once a bounded inventory would no longer fit in the state store.
    with ThreadPoolExecutor(max_workers=4) as workers:
        for offset in range(0, len(sources), 4):
            jobs = []
            for source in sources[offset : offset + 4]:
                key = source["id"]
                if source["pack"] not in packs:
                    issues[key] = "package_not_enabled"
                elif remaining <= 0:
                    issues[key] = "inventory_limit"
                else:
                    jobs.append((key, workers.submit(_load_one, source, seed)))
            for key, job in jobs:
                value, error = job.result()
                if error:
                    issues[key] = error
                    continue
                try:
                    remaining = _charge(remaining, {key: value})
                except SourceError:
                    remaining = 0
                    issues[key] = "inventory_limit"
                    continue
                state[key] = value
    return state, issues


def _definitions(value):
    # The route inventory has a synthetic row for changes to shared metadata.
    return len(value["rows"]) - int(value["kind"] == "routes" and "@shared" in value["rows"])


def differences(previous, current, issues):
    """Never interpret an unreadable snapshot as deletion of all its operations."""
    out = {}
    for key in sorted(previous.keys() | current.keys() | issues.keys()):
        if key in issues:
            out[key] = {"status": "unavailable", "reason": issues[key]}
        elif key not in current:
            out[key] = {"status": "source_removed"}
        elif key not in previous:
            out[key] = {"status": "new_source", "operations": _definitions(current[key])}
        else:
            before, after = previous[key], current[key]
            old, new = before["rows"], after["rows"]
            change = {
                "added": sorted(new.keys() - old.keys()),
                "removed": sorted(old.keys() - new.keys()),
                "changed": {
                    name: sorted(
                        k
                        for k in old[name].keys() | new[name].keys()
                        if old[name].get(k) != new[name].get(k)
                    )
                    for name in sorted(new.keys() & old.keys())
                    if old[name] != new[name]
                },
                "binding_changed": before["binding"] != after["binding"],
                "implementation_changed": before.get("code") != after.get("code"),
            }
            if any(change.values()):
                if after["kind"] in ("openapi", "routes"):
                    hints = current.get("pack:" + after["pack"], {}).get(
                        "route_index", {}
                    )
                    change["linked_tools"] = {
                        op: hints[digest(op)]
                        for op in sorted(
                            change["changed"].keys() | set(change["removed"])
                        )
                        if digest(op) in hints
                    }
                out[key] = {"status": "changed", **change}
    return out


def _coverage(values, sources, issues):
    coverage = {}
    for row in values.values():
        if row["kind"] == "native":
            coverage[row["pack"]] = {
                "visible": row["visible"],
                "registered": len(row["rows"]),
                "checks": {},
            }
    for src in sources:
        key = src["id"]
        if src["pack"] in coverage:
            coverage[src["pack"]]["checks"][key] = {
                "kind": src["kind"],
                "status": "unavailable" if key in issues else "checked",
                "definitions": _definitions(values[key]) if key in values else None,
            }
    return coverage


def _summary(baseline, sample):
    values, issues = sample["sources"], sample["issues"]
    delta = differences(baseline, values, issues)
    if "catalogue" in issues:
        delta = {
            "catalogue": {"status": "unavailable", "reason": "catalogue_incomplete"}
        }
    packs = list(sample["coverage"].values())
    return {
        "format": 1,
        "checked_at": sample["checked_at"],
        "seed": sample["seed"],
        "result": "incomplete" if issues else ("review" if delta else "current"),
        "accepted": digest(baseline) if baseline else None,
        "candidate": None if issues else digest(values),
        "coverage": sample["coverage"],
        "totals": {
            "packs": len(packs),
            "visible": sum(p["visible"] for p in packs),
            "registered": sum(p["registered"] for p in packs),
            "external_sources": sum(len(p["checks"]) for p in packs),
            "unavailable": len(issues),
            "packs_with_sources": sum(bool(p["checks"]) for p in packs),
            "review_items": len(delta),
        },
        "changes": delta,
    }


def _load(path, default=None):
    try:
        return decode(read_file(path, MAX_SNAPSHOT))
    except FileNotFoundError:
        if default is not None:
            return default
        raise SourceError("no_snapshot") from None


def _store(path, data):
    body = json.dumps(
        data, separators=(",", ":"), sort_keys=True, allow_nan=False
    ).encode()
    _check(len(body) <= MAX_SNAPSHOT, "snapshot_too_large")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _secure_directory(root, create=False):
    if create:
        root.mkdir(exist_ok=True, mode=0o700)
    st = root.lstat()
    _check(
        stat.S_ISDIR(st.st_mode)
        and st.st_uid == os.getuid()
        and not st.st_mode & 0o077,
        "state_directory_must_be_private",
    )


@contextlib.contextmanager
def _exclusive(root):
    import fcntl

    _secure_directory(root, True)
    fd = os.open(
        root / "review.lock",
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
        0o600,
    )
    try:
        _check(stat.S_ISREG(os.fstat(fd).st_mode), "invalid_lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SourceError("check_in_progress") from None
        yield
    finally:
        os.close(fd)


def _now():
    return int(time.time())


def _config_id(sources):
    return digest(
        [
            CHECK_REVISION,
            sources,
            list(catalog.get_tool_package_names()),
            get_setting(tool_policy.BATCH_READ_TOOLS_ENV),
        ]
    )


def _load_accepted(root):
    return _load(root / "accepted.json", {"sources": {}})["sources"]


def run(config, action, *, expect=None, seed=False, if_due=False):
    root, sources = configuration(Path(config).absolute())
    _check(action in {"check", "status", "accept", "rollback"}, "invalid_action")
    _check(
        not (seed and if_due) and (action == "check" or not (seed or if_due)),
        "invalid_action",
    )
    _check(
        (action in {"accept", "rollback"}) == bool(expect), "expected_digest_required"
    )
    if action == "status":
        _secure_directory(root)
        sample = _load(root / "latest.json")
        report = _summary(_load_accepted(root), sample)
        if sample.get("config") != _config_id(sources):
            report["result"] = "configuration_changed"
            report["candidate"] = None
        if not 0 <= _now() - sample["checked_at"] < INTERVAL:
            report["stale"] = True
            report["candidate"] = None
            if report["result"] == "current":
                report["result"] = "stale"
        return report
    with _exclusive(root):
        base = _load_accepted(root)
        if action == "check":
            _check(not seed or not base, "already_initialised")
            config_id = _config_id(sources)
            if if_due:
                latest = _load(root / "latest.json", {})
                if (
                    latest.get("config") == config_id
                    and not latest.get("seed")
                    and 0 <= _now() - latest["checked_at"] < INTERVAL
                ):
                    result = "incomplete" if latest.get("issues") else "recent"
                    return {"result": result, "checked_at": latest["checked_at"]}
            try:
                # A new core-only install has no catalogue to compare. A
                # missing selection must never erase a reviewed inventory.
                if not sources and not base and not catalog.get_tool_package_names():
                    values, errors = {}, {}
                else:
                    values, errors = snapshot(sources, seed)
            except Exception:
                # A broken package scan is not evidence that all tools disappeared.
                values, errors = {}, {"catalogue": "catalogue_incomplete"}
            sample = {
                "checked_at": _now(),
                "config": config_id,
                "seed": seed,
                "sources": values,
                "issues": errors,
                "coverage": _coverage(values, sources, errors),
            }
            report = _summary(base, sample)
            _store(root / "latest.json", sample)
            return report

        _check(
            isinstance(expect, str) and re.fullmatch(r"[0-9a-f]{64}", expect),
            "invalid_digest",
        )
        if action == "rollback":
            state = _load(root / "accepted.json")
            _check(
                digest(base) == expect and state.get("previous"), "stale_or_no_previous"
            )
            replacement = state["previous"]
            _store(root / "accepted.json", {"sources": replacement})
        else:
            sample = _load(root / "latest.json")
            _check(sample["config"] == _config_id(sources), "configuration_changed")
            _check(0 <= _now() - sample["checked_at"] < INTERVAL, "stale_candidate")
            replacement = sample["sources"]
            _check(
                not sample["issues"] and digest(replacement) == expect,
                "incomplete_or_stale",
            )
            _check(replacement != base, "already_accepted")
            _store(root / "accepted.json", {"sources": replacement, "previous": base})
        return {
            "result": "accepted" if action == "accept" else "restored",
            "accepted": digest(replacement),
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "status", "accept", "rollback"))
    parser.add_argument(
        "--config", default=os.environ.get("NEXUS_SOURCE_CONFIG", DEFAULT_CONFIG)
    )
    parser.add_argument(
        "--expect", help="Review digest for accept or active digest for rollback."
    )
    parser.add_argument(
        "--seed",
        action="store_true",
        help="Use available archived definitions on the first check.",
    )
    parser.add_argument(
        "--if-due",
        action="store_true",
        help="Skip a recent check of the same configuration.",
    )
    parser.add_argument(
        "--brief",
        action="store_true",
        help="Print totals and review digests without operation names.",
    )
    args = parser.parse_args(argv)
    try:
        report = run(
            args.config,
            args.action,
            expect=args.expect,
            seed=args.seed,
            if_due=args.if_due,
        )
    except SourceError as exc:
        report = {"result": "error", "reason": str(exc)}
    except Exception:
        report = {"result": "error", "reason": "check_failed"}
    if args.brief:
        report.pop("coverage", None)
        report.pop("changes", None)
    print(json.dumps(report, sort_keys=True, ensure_ascii=True))
    return {
        "review": 2,
        "incomplete": 3,
        "error": 3,
        "configuration_changed": 3,
        "stale": 3,
    }.get(report["result"], 0)


if __name__ == "__main__":
    sys.exit(main())
