"""Remember when a daily job ran, so a restart doesn't run it again."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.clock import lagos_midnight, lagos_today
from app.models.job_run import JobRun

# If a run breaks, the next one starts after this.
TRY_AGAIN_AFTER = timedelta(minutes=10)


def start_run(db: Session, name: str) -> JobRun | None:
    """Claim this run. None: it isn't time yet, or another worker has it."""
    now = datetime.now(UTC)
    db.execute(
        insert(JobRun)
        .values(name=name, next_run_at=now)
        .on_conflict_do_nothing()
    )
    run = db.scalar(
        select(JobRun)
        .where(JobRun.name == name, JobRun.next_run_at <= now)
        .with_for_update(skip_locked=True)
    )
    if run is not None:
        run.next_run_at = now + TRY_AGAIN_AFTER

    db.commit()
    return run


def finish_run(
    db: Session,
    name: str,
    started_at: datetime,
    next_run_at: datetime,
) -> None:
    run = db.get(JobRun, name, populate_existing=True)
    run.last_success_at = started_at
    run.next_run_at = next_run_at
    db.commit()


def tomorrow_at(hour: int) -> datetime:
    """Lagos time."""
    return lagos_midnight(lagos_today() + timedelta(days=1)) + timedelta(
        hours=hour
    )
