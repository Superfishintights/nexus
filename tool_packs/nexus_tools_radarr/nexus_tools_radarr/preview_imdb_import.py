"""Resolve exact IMDb identities into a read-only Radarr addition preview."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import re
import time
from typing import Any, Dict, List

from nexus.tool_registry import register_tool

from .client import get_client


_IMDB_ID = re.compile(r"tt[0-9]{7,10}\Z")
_MAX_IDS = 100
_LOOKUP_BUDGET_SECONDS = 90.0


def _positive(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _records(value: Any, resource: str) -> List[Dict[str, Any]]:
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError(f"Radarr returned an invalid {resource} response")
    return value


def _compact(movie: Dict[str, Any], imdb_id: str) -> Dict[str, Any]:
    result = {"imdbId": imdb_id, "tmdbId": movie["tmdbId"], "title": movie["title"]}
    if _positive(movie.get("year")):
        result["year"] = movie["year"]
    return result


def _valid_movie(movie: Any) -> bool:
    return (
        isinstance(movie, dict)
        and _positive(movie.get("tmdbId"))
        and isinstance(movie.get("title"), str)
        and bool(movie["title"].strip())
    )


@register_tool(
    namespace="radarr",
    tool_class="read",
    description="Preview adding up to 100 exact IMDb title IDs to Radarr without changing anything. Use IDs from a complete radarr.get_imdb_list response and verified root_folder_path and quality_profile_id. Resolve exact IMDb/TMDb identities, skip existing movies, and return createMovieImportArgs only when every supplied ID resolves; all new movies use searchForMovie=false. This previews supplied IDs only, not source-list completeness.",
    examples=[
        'load_tool("radarr.preview_imdb_import")(imdb_ids=["tt0068646", "tt0071562"], root_folder_path="/movies", quality_profile_id=1)',
    ],
    aliases=[],
)
def preview_imdb_import(
    imdb_ids: List[str],
    root_folder_path: str,
    quality_profile_id: int,
    monitored: bool = True,
) -> Dict[str, Any]:
    """Build an exact addition batch using only fixed authenticated GETs.

    This does not add movies, change existing monitoring, start searches or
    create a persistent import list. Verify the original list's completeness
    separately with ``get_imdb_list``. Existing entries expose IDs and current
    monitoring/file state for any separately authorized follow-up.

    The batch contains only new movies and is absent on any unresolved identity.
    Lookup responses must return the requested IMDb ID exactly; titles are
    never fuzzy matched. Repeated input IDs are deduplicated in source order.
    Lookups use at most six threads and stop starting requests when the
    remaining 90-second budget is shorter than a normal request timeout.
    """
    if not isinstance(imdb_ids, list) or not 1 <= len(imdb_ids) <= _MAX_IDS:
        raise ValueError("imdb_ids must contain 1 to 100 exact IMDb title IDs")
    if any(not isinstance(value, str) or not _IMDB_ID.fullmatch(value) for value in imdb_ids):
        raise ValueError("Each IMDb title ID must have the form tt followed by 7 to 10 digits")
    if not isinstance(root_folder_path, str) or not root_folder_path.strip() or len(root_folder_path) > 4096:
        raise ValueError("root_folder_path must be an existing Radarr root folder")
    if not _positive(quality_profile_id):
        raise ValueError("quality_profile_id must be a positive integer")
    if not isinstance(monitored, bool):
        raise ValueError("monitored must be a boolean")

    ids = list(dict.fromkeys(imdb_ids))
    client = get_client()
    deadline = time.monotonic() + _LOOKUP_BUDGET_SECONDS
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {name: pool.submit(client.get, name) for name in ("rootfolder", "qualityprofile", "movie")}
        roots = _records(futures["rootfolder"].result(), "root folder")
        profiles = _records(futures["qualityprofile"].result(), "quality profile")
        library = _records(futures["movie"].result(), "movie library")
    selected_roots = [row for row in roots if row.get("path") == root_folder_path]
    if len(selected_roots) != 1 or selected_roots[0].get("accessible") is False:
        raise ValueError("root_folder_path must exactly match one accessible existing Radarr root folder")
    if not any(row.get("id") == quality_profile_id for row in profiles):
        raise ValueError("quality_profile_id does not exist in Radarr")

    by_imdb: Dict[str, List[Dict[str, Any]]] = {}
    by_tmdb: Dict[int, List[Dict[str, Any]]] = {}
    for movie in library:
        if isinstance(movie.get("imdbId"), str):
            by_imdb.setdefault(movie["imdbId"], []).append(movie)
        if _positive(movie.get("tmdbId")):
            by_tmdb.setdefault(movie["tmdbId"], []).append(movie)

    def lookup(imdb_id: str):
        # The shared Radarr client bounds each GET (30 seconds by default).
        # Reserve that time instead of launching work that cannot fit the budget.
        request_timeout = float(getattr(client, "timeout_s", 30.0))
        if time.monotonic() + request_timeout > deadline:
            return None, "lookup_deadline"
        try:
            value = client.get("movie/lookup/imdb", params={"imdbId": imdb_id})
        except Exception:
            # Upstream exception text can include raw response bodies. Keep the
            # preview compact and do not expose credentials or arbitrary content.
            return None, "lookup_failed"
        if value is None or value == []:
            return None, "not_found"
        if not _valid_movie(value):
            return None, "invalid_lookup_response"
        if value.get("imdbId") != imdb_id:
            return None, "imdb_identity_mismatch"
        return value, None

    lookup_ids = [imdb_id for imdb_id in ids if imdb_id not in by_imdb]
    with ThreadPoolExecutor(max_workers=6) as pool:
        lookups = dict(zip(lookup_ids, pool.map(lookup, lookup_ids)))

    existing = []
    new = []
    unresolved = []
    body = []
    new_tmdb_ids = set()
    for imdb_id in ids:
        matches = by_imdb.get(imdb_id, [])
        matched_by = "imdbId"
        movie = None
        if not matches:
            movie, error = lookups[imdb_id]
            if error:
                unresolved.append({"imdbId": imdb_id, "reason": error})
                continue
            matches = by_tmdb.get(movie["tmdbId"], [])
            matched_by = "tmdbId"
        if matches:
            if len(matches) != 1 or not _valid_movie(matches[0]) or not _positive(matches[0].get("id")):
                unresolved.append({"imdbId": imdb_id, "reason": "ambiguous_library_identity"})
                continue
            entry = _compact(matches[0], imdb_id)
            entry.update({key: matches[0].get(key) for key in ("id", "monitored", "hasFile")})
            entry["matchedBy"] = matched_by
            if matched_by == "tmdbId" and matches[0].get("imdbId") != imdb_id:
                entry["libraryImdbId"] = matches[0].get("imdbId")
            existing.append(entry)
            continue
        if movie["tmdbId"] in new_tmdb_ids:
            unresolved.append({"imdbId": imdb_id, "reason": "duplicate_tmdb_identity"})
            continue
        new_tmdb_ids.add(movie["tmdbId"])
        entry = _compact(movie, imdb_id)
        new.append(entry)
        row = {key: entry[key] for key in ("tmdbId", "title", "year") if key in entry}
        row.update({
            "rootFolderPath": root_folder_path,
            "qualityProfileId": quality_profile_id,
            "monitored": monitored,
            "minimumAvailability": "released",
            "addOptions": {"searchForMovie": False},
        })
        body.append(row)

    return {
        "sourceCompleteness": "provided_ids_only",
        "resolutionComplete": not unresolved,
        "counts": {"existing": len(existing), "new": len(new), "unresolved": len(unresolved),
                   "duplicateInput": len(imdb_ids) - len(ids)},
        "existing": existing,
        "new": new,
        "unresolved": unresolved,
        "createMovieImportArgs": {"body": body} if not unresolved and body else None,
    }
