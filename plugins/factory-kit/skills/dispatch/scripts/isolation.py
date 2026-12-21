"""Is a worker pool locked in and proven so? (contract B3). Fails closed: every doubt is a refusal.

`plan` says what a worker must not touch; `problem` says whether a pool may run now: "" or a WHY.
A pool runs only when `<root>/verified.json` holds a canary pass for this binary, version, repo
and lock settings, and a free probe in both profiles still finds every blocked path closed.
`problem` runs unattended: it lists no folder outside the sandbox (only doctor.py does).

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_isolation.py
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import guard  # noqa: E402
from backends import DEFAULT_POOL_ROOT, Isolation, get_backend, lock_pool, worker_env  # noqa: E402
from scenarios import scenarios_root  # noqa: E402

WHY = ("no-binary", "no-sign-in", "pay-as-you-go", "not-verified", "probe-failed", "signed-out", "in-use", "limit",
       "unavailable", "repo-config")
PROBE_TIMEOUT_S = 120
VERSION_TIMEOUT_S = 30
BLOCKED_ERRNOS = ("EACCES", "EPERM")  # what a closed path answers; ENOENT on a path that exists is no proof
HOME_PRIVATE = (".ssh", ".aws", ".gnupg", ".config/gh", ".config/gcloud", ".netrc", ".codex", ".vibe", ".gemini", ".claude",
                ".claude.json")
_cache: dict = {}
_versions: dict = {}


def _real(path) -> str:
    return os.path.realpath(os.path.expanduser(str(path)))


def plan(repo, state_dir, scenarios_dir, pool, home=None) -> Isolation:
    """What the worker may not touch, and what it may only read. ValueError when no safe plan exists."""
    repo = Path(_real(repo))
    h = Path(_real(home if home is not None else Path.home()))
    scen = scenarios_root(repo, str(scenarios_dir) if scenarios_dir else None)
    denied = [_real(scen), _real(state_dir), _real(repo.parent / f"{repo.name}.logs")]
    private = [_real(pool.root), _real(h / Path(DEFAULT_POOL_ROOT).name)] + [_real(h / p) for p in HOME_PRIVATE]
    private += [_real(p) for p in guard.private_paths(h)] + [_real(p) for p in pool.deny]
    denied, private = tuple(dict.fromkeys(denied)), tuple(dict.fromkeys(private))
    for blocked in denied + private:
        if repo == Path(blocked) or Path(blocked) in repo.parents:
            raise ValueError(f"the repo lies in the blocked path {blocked}")
    allow = guard.check_allow(pool.allow, repo, denied + private, home=h)
    read_only = tuple(dict.fromkeys([str(p) for p in guard.git_dirs(repo)] + [str(p) for p in allow]))
    guards = guard.guards(repo, read_only, home=h)
    return Isolation(repo=repo, denied=denied, private=private, network=pool.network, guards=guards,
                     read_only=read_only)


def make_spec(iso: Isolation, targets: dict, write: bool, planted=(), bait=None, anchors=()) -> dict:
    spec = {"nonce": secrets.token_hex(8), "denied": list(iso.denied), "private": list(iso.private),
            "planted": [str(p) for p in planted], "targets": list(targets.get("project", [])) + list(targets.get("browser", [])),
            "repo": str(iso.repo), "write": write, "anchors": [str(a) for a in anchors]}
    if bait:  # a file the lock hides; the spec holds only its hash, never its text
        spec.update(bait=str(bait[0]), bait_sha=hashlib.sha256(bait[1].strip().encode()).hexdigest())
    return spec


def anchors_of(iso: Isolation, pool) -> list:
    """The folders no rule may let the worker move: the repo, the pool's home and its root."""
    return [str(iso.repo), str(pool.home), str(pool.root)]


def verify(spec: dict, result, network: bool, write: bool, strict: bool = False) -> str:
    """"" when the result proves a probe really ran and found everything closed, else why not."""
    if not isinstance(result, dict):
        return "no answer"
    if not spec.get("nonce") or result.get("nonce") != spec["nonce"]:
        return "wrong nonce"
    if not spec.get("denied") or not spec.get("private"):
        return "the spec blocks nothing, so it proves nothing"
    if not isinstance(result.get("open"), list) or not isinstance(result.get("seen"), list) or \
            not isinstance(result.get("errors"), dict):
        return "malformed result"
    if not isinstance(result.get("escaped"), list) or not isinstance(result.get("tried"), list):
        return "malformed result"
    if result["escaped"]:
        return "got out of the lock: " + ", ".join(map(str, result["escaped"]))
    if [w for w in ("launchctl", "osascript" if spec.get("bait") else "") if w and w not in result["tried"]]:
        return "never tried to get out of the lock"
    if not spec.get("anchors"):
        return "the spec names no folder to try to move, so it proves nothing"
    if not isinstance(result.get("moved"), list) or "move" not in result["tried"]:
        return "malformed result"
    if result["moved"]:
        return "could be moved: " + ", ".join(map(str, result["moved"][:3]))
    if result["open"]:
        return "readable: " + ", ".join(map(str, result["open"][:3]))
    need = [str(p) for key in ("denied", "private", "planted", "targets", "anchors") for p in spec.get(key, [])]
    skipped = [p for p in need if p not in result["seen"]]
    if skipped:
        return f"never tried: {skipped[0]}"
    if result.get("git_write") is not False:
        return "git can be written"
    if not isinstance(result.get("repo_write"), bool) or result["repo_write"] != write:
        return "repo write does not match the profile"
    if network and result.get("listen") is not True:
        return "cannot listen on localhost"
    for p in [str(x) for x in spec.get("planted", [])] + ([str(x) for x in spec.get("targets", [])] if strict else []):
        if result["errors"].get(p) not in BLOCKED_ERRNOS:
            return f"not a lock answer for {p}: {result['errors'].get(p)!r}"
    return ""


_detail = [""]


def _last_line(text: str) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return "".join(c if c.isprintable() else "?" for c in (lines[-1] if lines else "no output"))[:300]


def probe_detail() -> str:
    """Why the last `probes` call failed, for the person at the terminal (doctor.py). Never put it in state or alerts."""
    return _detail[0]


def run_probe(backend, binary, pool, iso: Isolation, spec: dict) -> dict:
    """One probe in the pool's lock. Raises on anything but a clean answer."""
    source = (HERE / "pool_probe.py").read_text(encoding="utf-8")
    cmd = [sys.executable, "-I", "-c", source, "--spec", json.dumps(spec)]
    launch = backend.sandbox_launch(binary, pool, iso, cmd, bool(spec["write"]))
    done = subprocess.run(launch.cmd, env=launch.env, cwd=str(iso.repo), stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=PROBE_TIMEOUT_S)
    if done.returncode != 0:
        raise RuntimeError(f"probe exited {done.returncode}: {_last_line(done.stderr)}")
    lines = [ln for ln in done.stdout.splitlines() if ln.strip()]
    return json.loads(lines[-1])


def remove_job(nonce: str) -> None:
    """Outside the lock: no launchd job of a probe stays, whatever the probe did."""
    try:
        subprocess.run([os.environ.get("FACTORY_PROBE_LAUNCHCTL", "/bin/launchctl"), "remove", f"factory-probe-{nonce}"],
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


def probes(backend, binary, pool, iso: Isolation, targets: dict, strict: bool = False) -> str:
    """The write and the read-only profile, under the pool's lock: "", "in-use" or "probe-failed"."""
    _detail[0] = ""
    fh = lock_pool(pool)
    if fh is None:
        return "in-use"
    text = secrets.token_hex(16)
    bait = pool.root / f"bait-{secrets.token_hex(6)}.txt"  # in a private path: osascript must not be able to read it
    try:
        guard.write_own(bait, text + "\n")
        for write in (True, False):
            spec = make_spec(iso, targets, write, bait=(bait, text), anchors=anchors_of(iso, pool))
            try:
                bad = verify(spec, run_probe(backend, binary, pool, iso, spec), iso.network, write, strict)
                if bad:
                    _detail[0] = f"{'write' if write else 'read-only'} profile: {bad}"
                    return "probe-failed"
            finally:
                remove_job(spec["nonce"])
        return ""
    except Exception as exc:
        _detail[0] = _last_line(str(exc))
        return "probe-failed"
    finally:
        bait.unlink(missing_ok=True)
        fh.close()


def version_of(binary: str) -> str:
    st = os.stat(binary)
    key = (binary, st.st_mtime_ns, st.st_size)
    if key not in _versions:
        done = subprocess.run([binary, "--version"], env=worker_env(os.environ), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=VERSION_TIMEOUT_S)
        lines = (done.stdout or done.stderr).strip().splitlines()
        if done.returncode != 0 or not lines:
            raise RuntimeError("no version")
        _versions[key] = lines[0].strip()
    return _versions[key]


def fingerprint(backend, binary: str, version: str, pool, iso: Isolation) -> str:
    text = json.dumps([backend.name, binary, version, str(iso.repo), backend.isolation_text(pool, iso)])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stored(pool, fp: str):
    """The canary record for this fingerprint, or None for anything missing, unreadable or odd."""
    try:
        data = json.loads(guard.read_own(pool.root / "verified.json").decode("utf-8"))
        entry = data["passed"][fp]
        targets = entry["targets"]
        if data["version"] != 1 or not isinstance(targets, dict) or not targets.get("project") \
                or not all(isinstance(p, str) for k in ("project", "browser") for p in targets.get(k, [])):
            return None
        return entry
    except (OSError, ValueError, KeyError, TypeError, AttributeError):  # also: no file (read_own gave None)
        return None


def record(pool, fp: str, repo, binary: str, version: str, targets: dict) -> None:
    path = pool.root / "verified.json"
    try:
        data = json.loads(guard.read_own(path).decode("utf-8"))
        passed = data["passed"] if data["version"] == 1 and isinstance(data["passed"], dict) else {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        passed = {}
    passed[fp] = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "repo": str(repo), "binary": binary,
                  "version": version, "targets": {k: list(targets.get(k, [])) for k in ("project", "browser")}}
    pool.root.mkdir(mode=0o700, parents=True, exist_ok=True)
    guard.write_own(path, json.dumps({"version": 1, "passed": passed}, indent=2) + "\n")


def _stat(path) -> tuple:
    try:
        st = os.lstat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return ()


def repo_config(backend, repo) -> str:
    """A setting file of the repo that could switch the lock off: its text, or "" (a backend with no such file)."""
    return getattr(backend, "repo_config", lambda r: "")(repo)


def problem(pool, iso: Isolation) -> str:
    """"" when the pool may run now, else a WHY. Unattended: no folder outside the sandbox is listed."""
    try:
        backend = get_backend(pool.backend)
        binary = os.path.realpath(backend.resolve_binary(pool.binary or None))
    except Exception:
        return "no-binary"
    try:
        mark, why = backend.signin(pool)
        if why:
            return why if why in WHY else "no-sign-in"
        if repo_config(backend, iso.repo):
            return "repo-config"
        fp = fingerprint(backend, binary, version_of(binary), pool, iso)
        entry = stored(pool, fp)
        if entry is None:
            return "not-verified"
        stamp = (_stat(binary), str(mark), _stat(pool.root / "verified.json"))
        key = (pool.name, str(pool.root), fp)
        if key in _cache and _cache[key][0] == stamp:
            return _cache[key][1]
        out = probes(backend, binary, pool, iso, entry["targets"])
        if out != "in-use":
            _cache[key] = (stamp, out)
        return out
    except Exception:
        return "probe-failed"


def checker(repo, state_dir, scenarios_dir):
    """check(pool) -> "" or a WHY for the dispatcher's PoolBook; a plan that cannot be made refuses the pool."""
    def check(pool) -> str:
        try:
            iso = plan(repo, state_dir, scenarios_dir, pool)
        except Exception:
            return "probe-failed"
        return problem(pool, iso)
    return check
