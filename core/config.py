"""Recipe discovery, loading, and validation."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SANDBOX_NAME = "media-operator"


def _parse_bool(value: str | None, default: bool = True) -> bool:
    if value is None:
        return default
    norm = value.strip().lower()
    if norm in ("1", "true", "yes", "on"):
        return True
    if norm in ("0", "false", "no", "off"):
        return False
    return default


def load_operator_env(repo_root: Path | None = None, *, override: bool = False) -> dict[str, str]:
    """Load key=value pairs from `<repo_root>/.env` without external dependencies.

    Existing environment variables are preserved unless `override=True`.
    """
    root = (repo_root or REPO_ROOT).resolve()
    env_path = root / ".env"
    loaded: dict[str, str] = {}
    if not env_path.is_file():
        return loaded

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        loaded[key] = val
        if override or key not in os.environ:
            os.environ[key] = val

    return loaded


@dataclass
class StorageConfig:
    """Adaptive storage layout loaded from `.env` / environment variables."""

    env_file: Path
    env_exists: bool
    media_root: Path | None
    downloads_dir: Path | None
    media_dir: Path | None
    sandbox_name: str = DEFAULT_SANDBOX_NAME
    shared_auth: bool = True

    def validate(self) -> list[str]:
        """Return human-readable validation errors for missing storage paths."""
        errors: list[str] = []
        if self.media_root is None:
            errors.append(
                f"MEDIA_ROOT is not set (copy .env.example to {self.env_file} and set MEDIA_ROOT)"
            )
            return errors
        if not self.media_root.is_dir():
            errors.append(f"MEDIA_ROOT directory does not exist: {self.media_root}")
        if self.downloads_dir is not None and not self.downloads_dir.is_dir():
            errors.append(f"Downloads directory does not exist: {self.downloads_dir}")
        if self.media_dir is not None and not self.media_dir.is_dir():
            errors.append(f"Media directory does not exist: {self.media_dir}")
        return errors


def resolve_storage_config(repo_root: Path | None = None) -> StorageConfig:
    """Resolve storage paths and SBX defaults from `.env` and process environment."""
    root = (repo_root or REPO_ROOT).resolve()
    env_file = root / ".env"
    load_operator_env(root)

    raw_root = os.environ.get("MEDIA_ROOT", "").strip()
    media_root = Path(raw_root).expanduser().resolve() if raw_root else None

    raw_dl = os.environ.get("DOWNLOADS_DIR", "").strip()
    raw_media = os.environ.get("MEDIA_DIR", "").strip()

    downloads_dir = (
        Path(raw_dl).expanduser().resolve()
        if raw_dl
        else (media_root / "Downloads" if media_root else None)
    )
    media_dir = (
        Path(raw_media).expanduser().resolve()
        if raw_media
        else (media_root / "Media" if media_root else None)
    )

    sandbox_name = os.environ.get("SANDBOX_NAME", "").strip() or DEFAULT_SANDBOX_NAME
    shared_auth = _parse_bool(os.environ.get("SHARED_AUTH"), default=True)

    return StorageConfig(
        env_file=env_file,
        env_exists=env_file.is_file(),
        media_root=media_root,
        downloads_dir=downloads_dir,
        media_dir=media_dir,
        sandbox_name=sandbox_name,
        shared_auth=shared_auth,
    )


@dataclass
class RecipeConfig:
    name: str
    version: str
    description: str
    path: Path
    instructions_file: Path
    gpu_default: bool = False
    network_default: bool = False
    timeout: str = "2h"
    resources: dict[str, Any] = field(default_factory=lambda: {
        "memory": "8g",
        "cpus": "4",
        "pids": "4096",
    })


class RecipeError(Exception):
    """Raised when recipe cannot be loaded or is invalid."""
    pass


def load_recipe(recipes_dir: Path, name: str) -> RecipeConfig:
    """Load and validate a recipe from the given directory."""
    recipe_dir = recipes_dir / name
    if not recipe_dir.is_dir():
        raise RecipeError(f"Recipe '{name}' not found at {recipe_dir}")

    config_path = recipe_dir / "config.json"
    instructions_path = recipe_dir / "INSTRUCTIONS.md"

    if not instructions_path.is_file():
        raise RecipeError(f"Recipe '{name}' is missing required 'INSTRUCTIONS.md' file.")

    if not config_path.is_file():
        raise RecipeError(f"Recipe '{name}' is missing required 'config.json' file.")

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise RecipeError(f"Failed to parse {config_path}: {e}") from e

    return RecipeConfig(
        name=data.get("name", name),
        version=data.get("version", "1.0.0"),
        description=data.get("description", "No description provided."),
        path=recipe_dir.resolve(),
        instructions_file=instructions_path.resolve(),
        gpu_default=bool(data.get("gpu", False)),
        network_default=bool(data.get("network", False)),
        timeout=str(data.get("timeout", "2h")),
        resources=data.get("resources", {
            "memory": "8g",
            "cpus": "4",
            "pids": "4096",
        }),
    )


def list_recipes(recipes_dir: Path) -> list[RecipeConfig]:
    """Scan and list all valid recipes in recipes_dir."""
    recipes: list[RecipeConfig] = []
    if not recipes_dir.is_dir():
        return recipes

    for item in sorted(recipes_dir.iterdir()):
        if item.is_dir() and (item / "INSTRUCTIONS.md").is_file():
            try:
                recipes.append(load_recipe(recipes_dir, item.name))
            except RecipeError:
                continue

    return recipes
