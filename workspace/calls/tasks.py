from celery import shared_task

from workspace.common.task_priority import NORMAL_PRIORITY

from .services import participants


@shared_task(name="calls.drop_silent", priority=NORMAL_PRIORITY, ignore_result=True)
def drop_silent():
    """Take whoever stopped answering out of their call."""
    participants.drop_silent()
