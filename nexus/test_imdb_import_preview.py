"""IMDb preview identity and side-effect boundaries; all service reads are fake."""

import importlib
import sys
import threading
import time

import pytest

from nexus import tool_catalog
from nexus.test_helpers import configure_tool_packages
from nexus.tool_registry import ensure_tool_loaded


FIRST = "tt0068646"
SECOND = "tt0071562"
THIRD = "tt0078788"


class ReadClient:
    timeout_s = 30.0

    def __init__(self):
        self.roots = [{"id": 1, "path": "/movies", "accessible": True}]
        self.profiles = [{"id": 2, "name": "HD"}]
        self.movies = []
        self.lookups = {}
        self.calls = []

    def get(self, endpoint, params=None):
        self.calls.append((endpoint, params))
        if endpoint == "movie/lookup/imdb":
            value = self.lookups.get(params["imdbId"])
            if isinstance(value, Exception):
                raise value
            return value
        return {"rootfolder": self.roots, "qualityprofile": self.profiles, "movie": self.movies}[endpoint]


def movie(imdb_id=FIRST, tmdb_id=238, **extra):
    return {"imdbId": imdb_id, "tmdbId": tmdb_id, "title": "A Movie", "year": 1972, **extra}


@pytest.fixture
def fixture(monkeypatch):
    configure_tool_packages(monkeypatch, ("nexus_tools_radarr",))
    sys.modules.pop("nexus_tools_radarr.preview_imdb_import", None)
    module = importlib.import_module("nexus_tools_radarr.preview_imdb_import")
    client = ReadClient()
    monkeypatch.setattr(module, "get_client", lambda: client)
    return module, client


def preview(module, ids, **options):
    return module.preview_imdb_import(ids, options.pop("root_folder_path", "/movies"),
                                      options.pop("quality_profile_id", 2), **options)


def test_preview_skips_existing_and_emits_only_exact_new_adds(fixture):
    module, client = fixture
    client.movies = [movie(id=7, monitored=False, hasFile=True, path="/movies/existing")]
    client.lookups[SECOND] = movie(SECOND, 240, id=99, path="/unexpected", addOptions={"searchForMovie": True})
    result = preview(module, [FIRST, SECOND, SECOND])
    assert result["resolutionComplete"] is True
    assert result["sourceCompleteness"] == "provided_ids_only"
    assert result["counts"] == {"existing": 1, "new": 1, "unresolved": 0, "duplicateInput": 1}
    assert result["existing"][0] == {"imdbId": FIRST, "tmdbId": 238, "id": 7, "title": "A Movie",
                                        "year": 1972, "monitored": False, "hasFile": True, "matchedBy": "imdbId"}
    assert result["createMovieImportArgs"] == {"body": [{"tmdbId": 240, "title": "A Movie", "year": 1972,
        "rootFolderPath": "/movies", "qualityProfileId": 2, "monitored": True, "minimumAvailability": "released",
        "addOptions": {"searchForMovie": False}}]}
    assert client.movies[0]["monitored"] is False
    assert [params for endpoint, params in client.calls if endpoint == "movie/lookup/imdb"] == [{"imdbId": SECOND}]


def test_tmdb_identity_finds_existing_movie_with_older_imdb_id(fixture):
    module, client = fixture
    client.movies = [movie(FIRST, 238, id=7, monitored=True, hasFile=False)]
    client.lookups[SECOND] = movie(SECOND, 238)
    result = preview(module, [SECOND])
    assert result["existing"][0]["matchedBy"] == "tmdbId"
    assert result["existing"][0]["libraryImdbId"] == FIRST
    assert result["existing"][0]["imdbId"] == SECOND
    assert result["resolutionComplete"] is True
    assert result["createMovieImportArgs"] is None


@pytest.mark.parametrize("value, reason", [
    (None, "not_found"), ([], "not_found"),
    ([movie()], "invalid_lookup_response"),
    (movie(SECOND), "imdb_identity_mismatch"),
    (movie(tmdb_id=0), "invalid_lookup_response"),
    (RuntimeError("secret response"), "lookup_failed"),
])
def test_unresolved_identity_suppresses_entire_batch(fixture, value, reason):
    module, client = fixture
    client.lookups = {FIRST: value, THIRD: movie(THIRD, 28)}
    result = preview(module, [FIRST, THIRD])
    assert result["resolutionComplete"] is False
    assert result["counts"]["new"] == 1
    assert result["unresolved"] == [{"imdbId": FIRST, "reason": reason}]
    assert result["createMovieImportArgs"] is None
    assert "secret" not in str(result)


def test_distinct_imdb_ids_resolving_to_one_new_tmdb_are_not_silently_merged(fixture):
    module, client = fixture
    client.lookups = {FIRST: movie(), SECOND: movie(SECOND)}
    result = preview(module, [FIRST, SECOND])
    assert result["unresolved"] == [{"imdbId": SECOND, "reason": "duplicate_tmdb_identity"}]
    assert result["createMovieImportArgs"] is None


@pytest.mark.parametrize("ids, options", [
    ([], {}), ([FIRST] * 101, {}), (["bad"], {}), ([FIRST + " "], {}), (FIRST, {}),
    ([FIRST], {"root_folder_path": ""}), ([FIRST], {"quality_profile_id": True}),
    ([FIRST], {"quality_profile_id": 0}), ([FIRST], {"monitored": "true"}),
])
def test_invalid_input_fails_before_service_reads(fixture, ids, options):
    module, client = fixture
    with pytest.raises(ValueError):
        preview(module, ids, **options)
    assert client.calls == []


@pytest.mark.parametrize("root, profile", [("/unknown", 2), ("/movies", 3)])
def test_unknown_library_settings_fail_before_identity_lookups(fixture, root, profile):
    module, client = fixture
    with pytest.raises(ValueError):
        preview(module, [FIRST], root_folder_path=root, quality_profile_id=profile)
    assert not any(endpoint == "movie/lookup/imdb" for endpoint, _ in client.calls)


def test_inaccessible_root_rejected(fixture):
    module, client = fixture
    client.roots[0]["accessible"] = False
    with pytest.raises(ValueError, match="accessible"):
        preview(module, [FIRST])


def test_lookup_deadline_reports_unresolved_without_starting_new_requests(fixture, monkeypatch):
    module, client = fixture
    monkeypatch.setattr(module, "_LOOKUP_BUDGET_SECONDS", 0)
    result = preview(module, [FIRST])
    assert result["unresolved"] == [{"imdbId": FIRST, "reason": "lookup_deadline"}]
    assert result["createMovieImportArgs"] is None
    assert not any(endpoint == "movie/lookup/imdb" for endpoint, _ in client.calls)


def test_lookup_concurrency_never_exceeds_six(fixture, monkeypatch):
    module, client = fixture
    original = client.get
    active = 0
    peak = 0
    lock = threading.Lock()
    ids = [f"tt{1000000 + index}" for index in range(20)]
    client.lookups = {imdb_id: movie(imdb_id, index + 1) for index, imdb_id in enumerate(ids)}

    def get(endpoint, params=None):
        nonlocal active, peak
        if endpoint != "movie/lookup/imdb":
            return original(endpoint, params)
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(0.01)
            return original(endpoint, params)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(client, "get", get)
    assert preview(module, ids)["resolutionComplete"] is True
    assert 1 < peak <= 6


def test_preview_catalog_and_loaded_class_are_read(fixture):
    del fixture
    name = "radarr.preview_imdb_import"
    assert tool_catalog.get_catalog(refresh=True)[name].tool_class == "read"
    assert ensure_tool_loaded(name).tool_class == "read"
