"""What a person can read of the module: their own tasks and memories, the
assistants they may use."""

from django.contrib.auth import get_user_model

from .models import AITask, BotProfile, UserMemory


def user_tasks(user):
    """The AI tasks started for *user*."""
    return AITask.objects.filter(owner=user)


def user_memories(user):
    """What the assistants remember about *user*."""
    return UserMemory.objects.filter(user=user)


def usable_bots(user):
    """The accounts of the assistants *user* may talk to, each with its profile."""
    return (
        get_user_model()
        .objects.filter(bot_profile__in=BotProfile.accessible_by(user))
        .select_related("bot_profile")
    )
