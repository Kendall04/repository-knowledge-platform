from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest

from rkp.config import ProjectConfig
from rkp.embeddings import HashingEmbedder
from rkp.service import Runtime, Settings
from rkp.snapshot import build_snapshot

SHA = "a" * 40

RECOVERY_MD = """\
# Recovery

Intro paragraph about recovery.

## NAT instance

When the NAT instance fails, a health check replaces it
and the private route table is repointed.

## Database

SQL Server backups are copied to S3 every night.

```bash
restore --from s3://bucket/backup.bak
```
"""

PROJECT_YAML = """\
id: demo
name: Demo Project
description: A demo project used by the test suite.
repository:
  slug: acme/demo
  ref: main
knowledge:
  include: ["README.md", "docs/**/*.md"]
assistant:
  languages: [en, es]
widget:
  allowed_origins: ["http://site.test"]
limits:
  requests_per_minute_per_ip: 3
  daily_requests: 5
"""


def make_archive(files: dict[str, bytes], *, extra: list[tarfile.TarInfo] | None = None) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"demo-{SHA}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for info in extra or []:
            tar.addfile(info)
    return buffer.getvalue()


@pytest.fixture
def archive() -> bytes:
    return make_archive(
        {
            "README.md": b"# Demo\n\nThe demo project deploys an API on ECS.\n",
            "docs/recovery.md": RECOVERY_MD.encode(),
            "docs/secrets/passwords.md": b"# Secret\n\nhunter2\n",
            ".env": b"TOKEN=abc\n",
            "src/app.py": b"print('not indexed')\n",
        }
    )


@pytest.fixture
def workspace(tmp_path: Path, archive: bytes) -> Runtime:
    projects = tmp_path / "projects"
    projects.mkdir()
    (projects / "demo.yaml").write_text(PROJECT_YAML, encoding="utf-8")
    settings = Settings(projects_dir=projects, data_dir=tmp_path / "data", provider="mock")
    runtime = Runtime(settings)
    build_snapshot(
        runtime.projects["demo"], settings.data_dir, embedder=HashingEmbedder(), archive=archive, sha=SHA
    )
    return runtime


@pytest.fixture
def project(workspace: Runtime) -> ProjectConfig:
    return workspace.projects["demo"]
