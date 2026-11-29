"""Versioned, immutable knowledge snapshots.

``data/snapshots/<project>/<commit sha>/`` holds everything derived from one
commit. ``CURRENT`` names the snapshot being served, so publishing a new index
(or rolling back) is one small file write and answers always cite the commit
they were built from.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import github
from .chunking import Chunk, chunk_document
from .config import PathFilter, ProjectConfig
from .embeddings import Embedder


@dataclass
class Snapshot:
    project_id: str
    slug: str
    sha: str
    chunks: list[Chunk]
    embeddings: np.ndarray | None
    embedder_name: str | None
    manifest: dict


def _project_dir(data_dir: Path, project_id: str) -> Path:
    return data_dir / "snapshots" / project_id


def build_snapshot(
    project: ProjectConfig,
    data_dir: Path,
    *,
    embedder: Embedder | None,
    archive: bytes | None = None,
    sha: str | None = None,
) -> Snapshot:
    """Index the project's repository at one commit and make it current.

    ``archive`` and ``sha`` can be supplied to index without the network
    (tests); otherwise the configured ref is resolved and downloaded.
    """
    slug = project.repository.slug
    sha = sha or github.resolve_sha(slug, project.repository.ref)
    archive = archive if archive is not None else github.download_archive(slug, sha)

    files: list[dict] = []
    chunks: list[Chunk] = []
    path_filter = PathFilter(project.knowledge)
    for path, text in sorted(
        github.iter_archive_files(archive, path_filter, project.knowledge.max_file_bytes)
    ):
        file_chunks = chunk_document(path, text)
        if not file_chunks:
            continue
        chunks.extend(file_chunks)
        files.append(
            {
                "path": path,
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "lines": len(text.splitlines()),
                "chunks": len(file_chunks),
            }
        )
    if not chunks:
        raise ValueError(
            f"no indexable files matched for {project.id}; check knowledge.include"
        )

    embeddings = embedder.embed_documents([c.search_text for c in chunks]) if embedder else None
    # No timestamps: indexing the same commit with the same configuration
    # must reproduce this manifest byte for byte.
    manifest = {
        "project": project.id,
        "repository": slug,
        "ref": project.repository.ref,
        "sha": sha,
        "embedder": embedder.name if embedder else None,
        "chunk_count": len(chunks),
        "files": files,
    }

    target = _project_dir(data_dir, project.id) / sha
    target.mkdir(parents=True, exist_ok=True)
    with (target / "chunks.jsonl").open("w", encoding="utf-8", newline="\n") as fh:
        for chunk in chunks:
            fh.write(json.dumps(chunk.to_dict(), ensure_ascii=False) + "\n")
    if embeddings is not None:
        np.save(target / "embeddings.npy", embeddings)
    elif (target / "embeddings.npy").exists():
        (target / "embeddings.npy").unlink()
    (target / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    (_project_dir(data_dir, project.id) / "CURRENT").write_text(sha, encoding="utf-8")
    return Snapshot(project.id, slug, sha, chunks, embeddings, manifest["embedder"], manifest)


def current_sha(data_dir: Path, project_id: str) -> str | None:
    pointer = _project_dir(data_dir, project_id) / "CURRENT"
    if not pointer.exists():
        return None
    sha = pointer.read_text(encoding="utf-8").strip()
    return sha if github.SHA.match(sha) else None


def load_snapshot(data_dir: Path, project_id: str, sha: str | None = None) -> Snapshot:
    sha = sha or current_sha(data_dir, project_id)
    if sha is None:
        raise FileNotFoundError(
            f"project {project_id!r} has no snapshot yet; run `rkp index {project_id}`"
        )
    source = _project_dir(data_dir, project_id) / sha
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    with (source / "chunks.jsonl").open(encoding="utf-8") as fh:
        chunks = [Chunk.from_dict(json.loads(line)) for line in fh if line.strip()]
    vectors = source / "embeddings.npy"
    embeddings = np.load(vectors, allow_pickle=False) if vectors.exists() else None
    return Snapshot(
        project_id, manifest["repository"], sha, chunks, embeddings, manifest["embedder"], manifest
    )
