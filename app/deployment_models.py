import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

DeploymentMode = Literal["compose", "systemd"]


def _validate_branch(value: str) -> str:
    value = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", value) or ".." in value:
        raise ValueError("branch contains unsupported characters")
    return value


def _validate_repo(value: str) -> str:
    value = value.strip()
    if not re.fullmatch(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?", value):
        raise ValueError("repository must be a GitHub HTTPS URL")
    return value


def _validate_domain(value: str) -> str:
    value = value.strip().lower()
    if not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", value):
        raise ValueError("domain must be a hostname")
    return value


def _validate_relative_path(value: str) -> str:
    value = value.strip().replace("\\", "/")
    if not value or value.startswith("/") or value == "." or ".." in value.split("/"):
        raise ValueError("path must stay inside the project")
    return value


class RepositoryInput(BaseModel):
    repo: str
    branch: str = "main"
    domain: str

    _repo = field_validator("repo")( _validate_repo)
    _branch = field_validator("branch")( _validate_branch)
    _domain = field_validator("domain")( _validate_domain)


class FrontendInput(RepositoryInput):
    port: int = Field(default=8080, ge=1024, le=65535)
    build_command: str = "npm run build"
    output_dir: str = "dist"

    _output_dir = field_validator("output_dir")( _validate_relative_path)

    @field_validator("build_command")
    @classmethod
    def validate_build_command(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"(?:npm|pnpm|yarn) (?:run )?[A-Za-z0-9:_-]+(?: [A-Za-z0-9._/-]+)*", value):
            raise ValueError("build command must be a package-manager command")
        return value


class BackendInput(RepositoryInput):
    port: int = Field(default=8000, ge=1024, le=65535)
    health_path: str = "/api/health"

    @field_validator("health_path")
    @classmethod
    def validate_health_path(cls, value: str) -> str:
        if not value.startswith("/") or " " in value or ".." in value:
            raise ValueError("health path must be an absolute URL path")
        return value


class DeploymentInput(BaseModel):
    deployment_mode: DeploymentMode = "systemd"
    frontend: FrontendInput | None = None
    backend: BackendInput | None = None
    environment: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_repositories(self):
        if not self.frontend or not self.backend:
            raise ValueError("frontend and backend repositories are required")
        for key in self.environment:
            if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", key):
                raise ValueError("environment variable names must be uppercase identifiers")
        return self
