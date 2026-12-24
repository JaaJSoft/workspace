import logging

from celery import shared_task

from workspace.common.task_priority import BACKGROUND_PRIORITY

from .services import trash

logger = logging.getLogger(__name__)


@shared_task(name="vault.purge_trash", priority=BACKGROUND_PRIORITY)
def purge_trash():
    """Destroy the entries that outstayed the trash retention of their owner."""
    purged = trash.purge_expired()
    logger.info("Vault trash purge: %d entries destroyed.", purged)
    return {"entries_deleted": purged}
