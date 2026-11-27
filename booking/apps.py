from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class BookingConfig(AppConfig):
    name = 'booking'
    verbose_name = _("Slots and students")

    def ready(self):
        from . import signals  # noqa: F401 (connects the signal receivers)
