"""
Signals of the booking app: emails to the booked students when staff changes
or deactivates a future slot (from the admin, inlines included, or any code).
"""
import logging

from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone

from . import notifications
from .models import ActivityAvailability

logger = logging.getLogger(__name__)

# Fields of a slot that matter to the booked students.
WATCHED_FIELDS = ("date_start", "date_end", "is_active")


@receiver(pre_save, sender=ActivityAvailability)
def remember_slot(sender, instance, **kwargs):
    """Keeps the saved values of the slot, to compare them after saving."""
    if instance.pk:
        instance._previous = (
            ActivityAvailability.objects.filter(pk=instance.pk).values(*WATCHED_FIELDS).first()
        )


@receiver(post_save, sender=ActivityAvailability)
def notify_slot_change(sender, instance, created, **kwargs):
    """Emails the booked students if the time changed or the slot was deactivated."""
    previous = getattr(instance, "_previous", None)
    instance._previous = None
    if created or not previous or instance.date_start <= timezone.now():
        return
    cancelled = previous["is_active"] and not instance.is_active
    moved = previous["date_start"] != instance.date_start or previous["date_end"] != instance.date_end
    if not (cancelled or (moved and instance.is_active)):
        return
    logger.info("ActivityAvailability#%s %s: notifying the booked students",
                instance.pk, "deactivated" if cancelled else "moved")
    notifications.slot_changed(instance, cancelled=cancelled)
