from __future__ import annotations

import logging
from typing import Any, Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.db import Database
from app.scrapers.dispatcher import check_all_listings

logger = logging.getLogger(__name__)
JOB_ID = "decathlon_price_monitor_job"


class MonitorScheduler:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
        self._started = False

    def start(self) -> None:
        if not self._started:
            self.scheduler.start()
            self._started = True
        self.apply_settings()

    def shutdown(self) -> None:
        if self._started:
            self.scheduler.shutdown(wait=False)
            self._started = False

    def _job_func(self) -> None:
        try:
            check_all_listings(self.db)
        except Exception as exc:
            logger.exception("Scheduled check failed: %s", exc)

    def apply_settings(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        enabled = (settings.get("scheduler_enabled") or "true").lower() == "true"
        interval_minutes = max(5, int(float(settings.get("check_interval_minutes") or "120")))

        if self.scheduler.get_job(JOB_ID):
            self.scheduler.remove_job(JOB_ID)

        if enabled and self._started:
            self.scheduler.add_job(
                self._job_func,
                trigger=IntervalTrigger(minutes=interval_minutes),
                id=JOB_ID,
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )

        return self.status()

    def status(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        enabled = (settings.get("scheduler_enabled") or "true").lower() == "true"
        interval_minutes = max(5, int(float(settings.get("check_interval_minutes") or "120")))
        job = self.scheduler.get_job(JOB_ID) if self._started else None
        next_run: Optional[str] = None
        if job and job.next_run_time:
            next_run = job.next_run_time.strftime("%Y-%m-%d %H:%M:%S")
        return {
            "enabled": enabled,
            "interval_minutes": interval_minutes,
            "next_run_at": next_run,
        }
