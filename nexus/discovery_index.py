"""Local text search over an already authorised, immutable view of the catalogue."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .tool_catalog import ToolSpec

# Vocabulary shared by every service. Preserve action distinctions (in
# particular, "get" versus "delete") and avoid expanding a synonym twice.
_FILLER = frozenset("""
a about after again already am an and any are as at be been before both by can could
did do does during either every for from had has have how i if in into is it its just
let like me much my of on one or our out over please so some still tell that
the their them then there these they this those through to use using was we were
what when where whether which while who will with would you your s t
""".split())
_READ = frozenset("check display fetch find get inspect list look query read retrieve search show view".split())
_CHANGE = frozenset("""
add archive assign cancel change clear close complete copy create delete disable download
edit enable insert invite mark merge move open patch pause post publish put remove rename
replace reset restart restore resume retry run save schedule send set share start stop
submit sync trash unmonitor update upload write
""".split())
_SPELLING = {
    "cookies": "cookie", "movies": "movie", "films": "movie", "film": "movie", "shows": "series", "series": "series",
    "status": "status", "statuses": "status", "news": "news", "history": "history",
    "played": "play", "playing": "play", "plays": "play", "latest": "recent", "recently": "recent",
    "watched": "watch", "watching": "watch", "streaming": "stream", "saved": "save",
    "archived": "archive", "surrounding": "surround", "airing": "air",
    "listening": "listen", "closed": "close", "completed": "complete",
    "finished": "finish", "stopped": "stop", "running": "run", "started": "start",
    "monitoring": "monitor", "files": "file", "configuration": "config",
    "configured": "config", "paged": "page", "pagination": "page", "currently": "current",
    "bodies": "body", "replies": "reply", "addresses": "address", "matches": "match",
    "minutes": "minute", "sent": "send", "words": "word", "users": "user",
    "added": "add", "grouped": "group", "covered": "coverage", "changed": "change", "deleted": "delete", "failed": "fail",
}
_GROUPS = (
    "activity active session stream current online", "history previous past last log",
    "recent latest last new", "queue pending waiting backlog", "movie cinema",
    "archive retain backup", "version revision", "conversation chat discussion message",
    "surround context adjacent around side", "range coverage span year extent",
    "health healthy status up", "execution run", "retry rerun", "air schedule calendar",
    "availability freebusy busy", "duplicate copy", "warning alert notification",
    "search find lookup query", "list enumerate browse", "get retrieve fetch read",
    "remove delete trash", "create insert add", "edit update patch modify change",
    "workflow automation", "job task", "issue ticket", "member user", "bucket column lane",
    "subtitle caption", "missing wanted need waiting", "book title", "file document",
    "progress position resume halfway", "finish complete history", "text wording content",
    "arrival add landed recent", "bookmark save link", "account profile", "open undone incomplete unfinished",
    "change revision", "draft unsent", "time timestamp date", "space storage disk", "stream watch play playback",
    "sheet spreadsheet cell", "slide presentation deck", "message mail email", "balance money",
    "tag label", "page offset limit", "application app", "status state", "details detail inspect",
)
_RELATED: dict[str, set[str]] = defaultdict(set)
for _group in _GROUPS:
    _members = set(_group.split())
    for _member in _members:
        _RELATED[_member].update(_members - {_member})

# Soft routing. A service name is evidence, never a filter or an access grant.
_DOMAINS = {
    "agent_memory": "memory remember recall",
    "audiobookshelf": "audiobook listen podcast",
    "bazarr": "subtitle caption",
    "chaptarr": "ebook author book",
    "chat_history": "cross platform chat",
    "gocardless": "bank banking",
    "google_calendar": "calendar event appointment",
    "google_docs": "document docs",
    "google_drive": "drive",
    "google_forms": "form",
    "google_gmail": "gmail email",
    "google_people": "contact",
    "google_sheets": "spreadsheet cell sheet",
    "google_slides": "presentation deck slide",
    "gramps": "genealogy ancestor relative",
    "homeassistant": "house light lamp sensor switch thermostat temperature",
    "jira": "issue ticket",
    "karakeep": "bookmark",
    "messenger_archive": "messenger facebook",
    "n8n": "workflow automation",
    "nzbget": "nzb usenet",
    "phone_notifications": "phone notification",
    "playtomic": "padel court",
    "portainer": "docker container",
    "prowlarr": "indexer",
    "qbittorrent": "torrent",
    "radarr": "movie",
    "sabnzbd": "usenet nzb",
    "shopping": "amazon asin retailer product",
    "sonarr": "tv series episode season",
    "starling": "bank banking",
    "tautulli": "plex playback",
    "vaultwarden": "vault password",
    "vikunja": "kanban",
    "waha": "whatsapp",
    "web": "browser research website",
    "whatsapp_archive": "whatsapp",
}
_COMPOUNDS = {
    "diskspace": "disk space", "freebusy": "free busy", "healthcheck": "health check",
    "airdate": "air date", "listgroups": "list groups", "homeassistant": "home assistant",
    "filename": "file name", "username": "user name", "webpage": "web page",
    "webhook": "web hook", "timeentry": "time entry", "timeentries": "time entries",
    "filepath": "file path", "watchlist": "watch list", "readonly": "read only",
    "qualityprofile": "quality profile", "rootfolder": "root folder",
    "episodefile": "episode file", "moviefile": "movie file",
}
_WORD = re.compile(r"[^\W_]+")
_PARAM = re.compile(r"(?:^|[(,])\s*\*{0,2}([A-Za-z_]\w*)\s*(?=[:,=)])")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")


def _stem(word: str) -> str:
    if word in _SPELLING:
        return _SPELLING[word]
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _words(text: str) -> set[str]:
    result = set()
    for word in _WORD.findall(_CAMEL.sub(" ", text).casefold()):
        result.add(_stem(word))
        if word in _COMPOUNDS:
            result.update(_stem(w) for w in _COMPOUNDS[word].split())
    return result - _FILLER


@dataclass(frozen=True, slots=True)
class _Entry:
    name: str
    namespace: str
    operation: str
    action: str
    nouns: frozenset[str]
    terms: dict[str, int]
    kind: str
    home: bool
    collection: bool
    grouping: tuple


def _entry(spec: ToolSpec) -> _Entry:
    namespace, _, operation = spec.name.casefold().rpartition(".")
    action = "list" if operation.startswith("list") else operation.split("_", 1)[0]
    nouns = _words(operation)
    if action in _READ | _CHANGE:
        nouns.discard(action)
    for word in operation.split("_"):
        if word in _COMPOUNDS:
            nouns.discard(word)
    terms = {}
    for weight, words in (
        (2, _words(" ".join(spec.examples)[:240])),
        (4, _words(" ".join(_PARAM.findall(spec.signature)))),
        (6, _words(spec.description[:360])),
        (8, _words(spec.description.partition(". ")[0][:150])),
        (9, _words(_DOMAINS.get(namespace, ""))),
        (10, _words(operation)),
        (16, nouns),
        (18, _words(namespace)),
    ):
        for word in words:
            terms[word] = weight
    home = spec.module.partition(".")[0] == "nexus_tools_" + namespace
    plural = operation.endswith("s") and not operation.endswith(("ss", "us", "is", "series"))
    grouping = (operation, spec.module, spec.description, spec.signature, spec.tool_class)
    return _Entry(spec.name, namespace, operation, action, frozenset(nouns), terms, spec.tool_class,
                  home, action == "list" or plural, grouping)


def _intent(text: str) -> str:
    # A request to inspect a change is different from a request to make it.
    for word in _WORD.findall(text.casefold()):
        if word in _READ or word in {"what", "when", "which", "who", "without", "whether"}:
            return "read"
        if word in _CHANGE:
            return word
    return ""


class Index:
    """Inverted postings with no top-k cutoff, shared only by equivalent visible views."""

    def __init__(self, specs: tuple[ToolSpec, ...]):
        self.entries = [_entry(s) for s in specs]
        self.postings = defaultdict(list)
        # Keep names and low-signal metadata searchable without letting a
        # generated example displace matches in the operation's contract.
        self.literal = tuple(" ".join((spec.name, spec.module, spec.description, *spec.examples)).casefold()
                             for spec in specs)
        self.repeated = len({row.grouping for row in self.entries}) < len(specs)
        self.services = {word for row in self.entries for word in row.namespace.split("_")
                         if word not in {"archive", "history", "google", "agent"}}
        for i, entry in enumerate(self.entries):
            for term in entry.terms:
                self.postings[term].append(i)

    def scores(self, query: str, expansions: dict[str, float]) -> dict[int, int]:
        words = _words(query) - {"show", "please"}
        intent = _intent(query)
        tokens = _WORD.findall(query.casefold())
        plural = any(w.endswith("s") and _stem(w) != w and w not in _FILLER for w in tokens)
        # Negated arguments ("without attachments") are not requested operations.
        negative = set(re.findall(r"\b(?:no|without|excluding|avoid)\s+(\w+)", query))
        words.difference_update(_stem(w) for w in negative)
        if re.search(r"\blook(?:ed|ing)?\s+up\b", query):
            words.add("lookup")
        if re.search(r"\blook(?:ed|ing)?\s+for\b", query):
            words.add("search")
        if words & {"air", "schedule", "agenda"}:
            words.add("calendar")
        if words & {"arrival", "landed"}:
            words.update(("recent", "add"))
        playback = words & {"stream", "play", "watch", "playback"}
        if playback:
            if words & {"active", "current", "now", "live", "who", "anyone"} or "who" in tokens:
                words.add("activity")
            elif words & {"past", "last", "recent", "previous", "yesterday"} and "add" not in words:
                words.add("history")
        if words & {"last", "first", "next"} and any(w.isdecimal() for w in tokens):
            words.add("page")
        if words & {"search", "find", "lookup"}:
            words.add("search")
        weights = {word: 10 for word in words}
        for word in words:
            for related in _RELATED.get(word, ()):
                weights.setdefault(related, 5)
        for word, weight in expansions.items():
            if word not in _FILLER and word not in {"get", "list", "show", "fetch"} and word not in negative:
                weights.setdefault(word, round(weight * 5))
        candidates = set()
        for word in weights:
            candidates.update(self.postings.get(word, ()))
        # A tool whose name starts with the literal query also participates
        # in scoring. Include it even if another tool has a whole-word hit.
        if " " not in query:
            candidates.update(i for i, row in enumerate(self.entries) if query in row.name.casefold())

        goals = words & {"activity", "history", "search", "lookup", "page", "calendar"}

        def score(i: int) -> int:
            row = self.entries[i]
            terms = row.terms
            name = row.name.casefold()
            if name == query:
                return 1000000
            points = sum(terms[w] * weights[w] for w in terms.keys() & weights.keys())
            if row.namespace and row.namespace in words:
                points += 260
            if name.startswith(query) or row.operation == query:
                points += 210
            elif query in name:
                points += 60
            # An explicit action or temporal goal matters more than incidental
            # words in a long name (e.g. historical statistics versus playback).
            for concept in goals:
                if concept in row.nouns:
                    points += 96
            if row.kind == "read":
                points += 172 if intent == "read" else 92 if not intent else 0
                if row.collection and plural:
                    points += 48
                if row.action == "list" and (plural or words & {"list", "history"}):
                    points += 18
                if row.action in ("find", "lookup", "search") and "search" in words:
                    points += 60
            elif intent and intent != "read":
                points += 110 if row.action == intent else 22
            points -= 32 * len(row.nouns - weights.keys())
            if row.operation.startswith(row.action + "_" + row.action + "_"):
                points -= 15
            if playback and "history" in words and {"recent", "add"} <= row.nouns:
                points -= 160
            if "history" in words and row.nouns == {"history"}:
                points += 65
            # Reward covering several distinct services in a cross-service request.
            if len(named) > 1 and named <= terms.keys():
                points += 145 * len(named)
            if row.home:
                points += 8
            return max(2, points + 1000)

        named = words & self.services
        result = {i: score(i) for i in candidates}
        for i, text in enumerate(self.literal):
            if i not in result and query in text:
                result[i] = 1
        return result

    def ranked(self, query: str, expansions: dict[str, float]) -> list[int]:
        scores = self.scores(query, expansions)
        ranked = sorted(scores, key=lambda i: (-scores[i], self.entries[i].name))
        if not self.repeated:
            return ranked
        # Mirrored routes should not fill a page. Keep them accessible,
        # with their own namespace, identity, pagination and eligibility.
        seen, first, rest = set(), [], []
        for i in ranked:
            key = self.entries[i].grouping
            (rest if key in seen else first).append(i)
            seen.add(key)
        return first + rest


@lru_cache(maxsize=4)
def index_for(specs: tuple[ToolSpec, ...]) -> Index:
    return Index(specs)
