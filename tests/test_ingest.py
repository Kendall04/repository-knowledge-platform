from __future__ import annotations

import tarfile

import pytest

from rkp import github
from rkp.chunking import chunk_document
from rkp.config import KnowledgeConfig, PathFilter, ProjectConfig, RepositoryConfig
from rkp.embeddings import HashingEmbedder
from rkp.snapshot import build_snapshot, load_snapshot

from .conftest import RECOVERY_MD, SHA, make_archive


def test_blocks_keep_exact_source_lines():
    source_lines = RECOVERY_MD.splitlines()
    for chunk in chunk_document("docs/recovery.md", RECOVERY_MD):
        for block in chunk.blocks:
            original = "\n".join(source_lines[block.start_line - 1 : block.end_line])
            assert block.text == original


def test_heading_path_and_code_fence_stay_whole():
    chunks = chunk_document("docs/recovery.md", RECOVERY_MD)
    blocks = [(chunk.heading, block) for chunk in chunks for block in chunk.blocks]
    fence = next(block for _, block in blocks if block.text.startswith("```"))
    assert fence.text.endswith("```") and "restore --from" in fence.text
    nat = next(heading for heading, block in blocks if "health check" in block.text)
    assert nat[0] == "Recovery"


def test_large_documents_split_into_bounded_chunks():
    text = "# Big\n\n" + "\n\n".join(f"Paragraph {i} " + "word " * 60 for i in range(40))
    chunks = chunk_document("big.md", text)
    assert len(chunks) > 5
    assert all(len(chunk.text) <= 2000 for chunk in chunks)
    covered = [block.start_line for chunk in chunks for block in chunk.blocks]
    assert covered == sorted(covered)


def test_path_filter_always_blocks_secret_material():
    allow_everything = PathFilter(KnowledgeConfig(include=["**"]))
    for path in (".env", "config/.env.production", "infra/terraform.tfstate", "keys/server.pem",
                 "docs/secrets/notes.md", "app/packages.lock.json"):
        assert not allow_everything.allows(path), path
    assert allow_everything.allows("docs/guide.md")
    assert not allow_everything.allows("src/main.py")


def test_snapshot_only_contains_allowed_files(workspace):
    snapshot = load_snapshot(workspace.settings.data_dir, "demo")
    assert [f["path"] for f in snapshot.manifest["files"]] == ["README.md", "docs/recovery.md"]
    assert "hunter2" not in " ".join(chunk.text for chunk in snapshot.chunks)


def test_reindexing_same_commit_reproduces_the_manifest(workspace, archive):
    manifest = workspace.settings.data_dir / "snapshots" / "demo" / SHA / "manifest.json"
    before = manifest.read_bytes()
    build_snapshot(
        workspace.projects["demo"], workspace.settings.data_dir,
        embedder=HashingEmbedder(), archive=archive, sha=SHA,
    )
    assert manifest.read_bytes() == before


def test_projects_share_one_embedder_instance(workspace, archive):
    """A copy of the model per project ran a 153-project red-team run out of memory."""
    from rkp.embeddings import load_embedder

    assert load_embedder("hashing:256") is load_embedder("hashing:256")
    second = workspace.projects["demo"].model_copy(update={"id": "demo-two"})
    workspace.projects["demo-two"] = second
    build_snapshot(second, workspace.settings.data_dir, embedder=HashingEmbedder(), archive=archive, sha=SHA)
    workspace.index("demo")
    workspace.index("demo-two")
    first_retriever = workspace._indexes["demo"][1]
    second_retriever = workspace._indexes["demo-two"][1]
    assert first_retriever._embedder is second_retriever._embedder


def test_archive_links_and_traversal_are_ignored():
    link = tarfile.TarInfo(f"demo-{SHA}/docs/link.md")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    archive = make_archive({"docs/ok.md": b"# Ok\n\nfine\n", "../escape.md": b"# no\n"}, extra=[link])
    allow = PathFilter(KnowledgeConfig(include=["**"]))
    paths = [path for path, _ in github.iter_archive_files(archive, allow, 100_000)]
    assert paths == ["docs/ok.md"]


def test_permalink_is_commit_pinned_and_markdown_uses_plain_view():
    url = github.permalink("acme/demo", SHA, "docs/my file.md", 7, 9)
    assert url == f"https://github.com/acme/demo/blob/{SHA}/docs/my%20file.md?plain=1#L7-L9"
    assert github.permalink("acme/demo", SHA, "data.json", 3, 3).endswith("/data.json#L3")


@pytest.mark.parametrize("slug", ["acme", "acme/demo/extra", "../etc/passwd", "acme/..", "http://x/y"])
def test_repository_slug_is_validated(slug):
    with pytest.raises(ValueError):
        RepositoryConfig(slug=slug)


def test_unknown_config_keys_are_rejected():
    with pytest.raises(ValueError):
        ProjectConfig.model_validate(
            {"id": "x1", "name": "X", "description": "d", "repository": {"slug": "a/b"},
             "knowledge": {"include": ["README.md"]}, "allow_general_knowledge": True}
        )
