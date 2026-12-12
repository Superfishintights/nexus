from unittest.mock import Mock, call

from nexus_tools_jira import get_issue_status as api


def test_status_reads_only_requested_field_and_transitions(monkeypatch):
    request = Mock(side_effect=[{"fields": {"status": {"name": "Done"}}}, {"transitions": []}])
    monkeypatch.setattr(api, "get_client", lambda: Mock(_make_request=request))
    result = api.get_issue_status("PROJ-123")
    assert result["currentStatus"]["name"] == "Done"
    assert result["availableTransitions"] == []
    assert request.call_args_list == [call("issue/PROJ-123?fields=status"), call("issue/PROJ-123/transitions")]
