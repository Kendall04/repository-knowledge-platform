"""Build the Lambda deployment package.

    python infra/aws/build_lambda.py cloud-native-eks-platform [more-project-ids...]

The package holds the application, its dependencies built for Lambda's
platform, the YAML of the listed projects and their current snapshots without
embeddings: the deployed assistant searches with BM25 only, which the
evaluation showed to be as good here and keeps the package small and cold
starts short. Index a project locally with ``rkp index`` before packaging it.

Output: infra/aws/build/lambda.zip
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUILD = Path(__file__).resolve().parent / "build"
PACKAGE = BUILD / "package"
DEPENDENCIES = ["fastapi", "pydantic", "pyyaml", "numpy", "anthropic", "mangum", "httpx"]
# Lambda's python3.13 runtime is Amazon Linux 2023 on arm64.
PLATFORMS = ["manylinux_2_28_aarch64", "manylinux2014_aarch64"]
PYTHON_VERSION = "3.13"
PRUNE = ("__pycache__", "tests", "testing", "_examples")


def install_dependencies() -> None:
    command = [
        sys.executable, "-m", "pip", "install", "--quiet", "--upgrade",
        "--target", str(PACKAGE),
        "--implementation", "cp", "--python-version", PYTHON_VERSION, "--only-binary=:all:",
    ]
    for platform in PLATFORMS:
        command += ["--platform", platform]
    subprocess.run([*command, *DEPENDENCIES], check=True)


def copy_application(project_ids: list[str]) -> None:
    shutil.copytree(ROOT / "src" / "rkp", PACKAGE / "rkp", ignore=shutil.ignore_patterns("__pycache__"))
    (PACKAGE / "projects").mkdir()
    for project_id in project_ids:
        config = ROOT / "projects" / f"{project_id}.yaml"
        if not config.exists():
            raise SystemExit(f"no project file {config}")
        shutil.copy(config, PACKAGE / "projects" / config.name)
        source = ROOT / "data" / "snapshots" / project_id
        pointer = source / "CURRENT"
        if not pointer.exists():
            raise SystemExit(f"{project_id} is not indexed; run `rkp index {project_id}` first")
        sha = pointer.read_text(encoding="utf-8").strip()
        target = PACKAGE / "data" / "snapshots" / project_id / sha
        target.mkdir(parents=True)
        shutil.copy(pointer, target.parent / "CURRENT")
        for name in ("manifest.json", "chunks.jsonl"):  # embeddings.npy is left out on purpose
            shutil.copy(source / sha / name, target / name)
        print(f"  {project_id} @ {sha[:12]}")


def prune() -> None:
    for path in sorted(PACKAGE.rglob("*"), reverse=True):
        if path.is_dir() and path.name in PRUNE and "rkp" not in path.relative_to(PACKAGE).parts[:1]:
            shutil.rmtree(path, ignore_errors=True)
    shutil.rmtree(PACKAGE / "bin", ignore_errors=True)


def make_zip() -> Path:
    target = BUILD / "lambda.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(PACKAGE.rglob("*")):
            if path.is_file():
                # A fixed timestamp keeps the archive identical for identical content.
                info = zipfile.ZipInfo(path.relative_to(PACKAGE).as_posix(), date_time=(2020, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                archive.writestr(info, path.read_bytes())
    return target


def main() -> None:
    project_ids = sys.argv[1:]
    if not project_ids:
        raise SystemExit(__doc__)
    shutil.rmtree(BUILD, ignore_errors=True)
    PACKAGE.mkdir(parents=True)
    print("installing dependencies for", ", ".join(PLATFORMS))
    install_dependencies()
    print("copying application and snapshots")
    copy_application(project_ids)
    prune()
    archive = make_zip()
    size = archive.stat().st_size
    unpacked = sum(p.stat().st_size for p in PACKAGE.rglob("*") if p.is_file())
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    print(f"{archive.relative_to(ROOT)}: {size / 1e6:.1f} MB zipped, {unpacked / 1e6:.1f} MB unpacked, sha256 {digest[:16]}")
    if size > 50e6:
        print("warning: over 50 MB, too large for a direct upload; publish it through S3")


if __name__ == "__main__":
    main()
