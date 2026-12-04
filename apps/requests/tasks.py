"""Celery tasks: reading request files in the background."""

import logging

from celery import shared_task
from django.db import OperationalError as DatabaseOperationalError

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    autoretry_for=(DatabaseOperationalError,),
    retry_backoff=True,
    max_retries=3,
)
def read_file_version(self, version_id):
    """Read one uploaded file version (:func:`apps.requests.reading.read_version`).

    Queued after the upload's transaction commits. A crash is recorded as a
    reading with a problem, so the file never stays «to be read» silently.

    Args:
        self: The bound Celery task (required by ``bind=True``).
        version_id: Primary key of the ``FileVersion``.
    """
    from apps.requests.models import FileReading, FileVersion, ReadingState
    from apps.requests.reading import read_version, refresh_stage

    version = (
        FileVersion.objects.select_related("attachment__request").filter(pk=version_id).first()
    )
    if version is None:
        return
    try:
        read_version(version)
    except DatabaseOperationalError:
        raise
    except Exception as exc:  # recorded, never a silent «to be read»
        logger.exception("Reading file version %s crashed", version_id)
        FileReading.objects.create(
            version=version,
            state=ReadingState.PROBLEM,
            error=str(exc)[:500],
            checks=[
                {
                    "code": "readable",
                    "state": "problem",
                    "params": {"error": str(exc)[:300]},
                    "message": "The file could not be read: %(error)s",
                }
            ],
        )
        refresh_stage(version)
