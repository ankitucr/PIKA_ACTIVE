"""Public source learning from GitHub, Codeberg, GitLab, Hugging Face and any
public HTTPS Git repository.

Downloads go into the shared corpus and are analyzed by PIKA's own native
extractor, so PIKABrain gets both searchable code and structured facts. No
model or inference API is used.

Safety contract:
- Downloads bounded text source only (no weights, pickles or binaries).
- Never imports or executes downloaded code on the host.
- Optional trial runs happen only inside a networkless, read-only Docker
  container (see core/sandbox_trial.py).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ("github", "codeberg", "gitlab", "hf-spaces", "hf-models")
GIT_SOURCES = {"github", "codeberg", "git"}
EXTENSIONS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".go", ".rs", ".java", ".kt",
    ".dart", ".rb", ".php", ".cs", ".c", ".h", ".cpp", ".hpp", ".sql",
    ".html", ".css", ".sh", ".md", ".txt", ".toml", ".yaml", ".yml",
}
SKIP_PARTS = {
    ".git", "node_modules", "vendor", "dist", "build", "__pycache__",
    ".venv", "venv", "target", "coverage", "site-packages",
}
MAX_FILE_BYTES = 180_000
MAX_JSON_BYTES = 5_000_000
ALLOWED_HOSTS = ("huggingface.co", "hf.co", "gitlab.com", "api.github.com", "codeberg.org")
USER_AGENT = "PIKA-Platform-Learning/1.0"
_SAFE_PART = re.compile(r"[A-Za-z0-9_.\- ]{1,100}")
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul"} | {
    f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(1, 10)
}

Fetch = Callable[[str, int], bytes]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not any(
        host == allowed or host.endswith("." + allowed) for allowed in ALLOWED_HOSTS
    ):
        raise ValueError(f"Blocked URL outside allowed platforms: {url}")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            # A token must never follow a redirect to another host.
            redirected.remove_header("Authorization")
        return redirected


def http_fetch(url: str, limit: int) -> bytes:
    _check_url(url)
    headers = {"User-Agent": USER_AGENT}
    token = os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_API_KEY")
    if token and urllib.parse.urlparse(url).hostname == "huggingface.co":
        headers["Authorization"] = f"Bearer {token}"
    opener = urllib.request.build_opener(_SafeRedirect)
    with opener.open(urllib.request.Request(url, headers=headers), timeout=30) as response:
        body = response.read(limit + 1)
    if len(body) > limit:
        raise ValueError("Response exceeds size limit.")
    return body


def safe_path(value: str) -> PurePosixPath | None:
    """Return a path that is safe to write on Linux, Android and Windows."""
    parts = str(value).split("/")
    for part in parts:
        if (
            not _SAFE_PART.fullmatch(part)
            or part in {".", ".."}
            or part.endswith((".", " "))
            or part.split(".")[0].lower() in _WINDOWS_RESERVED
        ):
            return None
    return PurePosixPath(*parts)


def _eligible(path: str) -> bool:
    pure = safe_path(path)
    return (
        pure is not None
        and pure.suffix.lower() in EXTENSIONS
        and not any(part.lower() in SKIP_PARTS for part in pure.parts)
    )


def _priority(path: str) -> tuple[int, int, str]:
    lower = path.lower()
    if lower.endswith(".py"):
        rank = 0
    elif lower.endswith("readme.md"):
        rank = 1
    else:
        rank = 2
    return rank, lower.count("/"), lower


def _json(fetch: Fetch, url: str) -> Any:
    return json.loads(fetch(url, MAX_JSON_BYTES).decode("utf-8"))


def search(fetch: Fetch, source: str, query: str, limit: int) -> list[dict[str, Any]]:
    if source in {"hf-spaces", "hf-models"}:
        kind = source.split("-", 1)[1]
        params = urllib.parse.urlencode({
            "search": query, "sort": "likes", "direction": -1,
            "limit": limit, "full": "true",
        })
        rows = _json(fetch, f"https://huggingface.co/api/{kind}?{params}")
        results = []
        for row in rows:
            license_id = next(
                (tag.split(":", 1)[1] for tag in row.get("tags", [])
                 if str(tag).startswith("license:")),
                "NOASSERTION",
            )
            prefix = "spaces/" if kind == "spaces" else ""
            results.append({
                "id": row["id"],
                "revision": row.get("sha") or "main",
                "license": license_id,
                "url": f"https://huggingface.co/{prefix}{row['id']}",
            })
        return results
    if source == "gitlab":
        params = urllib.parse.urlencode({
            "search": query, "order_by": "star_count", "sort": "desc",
            "visibility": "public", "per_page": limit,
        })
        rows = _json(fetch, f"https://gitlab.com/api/v4/projects?{params}")
        return [{
            "id": row["path_with_namespace"],
            "project": row["id"],
            "revision": row.get("default_branch") or "main",
            "license": "NOASSERTION",
            "url": row.get("web_url"),
        } for row in rows]
    if source in {"github", "codeberg"}:
        if source == "github":
            params = urllib.parse.urlencode({
                "q": f"{query} fork:false", "sort": "stars", "order": "desc", "per_page": limit,
            })
            rows = _json(fetch, f"https://api.github.com/search/repositories?{params}")["items"]
        else:
            params = urllib.parse.urlencode({
                "q": query, "sort": "stars", "order": "desc", "limit": limit,
            })
            rows = _json(fetch, f"https://codeberg.org/api/v1/repos/search?{params}")["data"]
        return [{"id": row["full_name"], "url": row["html_url"]} for row in rows]
    raise ValueError(f"Unknown source: {source}")


def parse_git_url(url: str) -> tuple[str, str, str]:
    """Accept only a plain public HTTPS repository URL on a named host."""
    parsed = urllib.parse.urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    parts = [part for part in parsed.path.strip("/").split("/") if part]
    if (
        parsed.scheme != "https" or parsed.username or parsed.password or parsed.port
        or parsed.query or parsed.fragment or "." not in host
        or not re.search(r"[a-z]", host.rsplit(".", 1)[-1])
        or host.endswith((".local", ".localhost", ".internal"))
        or len(parts) < 2 or safe_path("/".join(parts)) is None
    ):
        raise ValueError(f"Not a public HTTPS repository URL: {url}")
    parts[-1] = parts[-1].removesuffix(".git")
    return host, "__".join(parts[:-1]), parts[-1]


def list_files(fetch: Fetch, source: str, repo: dict[str, Any]) -> list[str]:
    revision = urllib.parse.quote(repo["revision"], safe="")
    if source.startswith("hf-"):
        kind = source.split("-", 1)[1]
        repo_id = urllib.parse.quote(repo["id"], safe="/")
        rows = _json(fetch, f"https://huggingface.co/api/{kind}/{repo_id}/tree/{revision}?recursive=true")
        return [
            row["path"] for row in rows
            if row.get("type") == "file" and 0 < row.get("size", 0) <= MAX_FILE_BYTES
        ]
    rows = _json(
        fetch,
        f"https://gitlab.com/api/v4/projects/{repo['project']}/repository/tree"
        f"?recursive=true&per_page=100&ref={revision}",
    )
    return [row["path"] for row in rows if row.get("type") == "blob"]


def raw_url(source: str, repo: dict[str, Any], path: str) -> str:
    revision = urllib.parse.quote(repo["revision"], safe="")
    if source.startswith("hf-"):
        prefix = "spaces/" if source == "hf-spaces" else ""
        repo_id = urllib.parse.quote(repo["id"], safe="/")
        return (f"https://huggingface.co/{prefix}{repo_id}/resolve/{revision}/"
                f"{urllib.parse.quote(path, safe='/')}")
    return (f"https://gitlab.com/api/v4/projects/{repo['project']}/repository/files/"
            f"{urllib.parse.quote(path, safe='')}/raw?ref={revision}")


class PlatformLearner:
    def __init__(self, root: str | Path = ROOT, *, fetch: Fetch = http_fetch) -> None:
        self.root = Path(root)
        self.fetch = fetch
        data = self.root / "data"
        self.corpus = data / "github_code_corpus"
        self.registry_path = data / "pika_platform_registry.json"

    def _load_registry(self) -> dict[str, Any]:
        try:
            value = json.loads(self.registry_path.read_text(encoding="utf-8"))
            if isinstance(value.get("repositories"), dict):
                return value
        except (OSError, ValueError, AttributeError):
            pass
        return {"schema": "pika.platform_registry.v1", "repositories": {}}

    def _save_registry(self, registry: dict[str, Any]) -> None:
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.registry_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(registry, indent=2), encoding="utf-8")
        os.replace(temporary, self.registry_path)

    def _clone(self, source: str, url: str, max_files: int) -> dict[str, Any] | None:
        """Learn over plain Git transport. Blobs are read; nothing is checked out."""
        from core import git_learning_loop as git

        host, owner, name = parse_git_url(url)
        source = {"github.com": "github", "codeberg.org": "codeberg"}.get(host, source)
        prefix = source if source != "git" else host
        folder = safe_path(f"{prefix}__{owner}/{name}")
        if folder is None:
            raise ValueError("Unsafe repository name.")
        repo_dir, commit = git._prepare_repository(url, f"{prefix}__{owner}", name)
        entries = [e for e in git._tree_entries(repo_dir, commit)
                   if safe_path(e["path"]) is not None]
        previous = self._load_registry()["repositories"].get(folder.as_posix(), {})
        files, _, license_id = git._copy_selected_files(
            repo_dir, commit, entries, self.corpus.joinpath(*folder.parts), max_files,
            [f["path"] for f in previous.get("files", [])],
        )
        if not files:
            return None
        return {
            "repository": folder.as_posix(), "source": source, "url": url,
            "commit": commit, "license_id": license_id,
            "last_scanned_at": _now(), "files": files,
        }

    def _extract_facts(self, records: list[dict[str, Any]], errors: list[str]) -> int:
        """Turn downloaded source into structured facts for the native brain."""
        from core.native_knowledge_extractor import NativeEngineeringKnowledgeExtractor

        extractor = NativeEngineeringKnowledgeExtractor(self.root)
        extractor.registry_path = self.registry_path
        total = 0
        for record in records:
            try:
                report = extractor.extract_repository(record["repository"])
                if report.get("success") is False:
                    errors.append(f"facts {record['repository']}: {report.get('error')}")
                total += len(report.get("facts", []))
            except Exception as exc:
                errors.append(f"facts {record['repository']}: {type(exc).__name__}: {exc}")
        return total

    def _download(self, source: str, repo: dict[str, Any], max_files: int) -> dict[str, Any] | None:
        parts = repo["id"].split("/")
        owner = "__".join(parts[:-1]) or "_"
        folder = safe_path(f"{source}__{owner}/{parts[-1]}")
        if folder is None:
            raise ValueError("Unsafe repository name.")
        paths = sorted(
            (p for p in list_files(self.fetch, source, repo) if _eligible(p)),
            key=_priority,
        )[:max_files]
        files = []
        for path in paths:
            try:
                body = self.fetch(raw_url(source, repo, path), MAX_FILE_BYTES)
                if not body or b"\x00" in body:
                    continue
                body.decode("utf-8")
                target = self.corpus.joinpath(*folder.parts, *PurePosixPath(path).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(body)
            except (OSError, ValueError, urllib.error.URLError):
                continue
            files.append({"path": path, "sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)})
        if not files:
            return None
        return {
            "repository": folder.as_posix(), "source": source, "url": repo["url"],
            "commit": repo["revision"], "license_id": repo["license"],
            "last_scanned_at": _now(), "files": files,
        }

    def run_cycle(self, query: str = "", *, urls: tuple[str, ...] = (),
                  sources: tuple[str, ...] = SOURCES,
                  limit: int = 2, max_files: int = 20, try_run: int = 0) -> dict[str, Any]:
        query = str(query).strip()
        if not query and not urls:
            raise ValueError("A search query or repository URL is required.")
        limit = max(1, min(int(limit), 10))
        max_files = max(1, min(int(max_files), 80))
        registry = self._load_registry()
        learned: list[dict[str, Any]] = []
        errors: list[str] = []

        for url in urls:
            try:
                record = self._clone("git", url, max_files)
            except Exception as exc:
                errors.append(f"{url}: {type(exc).__name__}: {exc}")
                continue
            if record:
                registry["repositories"][record["repository"]] = record
                learned.append(record)

        for source in sources if query else ():
            try:
                repos = search(self.fetch, source, query, limit)
            except Exception as exc:
                errors.append(f"{source} search: {type(exc).__name__}: {exc}")
                continue
            for repo in repos:
                try:
                    if source in GIT_SOURCES:
                        record = self._clone(source, repo["url"], max_files)
                    else:
                        record = self._download(source, repo, max_files)
                except Exception as exc:
                    errors.append(f"{source} {repo.get('id')}: {type(exc).__name__}: {exc}")
                    continue
                if record:
                    registry["repositories"][record["repository"]] = record
                    learned.append(record)
        self._save_registry(registry)

        index: dict[str, Any] = {"status": "skipped_no_new_data"}
        if learned:
            from core.pika_code_learning import PikaCodeLearning
            index = PikaCodeLearning(self.root).index_corpus()
        facts = self._extract_facts(learned, errors) if learned else 0

        trials: list[dict[str, Any]] = []
        if try_run > 0 and learned:
            from core.sandbox_trial import run_trials
            candidates = [
                self.corpus.joinpath(*PurePosixPath(r["repository"]).parts,
                                     *PurePosixPath(f["path"]).parts)
                for r in learned for f in r["files"] if f["path"].endswith(".py")
            ]
            trials = run_trials(self.root, candidates[:min(int(try_run), 20)])

        return {
            "success": bool(learned),
            "query": query,
            "repositories_learned": len(learned),
            "files_saved": sum(len(r["files"]) for r in learned),
            "repositories": [
                {key: r[key] for key in ("repository", "url", "license_id")} for r in learned
            ],
            "lexical_index": index,
            "native_facts": facts,
            "trials": trials,
            "host_execution": False,
            "errors": errors,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PIKA learning from public repositories.")
    parser.add_argument("--query", action="append", default=[], help="Search topic; repeatable.")
    parser.add_argument("--url", action="append", default=[],
                        help="Any public HTTPS Git repository; repeatable.")
    parser.add_argument("--source", action="append", choices=SOURCES, help="Default: all sources.")
    parser.add_argument("--limit", type=int, default=2, help="Repositories per source (1..10).")
    parser.add_argument("--max-files", type=int, default=20, help="Files per repository (1..80).")
    parser.add_argument("--try-run", type=int, default=0,
                        help="Run up to N downloaded .py files inside the Docker sandbox.")
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--interval-hours", type=float, default=6.0)
    args = parser.parse_args(argv)
    if not args.query and not args.url:
        parser.error("give at least one --query or --url")

    learner = PlatformLearner()
    try:
        while True:
            succeeded = False
            jobs = [(query, ()) for query in args.query]
            if args.url:
                jobs.append(("", tuple(args.url)))
            for query, urls in jobs:
                report = learner.run_cycle(
                    query, urls=urls, sources=tuple(args.source or SOURCES), limit=args.limit,
                    max_files=args.max_files, try_run=args.try_run,
                )
                succeeded = succeeded or report["success"]
                print(json.dumps(report, indent=2), flush=True)
            if not args.daemon:
                return 0 if succeeded else 1
            time.sleep(max(0.25, args.interval_hours) * 3600)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
