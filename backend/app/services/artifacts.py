"""Artifact storage: files under ``<DATA_DIR>/runs/<run_id>/`` with a row in ``artifacts``."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

from app.db import Database
from app.errors import FatalAgentError
from app.models import Artifact
from app.redaction import redact, redact_obj
from app.timeutil import now_iso

SUBDIRS = {
    "SCREENSHOT": "screenshots", "ERROR_SCREENSHOT": "screenshots", "APPROVAL_SCREENSHOT": "screenshots",
    "CSV": "files", "DOWNLOAD": "downloads", "EXTRACTED_DATA": "data", "REPORT_MD": "reports",
    "REPORT_HTML": "reports", "REPORT_JSON": "reports", "TRACE": "trace",
}


def run_dir(data_dir: Path, run_id: int) -> Path:
    return data_dir / "runs" / str(run_id)


def store_artifact(db: Database, data_dir: Path, *, run_id: int, kind: str, name: str,
                   mime_type: str, content: bytes | None = None, path: Path | None = None,
                   action_id: int | None = None, meta: dict[str, Any] | None = None) -> Artifact:
    """Write (or adopt) a file inside the run folder and record it. Raises STORAGE_ERROR (E14)."""
    name = redact(name, passwords_only=True)
    base = run_dir(data_dir, run_id)
    target_dir = base / SUBDIRS[kind]
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        if content is not None:
            target = target_dir / name
            n = 1
            while target.exists():
                stem, dot, ext = name.rpartition(".")
                target = target_dir / (f"{stem}_{n}.{ext}" if dot else f"{name}_{n}")
                n += 1
            target.write_bytes(content)
        elif path is not None:
            path = Path(path).resolve()
            if not path.is_relative_to(base.resolve()):
                target = target_dir / path.name
                shutil.copyfile(path, target)
            else:
                target = path
        else:
            raise ValueError("content or path is required")
        data = target.read_bytes()
    except OSError as exc:
        raise FatalAgentError(f"Could not store artifact {name}: {exc}", code="STORAGE_ERROR") from exc

    row = Artifact(run_id=run_id, action_id=action_id, kind=kind, name=target.name,
                   file_path=str(target.relative_to(data_dir)).replace("\\", "/"), mime_type=mime_type,
                   size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
                   meta_json=json.dumps(redact_obj(meta)) if meta is not None else None, created_at=now_iso())

    def _ins(s: Any) -> Artifact:
        s.add(row)
        s.flush()
        return row

    return db.run(_ins)


def artifact_path(data_dir: Path, artifact: Artifact) -> Path:
    p = (data_dir / artifact.file_path).resolve()
    if not p.is_relative_to(data_dir.resolve()):
        raise ValueError("Artifact path escapes the data directory")
    return p
