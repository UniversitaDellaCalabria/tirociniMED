from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from .current_user import get_current_user


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)
    updated_at = models.DateTimeField(_("updated at"), auto_now=True)

    class Meta:
        abstract = True


class UserStampedModel(models.Model):
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("created by"),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        # app_label avoids reverse accessor clashes between apps.
        related_name="%(app_label)s_%(class)s_created",
        # Set by the code (see core.admin.UserStampedAdminMixin), not by forms.
        editable=False,
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("updated by"),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="%(app_label)s_%(class)s_updated",
        editable=False,
    )

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        """
        Saves, filling created_by (on creation) and updated_by (always) with
        the user of the current request, if any: so every change from the
        admin or the frontend is stamped. Outside a request (scheduled
        commands) the values set by the code are kept.
        """
        user = get_current_user()
        if user is not None:
            fields = ["updated_by"]
            if self._state.adding and not self.created_by_id:
                self.created_by = user
                fields.append("created_by")
            self.updated_by = user
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = {*update_fields, *fields}
        super().save(*args, **kwargs)


class ActivableModel(models.Model):
    is_active = models.BooleanField(_("active"), default=True)

    class Meta:
        abstract = True
