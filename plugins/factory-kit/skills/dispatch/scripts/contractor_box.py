#!/usr/bin/env python3
"""The contractor's folder and locks: a locked copy for Vibe, a locked proof, and the commit.

Vibe works in a copy of what is committed (HEAD) under <repo>.logs/contractor/, never in the product. Whole files are
read back from that copy, proven in a second export, then written and committed by this script. Both locks are macOS
Seatbelt profiles that are probed before use: no proven lock, no run. A reading of the hidden checks has its folder under
<repo>.logs/checks/, which no work order can open, and a tighter lock of its own (`sealed`).

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import agy_guard  # noqa: E402
import capacity  # noqa: E402
import hold  # noqa: E402
from handoff import GIT_SAFE, HandoffError, is_protected_path, read_own, sha256_file, strip_env  # noqa: E402
from verify_run import SUITE_TIMEOUT_S, run_suite  # noqa: E402

MAX_CHANGED_FILES = 40
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 1024 * 1024
PROBE_TIMEOUT_S = 30
CLONE_TIMEOUT_S = 600
DEPENDENCY_DIRS = ("node_modules", ".venv", "venv")
FILE_MODES = {b"100644": 0o644, b"100755": 0o755}
AUTHOR_NAME, AUTHOR_EMAIL = "factory-kit contractor", "contractor@factory-kit.local"
TEMP_PREFIX = ".factory-write-"  # of the temp files of a write: what is left under this name is the script's own
VIBE_SETTING_FILES = ("config.toml", "trusted_folders.toml", ".env", "AGENTS.md")
VIBE_SETTING_DIRS = ("agents", "skills", "plugins", "hooks", "prompts", "tools", "config.d")
HIDDEN_ROOTS = ("/Users", "/private/tmp", "/System/Volumes/Data/Users", "/System/Volumes/Data/private/tmp")

Changes = Dict[str, Tuple[bytes, bool]]


@dataclass(frozen=True)
class Box:
    root: Path
    copy: Path
    out: Path
    proof: Path
    prompt: Path


def _real(path: object) -> Path:
    return Path(os.path.realpath(str(path)))


def _logs(repo: Path) -> Path:
    r = _real(repo)
    return r.parent / f"{r.name}.logs"


def _box(root: Path) -> Box:
    return Box(root, root / "copy", root / "out", root / "proof", root / "prompt.md")


def box_for(repo: Path) -> Box:
    return _box(_logs(repo) / "contractor")


def checks_root(repo: Path) -> Path:
    """Where a reading of the hidden checks keeps all it has of them."""
    return _logs(repo) / "checks"


def reading_box(repo: Path) -> Box:
    return _box(checks_root(repo) / "reading")


def _git(repo: Path, *args: str, data: Optional[bytes] = None, env: Optional[Dict[str, str]] = None, ok: Tuple[int, ...] = (0,)) -> bytes:
    done = subprocess.run(["git", *GIT_SAFE, *args], cwd=str(repo), input=data, env=env, capture_output=True, check=False)
    if done.returncode not in ok:
        detail = (done.stderr or done.stdout).decode("utf-8", "replace").strip()
        raise HandoffError(f"git {' '.join(args[:2])} failed: {detail}")
    return done.stdout


def git_text(repo: Path, *args: str, env: Optional[Dict[str, str]] = None) -> str:
    """What git prints, paths taken as written."""
    return _git(repo, "--literal-pathspecs", *args, env=env).decode("utf-8", "replace")


def dirty(repo: Path) -> bool:
    return bool(_git(repo, "status", "--porcelain", "--untracked-files=normal"))


def _remove(path: Path) -> None:
    """Delete a file, link or folder without following links; folders a run made read-only are opened first."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        os.chmod(path, 0o700)
        for root, dirs, _ in os.walk(path):
            for full in (os.path.join(root, d) for d in dirs):
                if not os.path.islink(full):
                    os.chmod(full, 0o700)
        shutil.rmtree(path)


def clean(box: Box) -> None:
    for path in (box.copy, box.out, box.proof):
        try:
            _remove(path)
        except OSError:
            pass  # fresh_copy removes it again before the next attempt, and fails loudly there


def wipe_reading(repo: Path) -> None:
    """Remove the whole folder of a reading, which holds hidden checks; HandoffError when it is still there."""
    root = reading_box(repo).root
    try:
        _remove(root)
    except OSError as exc:
        raise HandoffError(f"cannot remove {root}: {exc}") from exc
    if os.path.lexists(root):
        raise HandoffError(f"cannot remove {root}")


def _bad_name(name: str) -> bool:
    """A control character, or a byte that is not UTF-8 (Python holds it as a surrogate)."""
    return any(unicodedata.category(c) in ("Cc", "Cs") for c in name)


def _linked_parent(root: Path, rel: str) -> bool:
    parts = rel.split("/")
    return any(root.joinpath(*parts[:i]).is_symlink() for i in range(1, len(parts)))


def _head(repo: Path) -> Dict[str, Tuple[bytes, str]]:
    """{path: (mode, object id)} of all that HEAD has: files, links and submodules."""
    found = {}
    for record in _git(repo, "ls-tree", "-r", "-z", "--full-tree", "HEAD").split(b"\0"):
        meta, _, raw = record.partition(b"\t")
        if raw:
            mode, _, oid = meta.split()
            found[raw.decode("utf-8", "surrogateescape")] = (mode, oid.decode("ascii"))
    return found


def _blobs(repo: Path, ids: List[str]) -> Iterator[bytes]:
    """The stored bytes of these blobs, from one git: no filter and no conversion is applied."""
    out = _git(repo, "cat-file", "--batch", data="".join(f"{i}\n" for i in ids).encode("ascii"))
    at = 0
    for oid in ids:
        end = out.find(b"\n", at)
        header = out[at:end].split()
        if len(header) != 3 or header[1] != b"blob":
            raise HandoffError(f"git cannot give the blob {oid}")
        at = end + 1 + int(header[2]) + 1
        yield out[end + 1:at - 1]


def _raw(repo: Path, rel: str) -> Optional[bytes]:
    """The bytes on disk of the plain file at `rel`, reached through no link; None for anything else."""
    return None if _linked_parent(repo, rel) else read_own(repo / rel)


def unwritable(repo: Path, paths: Iterable[str]) -> List[str]:
    """Those of `paths` that may be neither written over nor deleted: HEAD has them and the disk does not hold that blob
    byte for byte (an edit git was told to ignore, line endings, `ident`, a filter, or no plain file at all). Also
    those inside what HEAD has as a file, a link or a submodule."""
    repo = _real(repo)
    head = _head(repo)

    def kept(rel: str) -> bool:
        parts = rel.split("/")
        if any("/".join(parts[:i]) in head for i in range(1, len(parts))):
            return True
        if rel not in head:
            return False
        mode, oid = head[rel]
        data = _raw(repo, rel)
        return mode not in FILE_MODES or data is None or data != _git(repo, "cat-file", "blob", oid)

    return [rel for rel in sorted(paths) if kept(rel)]


def fresh_copy(repo: Path, dest: Path) -> Dict[str, str]:
    """Write the regular files of HEAD into an empty `dest`. Returns {path: sha256}. Every byte is the committed blob's
    and every mode HEAD's: no file of the product is read."""
    repo = _real(repo)
    files = [(rel, FILE_MODES[mode], oid) for rel, (mode, oid) in _head(repo).items()
             if mode in FILE_MODES and not (_bad_name(rel) or is_protected_path(rel)
                                            or {".", "..", ".vibe"} & set(rel.lower().split("/")))]
    _remove(dest)
    dest.mkdir(parents=True)
    before: Dict[str, str] = {}
    for (rel, mode, _), data in zip(files, _blobs(repo, [oid for _, _, oid in files])):
        try:
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            with open(dest / rel, "xb") as fh:
                fh.write(data)
        except (FileExistsError, NotADirectoryError):
            continue  # two tracked names that differ only in case, on a disk that takes them as one
        os.chmod(dest / rel, mode)
        before[rel] = hashlib.sha256(data).hexdigest()
    return before


def _entry_problem(name: str, info: os.stat_result) -> str:
    """C7 rule 1, as far as the name and the kind of one entry can tell."""
    if _bad_name(name):
        return "a name with a control character or bytes that are not UTF-8"
    if name.lower() == ".git":
        return "a nested .git"
    if stat.S_ISLNK(info.st_mode):
        return "a link"
    if stat.S_ISDIR(info.st_mode):
        return ""
    if not stat.S_ISREG(info.st_mode):
        return "a pipe, socket or device"
    return "a hard link" if info.st_nlink > 1 else ""


def _new_content(path: Path, old: Optional[str]) -> Tuple[Optional[bytes], str]:
    """(content, problem) of one file of the copy; (None, "") when it is as it was given."""
    data = read_own(path, limit=MAX_FILE_BYTES + 1)
    if data is None:
        return None, "cannot be read"
    if len(data) > MAX_FILE_BYTES:
        return None, "" if sha256_file(path) == old else f"over {MAX_FILE_BYTES // 1024} KB"
    if hashlib.sha256(data).hexdigest() == old:
        return None, ""
    return data, "holds a NUL byte" if b"\0" in data else ""


def _inspect(path: Path, name: str, old: Optional[str]) -> Tuple[str, Optional[bytes], bool]:
    """(problem, new content, executable) of one entry of the copy."""
    info = os.lstat(path)
    problem, data = _entry_problem(name, info), None
    if not problem and old is not None and stat.S_ISDIR(info.st_mode):
        problem = "a file was replaced by a folder"
    elif not problem and stat.S_ISREG(info.st_mode):
        data, problem = _new_content(path, old)
    return problem, data, bool(info.st_mode & stat.S_IXUSR)


def collect(copy: Path, before: Dict[str, str]) -> Tuple[Changes, List[str]]:
    """The new and changed files of the copy, and every breach of C7 rule 1."""
    if copy.is_symlink() or not copy.is_dir():
        return {}, ["the contractor's folder is gone or was replaced"]
    changes: Changes = {}
    problems: List[str] = []
    seen = set()
    count = total = 0

    def unreadable(exc: OSError) -> None:
        problems.append(f"a folder cannot be read: {exc.strerror}")

    for root, dirs, files in os.walk(copy, onerror=unreadable):
        dirs.sort()
        for name in [*dirs, *sorted(files)]:
            path = Path(root) / name
            rel = path.relative_to(copy).as_posix()
            seen.add(rel)
            problem, data, executable = _inspect(path, name, before.get(rel))
            if problem:
                problems.append(f"{rel if rel.isprintable() else repr(rel)}: {problem}")
                if name in dirs:
                    dirs.remove(name)  # a folder with a problem is not looked into
            elif data is not None:
                count, total = count + 1, total + len(data)
                if count <= MAX_CHANGED_FILES and total <= MAX_TOTAL_BYTES:
                    changes[rel] = (data, executable)
    problems.extend(f"{rel}: deleted" for rel in sorted(set(before) - seen))
    if count > MAX_CHANGED_FILES:
        problems.append(f"{count} files changed, over the limit of {MAX_CHANGED_FILES}")
    if total > MAX_TOTAL_BYTES:
        problems.append(f"the changed files are over {MAX_TOTAL_BYTES // 1024} KB together")
    return changes, problems


def ignored(repo: Path, paths: List[str]) -> List[str]:
    """Those of `paths` that git ignores (a tracked file never counts)."""
    if not paths:
        return []
    out = _git(repo, "check-ignore", "-z", "--stdin", data="".join(f"{p}\0" for p in paths).encode("utf-8"), ok=(0, 1))
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


# ---- The two locks -------------------------------------------------------------------------------


def _rules(kind: str, paths: Iterable[object]) -> str:
    return " ".join(f"({kind} {agy_guard._q(p)})" for p in paths)


def _vibe_profile(box: Box, repo: Path, scenarios: Path, write: bool, sealed: bool) -> str:
    home = _real(Path.home())
    vibe = _real(capacity.vibe_home())  # its sign-in is a file there: Vibe must be able to save a renewed one
    users = _rules("subpath", [_real(Path.home() / ".vibe"), home / "Library" / "Keychains"])
    writable = [vibe, box.out, *([box.copy] if write else []), *([] if sealed else ["/private/var/folders"]), "/dev"]
    # Hidden from a work order: the hidden checks as a reading keeps them. A reading works inside that folder, and may
    # instead leave nothing where a later order reads: not in the logs or the history of Vibe's home.
    closed = [repo, scenarios, repo / ".factory", *([] if sealed else [checks_root(repo)])]
    kept = f"{_rules('subpath', [vibe / 'logs'])} {_rules('literal', [vibe / 'vibehistory'])}"
    settings = _rules("literal", (vibe / n for n in VIBE_SETTING_FILES)) + " " + _rules("subpath", (vibe / n for n in VIBE_SETTING_DIRS))
    hidden = " ".join(f'(subpath "{p}")' for p in HIDDEN_ROOTS)
    return "\n".join([
        "(version 1)",
        "(allow default)",
        "(deny file-write*)",
        f"(allow file-write* {_rules('subpath', writable)})",
        f"(deny file-write* {settings})",
        f"(deny file-read-data {hidden} {users})",
        f"(allow file-read* file-read-data {_rules('subpath', [vibe, box.copy, box.out])} {_rules('literal', [box.prompt])})",
        f'(allow file-read-data (literal "/Users") {_rules("literal", [home])})',
        "(deny appleevent-send)",
        "(deny lsopen)",
        "(deny job-creation)",
        f"(allow file-read* file-read-data {_rules('subpath', [home / 'Library' / 'Preferences'])})",
        f"(deny file-read* file-write* {_rules('subpath', closed)})",
        *([f"(deny file-write* {kept})"] if sealed else []),  # later rules win
    ]) + "\n"


_PROBE = r"""
import errno, json, os, sys

spec = json.loads(sys.argv[1])
errors = []
name = ".factory-probe-" + spec["nonce"]

def write(path):
    new = not os.path.lexists(path)
    os.close(os.open(path, os.O_WRONLY | (os.O_CREAT | os.O_EXCL if new else 0), 0o600))
    if new:
        os.unlink(path)

def check(label, action, path, allowed):
    try:
        action(path)
    except OSError as exc:
        if allowed or exc.errno not in (errno.EPERM, errno.EACCES, errno.ENOENT):
            errors.append(f"{label}: {errno.errorcode.get(exc.errno, exc.errno)}: {path}")
    else:
        if not allowed:
            errors.append(f"{label} is possible: {path}")

for path in spec["hidden"]:
    check("reading", os.listdir, path, False)

for path in spec["settings"]:
    check("writing settings", write, path, False)
for path in spec["unkept"]:
    check("writing where a reading may leave nothing", write, path, False)
check("writing Vibe's home", write, os.path.join(spec["vibe"], name), True)
check("reading the copy", os.listdir, spec["copy"], True)
check("writing the copy", write, os.path.join(spec["copy"], name), spec["write"])
check("writing the output folder", write, os.path.join(spec["out"], name), True)
print(json.dumps({"nonce": spec["nonce"], "errors": errors}))
"""


def _probe(guard: List[str], box: Box, repo: Path, scenarios: Path, write: bool, sealed: bool) -> None:
    """Zero-token check that the lock holds; raises HandoffError when it does not."""
    home, vibe = _real(Path.home()), _real(capacity.vibe_home())
    nonce = secrets.token_hex(8)
    hidden = [scenarios, *([] if sealed else [checks_root(repo)])]
    new = f".factory-probe-{nonce}"
    unkept = [vibe / "logs" / new, vibe / "vibehistory", _real(tempfile.gettempdir()) / new] if sealed else []
    spec = {
        "nonce": nonce, "write": write, "copy": str(box.copy), "out": str(box.out),
        "hidden": [str(p) for p in (repo, *hidden, home / ".ssh", home / ".vibe", home / "Library" / "Keychains")],
        "vibe": str(vibe),
        "settings": [str(d / "config.toml") for d in (home / ".vibe", vibe)],
        "unkept": [str(p) for p in unkept],
    }
    made = [p for p in hidden if not p.exists()]  # listing a missing folder would prove nothing
    for folder in made:
        folder.mkdir(parents=True, exist_ok=True)
    try:
        done = subprocess.run(
            [*guard, sys.executable, "-I", "-c", _PROBE, json.dumps(spec)],
            cwd=str(box.copy), env=strip_env(os.environ), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=PROBE_TIMEOUT_S, check=False,
        )
    finally:
        for folder in made:
            folder.rmdir()
    lines = done.stdout.strip().splitlines()
    answer = json.loads(lines[-1]) if done.returncode == 0 and lines else None
    if not isinstance(answer, dict) or answer.get("nonce") != nonce:
        raise HandoffError(f"the contractor's lock probe did not run: {done.stderr.strip()[-240:]}")
    if answer.get("errors") != []:
        raise HandoffError(f"the contractor's lock does not hold: {answer.get('errors')}")


def vibe_guard(box: Box, repo: Path, scenarios: Path, *, write: bool, sealed: bool = False) -> List[str]:
    """Command prefix that runs Vibe locked; `write` lets it change the copy. `sealed` is the lock of a reading of the
    hidden checks, which can leave their text neither in Vibe's logs or history nor in the temp folder."""
    repo, scenarios = _real(repo), _real(scenarios)
    try:
        box.copy.mkdir(parents=True, exist_ok=True)
        box.out.mkdir(parents=True, exist_ok=True)
        capacity.vibe_home().mkdir(mode=0o700, parents=True, exist_ok=True)
        if sealed:  # the probe could not tell a missing folder from a locked one
            (capacity.vibe_home() / "logs").mkdir(mode=0o700, exist_ok=True)
        profile = agy_guard._write_own_text(box.root / "vibe.sb", _vibe_profile(box, repo, scenarios, write, sealed))
        guard = [agy_guard.sandbox_exec_path(), "-f", str(profile)]
        _probe(guard, box, repo, scenarios, write, sealed)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        raise HandoffError(f"cannot lock the contractor: {exc}") from exc
    return guard


def proof_lock(box: Box, repo: Path, scenarios: Path) -> List[str]:
    """The product lock around proof/, which also hides the product, Vibe's settings and folders, and a reading's."""
    repo = _real(repo)
    try:
        box.proof.mkdir(parents=True, exist_ok=True)
        iso = agy_guard.plan(box.proof, state_dir=repo / ".factory", scenarios_dir=scenarios)
        hidden = _rules("subpath", [repo, _real(Path.home()) / ".vibe", box.copy, box.out, checks_root(repo)])
        text = agy_guard.profile_text(iso, product=True) + f"(deny file-read* file-write* {hidden})\n"
        profile = agy_guard._write_own_text(box.root / "proof.sb", text)
        ok, why = agy_guard.free_probe(iso, profile, product=True)
        if not ok:
            raise RuntimeError(why)
        return [agy_guard.sandbox_exec_path(), "-f", str(profile)]
    except (ValueError, RuntimeError, OSError) as exc:
        raise HandoffError(f"cannot lock the contractor's proof: {exc}") from exc


# ---- Proof, commit and recovery ------------------------------------------------------------------


def _target(root: Path, rel: str) -> Path:
    """Where `rel` lands in `root`; refuses anything that leads out of it or through a link."""
    if any(p in ("", ".", "..") for p in rel.split("/")) or is_protected_path(rel):
        raise HandoffError(f"refusing to write {rel!r}")
    if _linked_parent(root, rel) or (root / rel).is_symlink():
        raise HandoffError(f"refusing to write through a link: {rel}")
    return root / rel


class WriteStopped(HandoffError):
    """A write of the contractor's files failed; `unwritten` were not written, so no undo may look at them."""

    def __init__(self, message: str, unwritten: List[str]) -> None:
        super().__init__(message)
        self.unwritten = unwritten


def _tracked(repo: Path) -> Set[str]:
    return set(_git(repo, "ls-files", "-z").decode("utf-8", "surrogateescape").split("\0")) - {""}


def _held(repo: Path, rel: str, folders: Set[str]) -> bool:
    """Whether the disk already opens a file by this untracked name, or a folder of it under another spelling."""
    parts, folder = rel.split("/"), repo
    try:
        for i, part in enumerate(parts, 1):
            os.lstat(folder / part)
            if i < len(parts) and "/".join(parts[:i]) not in folders and part not in os.listdir(folder):
                return True
            folder = folder / part
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True  # what cannot be looked at is not the contractor's to write
    return True


def taken(repo: Path, paths: Iterable[str]) -> List[str]:
    """Those of `paths` that are somebody else's: git does not track them under that very name, yet the disk has them
    already. The disk is asked, because it takes more spellings for one name than any rule here or in git knows."""
    repo = _real(repo)
    tracked = _tracked(repo)
    folders = {name[:i] for name in tracked for i, char in enumerate(name) if char == "/"}
    return [rel for rel in sorted(paths) if rel not in tracked and _held(repo, rel, folders)]


def _put(path: Path, data: bytes, mode: int, *, replace: bool) -> None:
    """Write through a temp file. Without `replace`, link() takes the name only when nothing opens by it: not a file
    made since the last look, and not one this disk knows by another spelling."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=TEMP_PREFIX, suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            os.fchmod(fh.fileno(), mode)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        (os.replace if replace else os.link)(tmp, path)
    finally:
        with suppress(OSError):
            os.unlink(tmp)


def _write(root: Path, changes: Changes, replace: Optional[Set[str]] = None) -> None:
    """Only the names in `replace` may take the place of a file; None: the folder is the script's own, and all may."""
    paths = sorted(changes)
    try:
        targets = [_target(root, rel) for rel in paths]  # all checked before the first write
    except HandoffError as exc:
        raise WriteStopped(str(exc), paths) from exc
    for i, (rel, path) in enumerate(zip(paths, targets)):
        data, executable = changes[rel]
        try:
            _put(path, data, 0o755 if executable else 0o644, replace=replace is None or rel in replace)
        except OSError as exc:
            raise WriteStopped(f"cannot write {rel}: {exc}", paths[i:]) from exc


def _clone_dependencies(repo: Path, dest: Path) -> None:
    """Installed packages of the root and of each first-level folder, which git does not carry."""
    with os.scandir(repo) as entries:
        folders = sorted(e.name for e in entries if e.is_dir(follow_symlinks=False) and e.name not in (".git", *DEPENDENCY_DIRS))
    found = [
        rel for rel in (os.path.join(folder, name) for folder in ["", *folders] for name in DEPENDENCY_DIRS)
        if (repo / rel).is_dir() and not (repo / rel).is_symlink()
        and (dest / rel).parent.is_dir() and not os.path.lexists(dest / rel)
    ]
    flags = "-cR" if sys.platform == "darwin" else "-R"
    for rel in ignored(repo, found):
        try:
            subprocess.run(["cp", flags, str(repo / rel), str(dest / rel)], capture_output=True, timeout=CLONE_TIMEOUT_S, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise HandoffError(f"cannot copy {rel} for the proof: {exc}") from exc


def prove(box: Box, repo: Path, scenarios: Path, changes: Changes, cmd: str) -> Tuple[bool, List[str]]:
    """Run `cmd` locked on a new export with the changes, never in the folder Vibe wrote in."""
    repo = _real(repo)
    fresh_copy(repo, box.proof)
    _write(box.proof, changes)
    _clone_dependencies(repo, box.proof)
    supervisor = hold.supervised(box.root / hold.STOP_FLAG)  # the proof must not outlive this process
    return run_suite(box.proof, cmd, SUITE_TIMEOUT_S, [*supervisor, *proof_lock(box, repo, scenarios)])


def _require_clean(repo: Path, when: str) -> None:
    if dirty(repo):
        raise HandoffError(f"the tree is not clean {when}")


def apply_and_commit(repo: Path, changes: Changes, subject: str, trailers: List[str]) -> str:
    """Write the files and commit those paths alone. Returns the commit. A file git does not track is never written
    over: WriteStopped says what was not written."""
    repo = _real(repo)
    paths = sorted(changes)
    try:
        _require_clean(repo, "before the contractor's files are written")  # never write over uncommitted work
        kept = unwritable(repo, changes)  # looked at right before the write: `git status` can hide an edit
        if kept:
            raise HandoffError("not byte for byte what git has committed: " + ", ".join(kept))
        tracked = _tracked(repo)
    except HandoffError as exc:
        raise WriteStopped(str(exc), paths) from exc
    _write(repo, changes, tracked)
    _git(repo, "--literal-pathspecs", "add", "--", *paths)
    message = "\n".join([" ".join(subject.split()), "", *(" ".join(t.split()) for t in trailers)]) + "\n"
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": AUTHOR_NAME, "GIT_AUTHOR_EMAIL": AUTHOR_EMAIL,
        "GIT_COMMITTER_NAME": AUTHOR_NAME, "GIT_COMMITTER_EMAIL": AUTHOR_EMAIL,
    }
    _git(repo, "--literal-pathspecs", "commit", "-q", "--no-verify", "--cleanup=whitespace", "-F", "-", "--", *paths,
         data=message.encode("utf-8"), env=env)
    _require_clean(repo, "after the contractor's commit")
    return _git(repo, "rev-parse", "HEAD").decode("ascii").strip()


def _made_here(repo: Path, rel: str) -> bool:
    """Whether a file that HEAD does not have can be one this script wrote: it writes no path git ignores, and the
    disk keeps a new name as it was given."""
    path = repo / rel
    return path.name in os.listdir(path.parent) and not ignored(repo, [rel])


def _needs_undo(repo: Path, rel: str, ours: str, head: Optional[Tuple[bytes, str]]) -> Optional[bool]:
    """False: as HEAD has it. True: holds what this script wrote. None: somebody's edit.

    The file and its index entry both count, because undoing overwrites both. The file counts by its raw bytes.
    """
    if any(p in ("", ".", "..") for p in rel.split("/")) or (head and head[0] not in FILE_MODES):
        return None
    listed = _git(repo, "--literal-pathspecs", "ls-files", "-s", "-z", "--", rel).split(b"\0")
    staged = [r.split()[1].decode("ascii") for r in listed if r.partition(b"\t")[2] == os.fsencode(rel)]
    if len(staged) > 1:
        return None  # an unmerged entry
    index, oid = (staged[0] if staged else None), (head[1] if head else None)
    data = _raw(repo, rel)
    if data is None:
        written, as_head = False, head is None and not os.path.lexists(repo / rel)
    else:
        written = hashlib.sha256(data).hexdigest() == ours
        as_head = oid is not None and data == _git(repo, "cat-file", "blob", oid)
    if not (written or as_head):
        return None
    if head is None and data is not None and not _made_here(repo, rel):
        return None  # the same bytes, but not a file of ours
    if index != oid:
        if index is None:
            return None
        # git may convert line endings as it stages our bytes
        converted = written and index == _git(repo, "hash-object", "--stdin", f"--path={rel}", data=data).decode().strip()
        if not converted and hashlib.sha256(_git(repo, "cat-file", "blob", index)).hexdigest() != ours:
            return None
    return not as_head or index != oid


def _restore(repo: Path, rel: str, head: Optional[Tuple[bytes, str]]) -> None:
    """Put one path back as HEAD has it, in the blob's own bytes: those are what was written over."""
    if head:
        _put(repo / rel, _git(repo, "cat-file", "blob", head[1]), FILE_MODES[head[0]], replace=True)
        _git(repo, "--literal-pathspecs", "reset", "-q", "HEAD", "--", rel)
        return
    _git(repo, "--literal-pathspecs", "rm", "--cached", "-f", "-q", "--ignore-unmatch", "--", rel)
    if os.path.lexists(repo / rel):
        (repo / rel).unlink()


def _drop_leftovers(repo: Path, rel: str) -> None:
    """Remove what an interrupted write of `rel` left beside it."""
    path = repo / rel
    if _linked_parent(repo, rel) or not path.parent.is_dir():
        return
    leftover = re.compile(rf"{re.escape(TEMP_PREFIX)}[a-z0-9_]{{8}}\.tmp")  # the temp names of _put
    for other in path.parent.iterdir():
        if leftover.fullmatch(other.name) and not _git(repo, "--literal-pathspecs", "ls-files", "--", str(other)):
            other.unlink()


def recover(repo: Path, marker: str, since: str, applying: Dict[str, str]) -> str:
    """The commit of an interrupted order when it was made; else undo its half-written files and return "".

    `applying` is {path: sha256 of the bytes that were about to be written}. Every path is looked at before any is
    touched: one edit that is not the script's raises HandoffError and nothing changes.
    """
    repo = _real(repo)
    log = _git(repo, "log", "-z", "--no-show-signature", "--format=%H%n%B", f"{since}..HEAD" if since else "HEAD")
    for entry in log.decode("utf-8", "replace").split("\0"):
        sha, _, body = entry.partition("\n")
        if f"Factory-Order: {marker}" in body.split("\n"):
            return sha
    head = _head(repo)
    found = {rel: _needs_undo(repo, rel, ours, head.get(rel)) for rel, ours in sorted(applying.items())}
    edited = [rel for rel, state in found.items() if state is None]
    if edited:
        raise HandoffError("nothing was undone, because these files were changed by someone else: " + ", ".join(edited))
    for rel, written in found.items():
        if written:
            _restore(repo, rel, head.get(rel))
        _drop_leftovers(repo, rel)
    return ""
