"""Why a connection to the coordinator failed and what to do about it, in one place for `agent doctor` (its
fix, the window's "What to do"), the tolerant `agent start` of autostart and the worker's log line and last
error.

The macOS case (found 2026-12-26 on the worker mbp-intel, macOS 15): a farm agent started by launchd at login
got `OSError: [Errno 65] No route to host` on every try until the user allowed Python under System Settings >
Privacy & Security > Local Network, while the same start from a Terminal worked (Terminal had the permission).
The fix text then named only the address, the coordinator and the firewall. Everything here is a pure function
of an errno, a platform name and paths, so the darwin case is tested on any machine without touching the
network.
"""

import os
import re
import sys

BASE_FIX = "check the address, that the coordinator is running, and the firewall"

# The errnos macOS gives when its Local Network privacy check blocks a connection to the LAN, as seen on
# mbp-intel (65), plus its two siblings for an unreachable network or host. Literal macOS numbers
# (<sys/errno.h>: ENETUNREACH 51, EHOSTDOWN 64, EHOSTUNREACH 65), not this machine's errno module, so the
# darwin case is judged the same when the tests run on Linux (where EHOSTUNREACH is 113).
DARWIN_LOCAL_NETWORK_ERRNOS = {51: "ENETUNREACH", 64: "EHOSTDOWN", 65: "EHOSTUNREACH"}

SETTINGS_PATH = "System Settings > Privacy & Security > Local Network"


def current_platform():
    """sys.platform; a function so a scenario can stand in another operating system for the doctor."""
    return sys.platform


def errno_of(exc):
    """The errno of a failed connection, or None. An OSError usually carries it; asyncio's connect to a host
    with several addresses raises one with errno None whose message lists each try ("Multiple exceptions:
    [Errno 65] ..."), so the first "[Errno N]" in the message is used then."""
    value = getattr(exc, "errno", None)
    if isinstance(value, int):
        return value
    found = re.search(r"\[Errno (\d+)\]", str(exc))
    return int(found.group(1)) if found else None


def local_network_suspect(err, platform=None):
    """True when the errno `err` on `platform` (default: this one) may be macOS's Local Network permission."""
    return (platform or current_platform()) == "darwin" and err in DARWIN_LOCAL_NETWORK_ERRNOS


def python_names(paths):
    """The Pythons to name, each once, in order, with the file a symlink resolves to when it differs (a venv's
    python is a link to the interpreter that macOS lists in the Local Network settings)."""
    names = []
    seen = set()
    for p in paths:
        if not p or str(p) in seen:
            continue
        seen.add(str(p))
        real = os.path.realpath(str(p))
        names.append(str(p) if real == str(p) else f"{p} (the file {real})")
    return " and ".join(names)


def local_network_hint(pythons):
    """The sentence the fix gains on macOS: who needs the permission, where it is granted, the telltale."""
    return (
        "on macOS, an agent started by launchd (agent autostart, at login) also needs the Local Network "
        f"permission for the Python that runs it ({python_names(pythons)}): turn it on in {SETTINGS_PATH} "
        '(it may be listed as "Python"), then run `agent restart`; the telltale is that `agent start` from a '
        "Terminal works while the start at login fails with this error"
    )


def unreachable_fix(err, pythons, platform=None):
    """The doctor's fix for an unreachable coordinator: the base text, plus the macOS Local Network hint when
    the errno is one that permission gives."""
    if local_network_suspect(err, platform):
        return f"{BASE_FIX}; {local_network_hint(pythons)}"
    return BASE_FIX


def short_hint(err, python, platform=None):
    """A short form for the worker's last error and log line (agent status shows it), or "" when the errno is
    not a Local Network suspect. `python` is the interpreter that tried to connect."""
    if not local_network_suspect(err, platform):
        return ""
    return f"macOS: allow {python} under {SETTINGS_PATH} if this agent was started at login (agent doctor)"
