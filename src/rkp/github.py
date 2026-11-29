"""Read-only access to public GitHub repositories.

The only network destinations are the two GitHub hosts below, with URLs built
from a validated ``owner/name`` slug and a resolved commit SHA. Repository
content is treated strictly as data: nothing downloaded is executed, imported
or written to disk outside the snapshot directory.
"""

from __future__ import annotations

import io
import os
import re
import tarfile
from collections.abc import Iterator
from urllib.parse import quote

import httpx

from .config import PathFilter

API_HOST = "https://api.github.com"
ARCHIVE_HOST = "https://codeload.github.com"
SHA = re.compile(r"^[0-9a-f]{40}$")
MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
MARKDOWN_SUFFIXES = (".md", ".markdown")


def _headers() -> dict[str, str]:
    headers = {"User-Agent": "repository-knowledge-platform"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def resolve_sha(slug: str, ref: str, *, client: httpx.Client | None = None) -> str:
    """Resolve a branch, tag or SHA to the full commit SHA it points at now."""
    owned = client is None
    client = client or httpx.Client(timeout=30)
    try:
        response = client.get(
            f"{API_HOST}/repos/{slug}/commits/{quote(ref, safe='')}",
            headers={**_headers(), "Accept": "application/vnd.github.sha"},
        )
        response.raise_for_status()
        sha = response.text.strip()
    finally:
        if owned:
            client.close()
    if not SHA.match(sha):
        raise ValueError(f"GitHub returned an unexpected commit id for {slug}@{ref}")
    return sha


def download_archive(slug: str, sha: str, *, client: httpx.Client | None = None) -> bytes:
    if not SHA.match(sha):
        raise ValueError("archives are only downloaded by full commit SHA")
    owned = client is None
    client = client or httpx.Client(timeout=120, follow_redirects=False)
    try:
        response = client.get(f"{ARCHIVE_HOST}/{slug}/tar.gz/{sha}", headers=_headers())
        response.raise_for_status()
        data = response.content
    finally:
        if owned:
            client.close()
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("repository archive is larger than the allowed size")
    return data


def iter_archive_files(
    archive: bytes, path_filter: PathFilter, max_file_bytes: int
) -> Iterator[tuple[str, str]]:
    """Yield ``(repo_relative_path, text)`` for the files a project may index.

    Only regular files are read (links and devices are skipped), paths are
    taken relative to the archive's single top-level directory, and files that
    are too large or not valid UTF-8 are skipped.
    """
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar:
            if not member.isfile():
                continue
            parts = member.name.split("/", 1)
            if len(parts) != 2:
                continue
            path = parts[1]
            if path.startswith("/") or ".." in path.split("/"):
                continue
            if not path_filter.allows(path) or member.size > max_file_bytes:
                continue
            handle = tar.extractfile(member)
            if handle is None:
                continue
            try:
                text = handle.read().decode("utf-8")
            except UnicodeDecodeError:
                continue
            yield path, text


def permalink(slug: str, sha: str, path: str, start_line: int, end_line: int) -> str:
    """Commit-pinned link to a line range. Built here, never by the model."""
    url = f"https://github.com/{slug}/blob/{sha}/{quote(path, safe='/')}"
    if path.lower().endswith(MARKDOWN_SUFFIXES):
        # Without ?plain=1 GitHub shows rendered Markdown and ignores #L anchors.
        url += "?plain=1"
    anchor = f"#L{start_line}" if start_line == end_line else f"#L{start_line}-L{end_line}"
    return url + anchor
