from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, create_model, field_validator, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=3500)]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=180)]
Strings = Annotated[list[Text], Field(min_length=2, max_length=12)]
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{1,58}$")]
Node = Annotated[str, StringConstraints(pattern=r"^test_feature\.py::test_[a-z][a-z0-9_]*$")]
Source = Annotated[str, StringConstraints(pattern=r"^src/click/(?:[A-Za-z_]\w*/)*[A-Za-z_]\w*\.py$")]
State = Literal["proposed", "generated", "validating", "accepted", "rejected", "blocked", "fixture"]
Failure = Literal["environment", "packaging", "test", "implementation", "task-definition"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class ProviderConfig(Model):
    kind: Literal["openai-compatible", "fixture"] = "openai-compatible"
    endpoint: str = ""
    model: str = ""
    credential_env: str = Field(default="CODEFOUNDRY_API_KEY", pattern=r"^[A-Z_][A-Z0-9_]*$")
    output_limit_field: Literal["max_completion_tokens", "max_tokens"] = "max_completion_tokens"
    output_tokens: int = Field(default=5000, ge=128, le=65536)
    timeout_seconds: int = Field(default=120, ge=1, le=600)

    @field_validator("endpoint")
    @classmethod
    def base_url(cls, v: str):
        if v:
            u = urlsplit(v)
            local = u.scheme == "http" and u.hostname in {"127.0.0.1", "localhost", "::1"}
            if (u.scheme != "https" and not local) or not u.hostname or u.username or u.password or u.query or u.fragment:
                raise ValueError("Use an HTTPS base URL without credentials, query or fragment")
        return v.rstrip("/")


class Limits(Model):
    calls: int = Field(default=0, ge=0, le=5000)
    tokens: int = Field(default=0, ge=0)
    duration_seconds: int = Field(default=21600, ge=1, le=604800)
    candidate_surplus: int = Field(default=4, ge=1, le=12)
    repair_attempts: int = Field(default=2, ge=0, le=5)
    malformed_retries: int = Field(default=1, ge=0, le=3)
    dollars: float | None = Field(default=None, gt=0)
    input_price: float | None = Field(default=None, ge=0)
    output_price: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def prices(self):
        if (self.input_price is None) != (self.output_price is None) or (self.dollars is not None and self.input_price is None):
            raise ValueError("Monetary limits require both per-million-token rates")
        return self


class Config(Model):
    provider: ProviderConfig = Field(default_factory=ProviderConfig)
    limits: Limits = Field(default_factory=Limits)

    @classmethod
    def load(cls, path: Path):
        return cls.model_validate(tomllib.loads(path.read_text("utf-8")))


class Candidate(Model):
    slug: Slug
    title: Short
    need: Text
    behavior: Text
    criteria: Strings
    area: Annotated[list[Source], Field(min_length=1, max_length=4)]
    mechanism: Short
    complexity: Literal["medium", "hard"]
    search_terms: Annotated[list[Short], Field(min_length=2, max_length=8)]


class Plan(Model):
    candidates: Annotated[list[Candidate], Field(min_length=2, max_length=32)]


def plan_schema(count: int):
    return create_model("ProposalBatch", __base__=Plan, candidates=(list[Candidate], Field(min_length=count, max_length=count)))


class Assessment(Model):
    feasible: bool
    unambiguous: bool
    novel: bool
    diverse: bool
    substantive_feature: bool
    rationale: Text
    upstream_paths: Annotated[list[Short], Field(min_length=1, max_length=12)]

    def approved(self):
        return all((self.feasible, self.unambiguous, self.novel, self.diverse, self.substantive_feature))


class Edit(Model):
    path: Source
    before: Annotated[str, Field(min_length=1, max_length=18000)]
    after: Annotated[str, Field(min_length=1, max_length=30000)]


class FeatureCase(Model):
    node: Node
    missing_message: Short


class Tests(Model):
    source: Annotated[str, Field(min_length=50, max_length=36000)]
    cases: Annotated[list[FeatureCase], Field(min_length=2, max_length=16)]


class Mutation(Model):
    description: Text
    edit: Edit
    killed_by: Node


class Implementation(Model):
    edits: Annotated[list[Edit], Field(min_length=1, max_length=16)]
    mutation: Mutation


class Review(Model):
    aligned: bool
    behavioral_tests: bool
    covers_edges: bool
    meaningful_mutation: bool
    safe: bool
    rationale: Text

    def approved(self):
        return all((self.aligned, self.behavioral_tests, self.covers_edges, self.meaningful_mutation, self.safe))


class CandidateRecord(Model):
    candidate: Candidate
    status: State = "proposed"
    attempt: int = 0
    history: list[dict] = Field(default_factory=list)
    package: str | None = None
    fingerprint: str | None = None
    review_sha256: str | None = None


class Validation(Model):
    passed: bool
    category: Failure | None = None
    detail: str
    fingerprint: str
    passes: list[dict] = Field(default_factory=list)


def safe_source(path: str) -> str:
    if not re.fullmatch(r"src/click/(?:[A-Za-z_]\w*/)*[A-Za-z_]\w*\.py", path, re.ASCII):
        raise ValueError(f"Protected or invalid source path {path!r}")
    return path
