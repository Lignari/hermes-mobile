"""Pure configuration helpers shared by the Stock Bridge and the standalone installer."""
from __future__ import annotations

import os
import re
from pathlib import Path

SAFE_GITHUB_REPO = re.compile(r'^[A-Za-z0-9_.-]{1,64}/[A-Za-z0-9_.-]{1,100}$')


def normalize_github_repo(value: object) -> str | None:
    """Normalize the optional configuration field before validation and persistence."""
    if value is None:
        return None
    if isinstance(value, str):
        slug = value.strip()
        if not slug or SAFE_GITHUB_REPO.fullmatch(slug):
            return slug
    raise ValueError('github_updates_repo must be owner/repo or null')


def resolve_ota_directory(project_root: Path) -> Path:
    """Select a local directory without following links or touching the filesystem."""
    raw = os.environ.get('HERMES_OTA_DIR', '').strip()
    if not raw:
        return project_root / '.private' / 'ota'
    path = Path(raw)
    if (not path.is_absolute() or raw.startswith(('\\\\', '//')) or '..' in path.parts
            or path == path.parent or '\x00' in raw):
        raise ValueError('HERMES_OTA_DIR must be an absolute local directory below the filesystem root')
    return path
