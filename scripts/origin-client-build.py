"""Build the origin's frontend with an install owned by this invocation."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys


ORIGIN = Path("/var/www/taxadvocategroup")
# This public lock was generated with legacy peer resolution (React / react-simple-maps).
LEGACY_MANIFESTS = (
    "a3aa36d526862b71e4c360b40530c948b7cad4f452f24b4ea634099e2fc82024",
    "30956fc7cade1b87769e6d4cfbbe8b632844ff90168fab5f5b5ec63efa2ca408",
)


def require(value, message):
    if not value:
        raise RuntimeError(message)


def regular(path):
    return path.is_file() and path.resolve(strict=True) == path and stat.S_ISREG(path.lstat().st_mode)


def verify_build(build, before):
    index = build / "index.html"
    manifest = build / "asset-manifest.json"
    for path in (index, manifest, build / "sitemap.xml"):
        require(regular(path) and path.stat().st_size, "Incomplete static build")
    after = index.stat()
    require(before is None or (after.st_ino, after.st_mtime_ns) !=
            (before.st_ino, before.st_mtime_ns), "The build did not replace the previous index")
    entries = json.loads(manifest.read_bytes())["entrypoints"]
    require(isinstance(entries, list) and entries, "Missing compiled entrypoints")
    for name in entries:
        require(isinstance(name, str) and re.fullmatch(r"static/[\w./-]+", name)
                and ".." not in Path(name).parts, "Unexpected compiled entrypoint")
        entry = build / name
        require(regular(entry) and entry.stat().st_size, "Missing compiled entrypoint")
    require(any(name.endswith(".js") for name in entries), "Missing JavaScript entrypoint")


def check_consumers(work):
    """Other accounts cannot enter work (0700). Check other processes of its owner."""
    def under(path, parent):
        return path == str(parent) or path.startswith(str(parent) + "/")

    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or int(proc.name) == os.getpid():
            continue
        try:
            if proc.stat().st_uid != os.geteuid():
                continue
            cwd = os.readlink(proc / "cwd")
            require(not under(cwd, work), "Another process is using the private build")
            command = (proc / "cmdline").read_bytes().split(b"\0")
            require(not any(under(os.fsdecode(arg), work) for arg in command),
                    "Another process runs from the frontend install")
            for fd in (proc / "fd").iterdir():
                try:
                    target = os.readlink(fd)
                except FileNotFoundError:
                    continue
                require(not under(target, work),
                        "Another process holds the frontend install")
            for line in (proc / "maps").read_text().splitlines():
                columns = line.split(maxsplit=5)
                if len(columns) == 6:
                    require(not under(columns[5], work),
                            "Another process maps the frontend install")
        except (FileNotFoundError, ProcessLookupError):
            continue


def check_private_install(work, identity):
    require(work.resolve(strict=True) == work and work.stat().st_uid == os.geteuid()
            and os.path.samestat(work.stat(), identity) and stat.S_IMODE(work.stat().st_mode) == 0o700
            and shutil.rmtree.avoids_symlink_attacks,
            "Private install location changed")
    # rmtree unlinks symlinks. Nested mounts, including same-device bind mounts,
    # would instead be traversed. Never remove a tree containing one.
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4])
        require(mount != str(work) and not mount.startswith(str(work) + "/"),
                "Private install contains a mount")


def build_client(root, scratch_parent, run=subprocess.run, consumers=check_consumers):
    client = root / "client"
    require(root.resolve(strict=True) == root and client.resolve(strict=True) == client
            and scratch_parent.resolve(strict=True) == scratch_parent, "Unexpected build path")
    fd = os.open(client, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # Lock an existing directory inode. There is no lock file to unlink or steal.
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        build = client / "build"
        require(not os.path.lexists(build) or (build.resolve(strict=True) == build
                and build.is_dir() and build.stat().st_dev == os.fstat(fd).st_dev),
                "Unexpected build directory")
        index = build / "index.html"
        require(not os.path.lexists(index) or regular(index), "Unexpected previous index")
        before = index.stat() if index.exists() else None
        require(os.environ.get("BUILD_PATH", "build") == "build", "Unexpected build output path")
        inputs = [client / "package.json", client / "package-lock.json"]
        require(all(regular(p) for p in inputs), "Unexpected frontend manifests")
        data = [p.read_bytes() for p in inputs]
        package, lock = (json.loads(b) for b in data)
        known = {"package.json", "package-lock.json", "src", "scripts", "public", "build",
                 "node_modules", ".gitignore", "README.md"}
        require(all(p.name in known for p in client.iterdir()), "Unexpected frontend build input")
        for name in ("src", "scripts", "public"):
            directory = client / name
            require(directory.resolve(strict=True) == directory and directory.is_dir(),
                    "Unexpected frontend source path")
        for name in ("src", "scripts"):
            require(not any(p.is_symlink() or not (p.is_file() or p.is_dir())
                            for p in (client / name).rglob("*")), "Unexpected frontend input type")
        require(not any(key in package.get("scripts", {}) for key in
                        ("preinstall", "install", "postinstall", "prepare", "preprepare",
                         "postprepare", "prepublish", "dependencies")),
                "Frontend install lifecycle requires review")
        require(not package.get("workspaces") and not os.path.lexists(client / ".npmrc")
                and all(not p.get("link") and not str(p.get("resolved", "")).startswith("file:")
                        for p in lock["packages"].values()), "Nonportable frontend install")
        # One reserved workspace per origin. A failed prior build keeps its
        # evidence and blocks another install from consuming the same disk.
        work = scratch_parent / "tag-site-frontend-build"
        try:
            work.mkdir(mode=0o700)
        except FileExistsError as exc:
            raise RuntimeError(f"Existing build workspace requires review: {work}") from exc
        identity = work.stat()
        try:
            for p, contents in zip(inputs, data):
                (work / p.name).write_bytes(contents)
            # A root install may omit dev dependencies. The temporary build still
            # needs the client's renderer, which is declared as a dev dependency.
            args = ["npm", "ci", "--include=dev", "--no-audit", "--no-fund"]
            if tuple(hashlib.sha256(b).hexdigest() for b in data) == LEGACY_MANIFESTS:
                args.append("--legacy-peer-deps")
            run(args, cwd=work, check=True, pass_fds=(fd,))
            owned = work / "node_modules"
            require(owned.resolve(strict=True) == owned and owned.is_dir()
                    and owned.stat().st_dev == identity.st_dev, "Unexpected private install")
            # CRA resolves dependencies beside the copied source. Its existing output
            # and the sitemap generator's public directory keep their usual locations.
            # Never hide, open or delete the site's own client/node_modules.
            for name in ("src", "scripts"):
                shutil.copytree(client / name, work / name, symlinks=True)
                require(not any(p.is_symlink() for p in (work / name).rglob("*")),
                        "Frontend source changed while copying")
            build.mkdir(exist_ok=True)
            links = {}
            for name in ("public", "build"):
                target = client / name
                require(target.resolve(strict=True) == target and target.is_dir(),
                        "Frontend output path changed")
                (work / name).symlink_to(target, target_is_directory=True)
                links[name] = (work / name).lstat()
            run(["npm", "run", "build"], cwd=work, check=True, pass_fds=(fd,))
            verify_build(build, before)
            require([p.read_bytes() for p in inputs] == data, "Frontend manifests changed")
            for name, old_link in links.items():
                link = work / name
                require(link.is_symlink() and os.path.samestat(link.lstat(), old_link)
                        and os.readlink(link) == str(client / name), "Build link changed")
            consumers(work)
            check_private_install(work, identity)
            shutil.rmtree(work)
        except BaseException:
            print(f"Frontend build stopped. Retained private workspace for review: {work}",
                  file=sys.stderr)
            raise
    finally:
        os.close(fd)


if __name__ == "__main__":
    require(Path.cwd() == ORIGIN and Path(__file__).resolve().parents[1] == ORIGIN,
            "Origin full-build hook invoked from another checkout")
    build_client(ORIGIN, Path("/var/tmp"))
