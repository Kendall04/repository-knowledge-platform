"""Declarative project configuration.

One YAML file per indexed repository. Nothing about a specific repository lives
in the code: registering a new one means adding a file under ``projects/``.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

PROJECT_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
REPO_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
GIT_REF = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")

# Applied to every project on top of its own ``exclude`` list. A project cannot
# opt out: these are files that must never reach a model's context.
ALWAYS_EXCLUDE = [
    "**/.env*",
    "**/*.tfstate*",
    "**/*.tfvars",
    "**/*.pem",
    "**/*.key",
    "**/*.pfx",
    "**/*.p12",
    "**/id_rsa*",
    "**/secrets/**",
    "**/.git/**",
    "**/node_modules/**",
    "**/*.lock.json",
    "**/package-lock.json",
]

# v1 indexes prose and structured evidence, not source code.
INDEXABLE_SUFFIXES = (".md", ".markdown", ".txt", ".json", ".yaml", ".yml")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RepositoryConfig(_Strict):
    slug: str
    ref: str = "main"

    @field_validator("slug")
    @classmethod
    def _slug(cls, v: str) -> str:
        if not REPO_SLUG.match(v) or ".." in v:
            raise ValueError("repository.slug must look like 'owner/name'")
        return v

    @field_validator("ref")
    @classmethod
    def _ref(cls, v: str) -> str:
        if not GIT_REF.match(v) or ".." in v:
            raise ValueError("repository.ref is not a valid branch, tag or SHA")
        return v


class KnowledgeConfig(_Strict):
    include: list[str] = Field(min_length=1)
    exclude: list[str] = []
    max_file_bytes: int = Field(default=200_000, ge=1_000, le=2_000_000)
    # Language the indexed documents are written in. Questions in any other
    # language are translated to it before retrieval.
    language: str = Field(default="en", pattern=r"^[a-z]{2}$")


class AssistantConfig(_Strict):
    languages: list[str] = ["en"]
    welcome: dict[str, str] = {}
    suggested_questions: dict[str, list[str]] = {}
    require_citations: bool = True
    # Hosts an answer may mention besides github.com and loopback addresses.
    # Any other URL or domain is removed from the answer before it is returned,
    # whatever the documents or the model say.
    allowed_link_hosts: list[str] = []

    @field_validator("allowed_link_hosts")
    @classmethod
    def _hosts(cls, hosts: list[str]) -> list[str]:
        for host in hosts:
            if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", host):
                raise ValueError(f"allowed_link_hosts entries are bare lowercase hostnames, got {host!r}")
        return hosts


class WidgetConfig(_Strict):
    # Browser origins allowed to call this project's API (CORS). This limits
    # which sites can embed the widget; it is not authentication.
    allowed_origins: list[str] = []
    accent: str = "#2f6feb"

    @field_validator("accent")
    @classmethod
    def _accent(cls, v: str) -> str:
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", v):
            raise ValueError("widget.accent must be a #rrggbb color")
        return v


class LimitsConfig(_Strict):
    max_question_chars: int = Field(default=400, ge=20, le=2_000)
    requests_per_minute_per_ip: int = Field(default=6, ge=1)
    daily_requests: int = Field(default=300, ge=1)
    daily_budget_usd: float = Field(default=1.0, gt=0)


class ProjectConfig(_Strict):
    id: str
    name: str
    # One or two sentences. Goes into the system prompt so the model knows
    # what counts as on-topic.
    description: str
    repository: RepositoryConfig
    knowledge: KnowledgeConfig
    assistant: AssistantConfig = AssistantConfig()
    widget: WidgetConfig = WidgetConfig()
    limits: LimitsConfig = LimitsConfig()

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not PROJECT_ID.match(v):
            raise ValueError("id must be lowercase letters, digits and dashes")
        return v


def load_project(path: Path) -> ProjectConfig:
    with path.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    return ProjectConfig.model_validate(raw)


def load_projects(directory: Path) -> dict[str, ProjectConfig]:
    projects: dict[str, ProjectConfig] = {}
    for path in sorted(directory.glob("*.y*ml")):
        project = load_project(path)
        if project.id in projects:
            raise ValueError(f"duplicate project id {project.id!r} in {path}")
        projects[project.id] = project
    return projects


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a repo-relative glob (``**``, ``*``, ``?``) to a regex."""
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z", re.IGNORECASE)


class PathFilter:
    """Decides which repository paths may be indexed for a project."""

    def __init__(self, knowledge: KnowledgeConfig) -> None:
        self._include = [glob_to_regex(p) for p in knowledge.include]
        self._exclude = [glob_to_regex(p) for p in [*ALWAYS_EXCLUDE, *knowledge.exclude]]

    def allows(self, path: str) -> bool:
        if not path.lower().endswith(INDEXABLE_SUFFIXES):
            return False
        if any(rx.match(path) for rx in self._exclude):
            return False
        return any(rx.match(path) for rx in self._include)
