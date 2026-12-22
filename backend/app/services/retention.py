"""Run retention (spec 12.5): screenshots and extracted data may contain personal data from visited sites.

Setting ``run_retention_days`` (default 0 = keep everything). When set, finished runs that ended more than that
many days ago are deleted with their files, at startup and then hourly. Evaluation runs are kept: they are the
evidence behind stored evaluation results. Each purge is audited (``RUNS_PURGED``); the audit log itself is
never purged.
"""

from __future__ import annotations

import logging
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select

from app.db import Database
from app.models import Run
from app.services import audit
from app.services import settings as settings_service
from app.services.artifacts import run_dir
from app.timeutil import to_iso, utcnow

log = logging.getLogger(__name__)

TERMINAL = ("SUCCEEDED", "FAILED", "CANCELLED")


def remove_run_folder(data_dir: Path, run_id: int) -> None:
    """Delete a run's folder, only if it resolves inside the data dir."""
    root = data_dir.resolve()
    folder = run_dir(root, run_id).resolve()
    if folder.is_relative_to(root) and folder != root:
        shutil.rmtree(folder, ignore_errors=True)


def purge_expired_runs(db: Database, data_dir: Path, *, active_run_id: int | None = None,
                       now: datetime | None = None) -> list[int]:
    def _purge(s: Any) -> list[int]:
        days = int(settings_service.get_all(s).get("run_retention_days", 0))
        if days <= 0:
            return []
        cutoff = to_iso((now or utcnow()) - timedelta(days=days))
        ids = [i for i in s.scalars(select(Run.id).where(
            Run.status.in_(TERMINAL), Run.finished_at.is_not(None), Run.finished_at < cutoff,
            Run.is_evaluation == 0)) if i != active_run_id]
        if ids:
            s.execute(delete(Run).where(Run.id.in_(ids)))
            audit.record(s, action="RUNS_PURGED", entity_type="run", actor_type="SYSTEM",
                         detail={"run_ids": ids, "retention_days": days, "finished_before": cutoff})
        return ids

    ids = db.run(_purge)
    for run_id in ids:
        remove_run_folder(data_dir, run_id)
    if ids:
        log.info("expired runs purged", extra={"count": len(ids)})
    return ids
