"""Clone a public git repository (safely) and load its text files into the DB.

The repository is never executed: we only read files. The clone directory is
deleted as soon as files are stored, so the database is the single source of truth.
"""
import ipaddress
import logging
import os
import re
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from app.config import get_settings
from app.services.languages import detect_language

log = logging.getLogger(__name__)

SKIP_DIRS = {
    ".git", "node_modules", "vendor", "dist", "build", "out", "target", "bin", "obj",
    "__pycache__", ".venv", "venv", "env", ".tox", ".mypy_cache", ".pytest_cache", ".next",
    ".nuxt", ".svelte-kit", ".idea", ".vscode", "coverage", ".gradle", "Pods", "DerivedData",
    "bower_components", ".terraform", "site-packages", ".cache", "third_party", "external",
}
SKIP_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock",
              "composer.lock", "Gemfile.lock", "go.sum", "uv.lock", "Pipfile.lock"}
SKIP_SUFFIXES = (".min.js", ".min.css", ".map", ".bundle.js", ".pb.go", "_pb2.py")


class IngestError(Exception):
    """Error with a message that is safe to show to the user."""


KNOWN_HOSTS = {"github.com", "gitlab.com", "bitbucket.org", "codeberg.org", "gitea.com"}
_EXAMPLE = "e.g. https://github.com/owner/repo"


def validate_repo_url(url: str) -> tuple[str, str]:
    """Return (normalized_url[#branch], display_name). Only public http(s) hosts are allowed."""
    url = url.strip()
    if re.fullmatch(r"[\w.-]+/[\w.-]+", url):  # "owner/repo" shorthand
        url = f"https://github.com/{url}"
    if m := re.fullmatch(r"(?:ssh://)?git@([\w.-]+)[:/](.+?)/?", url):  # SSH address -> public https equivalent
        url = f"https://{m.group(1)}/{m.group(2)}"
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise IngestError(f"Please provide a public http(s) git URL, {_EXAMPLE}")
    if parsed.username or parsed.password:
        raise IngestError("URLs with credentials are not allowed. Only public repositories are supported.")
    try:
        infos = socket.getaddrinfo(parsed.hostname, None)
    except socket.gaierror:
        raise IngestError(f"Could not resolve host '{parsed.hostname}'.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise IngestError("That host points to a private network address, which is not allowed.")

    host = parsed.hostname.lower()
    segs = [x for x in parsed.path.split("/") if x]
    branch = None
    if host in KNOWN_HOSTS or host.endswith(".github.com"):
        if host == "gitlab.com" and "-" in segs:  # gitlab: group/sub/repo/-/tree/branch
            i = segs.index("-")
            repo, rest = segs[:i], segs[i + 1:]
        elif host == "gitlab.com":
            repo, rest = segs, []
        else:
            repo, rest = segs[:2], segs[2:]
        if len(repo) < 2:
            raise IngestError(f"That link doesn't point to a repository. Please use the full repository URL, {_EXAMPLE}")
        if rest and rest[0] in ("tree", "blob", "src") and len(rest) > 1:
            # a branch name may contain "/", so keep the whole tail; clone() matches it against real branches
            branch = "/".join(rest[1:]) if rest[0] != "blob" else "/".join(rest[1:-1]) or rest[1]
        # anything else after owner/repo (issues, pulls, wiki, ...) is just a page of the repository
        repo[-1] = re.sub(r"\.git$", "", repo[-1])
        path = "/" + "/".join(repo)
    else:
        path = re.sub(r"\.git$", "", parsed.path.rstrip("/"))
        if not path:
            raise IngestError(f"That link doesn't point to a repository. Please use the full repository URL, {_EXAMPLE}")
    clean = f"{parsed.scheme}://{parsed.hostname}{(':' + str(parsed.port)) if parsed.port else ''}{path}"
    owner_repo = "/".join(path.strip("/").split("/")[-2:])
    return clean + ("#" + branch if branch else ""), owner_repo


def _pick_branch(url: str, hint: str) -> str:
    """A tree URL tail like 'feature/x/src' may be a branch with slashes plus a folder: match it to real branches."""
    if "/" not in hint:
        return hint
    try:
        heads = _git(["ls-remote", "--heads", "--", url], timeout=30)
    except (IngestError, subprocess.TimeoutExpired):
        return hint.split("/")[0]
    names = [ln.split("refs/heads/", 1)[1] for ln in heads.splitlines() if "refs/heads/" in ln]
    matches = [n for n in names if hint == n or hint.startswith(n + "/")]
    return max(matches, key=len) if matches else hint.split("/")[0]


def _git(args: list[str], cwd: str | None = None, timeout: int = 60) -> str:
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",      # never prompt -> private repos fail fast
        "GIT_LFS_SKIP_SMUDGE": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GCM_INTERACTIVE": "never",
    }
    safe = ["-c", "protocol.file.allow=never", "-c", "protocol.ext.allow=never",
            "-c", "core.symlinks=false", "-c", "core.hooksPath=" + os.devnull,
            "-c", "credential.helper="]
    res = subprocess.run(["git", *safe, *args], cwd=cwd, env=env, capture_output=True,
                         text=True, timeout=timeout, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise IngestError(_friendly_git_error(res.stderr))
    return res.stdout.strip()


def _friendly_git_error(stderr: str) -> str:
    s = stderr.lower()
    if "remote branch" in s and "not found" in s:
        return "That branch does not exist in the repository. Check the branch name, or use the plain repository URL."
    if "unknown revision" in s or "does not have any commits" in s or "empty repository" in s:
        return "This repository is empty: it has no commits yet, so there is nothing to analyze."
    if "not found" in s or "could not read username" in s or "authentication" in s or "403" in s:
        return "Repository not found or not public. RepoGuide only supports public repositories."
    return "git clone failed: " + stderr.strip().splitlines()[-1][:300] if stderr.strip() else "git clone failed."


def clone(url_with_branch: str) -> tuple[Path, str, str]:
    """Shallow-clone into a temp dir. Returns (path, branch, commit_sha)."""
    settings = get_settings()
    url, _, branch = url_with_branch.partition("#")
    if branch:
        branch = _pick_branch(url, branch)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix="clone-", dir=settings.data_dir))
    args = ["clone", "--depth", "1", "--single-branch", "--no-tags"]
    if branch:
        args += ["--branch", branch]
    try:
        _git([*args, "--", url, str(dest)], timeout=settings.clone_timeout)
        sha = _git(["rev-parse", "HEAD"], cwd=str(dest))
        actual_branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=str(dest))
    except subprocess.TimeoutExpired:
        remove_dir(dest)
        raise IngestError("Cloning took too long. The repository may be too large.")
    except Exception:
        remove_dir(dest)
        raise
    return dest, actual_branch, sha


def remove_dir(path: Path) -> None:
    def _onerror(func, p, _exc):  # git objects are read-only on Windows
        try:
            os.chmod(p, 0o700)
            func(p)
        except OSError:
            pass

    shutil.rmtree(path, onerror=_onerror)


def _is_text(data: bytes) -> bool:
    if b"\x00" in data[:8192]:
        return False
    try:
        data[:8192].decode("utf-8")
        return True
    except UnicodeDecodeError as e:
        return e.start > 8000  # cut mid-character at the boundary


def walk_repo(root: Path) -> tuple[list[dict], dict]:
    """Return ([{path, language, content}], stats)."""
    settings = get_settings()
    files: list[dict] = []
    total = skipped = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".") or d in {".github"})
        for fn in sorted(filenames):
            full = Path(dirpath) / fn
            rel = full.relative_to(root).as_posix()
            if fn in SKIP_FILES or fn.endswith(SKIP_SUFFIXES) or full.is_symlink():
                skipped += 1
                continue
            lang = detect_language(rel)
            if lang is None:
                skipped += 1
                continue
            try:
                size = full.stat().st_size
                if size > settings.max_file_bytes or size == 0:
                    skipped += 1
                    continue
                data = full.read_bytes()
            except OSError:
                skipped += 1
                continue
            if not _is_text(data):
                skipped += 1
                continue
            total += size
            if total > settings.max_total_bytes or len(files) >= settings.max_files:
                return files, {"truncated": True, "skipped": skipped}
            text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
            if lang == "Jupyter":
                text, lang = _notebook_to_text(text), "Python"
            files.append({"path": rel, "language": lang, "content": text})
    return files, {"truncated": False, "skipped": skipped}


def _notebook_to_text(raw: str) -> str:
    import json

    try:
        nb = json.loads(raw)
        parts = []
        for cell in nb.get("cells", []):
            src = "".join(cell.get("source", []))
            parts.append(src if cell.get("cell_type") == "code" else "# " + src.replace("\n", "\n# "))
        return "\n\n".join(parts)
    except (ValueError, AttributeError):
        return raw
