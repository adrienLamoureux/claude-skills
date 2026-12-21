"""Other projects and browser data a worker must not see (contract B9).

Pure functions on paths. Nothing here imports the kit. Only `targets` lists folders, and only
doctor.py run by the user may call it: listing Desktop or Documents from launchd can raise a
macOS permission prompt. A rule that cannot be built raises ValueError and is never left out.
"""
import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

SAFE = re.compile(r"[A-Za-z0-9 ._@+~,-]+")  # a kept name outside this cannot be turned into a safe glob
UNSAFE_FOLDER = re.compile(r'[\x00-\x1f\x7f"\\*?\[\]{}]')  # breaks a glob or a seatbelt string
HOME_KEEPS = ("Library", "Applications")  # build tools need them; private_paths closes the sensitive parts
NO_GUARD_PARENTS = ("/", "/Volumes", "/opt", "/usr", "/private", "/Users/Shared")
TEMP_FOLDERS = ("/tmp", "/var/folders", "/private/tmp", "/private/var/folders")
MAX_TARGETS = 5

# Programs that ask macOS to start something outside the sandbox. No worker may run them.
NO_LAUNCH = ("/bin/launchctl", "/usr/bin/open", "/usr/bin/osascript", "/usr/bin/at", "/usr/bin/batch", "/usr/bin/crontab")

# Browser folders under ~/Library/Application Support and ~/Library/Caches
APP_SUPPORT_BROWSERS = ("Safari", "Google/Chrome", "Chromium", "Firefox", "Microsoft Edge", "BraveSoftware", "Arc",
                        "Vivaldi", "com.operasoftware.Opera", "Orion", "zen", "Dia", "Comet")
CACHE_BROWSERS = ("com.apple.Safari", "Safari", "Google/Chrome", "Chromium", "Firefox", "Microsoft Edge", "BraveSoftware",
                  "company.thebrowser.Browser", "Arc", "Vivaldi", "com.operasoftware.Opera", "Orion", "zen", "Dia", "Comet")
SAFARI_PARTS = ("Library/Safari", "Library/Cookies", "Library/HTTPStorages", "Library/WebKit",
                "Library/Containers/com.apple.Safari")
OTHER_PRIVATE = ("Library/Mobile Documents", "Library/CloudStorage", "Library/Keychains")


@dataclass(frozen=True)
class Guard:
    folder: str   # every child of folder is blocked, also one created later, except keep (and dot names if dots)
    keep: tuple
    dots: bool

    def __post_init__(self):
        if not self.folder.startswith("/") or UNSAFE_FOLDER.search(self.folder):
            raise ValueError(f"cannot protect the folders in {self.folder!r}")
        for k in self.keep:
            if not SAFE.fullmatch(k):
                raise ValueError(f"cannot protect the folders beside {k!r}")


def other_names(kept, dots=False):
    """Globs that together match every file name except `kept` (and names starting with a dot, if dots)."""
    for k in kept:
        if not SAFE.fullmatch(k):
            raise ValueError(f"cannot protect the folders beside {k!r}")
    names = [k for k in kept if not (dots and k.startswith("."))]
    out = []

    def walk(prefix, inside):  # `inside`: the kept names that start with prefix, whatever their case
        full = any(len(n) == len(prefix) for n in inside)
        nxt = {}
        for n in inside:
            if len(n) > len(prefix):
                nxt.setdefault(n[len(prefix)].lower(), []).append(n)
        chars = {x for c in nxt for x in (c, c.upper())} | ({"."} if dots and not prefix else set())
        text = "".join(sorted(chars, key=lambda c: (c != "-", c)))  # a "-" that is not first would be a range
        if text:
            out.append(prefix + "[!" + text + ("/" if full else "") + "]*")  # "/": never the kept folder itself
        else:
            out.append(prefix + "?*")
        if prefix and not full and prefix not in (".", ".."):  # "folder/." is the folder itself
            out.append(prefix)
        for c in sorted(nxt):
            walk(prefix + nxt[c][0][len(prefix)], nxt[c])

    walk("", names)
    return out


def _real(p):
    return Path(os.path.realpath(str(p)))


def _home(home):
    return _real(home if home is not None else Path.home())


def _inside(p, root):
    """p is root or lies below it."""
    return p == root or root in p.parents


def git_dirs(repo):
    """The real git dir and common dir when they lie outside the repo (a worktree), else ()."""
    repo = _real(repo)
    dot = repo / ".git"
    try:
        if not dot.is_file():
            return ()
        lines = dot.read_text(errors="replace").splitlines()
    except OSError:
        return ()
    m = re.match(r"gitdir:\s*(.+?)\s*$", lines[0]) if lines else None
    if not m:
        return ()
    gitdir = _real(os.path.join(str(repo), m.group(1)))
    found = [gitdir]
    try:
        common = gitdir / "commondir"
        if common.is_file():
            found.append(_real(os.path.join(str(gitdir), common.read_text(errors="replace").strip())))
    except OSError:
        pass
    out = []
    for p in found:
        if not _inside(p, repo) and p not in out:
            out.append(p)
    return tuple(out)


def _browser_paths(home):
    lib = home / "Library"
    return tuple([lib / "Application Support" / b for b in APP_SUPPORT_BROWSERS] + [lib / "Caches" / b for b in CACHE_BROWSERS]
                 + [home / p for p in SAFARI_PARTS])


def private_paths(home=None):
    """Fixed list, whether or not a path exists, so the fingerprint is stable."""
    home = _home(home)
    return tuple([home / p for p in OTHER_PRIVATE] + list(_browser_paths(home)))


def check_allow(read_only, repo, denied=(), home=None):
    """The real `allow` paths, or ValueError for one that is, holds or lies in a private or `denied` path, or holds the repo or home."""
    home, repo = _home(home), _real(repo)
    blocked = list(private_paths(home)) + [_real(d) for d in denied]
    out = []
    for a in read_only:
        if not os.path.isabs(str(a)):
            raise ValueError(f"allow path {str(a)!r} is not absolute")
        p = _real(a)
        if _inside(repo, p) or _inside(home, p):
            raise ValueError(f"allow path {str(p)!r} is or holds the repo or the home folder")
        for q in blocked:
            if _inside(p, q) or _inside(q, p):
                raise ValueError(f"allow path {str(p)!r} is, holds or lies in the blocked path {str(q)!r}")
        if p not in out:
            out.append(p)
    return tuple(out)


def _exempt_parent(parent):
    if str(parent) in NO_GUARD_PARENTS:
        return True
    temps = {str(_real(t)) for t in TEMP_FOLDERS} | {str(_real(tempfile.gettempdir()))}
    return any(_inside(parent, Path(t)) for t in temps)


def guards(repo, read_only=(), home=None):
    """Guarded folders, outer first: home, then each folder on the way to the repo, its git dirs and each allow path."""
    home, repo = _home(home), _real(repo)
    if repo == home or _inside(home, repo):
        raise ValueError("the repo is or holds the home folder")
    allow = check_allow(read_only, repo, home=home)
    gits = git_dirs(repo)
    wanted = [p for p in gits if not any(p != o and _inside(p, o) for o in gits)] + list(allow)
    wanted = [p for p in dict.fromkeys(wanted) if not _inside(p, repo) and not any(p != o and _inside(p, o) for o in wanted)]
    keep = {home: set(HOME_KEEPS)}
    for t in [repo] + wanted:
        if _inside(t, home):
            parts = t.relative_to(home).parts
            if parts[0] in HOME_KEEPS:
                continue  # already open as a whole
            cur = home
            for part in parts:
                keep.setdefault(cur, set()).add(part)
                cur = cur / part
        elif not _exempt_parent(t.parent):
            keep.setdefault(t.parent, set()).add(t.name)
    for f in list(keep):
        if f != home and _inside(home, f):
            raise ValueError(f"cannot guard {str(f)!r}: it holds the home folder")
        for g in list(keep):
            if g != f and _inside(g, f):  # a guarded folder inside another one: its parent keeps the way to it
                keep[f].add(g.relative_to(f).parts[0])
    order = sorted(keep, key=lambda f: (len(f.parts), str(f)))
    return tuple(Guard(str(f), tuple(sorted(keep[f])), f == home) for f in order)


def codex_globs(guards):
    """Absolute globs to set to "deny", about half as many as `x` plus `x/**` for each pattern: macOS refuses a
    profile with over ~200 globs ("too many levels of backtracking"). A pattern ending in `*` gets one more `*`
    (`x**` takes the folder and all below it); an exact name becomes `name{,/**}`. The same names stay closed."""
    out = []
    for g in guards:
        for pat in other_names(g.keep, g.dots):
            out.append(f"{g.folder}/{pat}*" if pat.endswith("*") else f"{g.folder}/{pat}{{,/**}}")
    return out


# ---- files and folders the worker can write: never follow a link, never block on a pipe -----------------

def read_own(path, limit=None, tail=False):
    """The bytes of a regular file, or None (missing, a link, a pipe or anything else). `limit`: at most that many
    bytes, from the start or, with `tail`, from the end. Never follows a link and never blocks on a pipe."""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        if limit is not None and tail and st.st_size > limit:
            os.lseek(fd, st.st_size - limit, os.SEEK_SET)
        chunks, left = [], limit
        while left is None or left > 0:
            chunk = os.read(fd, 1 << 20 if left is None else min(left, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            left = None if left is None else left - len(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def own_dir(path):
    """Make the folder (0700) when missing and return it. ValueError when it is a link or not a folder."""
    path = Path(path)
    if path.is_symlink() or (os.path.lexists(path) and not path.is_dir()):
        raise ValueError(f"{path} must be a plain folder, not a link or a file")
    os.makedirs(path, mode=0o700, exist_ok=True)
    if path.is_symlink() or not path.is_dir():  # swapped meanwhile
        raise ValueError(f"{path} must be a plain folder, not a link or a file")
    return path


def write_own(path, text, mode=0o600):
    """Write a file in a folder the worker may touch: a new random-named file, then rename over `path`. A link
    or a folder planted at `path` is replaced, not followed; a planted file name is never used."""
    path = Path(path)
    if path.parent.is_symlink():
        raise ValueError(f"{path.parent} is a link")
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            os.fchmod(fh.fileno(), mode)
            fh.write(text if isinstance(text, bytes) else text.encode("utf-8"))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _quote(s):
    if UNSAFE_FOLDER.search(s):
        raise ValueError(f"cannot protect {s!r}")
    return '"' + s + '"'


def _regex(path):
    return re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", path)


def seatbelt_rules(guards):
    """Profile lines for Vibe, no character classes in names. Outer folders first: the last matching rule wins."""
    folders = [g.folder for g in guards]
    for i, f in enumerate(folders):
        if any(f != o and (f + "/").startswith(o + "/") for o in folders[i + 1:]):
            raise ValueError("guards must be given outer folders first")
    known = {f.lower() for f in folders}
    out = []
    for g in guards:
        f = _quote(g.folder)
        out.append(f"(deny file-read* file-write* (subpath {f}))")
        out.append(f"(allow file-read-metadata (literal {f}))")
        for name in g.keep:
            child = g.folder + "/" + name
            if child.lower() not in known:
                out.append(f"(allow file-read* (subpath {_quote(child)}))")
        if g.dots:
            out.append(f'(allow file-read* (regex #"^{_regex(g.folder)}/[.]"))')
    return out


def _entries(folder):
    try:
        return sorted(os.listdir(folder))
    except OSError:
        return []


def _open_dir(path):
    """A real folder this process can list now, with something in it."""
    return os.path.isdir(path) and not os.path.islink(path) and bool(_entries(path))


def targets(guards, home=None):
    """{"project": [..], "browser": [..]}: at most 5 each, blocked paths this process CAN list now. Lists folders: doctor.py only."""
    home = _home(home)
    project = []
    for g in sorted(guards, key=lambda g: (-len(Path(g.folder).parts), g.folder)):  # the repo's neighbours first
        kept = {k.lower() for k in g.keep}
        for name in _entries(g.folder):
            path = os.path.join(g.folder, name)
            if name.lower() in kept or (g.dots and name.startswith(".")) or not _open_dir(path):
                continue
            project.append(path)
    browser = [str(p) for p in _browser_paths(home) if _open_dir(str(p))]
    return {"project": project[:MAX_TARGETS], "browser": browser[:MAX_TARGETS]}
