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


def validate_repo_url(url: str) -> tuple[str, str]:
    """Return (normalized_url, display_name). Only public http(s) hosts are allowed."""
    url = url.strip()
    if re.fullmatch(r"[\w.-]+/[\w.-]+", url):  # "owner/repo" shorthand
        url = f"https://github.com/{url}"
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise IngestError("Please provide a public http(s) git URL, e.g. https://github.com/owner/repo")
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

    path = parsed.path.rstrip("/")
    # Accept browser URLs like https://github.com/o/r/tree/branch
    branch = None
    m = re.match(r"^(/[^/]+/[^/]+?)(?:\.git)?(?:/(?:tree|blob)/([^/]+).*)?$", path)
    if m:
        path, branch = m.group(1), m.group(2)
    clean = f"{parsed.scheme}://{parsed.hostname}{(':' + str(parsed.port)) if parsed.port else ''}{path}"
    name = path.strip("/").split("/")[-1] if path.strip("/") else parsed.hostname
    owner_repo = "/".join(path.strip("/").split("/")[-2:])
    return clean + ("#" + branch if branch else ""), owner_repo or name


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
    if "not found" in s or "could not read username" in s or "authentication" in s or "403" in s:
        return "Repository not found or not public. RepoGuide only supports public repositories."
    if "remote branch" in s and "not found" in s:
        return "That branch does not exist in the repository."
    return "git clone failed: " + stderr.strip().splitlines()[-1][:300] if stderr.strip() else "git clone failed."


def clone(url_with_branch: str) -> tuple[Path, str, str]:
    """Shallow-clone into a temp dir. Returns (path, branch, commit_sha)."""
    settings = get_settings()
    url, _, branch = url_with_branch.partition("#")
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
