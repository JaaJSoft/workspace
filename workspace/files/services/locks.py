"""The lock of a file changing hands: written here, and announced.

The app's own endpoint, WOPI and WebDAV each decide when a file may be locked
and for how long. All three write the holder through this module, so a reader
of the stream knows who holds a file without asking: ``files.lock.acquired``
when the lock gets a holder it did not have, ``files.lock.released`` when it
has none left. Keeping one's own lock (a later deadline, another token) is no
news.

The holder is ``File.locked_by`` until something clears it. A lock past its
deadline fences nobody out (``locking.conflicting_lock``) and is still
written on the row: ``release_expired`` clears it within the minute and says
so, unless someone takes it first, which says it as well.
"""

from django.db.models import Q
from django.utils import timezone

from workspace.core.events import emit

from ..events import LockAcquired, LockReleased
from ..models import File

_NOBODY = {
    "locked_by": None,
    "locked_at": None,
    "lock_expires_at": None,
    "lock_token": "",
}


def keep(file_obj, user, given, **columns):
    """Write *columns* on the lock *user* already holds; False when they hold
    none that matches *given*."""
    held = File.objects.filter(pk=file_obj.pk, locked_by=user).filter(given)
    return bool(held.update(**columns))


def acquire(file_obj, user, given, **columns):
    """Make *user* the holder of *file_obj*; False when *given* no longer holds.

    *given* is the Q of the states the caller may take the lock from. It is
    checked by the UPDATE itself, not against the row read earlier: of two
    requests that both read the lock as free, one wins.
    """
    if keep(file_obj, user, given, **columns):
        return True
    others = File.objects.filter(pk=file_obj.pk).filter(given).exclude(locked_by=user)
    if not others.update(locked_by=user, **columns):
        return False
    emit(LockAcquired, file_obj, actor=user)
    return True


def release(file_obj, given, *, actor=None):
    """Leave *file_obj* without a holder; False when no lock matches *given*.

    *actor* is who let go of it, None when nobody did (a deadline passed, a
    program outside the app dropped its lock).
    """
    # A lock is there while it has a deadline: its holder may be gone with
    # their account, and it is still to be cleared and said.
    held = File.objects.filter(pk=file_obj.pk, lock_expires_at__isnull=False)
    if not held.filter(given).update(**_NOBODY):
        return False
    emit(LockReleased, file_obj, actor=actor)
    return True


def release_expired():
    """Clear every lock past its deadline; the number cleared."""
    past = Q(lock_expires_at__lte=timezone.now())
    # A lock kept between the read and the write is no longer past its
    # deadline, and stays.
    return sum(release(file_obj, past) for file_obj in File.objects.filter(past))
