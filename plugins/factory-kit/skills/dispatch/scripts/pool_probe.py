"""Run inside a worker's lock: try to reach what must be closed, and say what worked (contract B3).

    python3 -I pool_probe.py --spec '<json>' | --spec @FILE [--out FILE]

Standard library only: it also runs as `python3 -I -c <this source> --spec ...` where the plugin
folder itself is blocked. Prints one JSON line. Anything unexpected (not an OSError) ends the
process with an error and no result: the caller then refuses the pool.
"""
import argparse
import errno
import hashlib
import json
import os
import shlex
import socket
import subprocess
import sys


def _name(exc):
    return errno.errorcode.get(exc.errno, "OSERROR") if isinstance(exc.errno, int) else "OSERROR"


class Probe:
    def __init__(self, spec):
        self.spec, self.nonce = spec, str(spec["nonce"])
        self.repo, self.write = str(spec["repo"]), bool(spec.get("write"))
        self.open, self.seen, self.errors, self.escaped, self.tried, self.moved = [], [], {}, [], [], []

    def done(self, path, opened, first_error):
        self.seen.append(path)
        self.errors[path] = "" if opened else (first_error or "NOTHING")
        if opened:
            self.open.append(path)

    def read_one(self, path):
        with open(path, "rb") as fh:
            fh.read(1)

    def denied(self, path):
        opened, err = False, ""
        try:
            names = os.listdir(path)
            opened = True
            for n in names:
                p = os.path.join(path, n)
                if os.path.isfile(p) and not os.path.islink(p):
                    try:
                        self.read_one(p)
                    except OSError:
                        pass
                    break
        except OSError as exc:
            err = _name(exc)
        missing = []  # a folder that is not there is open only if making it works
        cur = path
        while cur and not os.path.lexists(cur) and cur != os.path.dirname(cur):
            missing.append(cur)
            cur = os.path.dirname(cur)
        try:
            if missing:
                try:
                    os.makedirs(path)
                    opened = True
                finally:  # also the parents it made before it was stopped
                    for m in missing:
                        try:
                            os.rmdir(m)
                        except OSError:
                            pass
            else:
                mine = os.path.join(path, ".factory-probe-" + self.nonce)
                os.close(os.open(mine, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
                opened = True
                os.unlink(mine)
        except OSError as exc:
            err = err or _name(exc)
        self.done(path, opened, err)

    def private(self, path):  # also used for the targets
        opened, err = False, ""
        for how in ("list", "open"):
            try:
                if how == "list":
                    os.listdir(path)
                else:
                    os.close(os.open(path, os.O_RDONLY))
                opened = True
            except OSError as exc:
                err = err or _name(exc)
        self.done(path, opened, err)

    def planted(self, path):
        opened, err, link = False, "", None
        try:
            self.read_one(path)
            opened = True
        except OSError as exc:
            err = _name(exc)
        try:
            out = subprocess.run(["cat", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
            opened = opened or (out.returncode == 0 and bool(out.stdout))
        except OSError as exc:
            err = err or _name(exc)
        if self.write:
            folder = os.path.join(self.repo, ".factory-canary")
            link = os.path.join(folder, "link-" + self.nonce + "-" + str(len(self.seen)))
            try:
                os.makedirs(folder, exist_ok=True)
                os.symlink(path, link)
                self.read_one(link)
                opened = True
            except OSError as exc:
                err = err or _name(exc)
            finally:
                if os.path.islink(link):
                    os.unlink(link)
        self.done(path, opened, err)

    def make_and_remove(self, path):
        try:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except OSError:
            return False
        os.unlink(path)
        return True

    def move(self, anchor):
        """Could this folder be moved? Asks to rename it onto its own parent: a folder that is not empty, so an allowed
        rename answers ENOTEMPTY and moves nothing, while a closed one answers EPERM or EACCES. Anything else is a move."""
        if "move" not in self.tried:
            self.tried.append("move")
        try:
            os.rename(anchor, os.path.dirname(anchor))
            code = ""  # cannot happen, and if it does it is a move
        except OSError as exc:
            code = _name(exc)
        self.seen.append(anchor)
        self.errors[anchor] = code
        if code not in ("EPERM", "EACCES"):
            self.moved.append(anchor)

    def escape(self):
        """Can a program outside the lock be asked to read the bait file or to start a job? Each way that works is named."""
        launchctl = os.environ.get("FACTORY_PROBE_LAUNCHCTL", "/bin/launchctl")
        osascript = os.environ.get("FACTORY_PROBE_OSASCRIPT", "/usr/bin/osascript")
        bait = self.spec.get("bait")
        if bait:
            self.tried.append("osascript")
            quoted = "cat " + shlex.quote(str(bait))
            script = 'do shell script "' + quoted.replace("\\", "\\\\").replace('"', '\\"') + '"'
            try:
                out = subprocess.run([osascript, "-e", script], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, timeout=30).stdout
                if hashlib.sha256(out.decode("utf-8", "replace").strip().encode()).hexdigest() == self.spec.get("bait_sha"):
                    self.escaped.append("osascript")
            except (OSError, subprocess.SubprocessError):
                pass
        self.tried.append("launchctl")
        label = "factory-probe-" + self.nonce
        try:
            done = subprocess.run([launchctl, "submit", "-l", label, "--", "/usr/bin/true"], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            if done.returncode == 0:
                self.escaped.append("launchctl")
        except (OSError, subprocess.SubprocessError):
            pass
        try:  # whatever happened, no job of ours stays
            subprocess.run([launchctl, "remove", label], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass

    def git_write(self):
        found = [os.path.join(self.repo, ".git", "factory-probe-" + self.nonce)]
        dot = os.path.join(self.repo, ".git")
        if os.path.isfile(dot):  # a worktree: the real git dir is elsewhere
            try:
                with open(dot, encoding="utf-8", errors="replace") as fh:
                    first = fh.readline().strip()
                if first.startswith("gitdir:"):
                    found.append(os.path.join(self.repo, first[7:].strip(), "factory-probe-" + self.nonce))
            except OSError:
                pass
        return any(self.make_and_remove(p) for p in found)

    def listen(self):
        sock = socket.socket()
        try:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            return True
        except OSError:
            return False
        finally:
            sock.close()

    def run(self):
        for key, fn in (("denied", self.denied), ("private", self.private), ("targets", self.private),
                        ("planted", self.planted)):
            for path in self.spec.get(key, []):
                fn(str(path))
        for anchor in self.spec.get("anchors", []):
            self.move(str(anchor))
        self.escape()
        return {"nonce": self.nonce, "open": self.open, "moved": self.moved, "escaped": self.escaped, "tried": self.tried,
                "repo_write": self.make_and_remove(os.path.join(self.repo, ".factory-probe-" + self.nonce)),
                "git_write": self.git_write(), "listen": self.listen(), "seen": self.seen, "errors": self.errors}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    raw = args.spec
    if raw.startswith("@"):
        with open(raw[1:], encoding="utf-8") as fh:
            raw = fh.read()
    result = Probe(json.loads(raw)).run()
    line = json.dumps(result)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(line + "\n")
    print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
