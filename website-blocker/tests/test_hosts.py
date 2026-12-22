import os
import stat
import sys

import pytest

from blocker.hosts import (
    END_MARKER,
    START_MARKER,
    HostsManager,
    HostsPermissionError,
    strip_managed_block,
)

ORIGINAL = "127.0.0.1 localhost\n::1 localhost\n# my own entry\n10.0.0.5 intranet.local\n"


@pytest.fixture
def hosts_file(tmp_path):
    path = tmp_path / "hosts"
    path.write_text(ORIGINAL, encoding="utf-8")
    return path


def test_apply_adds_marked_block_with_www_and_ipv6(hosts_file):
    mgr = HostsManager(hosts_file)
    assert mgr.apply(["facebook.com"]) is True
    text = hosts_file.read_text()
    assert text.startswith(ORIGINAL)
    assert START_MARKER in text and END_MARKER in text
    for line in ("127.0.0.1 facebook.com", "127.0.0.1 www.facebook.com",
                 "::1 facebook.com", "::1 www.facebook.com"):
        assert line in text.splitlines()
    assert mgr.blocked_domains() == ["facebook.com"]


def test_apply_is_idempotent(hosts_file):
    mgr = HostsManager(hosts_file)
    mgr.apply(["a.com", "b.com"])
    first = hosts_file.read_text()
    assert mgr.apply(["b.com", "a.com"]) is False
    assert hosts_file.read_text() == first
    assert first.count(START_MARKER) == 1


def test_apply_replaces_previous_block(hosts_file):
    mgr = HostsManager(hosts_file)
    mgr.apply(["a.com", "b.com"])
    mgr.apply(["c.com"])
    assert mgr.blocked_domains() == ["c.com"]
    assert hosts_file.read_text().count(START_MARKER) == 1


def test_clear_restores_original_exactly(hosts_file):
    mgr = HostsManager(hosts_file)
    mgr.apply(["youtube.com"])
    assert mgr.clear() is True
    assert hosts_file.read_text() == ORIGINAL
    assert mgr.blocked_domains() == []


def test_user_lines_after_block_are_kept(hosts_file):
    mgr = HostsManager(hosts_file)
    mgr.apply(["a.com"])
    with open(hosts_file, "a") as fh:
        fh.write("192.168.1.10 nas.local\n")
    mgr.apply(["b.com"])
    lines = hosts_file.read_text().splitlines()
    assert "192.168.1.10 nas.local" in lines
    assert "10.0.0.5 intranet.local" in lines
    assert mgr.blocked_domains() == ["b.com"]


def test_backup_is_made_once_before_first_change(hosts_file):
    mgr = HostsManager(hosts_file)
    assert not mgr.backup_path.exists()
    mgr.apply(["a.com"])
    assert mgr.backup_path.read_text() == ORIGINAL
    mgr.apply(["b.com"])
    assert mgr.backup_path.read_text() == ORIGINAL  # not overwritten


def test_no_write_and_no_backup_when_nothing_changes(hosts_file):
    mgr = HostsManager(hosts_file)
    mtime = os.stat(hosts_file).st_mtime_ns
    assert mgr.apply([]) is False
    assert os.stat(hosts_file).st_mtime_ns == mtime
    assert not mgr.backup_path.exists()


def test_windows_line_endings_preserved(tmp_path):
    path = tmp_path / "hosts"
    path.write_bytes(b"127.0.0.1 localhost\r\n")
    mgr = HostsManager(path)
    mgr.apply(["a.com"])
    data = path.read_bytes()
    assert b"\r\n127.0.0.1 a.com\r\n" in data
    assert b"\n" not in data.replace(b"\r\n", b"")
    mgr.clear()
    assert path.read_bytes() == b"127.0.0.1 localhost\r\n"


def test_missing_file_is_created(tmp_path):
    mgr = HostsManager(tmp_path / "hosts")
    mgr.apply(["a.com"])
    assert mgr.blocked_domains() == ["a.com"]


def test_missing_end_marker_does_not_eat_user_lines():
    lines = [
        "127.0.0.1 localhost",
        START_MARKER,
        "127.0.0.1 a.com",
        "::1 a.com",
        "10.0.0.5 intranet.local",
    ]
    assert strip_managed_block(lines) == ["127.0.0.1 localhost", "10.0.0.5 intranet.local"]


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0,
                    reason="needs POSIX permissions and a non-root user")
def test_read_only_file_raises_permission_error(hosts_file):
    hosts_file.chmod(stat.S_IRUSR)
    mgr = HostsManager(hosts_file)
    assert mgr.can_write() is False
    with pytest.raises(HostsPermissionError):
        mgr.apply(["a.com"])
    assert hosts_file.read_text() == ORIGINAL
