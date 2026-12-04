"""Locate the bundled sample data, whether run from a checkout, an editable install or a container."""
from __future__ import annotations

import os
from pathlib import Path

SAMPLE_FILE = "sample_conversations.jsonl"
EXPECTED_FILE = "expected_outcomes.json"


def data_dir() -> Path:
    """VOICEGUARD_DATA_DIR if set; else <repo root>/data next to the package; else ./data."""
    env = os.environ.get("VOICEGUARD_DATA_DIR")
    if env:
        return Path(env)
    repo_data = Path(__file__).resolve().parents[2] / "data"
    return repo_data if repo_data.is_dir() else Path.cwd() / "data"


def data_file(name: str) -> Path:
    return data_dir() / name
