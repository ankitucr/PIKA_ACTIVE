"""Bounded local/public-document fetching with injectable offline transports.

Raw PDFs are intentionally not decoded here. Callers may provide pre-extracted
PDF text as a local UTF-8 text file; no heavyweight binary dependency is needed.
"""
from __future__ import annotations

import hashlib
import ipaddress
import re
import mimetypes
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol


DEFAULT_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT = 8.0
ALLOWED_CONTENT_TYPES = {
    "text/plain", "text/markdown", "text/html", "application/xhtml+xml",
    "application/json", "application/xml", "text/xml",
}


class DocumentFetchError(ValueError):
    """A source could not be safely acquired within configured limits."""


@dataclass(frozen=True)
class FetchedDocument:
    canonical_source: str
    content_type: str
    raw: bytes
    text: str
    sha256: str
    byte_count: int
    retrieved_at: str
    revision: str | None = None
    last_modified: str | None = None


class HTTPTransport(Protocol):
    def fetch(self, url: str, *, timeout: float, max_bytes: int) -> Any:
        """Return bytes, content type, and optional response metadata."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class UrllibHTTPTransport:
    """Small stdlib transport that rejects redirects and non-public destinations."""

    @staticmethod
    def _validate_url(url: str) -> urllib.parse.SplitResult:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise DocumentFetchError("Only absolute HTTP(S) URLs are supported")
        if parsed.username or parsed.password or parsed.fragment:
            raise DocumentFetchError("URL credentials and fragments are not accepted")
        if parsed.port not in {None, 80, 443}:
            raise DocumentFetchError("Non-standard HTTP ports are not accepted")
        host = parsed.hostname.rstrip(".").lower()
        if host in {"localhost", "localhost.localdomain"} or host.endswith((".localhost", ".local", ".internal")):
            raise DocumentFetchError("Local and internal hostnames are not accepted")
        try:
            addresses = {ipaddress.ip_address(host)}
        except ValueError:
            try:
                addresses = {
                    ipaddress.ip_address(item[4][0])
                    for item in socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
                }
            except OSError as exc:
                raise DocumentFetchError("Public hostname resolution failed") from exc
        if not addresses or any(not address.is_global for address in addresses):
            raise DocumentFetchError("Private, loopback, and non-global destinations are not accepted")
        return parsed

    def fetch(self, url: str, *, timeout: float, max_bytes: int) -> dict[str, Any]:
        parsed = self._validate_url(url)
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "PIKA-NativeResearchFetcher/1.0", "Accept": ", ".join(sorted(ALLOWED_CONTENT_TYPES))},
            method="GET",
        )
        opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        try:
            with opener.open(request, timeout=timeout) as response:
                if response.status != 200:
                    raise DocumentFetchError(f"HTTP status {response.status} is not accepted")
                headers = response.headers
                declared = headers.get("Content-Length")
                if declared:
                    try:
                        if int(declared) > max_bytes:
                            raise DocumentFetchError("Remote document exceeds configured byte limit")
                    except ValueError as exc:
                        raise DocumentFetchError("Invalid Content-Length header") from exc
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise DocumentFetchError("Remote document exceeds configured byte limit")
                return {
                    "body": body,
                    "content_type": headers.get_content_type(),
                    "url": response.geturl(),
                    "last_modified": headers.get("Last-Modified"),
                    "revision": headers.get("ETag"),
                }
        except urllib.error.HTTPError as exc:
            raise DocumentFetchError(f"HTTP request rejected with status {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise DocumentFetchError(f"HTTP fetch failed: {type(exc).__name__}") from exc


class DocumentFetcher:
    """Fetch bounded UTF-8 technical documents from local files or an HTTP transport."""

    def __init__(
        self,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        timeout: float = DEFAULT_TIMEOUT,
        allowed_content_types: set[str] | None = None,
        http_transport: HTTPTransport | Any | None = None,
    ) -> None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= 20 * 1024 * 1024:
            raise ValueError("max_bytes must be between 1 byte and 20 MiB")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0.1 <= float(timeout) <= 60:
            raise ValueError("timeout must be between 0.1 and 60 seconds")
        self.max_bytes = max_bytes
        self.timeout = float(timeout)
        self.allowed_content_types = set(allowed_content_types or ALLOWED_CONTENT_TYPES)
        self.http_transport = http_transport if http_transport is not None else UrllibHTTPTransport()

    @staticmethod
    def _content_type(value: str | None) -> str:
        if not isinstance(value, str) or not value.strip():
            raise DocumentFetchError("Document content type is missing")
        return value.split(";", 1)[0].strip().lower()

    def _finish(self, source: str, body: bytes, content_type: str, *, revision: str | None = None,
                last_modified: str | None = None) -> FetchedDocument:
        if not isinstance(body, bytes) or not body:
            raise DocumentFetchError("Document body must be non-empty bytes")
        if len(body) > self.max_bytes:
            raise DocumentFetchError("Document exceeds configured byte limit")
        normalized = self._content_type(content_type)
        if normalized not in self.allowed_content_types:
            raise DocumentFetchError(f"Content type is not accepted: {normalized}")
        if b"\x00" in body:
            raise DocumentFetchError("Binary content is not accepted; supply pre-extracted UTF-8 text")
        try:
            text = body.decode("utf-8-sig")
        except UnicodeError as exc:
            raise DocumentFetchError("Document must be UTF-8 text") from exc
        if not text.strip():
            raise DocumentFetchError("Document text is empty")
        retrieved = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return FetchedDocument(
            canonical_source=source,
            content_type=normalized,
            raw=body,
            text=text,
            sha256=hashlib.sha256(body).hexdigest(),
            byte_count=len(body),
            retrieved_at=retrieved,
            revision=revision[:256] if isinstance(revision, str) else None,
            last_modified=last_modified[:128] if isinstance(last_modified, str) else None,
        )

    def fetch(self, source: str) -> FetchedDocument:
        if not isinstance(source, str) or not source.strip() or len(source) > 4096:
            raise DocumentFetchError("source must be a non-empty path or URL of at most 4096 characters")
        source = source.strip()
        # urllib.parse treats a Windows drive prefix (for example C:\\)
        # as a URI scheme. Recognize absolute drive paths before URL parsing.
        is_windows_drive_path = len(source) >= 3 and source[0].isalpha() and source[1] == ":" and source[2] in (chr(92), "/")
        parsed = urllib.parse.urlsplit("") if is_windows_drive_path else urllib.parse.urlsplit(source)
        if parsed.scheme in {"http", "https"}:
            transport = self.http_transport
            try:
                result = transport.fetch(source, timeout=self.timeout, max_bytes=self.max_bytes)
            except DocumentFetchError:
                raise
            except Exception as exc:
                raise DocumentFetchError(f"HTTP transport failed: {type(exc).__name__}") from exc
            if isinstance(result, dict):
                body = result.get("body")
                content_type = result.get("content_type")
                canonical = result.get("url") or source
                revision = result.get("revision")
                last_modified = result.get("last_modified")
            elif isinstance(result, tuple) and len(result) in {2, 3}:
                body, content_type = result[:2]
                canonical = source
                metadata = result[2] if len(result) == 3 and isinstance(result[2], dict) else {}
                revision = metadata.get("revision")
                last_modified = metadata.get("last_modified")
            else:
                raise DocumentFetchError("HTTP transport returned an unsupported response")
            if not isinstance(canonical, str) or urllib.parse.urlsplit(canonical).scheme not in {"http", "https"}:
                raise DocumentFetchError("HTTP transport returned an invalid canonical URL")
            return self._finish(canonical, body, content_type, revision=revision, last_modified=last_modified)
        if parsed.scheme:
            raise DocumentFetchError("Only local paths and HTTP(S) sources are supported")
        path = Path(source).expanduser()
        if path.is_symlink():
            raise DocumentFetchError("Local source symlinks are rejected")
        try:
            resolved = path.resolve(strict=True)
            if not resolved.is_file():
                raise DocumentFetchError("Local source must be a regular file")
            stat_result = resolved.stat()
            if stat_result.st_size > self.max_bytes:
                raise DocumentFetchError("Local document exceeds configured byte limit")
            body = resolved.read_bytes()
        except OSError as exc:
            raise DocumentFetchError(f"Local document could not be read: {type(exc).__name__}") from exc
        content_type = mimetypes.guess_type(resolved.name)[0] or "text/plain"
        if content_type == "text/x-markdown":
            content_type = "text/markdown"
        return self._finish(resolved.as_uri(), body, content_type)

