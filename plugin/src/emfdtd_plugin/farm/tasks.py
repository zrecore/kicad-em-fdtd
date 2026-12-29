"""Task jobs (docs/farm.md, "Task jobs"): the source a submitter sends, how a worker unpacks it, and what
comes back.

Submitter side: the source is the checkout's HEAD plus every change in the working tree plus untracked files
that git does not ignore (a bare `git diff` misses new files), minus an exclude list of private paths and
minus nested repositories. It is built in a temporary git index (the person's own index, working tree and refs
are never touched), written as a tree object, and sent as one archive of that tree. The job records the base
revision, the tree id (git's own hash of exactly what was sent) and the SHA-256 of the binary patch from the
base to that tree, so a result says which source made it.

Worker side: the archive is unpacked by hand (regular files and folders only, every path checked to stay in
the tree; tarfile's extraction filters are not in Python 3.9). A job with a build name runs in a tree at a
fixed path whose build folder is kept between jobs, and files whose content did not change get back the time
stamp they had, so a build tool (Ninja, MSBuild) rebuilds only what changed. Everything but that build folder
is removed after the job (untracked files may be private). The declared outputs come back as one archive.
"""

import contextlib
import fnmatch
import gzip
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath

from . import config

# Never sent, whatever their git status (additive: the farm folder's task.json and --exclude add to it).
# portgap_controls.py: the user's private control script; settings.local.json: this machine's assistant
# permissions; .claude/worktrees/: other agents' checkouts (nested repositories, not this tree's content).
DEFAULT_EXCLUDES = (
    "scripts/antenna/portgap_controls.py",
    ".claude/settings.local.json",
    ".claude/worktrees/",
)
MAX_FILE_BYTES = (
    16 << 20
)  # a single file over this is refused (a stray capture, a binary): say so, send nothing
MAX_UNPACKED_BYTES = 2 << 30  # a worker refuses an archive that unpacks to more (a compression bomb)
MAX_UNPACKED_FILES = 200_000  # members of every kind (folders too: the 2026-12-28 resource audit, 1.4)
# The bytes tarfile may read between two members: the next header, with its pax or GNU long-name records and
# the padding of the member before it. tarfile reads such a record into memory whole, whatever size its header
# claims (a 48 MiB pax header from a peer was 48 MiB held); real ones are a few hundred bytes.
MAX_HEADER_BYTES = 1 << 20
MAX_OUTPUT_FILES = 10_000
GITLINK = "160000"  # a nested repository or submodule in a git index: its content is not this tree's
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()  # the patch hash of a job sent from a clean checkout
MANIFEST = "manifest.json"  # in a build's folder: {"build_dir", "files": {path: [sha256, mtime_ns]}}
STEP_LINE = "emfdtd-farm: step "  # how the runner marks each command in the log


class SourceError(Exception):
    """The source cannot be sent or unpacked; the message says why (and what to change)."""


# ---- submitter side ----------------------------------------------------------------------------------------


def _git(args, repo, env=None, data=None):
    """Run git in `repo` and return its stdout as bytes; SourceError with git's own words if it fails."""
    try:
        r = subprocess.run(
            ["git", *args], cwd=str(repo), env=env, input=data, capture_output=True, check=False, timeout=300
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise SourceError(f"git could not run: {e}") from None
    if r.returncode != 0:
        words = r.stderr.decode("utf-8", "replace").strip().splitlines()
        raise SourceError(f"git {args[0]} failed: {words[-1] if words else r.returncode}")
    return r.stdout


def find_repo(start="."):
    """The top folder of the git checkout that holds `start` (the person's working copy, not this tool's)."""
    top = _git(["rev-parse", "--show-toplevel"], Path(start).resolve()).decode().strip()
    return Path(top)


def excludes(extra=()):
    """The exclude list: DEFAULT_EXCLUDES, then the farm folder's task.json {"exclude": [...]}, then `extra`
    (each a path relative to the checkout; a trailing / means a folder, * ? [ ] are globs)."""
    out = list(DEFAULT_EXCLUDES)
    with contextlib.suppress(OSError, ValueError, AttributeError):
        more = json.loads((config.home() / "task.json").read_text()).get("exclude") or []
        out += [str(x) for x in more if isinstance(x, str) and x]
    out += [str(x) for x in extra if x]
    return list(dict.fromkeys(p.replace("\\", "/") for p in out))


def is_excluded(path, patterns):
    """True when the checkout-relative `path` (forward slashes) is one of `patterns`: a folder pattern
    ("a/b/") covers everything under it, a glob matches the whole path or its file name."""
    for p in patterns:
        if p.endswith("/"):
            if path == p[:-1] or path.startswith(p):
                return True
        elif (
            path == p
            or fnmatch.fnmatchcase(path, p)
            or ("/" not in p and fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], p))
        ):
            return True
    return False


def _not_ignored(patterns, repo, env):
    """The patterns git does not already ignore: an exclude pathspec that names an ignored file makes
    `git add` refuse ("Use -f"), and an ignored path is never added anyway. Globs are kept as they are."""
    out = []
    for p in patterns:
        if any(c in p for c in "*?["):
            out.append(p)
            continue
        r = subprocess.run(["git", "check-ignore", "-q", "--", p.rstrip("/")], cwd=str(repo), env=env,
                           capture_output=True)  # fmt: skip
        if r.returncode != 0:  # 0: ignored; 1: not ignored (or not there)
            out.append(p)
    return out


def _pathspec(patterns):
    """The exclude list as git pathspecs for `git add`, so an excluded folder is never even read."""
    out = []
    for p in patterns:
        if p.endswith("/"):
            out.append(":(exclude)" + p[:-1])
        elif any(c in p for c in "*?["):
            out.append(":(exclude,glob)" + p)
        else:
            out.append(":(exclude,literal)" + p)
    return out


def _split_z(data):
    """The NUL-separated names of a `git ... -z` listing."""
    return [x for x in data.decode("utf-8", "surrogateescape").split("\0") if x]


def _check_sizes(repo, env, patterns, max_file_bytes):
    """Refuse before git reads them: untracked and changed files over the size limit (so a stray 2 GB file is
    named, not hashed). Returns (the untracked paths the exclude list keeps out, the nested repositories):
    git lists an untracked folder that is a repository of its own (another checkout, a worktree) as "dir/";
    it is never added (its files are not this tree's, and `git add` fails on one without a commit)."""
    untracked = _split_z(_git(["ls-files", "-z", "--others", "--exclude-standard"], repo, env))
    changed = _split_z(_git(["diff", "--name-only", "-z", "HEAD"], repo, env))
    big, excluded, nested = [], [], []
    for rel in dict.fromkeys(untracked + changed):
        if is_excluded(rel.rstrip("/"), patterns):
            excluded.append(rel)
            continue
        if rel.endswith("/"):
            nested.append(rel)
            continue
        path = repo / rel
        with contextlib.suppress(OSError):
            if path.is_file() and path.stat().st_size > max_file_bytes:
                big.append(f"{rel} ({path.stat().st_size / (1 << 20):.1f} MB)")
    if big:
        raise SourceError(
            f"not sent: {len(big)} file(s) over the limit of {max_file_bytes / (1 << 20):g} MB per file: "
            + ", ".join(big[:10])
            + " (ignore them in .gitignore, exclude them with --exclude, or raise --max-file-mb)"
        )
    return excluded, nested


def pack_source(repo, dest, patterns=None, max_file_bytes=MAX_FILE_BYTES, max_total_bytes=None):
    """Write the job's source archive (gzip-compressed tar of the tree) to `dest`. Returns {"base", "tree",
    "patch_sha256", "files", "bytes", "paths", "excluded"}. SourceError when the checkout has no commit, a
    file is over `max_file_bytes`, or the archive is over `max_total_bytes`. Only a temporary index is written
    (and blob objects in the repository's object store, as `git add` makes)."""
    repo = Path(repo)
    patterns = excludes() if patterns is None else list(patterns)
    base = _git(["rev-parse", "--verify", "HEAD^{commit}"], repo).decode().strip()
    with tempfile.TemporaryDirectory(prefix="emfdtd-task-") as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        _git(["read-tree", "HEAD"], repo, env)
        excluded, nested = _check_sizes(repo, env, patterns, max_file_bytes)
        _git(["add", "-A", "--", ".", *_pathspec(_not_ignored(patterns + nested, repo, env))], repo, env)
        excluded += nested
        drop = []
        for line in _split_z(_git(["ls-files", "-s", "-z"], repo, env)):
            meta, _, rel = line.partition("\t")
            if meta.split(" ")[0] == GITLINK or is_excluded(rel, patterns):
                drop.append(rel)
        if drop:
            data = "".join(p + "\0" for p in drop).encode("utf-8", "surrogateescape")
            _git(["update-index", "--force-remove", "-z", "--stdin"], repo, env, data)
            excluded += drop
        tree = _git(["write-tree"], repo, env).decode().strip()
        patch = _git(
            ["-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false", "diff", "--cached", "--binary",
             "--full-index", "--no-renames", "--no-color", "--no-ext-diff", "HEAD"],
            repo, env,
        )  # fmt: skip
    paths, total = [], 0
    for line in _split_z(_git(["ls-tree", "-r", "-l", "-z", tree], repo)):
        meta, _, rel = line.partition("\t")
        size = meta.split()[3]
        if size.isdigit():
            total += int(size)
            if int(size) > max_file_bytes:
                raise SourceError(
                    f"not sent: {rel} is over the limit of {max_file_bytes / (1 << 20):g} MB per file"
                )
        paths.append(rel)
    _archive(repo, tree, dest)
    size = Path(dest).stat().st_size
    if max_total_bytes is not None and size > max_total_bytes:
        raise SourceError(
            f"not sent: the source archive is {size / (1 << 20):.1f} MB, over the input limit of "
            f"{max_total_bytes / (1 << 20):g} MB (exclude large files, or ask for a higher limit)"
        )
    return {
        "base": base, "tree": tree, "patch_sha256": hashlib.sha256(patch).hexdigest(), "files": len(paths),
        "bytes": total, "paths": paths, "excluded": sorted({x.rstrip("/") for x in excluded}),
    }  # fmt: skip


def _archive(repo, tree, dest):
    """`git archive` of the tree, gzip-compressed with a fixed time stamp (one tree gives the same bytes)."""
    proc = subprocess.Popen(
        ["git", "archive", "--format=tar", tree],
        cwd=str(repo),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        with open(dest, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
            shutil.copyfileobj(proc.stdout, gz, 1 << 20)
    finally:
        proc.stdout.close()
        err = proc.stderr.read().decode("utf-8", "replace").strip()
        proc.stderr.close()
        code = proc.wait()
    if code != 0:
        raise SourceError(f"git archive failed: {err or code}")


# ---- worker side: unpacking --------------------------------------------------------------------------------


def _member_path(name, keep_dir):
    """A tar member's path as a safe relative path (SourceError otherwise): no absolute path, drive, backslash
    or ".." part, and never inside the build folder kept between jobs (the worker's, not the source's)."""
    rel = name[2:] if name.startswith("./") else name
    rel = rel.rstrip("/")
    parts = rel.split("/")
    bad = (
        not rel or len(rel) > 1024 or "\\" in rel or ":" in rel or "\0" in rel
        or any(p in ("", ".", "..") for p in parts)
    )  # fmt: skip
    if bad:
        raise SourceError(f"the source holds a path that is not allowed: {name[:80]!r}")
    if keep_dir and parts[0] == keep_dir:
        raise SourceError(
            f"the source holds {keep_dir}/, the folder this build keeps between jobs: {name[:80]!r}"
        )
    return rel


class _Bounded:
    """The uncompressed archive as tarfile reads it, refusing (SourceError) a read past `limit` bytes from the
    start: extract_source moves the limit before each header and each member's data, so a header that claims
    more than MAX_HEADER_BYTES or data longer than its member is refused while it is read, before tarfile has
    gathered it in memory."""

    def __init__(self, raw):
        self.raw = raw
        self.pos = 0
        self.limit = 0

    def read(self, n=-1):
        """Up to `n` bytes (never more than the limit allows; SourceError past it)."""
        room = self.limit - self.pos
        if room <= 0:
            raise SourceError(
                f"the source holds a header over {MAX_HEADER_BYTES >> 10} KiB or a member longer than it says"
            )
        data = self.raw.read(room if n is None or n < 0 else min(n, room))
        self.pos += len(data)
        return data


def extract_source(archive, tree, keep_dir=None, manifest=None, max_bytes=MAX_UNPACKED_BYTES, now_ns=None):
    """Unpack the source archive into `tree` (which holds nothing but `keep_dir`, if anything). Only folders
    and regular files are made; a link, a device or an unsafe path is refused (SourceError). A file whose
    content has the SHA-256 recorded for its path in `manifest` ({path: [sha256, mtime_ns]}) gets that time
    stamp back; any other file gets the time of unpacking, so a build tool sees exactly the changed files as
    new. Returns the manifest of this tree.

    The archive comes from a peer, so it is read as a stream (tarfile's "r|" over our own gzip reader: the
    same as "r|gz", but the uncompressed bytes pass through _Bounded) and nothing grows with it: each member,
    folders included, counts toward MAX_UNPACKED_FILES; tarfile's list of the members it has read is emptied
    at each one (it keeps every member otherwise, even in stream mode); and the bytes read between members
    are capped at MAX_HEADER_BYTES (the 2026-12-28 resource audit, 1.4)."""
    tree = Path(tree)
    manifest = manifest or {}
    now_ns = time.time_ns() if now_ns is None else now_ns
    out, total, count = {}, 0, 0
    try:
        raw = gzip.open(str(archive), "rb")  # noqa: SIM115  (closed by the with below)
    except OSError as e:
        raise SourceError(f"the source archive cannot be read: {e}") from None
    with raw:
        bounded = _Bounded(raw)
        try:
            bounded.limit = MAX_HEADER_BYTES
            tar = tarfile.open(fileobj=bounded, mode="r|")  # noqa: SIM115  (closed by the with below)
            with tar:
                while True:
                    bounded.limit = bounded.pos + MAX_HEADER_BYTES
                    member = tar.next()
                    tar.members = []  # stream mode reads each member once: keep none of them
                    if member is None:
                        break
                    count += 1
                    if count > MAX_UNPACKED_FILES:
                        raise SourceError("the source unpacks to more than this worker allows")
                    if member.isdir():
                        (tree / _member_path(member.name, keep_dir)).mkdir(parents=True, exist_ok=True)
                        continue
                    if not member.isfile():
                        raise SourceError(
                            "the source holds a link or a special file, which is not unpacked: "
                            f"{member.name[:80]!r}"
                        )
                    rel = _member_path(member.name, keep_dir)
                    total += member.size
                    if total > max_bytes:
                        raise SourceError("the source unpacks to more than this worker allows")
                    # the member's data, plus what tarfile reads ahead (a record) before the next header
                    bounded.limit = bounded.pos + member.size + tarfile.RECORDSIZE
                    target = tree / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    sha = _write_member(tar.extractfile(member), target)
                    if member.mode & 0o111 and os.name != "nt":
                        target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                    old = manifest.get(rel)
                    stamp = (
                        int(old[1]) if isinstance(old, list) and len(old) == 2 and old[0] == sha else now_ns
                    )
                    os.utime(str(target), ns=(stamp, stamp))
                    out[rel] = [sha, stamp]
        except (OSError, EOFError, tarfile.TarError) as e:
            raise SourceError(f"the source archive cannot be read: {e}") from None
    return out


def _write_member(src, target):
    """Copy one archive member's bytes (`src`, a file object) to `target`; returns their SHA-256."""
    h = hashlib.sha256()
    with open(target, "wb") as f:
        while True:
            chunk = src.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            h.update(chunk)
    return h.hexdigest()


def read_manifest(folder):
    """(build_dir, {path: [sha256, mtime_ns]}) from a build's folder; (None, {}) when there is none yet."""
    try:
        data = json.loads((Path(folder) / MANIFEST).read_text())
        files = data.get("files")
        return data.get("build_dir"), files if isinstance(files, dict) else {}
    except (OSError, ValueError, AttributeError):
        return None, {}


def write_manifest(folder, build_dir, files):
    """Save a build's manifest (atomic replace)."""
    path = Path(folder) / MANIFEST
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"build_dir": build_dir, "files": files}))
    os.replace(str(tmp), str(path))


def _force_remove(func, path, _exc):
    """shutil.rmtree's error hook: clear a read-only bit (Windows) and try once more."""
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        func(path)


def clear_tree(tree, keep=None):
    """Remove everything at the top of `tree` except the folder `keep` (the build kept between jobs)."""
    tree = Path(tree)
    if not tree.is_dir():
        return
    for entry in list(tree.iterdir()):
        if keep and entry.name == keep:
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(str(entry), onerror=_force_remove)
        else:
            with contextlib.suppress(OSError):
                entry.unlink()


# ---- worker side: outputs ----------------------------------------------------------------------------------


def _inside(path, root):
    """True when `path`, links followed, is inside `root` (an output must never reach out of the tree)."""
    real, top = os.path.realpath(str(path)), os.path.realpath(str(root))
    return real.startswith(top + os.sep)


def _portable_name(rel):
    """True when an output's path passes the submitter's unpacking rule (no colon, backslash or control
    character: _member_path), so a done job's results can always be fetched; such a file is refused here."""
    try:
        _member_path(rel, None)
    except SourceError:
        return False
    return True


def collect_outputs(tree, patterns, dest, max_bytes):
    """Pack the files the job declared (globs relative to the tree; a folder brings everything under it)
    into `dest` (gzip tar, paths relative to the tree). A path that leads out of the tree (a link) is
    refused, a pattern with no match is listed as missing, and when the files together are over `max_bytes`
    nothing is packed and `dropped` says why (the log still comes back). Returns {"outputs", "missing",
    "refused", "bytes", "dropped"}."""
    tree = Path(tree)
    found, missing, refused = {}, [], []
    for pattern in patterns:
        matches = sorted(tree.glob(pattern))
        if not matches:
            missing.append(pattern)
        for m in matches:
            for f in [m] if not m.is_dir() else sorted(p for p in m.rglob("*") if not p.is_dir()):
                rel = PurePosixPath(*f.relative_to(tree).parts).as_posix()
                if not _inside(f, tree) or not f.is_file() or not _portable_name(rel):
                    refused.append(rel)
                    continue
                found[rel] = f
    total = sum(f.stat().st_size for f in found.values())
    info = {"outputs": sorted(found), "missing": missing, "refused": sorted(set(refused)), "bytes": total,
            "dropped": None}  # fmt: skip
    if len(found) > MAX_OUTPUT_FILES:
        info["dropped"] = f"{len(found)} output files, more than {MAX_OUTPUT_FILES}"
    elif total > max_bytes:
        mb, limit = total / (1 << 20), max_bytes / (1 << 20)
        info["dropped"] = f"the outputs are {mb:.1f} MB, over the result limit of {limit:g} MB"
    if info["dropped"] or not found:
        return info
    with open(dest, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
        _write_tar(gz, found)
    return info


def _write_tar(stream, files):
    """Write {relative path: file} as a tar into `stream` (owner and group left blank: nothing of the
    worker's accounts goes out)."""
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for rel, f in sorted(files.items()):
            ti = tar.gettarinfo(str(f), arcname=rel)
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = ""
            with open(f, "rb") as src:
                tar.addfile(ti, src)


def extract_outputs(archive, dest, max_bytes=MAX_UNPACKED_BYTES):
    """Unpack a task job's outputs archive into `dest` on the submitter's machine (the same checks as the
    worker's unpacking: regular files and folders only, every path inside `dest`). Returns the files
    made."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    made = extract_source(archive, dest, None, None, max_bytes)
    return sorted(str(dest / rel) for rel in made)


# ---- worker side: the runner -------------------------------------------------------------------------------

# The program a task job runs, from a file in the job's folder (never through a shell): print the start
# marker (the job's time ceiling counts from it, after any wait in this machine's CPU queue), then run each
# command in turn in the tree, stopping at the first that fails. A program is found on PATH as the job's
# environment has it (a task_wrapper may have set it up, e.g. an MSVC developer shell). "python" and "python3"
# are always the worker's own Python (the one the agent runs on: Python 3.9 or later on every OS, where a PATH
# python3 may be missing, as on Windows, or a stub that asks to install tools, as on macOS). A program that
# resolves inside the job's tree is refused: the tree is the submitter's, the allow-list is the worker's.
RUNNER = r"""
import json, os, shutil, subprocess, sys
marker, steps_file = sys.argv[1], sys.argv[2]
print(marker, flush=True)
with open(steps_file) as f:
    steps = json.load(f)
here = os.path.realpath(os.getcwd())
code = 0
for i, argv in enumerate(steps, 1):
    head = "emfdtd-farm: step %d of %d" % (i, len(steps))
    exe = sys.executable if argv[0].lower() in ("python", "python3") else shutil.which(argv[0])
    if exe is None:
        print("%s: %s is not on this worker's PATH" % (head, argv[0]), flush=True)
        code = 127
        break
    real = os.path.realpath(exe)
    if real == here or real.startswith(here + os.sep):
        print("%s: %s resolves inside the job's tree (%s): refused" % (head, argv[0], exe), flush=True)
        code = 126
        break
    print("%s: %s" % (head, " ".join(argv)), flush=True)
    code = subprocess.call([exe] + argv[1:])
    if code != 0:
        print("%s exited with %d" % (head, code), flush=True)
        break
sys.exit(code)
"""


def failed_step(lines):
    """The number of the command that failed, from the runner's own lines (None when none failed)."""
    for line in reversed(list(lines)):
        if line.startswith(STEP_LINE) and (
            " exited with " in line or ": refused" in line or "not on this" in line
        ):
            with contextlib.suppress(ValueError, IndexError):
                return int(line[len(STEP_LINE) :].split(" ", 1)[0])
    return None


def os_capability():
    """This machine's operating system as a capability name: os:macos, os:windows or os:linux."""
    if sys.platform == "darwin":
        return "os:macos"
    if sys.platform == "win32":
        return "os:windows"
    return "os:linux" if sys.platform.startswith("linux") else "os:" + sys.platform.lower()[:30]


def summary_text(task_json):
    """One line for a person: the exit status, the failed command if any, and what came back."""
    t = task_json
    head = "exit status {}".format(t.get("exit_status"))
    if t.get("failed_step"):
        head += f" (command {t['failed_step']} of {len(t.get('steps') or [])})"
    outs = len(t.get("outputs") or [])
    tail = f"; {outs} output file(s)"
    if t.get("missing"):
        tail += "; no match for " + ", ".join(t["missing"])
    if t.get("outputs_dropped"):
        tail += "; outputs not kept: " + t["outputs_dropped"]
    return head + tail


def read_json_bytes(data):
    """A JSON object from bytes, or {} when it is not one (a result written by a broken worker)."""
    with contextlib.suppress(ValueError, UnicodeDecodeError):
        obj = json.load(io.BytesIO(data))
        return obj if isinstance(obj, dict) else {}
    return {}
