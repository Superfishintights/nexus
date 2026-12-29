"""Runtime tool authorization policy for Nexus."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, FrozenSet, Iterable, Optional

from .env import get_setting

if TYPE_CHECKING:
    from .tool_catalog import ToolSpec


POLICY_MODE_ENV = "NEXUS_TOOL_POLICY_MODE"
POLICY_NAME_ENV = "NEXUS_TOOL_POLICY_NAME"
POLICY_PRESET_ENV = "NEXUS_TOOL_POLICY_PRESET"
ALLOWED_NAMESPACES_ENV = "NEXUS_ALLOWED_TOOL_NAMESPACES"
ALLOWED_TOOLS_ENV = "NEXUS_ALLOWED_TOOLS"
DENIED_TOOLS_ENV = "NEXUS_DENIED_TOOLS"
ALLOWED_CLASSES_ENV = "NEXUS_ALLOWED_TOOL_CLASSES"
DENIED_CLASSES_ENV = "NEXUS_DENIED_TOOL_CLASSES"
BATCH_READ_TOOLS_ENV = "NEXUS_BATCH_READ_TOOLS"

MODE_UNRESTRICTED = "unrestricted"
MODE_RESTRICTED = "restricted"

CLASS_READ = "read"
CLASS_WRITE = "write"
CLASS_DESTRUCTIVE = "destructive"
CLASS_ADMIN = "admin"
CLASS_UTILITY = "utility"

# Parallel execution is a separate decision from access to an individual tool.
# Keep this to reviewed local schema readers and simple status endpoints.
_DEFAULT_BATCH_READ_TOOLS = frozenset({
    "agent_memory.get_health", "agent_memory.get_ready",
    "chaptarr.get_api_schema", "chaptarr.get_api_operation",
    "radarr.get_system_status", "radarr.get_health", "radarr.get_ping",
    "radarr.get_diskspace", "radarr.get_queue_status",
    "sonarr.get_system_status", "sonarr.get_health", "sonarr.get_ping",
    "sonarr.get_diskspace", "sonarr.get_queue_status",
    "waha.get_health",
})


def _names(namespaces: str, operations: str) -> FrozenSet[str]:
    return frozenset(
        f"{namespace}.{operation}"
        for namespace in namespaces.split()
        for operation in operations.split()
    )


# Legacy packs predate explicit tool_class declarations. Only these reviewed
# names can satisfy a class/namespace grant from their inferred effect. New
# tools should declare tool_class on the decorator. Never match by prefix.
_REVIEWED_READS = (
    _DEFAULT_BATCH_READ_TOOLS
    | _names("sonarr radarr", """
        get_autotagging get_autotagging_by_id get_autotagging_schema get_blocklist get_calendar
        get_command get_command_by_id get_config_downloadclient get_config_downloadclient_by_id
        get_config_host get_config_host_by_id get_config_indexer get_config_indexer_by_id
        get_config_mediamanagement get_config_mediamanagement_by_id get_config_naming
        get_config_naming_by_id get_config_naming_examples get_config_ui get_config_ui_by_id
        get_customfilter get_customfilter_by_id get_customformat get_customformat_by_id
        get_customformat_schema get_delayprofile get_delayprofile_by_id get_diskspace
        get_downloadclient get_downloadclient_by_id get_downloadclient_schema get_filesystem
        get_filesystem_mediafiles get_filesystem_type get_health get_history get_history_since
        get_indexer get_indexer_by_id get_indexer_schema get_indexerflag get_language
        get_language_by_id get_localization get_localization_language get_log get_log_file
        get_log_file_by_filename get_log_file_update get_log_file_update_by_filename
        get_metadata get_metadata_by_id get_metadata_schema get_notification
        get_notification_by_id get_notification_schema get_parse get_ping get_qualitydefinition
        get_qualitydefinition_by_id get_qualitydefinition_limits get_qualityprofile
        get_qualityprofile_by_id get_qualityprofile_schema get_queue get_queue_details
        get_queue_status get_release get_releaseprofile get_releaseprofile_by_id
        get_remotepathmapping get_remotepathmapping_by_id get_rename get_rootfolder
        get_rootfolder_by_id get_system_routes get_system_routes_duplicate get_system_status
        get_system_task get_system_task_by_id get_tag get_tag_by_id get_tag_detail
        get_tag_detail_by_id get_update get_wanted_cutoff get_wanted_missing head_ping
    """)
    | _names("sonarr", """
        get_calendar_by_id get_episode get_episode_by_id get_episodefile get_episodefile_by_id
        get_history_series get_languageprofile_by_id get_localization_by_id
        get_mediacover_by_series_id_by_filename get_series get_series_by_id
        get_series_by_id_folder get_series_lookup get_wanted_cutoff_by_id
        get_wanted_missing_by_id
    """)
    | _names("radarr", """
        get_alttitle get_alttitle_by_id get_blocklist_movie get_collection get_collection_by_id
        get_config_metadata get_config_metadata_by_id get_credit get_credit_by_id
        get_exclusions_by_id get_exclusions_paged get_extrafile get_history_movie get_imdb_list
        get_importlist get_importlist_by_id get_importlist_movie get_importlist_schema
        get_mediacover_by_movie_id_by_filename get_movie get_movie_by_id get_movie_by_id_folder
        get_movie_lookup get_movie_lookup_imdb get_movie_lookup_tmdb get_moviefile
        get_moviefile_by_id
    """)
    | _names("tautulli", """
        get_activity get_arnold get_get_activity get_get_children_metadata
        get_get_collections_table get_get_concurrent_streams_by_stream_type get_get_date_formats
        get_get_export_fields get_get_exports_table get_get_geoip_lookup get_get_history
        get_get_home_stats get_get_item_user_stats get_get_item_watch_time_stats
        get_get_libraries get_get_libraries_table get_get_library get_get_library_media_info
        get_get_library_names get_get_library_user_stats get_get_library_watch_time_stats
        get_get_logs get_get_metadata get_get_new_rating_keys get_get_newsletter_config
        get_get_newsletter_log get_get_newsletters get_get_notification_log
        get_get_notifier_config get_get_notifier_parameters get_get_notifiers
        get_get_old_rating_keys get_get_playlists_table get_get_plays_by_date
        get_get_plays_by_dayofweek get_get_plays_by_hourofday get_get_plays_by_source_resolution
        get_get_plays_by_stream_resolution get_get_plays_by_stream_type
        get_get_plays_by_top_10_platforms get_get_plays_by_top_10_users get_get_plays_per_month
        get_get_plex_log get_get_pms_update get_get_recently_added get_get_server_friendly_name
        get_get_server_id get_get_server_identity get_get_server_info get_get_server_list
        get_get_server_pref get_get_servers_info get_get_settings get_get_stream_data
        get_get_stream_type_by_top_10_platforms get_get_stream_type_by_top_10_users
        get_get_synced_items get_get_tautulli_info get_get_user get_get_user_ips
        get_get_user_logins get_get_user_names get_get_user_player_stats
        get_get_user_watch_time_stats get_get_users get_get_users_table get_get_whois_lookup
        get_history get_libraries get_library_names get_server_info get_status get_users
    """)
    | _names("n8n", """
        generate_audit get_credential_schema get_credentials get_data_table get_data_table_rows
        get_execution get_execution_tags get_executions get_projects get_tag get_tags get_user
        get_users get_variables get_workflow get_workflow_tags get_workflow_version
        get_workflows list_data_tables list_project_users
    """)
    | _names("waha", """
        get_chats_overview get_contact get_group get_group_participants get_health get_me
        get_message get_messages get_phone_number_by_lid get_poll_votes get_presence get_session
        list_chats list_contacts list_sessions
    """)
    | _names("agent_memory", """
        get_health get_ready list_memories recall
    """)
    | _names("jira", """
        get_issue_status
    """)
)
# Ordinary library, workflow, table and tag edits. Avoid arbitrary command
# dispatch, system configuration, account administration and activation.
_REVIEWED_WRITES = (
    _names("sonarr radarr", """
        create_autotagging create_customfilter create_customformat create_delayprofile
        create_history_failed_by_id create_qualityprofile create_queue_grab_bulk
        create_queue_grab_by_id create_release create_release_push create_releaseprofile
        create_rootfolder create_tag update_autotagging_by_id update_customfilter_by_id
        update_customformat_bulk update_customformat_by_id update_delayprofile_by_id
        update_delayprofile_reorder_by_id update_qualitydefinition_by_id
        update_qualitydefinition_update update_qualityprofile_by_id update_releaseprofile_by_id
        update_tag_by_id
    """)
    | _names("sonarr", """
        create_seasonpass create_series update_episode_by_id update_episode_monitor
        update_episodefile_bulk update_episodefile_by_id update_episodefile_editor
        update_series_by_id update_series_editor
    """)
    | _names("radarr", """
        create_exclusions create_exclusions_bulk create_movie update_collection
        update_collection_by_id update_exclusions_by_id update_movie_by_id update_movie_editor
        update_moviefile_bulk update_moviefile_by_id
    """)
    | _names("tautulli", """
        create_export_metadata create_notify create_notify_newsletter create_notify_recently_added
        update_edit_library update_edit_user update_update_metadata_details
    """)
    | _names("n8n", """
        add_node create_data_table create_project create_tag create_variable insert_data_table_rows
        retry_execution update_data_table update_data_table_rows update_execution_tags update_project
        update_tag update_variable update_workflow_tags upsert_data_table_row
    """)
)

_ADMIN_TOKENS = {
    "activate",
    "backup",
    "deactivate",
    "import",
    "logout",
    "pull_source_control",
    "refresh",
    "register",
    "restart",
    "restore",
    "shutdown",
    "stop",
    "terminate",
}
_WRITE_PREFIXES = {
    "add",
    "change",
    "create",
    "insert",
    "retry",
    "set",
    "transfer",
    "update",
    "upsert",
}


class ToolAccessError(PermissionError):
    """Raised when a tool is blocked by the active policy."""


def _csv_to_frozenset(value: Optional[str]) -> FrozenSet[str]:
    if not value:
        return frozenset()
    return frozenset(item.strip() for item in value.split(",") if item.strip())


def is_batch_read(name: str, spec: ToolSpec) -> bool:
    """Check an already authorized canonical tool against the exact batch list.

    A configured list replaces the defaults. No aliases, wildcards or guessed
    effects qualify, even if the active policy permits the individual call.
    """
    if name != spec.name or spec.alias_of is not None or spec.tool_class != CLASS_READ:
        return False
    configured = get_setting(BATCH_READ_TOOLS_ENV)
    names = _csv_to_frozenset(configured) if configured else _DEFAULT_BATCH_READ_TOOLS
    return name in names and (not spec.class_inferred or name in _REVIEWED_READS)


def classify_tool_name(name: str) -> str:
    """Infer a coarse safety class from the canonical tool name."""

    if name in _REVIEWED_READS:
        return CLASS_READ
    base = name.split(".", 1)[-1]
    if base.startswith("delete_"):
        return CLASS_DESTRUCTIVE
    if any(token in base for token in _ADMIN_TOKENS):
        return CLASS_ADMIN
    if any(base.startswith(prefix + "_") for prefix in _WRITE_PREFIXES):
        return CLASS_WRITE
    return CLASS_READ


@dataclass(frozen=True)
class ToolPolicy:
    """Server-wide policy applied to discovery and tool loading."""

    name: str = MODE_UNRESTRICTED
    mode: str = MODE_UNRESTRICTED
    allowed_namespaces: FrozenSet[str] = frozenset()
    allowed_tools: FrozenSet[str] = frozenset()
    denied_tools: FrozenSet[str] = frozenset()
    allowed_classes: FrozenSet[str] = frozenset()
    denied_classes: FrozenSet[str] = frozenset()

    denied_namespaces: FrozenSet[str] = frozenset()
    allow_all: bool = False

    def __post_init__(self) -> None:
        if self.mode not in {MODE_UNRESTRICTED, MODE_RESTRICTED}:
            raise ValueError(f"Unknown Nexus tool policy mode: {self.mode}")

    @property
    def is_restricted(self) -> bool:
        return self.mode == MODE_RESTRICTED

    def check_canonical(
        self,
        canonical_name: str,
        *,
        namespace: str,
        tool_class: str,
        class_inferred: bool = False,
    ) -> bool:
        """Return True when a canonical tool is allowed."""

        if not self.is_restricted:
            return True
        if canonical_name in self.denied_tools or namespace in self.denied_namespaces:
            return False
        if tool_class in self.denied_classes:
            return False
        if self.allow_all:
            return True
        # Each configured dimension narrows the grant. A namespace match
        # must never bypass a read-only constraint, or vice versa.
        if not (self.allowed_namespaces or self.allowed_tools or self.allowed_classes):
            return False
        if self.allowed_namespaces and namespace not in self.allowed_namespaces:
            return False
        if self.allowed_tools and canonical_name not in self.allowed_tools:
            return False
        if self.allowed_classes and tool_class not in self.allowed_classes:
            return False
        if not class_inferred:
            return True
        # A grant by exact name alone remains valid for a legacy tool. Class
        # constraints require matching evidence, even alongside a named grant.
        if self.allowed_tools and not (self.allowed_classes or self.denied_classes):
            return True
        return (
            tool_class == CLASS_READ and canonical_name in _REVIEWED_READS
        ) or (
            tool_class == CLASS_WRITE and canonical_name in _REVIEWED_WRITES
        )

    def assert_canonical_allowed(
        self,
        canonical_name: str,
        *,
        namespace: str,
        tool_class: str,
        class_inferred: bool = False,
    ) -> None:
        if self.check_canonical(
            canonical_name,
            namespace=namespace,
            tool_class=tool_class,
            class_inferred=class_inferred,
        ):
            return
        raise ToolAccessError(
            f"Tool '{canonical_name}' is not permitted by the active Nexus tool policy"
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "mode": self.mode,
            **({"deniedNamespaces": sorted(self.denied_namespaces)} if self.denied_namespaces else {}),
            **({"allowAll": True} if self.allow_all else {}),
            "allowedNamespaces": sorted(self.allowed_namespaces),
            "allowedTools": sorted(self.allowed_tools),
            "deniedTools": sorted(self.denied_tools),
            "allowedClasses": sorted(self.allowed_classes),
            "deniedClasses": sorted(self.denied_classes),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> "ToolPolicy":
        return cls(
            name=str(payload.get("name", MODE_UNRESTRICTED)),
            mode=str(payload.get("mode", MODE_UNRESTRICTED)),
            allow_all=payload.get("allowAll") is True,
            denied_namespaces=frozenset(str(v) for v in payload.get("deniedNamespaces", [])),
            allowed_namespaces=frozenset(str(v) for v in payload.get("allowedNamespaces", [])),
            allowed_tools=frozenset(str(v) for v in payload.get("allowedTools", [])),
            denied_tools=frozenset(str(v) for v in payload.get("deniedTools", [])),
            allowed_classes=frozenset(str(v) for v in payload.get("allowedClasses", [])),
            denied_classes=frozenset(str(v) for v in payload.get("deniedClasses", [])),
        )


def policy_from_preset(name: str) -> ToolPolicy:
    normalized = name.strip().lower()
    if normalized in {"", MODE_UNRESTRICTED}:
        return ToolPolicy(name=MODE_UNRESTRICTED, mode=MODE_UNRESTRICTED)
    if normalized == "plex-readonly":
        return ToolPolicy(
            name="plex-readonly",
            mode=MODE_RESTRICTED,
            allowed_namespaces=frozenset({"tautulli", "sonarr", "radarr"}),
            allowed_classes=frozenset({CLASS_READ}),
        )
    if normalized == "plex-safe-write":
        return ToolPolicy(
            name="plex-safe-write",
            mode=MODE_RESTRICTED,
            allowed_namespaces=frozenset({"tautulli", "sonarr", "radarr"}),
            allowed_classes=frozenset({CLASS_READ, CLASS_WRITE}),
            denied_classes=frozenset({CLASS_DESTRUCTIVE, CLASS_ADMIN}),
        )
    if normalized == "work-n8n":
        return ToolPolicy(
            name="work-n8n",
            mode=MODE_RESTRICTED,
            allowed_namespaces=frozenset({"n8n"}),
            allowed_classes=frozenset({CLASS_READ, CLASS_WRITE}),
            denied_classes=frozenset({CLASS_DESTRUCTIVE, CLASS_ADMIN}),
        )
    if normalized == "personal-admin":
        return ToolPolicy(name="personal-admin", mode=MODE_UNRESTRICTED)
    raise ValueError(f"Unknown Nexus tool policy preset: {name}")


def get_active_tool_policy(*, catalog=None) -> ToolPolicy:
    """Resolve combined server and caller grants on the supplied snapshot."""
    from .access import policy_for_request
    return policy_for_request(server_policy(), catalog=catalog)


def server_policy() -> ToolPolicy:
    preset = (get_setting(POLICY_PRESET_ENV) or "").strip()
    if preset:
        return policy_from_preset(preset)

    mode = (get_setting(POLICY_MODE_ENV) or MODE_UNRESTRICTED).strip().lower()
    if mode == MODE_UNRESTRICTED:
        return ToolPolicy(
            name=(get_setting(POLICY_NAME_ENV) or MODE_UNRESTRICTED).strip() or MODE_UNRESTRICTED,
            mode=MODE_UNRESTRICTED,
        )

    return ToolPolicy(
        name=(get_setting(POLICY_NAME_ENV) or MODE_RESTRICTED).strip() or MODE_RESTRICTED,
        mode=mode,
        allowed_namespaces=_csv_to_frozenset(get_setting(ALLOWED_NAMESPACES_ENV)),
        allowed_tools=_csv_to_frozenset(get_setting(ALLOWED_TOOLS_ENV)),
        denied_tools=_csv_to_frozenset(get_setting(DENIED_TOOLS_ENV)),
        allowed_classes=_csv_to_frozenset(get_setting(ALLOWED_CLASSES_ENV)),
        denied_classes=_csv_to_frozenset(get_setting(DENIED_CLASSES_ENV)),
    )


def namespace_for_tool(name: str) -> str:
    if "." not in name:
        return ""
    return name.split(".", 1)[0]


def unique_canonical_names(names: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        ordered.append(name)
    return ordered


__all__ = [
    "ALLOWED_CLASSES_ENV",
    "ALLOWED_NAMESPACES_ENV",
    "ALLOWED_TOOLS_ENV",
    "BATCH_READ_TOOLS_ENV",
    "CLASS_ADMIN",
    "CLASS_DESTRUCTIVE",
    "CLASS_READ",
    "CLASS_WRITE",
    "CLASS_UTILITY",
    "DENIED_CLASSES_ENV",
    "DENIED_TOOLS_ENV",
    "MODE_RESTRICTED",
    "MODE_UNRESTRICTED",
    "POLICY_MODE_ENV",
    "POLICY_NAME_ENV",
    "POLICY_PRESET_ENV",
    "ToolAccessError",
    "ToolPolicy",
    "classify_tool_name",
    "get_active_tool_policy",
    "is_batch_read",
    "namespace_for_tool",
    "policy_from_preset",
    "unique_canonical_names",
]
