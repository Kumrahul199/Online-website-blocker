"""Read and write the app's managed section of the hosts file.

The app only ever touches lines between its own start and end markers, so
anything the user (or another tool) put in the hosts file is left alone.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Iterable, List

START_MARKER = "# >>> website-blocker start (managed by Website Blocker - do not edit) >>>"
END_MARKER = "# <<< website-blocker end <<<"
REDIRECT_V4 = "127.0.0.1"
REDIRECT_V6 = "::1"
BACKUP_SUFFIX = ".website-blocker.bak"


class HostsPermissionError(PermissionError):
    """The hosts file cannot be written without admin/root rights."""


def default_hosts_path() -> Path:
    if platform.system() == "Windows":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        return Path(root) / "System32" / "drivers" / "etc" / "hosts"
    return Path("/etc/hosts")


def _is_managed_entry(line: str) -> bool:
    parts = line.split()
    return len(parts) == 2 and parts[0] in (REDIRECT_V4, REDIRECT_V6)


def strip_managed_block(lines: List[str]) -> List[str]:
    """Return ``lines`` without the app's block.

    If the end marker is missing (file edited by hand or a crash), only the
    start marker and the redirect lines directly under it are removed, so
    user entries further down are never lost.
    """
    out: List[str] = []
    i = 0
    while i < len(lines):
        if lines[i].strip() != START_MARKER:
            if lines[i].strip() != END_MARKER:  # stray end marker
                out.append(lines[i])
            i += 1
            continue
        try:
            end = next(
                j for j in range(i + 1, len(lines)) if lines[j].strip() == END_MARKER
            )
            i = end + 1
        except StopIteration:
            i += 1
            while i < len(lines) and _is_managed_entry(lines[i]):
                i += 1
    # Drop blank lines we left dangling at the end of the file.
    while out and not out[-1].strip():
        out.pop()
    return out


def build_block(domains: Iterable[str]) -> List[str]:
    lines = [START_MARKER]
    for domain in sorted(set(domains)):
        for host in (domain, f"www.{domain}"):
            lines.append(f"{REDIRECT_V4} {host}")
            lines.append(f"{REDIRECT_V6} {host}")
    lines.append(END_MARKER)
    return lines


class HostsManager:
    def __init__(self, path: Path, flush_dns: bool = False):
        self.path = Path(path)
        self.flush_dns = flush_dns

    @property
    def backup_path(self) -> Path:
        return self.path.with_name(self.path.name + BACKUP_SUFFIX)

    def _read(self):
        try:
            with open(self.path, "r", encoding="utf-8", newline="") as fh:
                text = fh.read()
        except FileNotFoundError:
            text = ""
        except PermissionError as exc:
            raise HostsPermissionError(str(exc)) from exc
        newline = "\r\n" if "\r\n" in text else "\n"
        return text.splitlines(), newline

    def can_write(self) -> bool:
        if self.path.exists():
            return os.access(self.path, os.W_OK)
        return os.access(self.path.parent, os.W_OK)

    def blocked_domains(self) -> List[str]:
        """Domains currently inside the managed block (without ``www.``)."""
        lines, _ = self._read()
        domains = set()
        inside = False
        for line in lines:
            if line.strip() == START_MARKER:
                inside = True
            elif line.strip() == END_MARKER:
                inside = False
            elif inside and _is_managed_entry(line):
                host = line.split()[1]
                domains.add(host[4:] if host.startswith("www.") else host)
        return sorted(domains)

    def apply(self, domains: Iterable[str]) -> bool:
        """Make the managed block contain exactly ``domains``.

        Returns True if the file changed. Domains must already be validated
        (see :func:`blocker.config.normalize_domain`).
        """
        domains = sorted(set(domains))
        lines, newline = self._read()
        new_lines = strip_managed_block(lines)
        if domains:
            if new_lines:
                new_lines.append("")
            new_lines.extend(build_block(domains))
        if new_lines == lines or (not lines and not new_lines):
            return False
        text = newline.join(new_lines) + newline if new_lines else ""
        self._backup_once()
        try:
            # Write in place (not rename) so the hosts file keeps its owner,
            # permissions and, on Windows, its ACLs.
            with open(self.path, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
        except PermissionError as exc:
            raise HostsPermissionError(str(exc)) from exc
        if self.flush_dns:
            flush_dns_cache()
        return True

    def clear(self) -> bool:
        return self.apply([])

    def _backup_once(self) -> None:
        if self.backup_path.exists() or not self.path.exists():
            return
        try:
            shutil.copy2(self.path, self.backup_path)
        except PermissionError as exc:
            raise HostsPermissionError(str(exc)) from exc


def flush_dns_cache() -> None:
    """Best effort: ask the OS to forget cached lookups of blocked sites."""
    system = platform.system()
    if system == "Darwin":
        commands = [["dscacheutil", "-flushcache"], ["killall", "-HUP", "mDNSResponder"]]
    elif system == "Windows":
        commands = [["ipconfig", "/flushdns"]]
    else:
        commands = [["resolvectl", "flush-caches"]]
    for cmd in commands:
        try:
            subprocess.run(cmd, check=False, capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
