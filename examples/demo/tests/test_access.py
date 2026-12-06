import pytest
from app.access import can_read


def test_anonymous_users_are_refused():
    with pytest.raises(PermissionError):
        can_read(None, {})


def test_a_user_reads_a_live_document():
    assert can_read("ada", {}) is True


# Nothing tests an archived document, so the archived check is held in place
# by nothing. The gate reports it.
