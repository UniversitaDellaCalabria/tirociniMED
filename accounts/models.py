from django.db import models
from django.contrib.auth.models import AbstractUser
from django.utils.translation import gettext_lazy as _


class User(AbstractUser):
    """Custom user, with personal data mostly filled in by SAML login."""
    # Not used by any field at the moment.
    GENDER = (
                ('male', _('Male')),
                ('female', _('Female')),
                ('other', _('Other')),
            )

    email = models.EmailField(_('email address'), blank=True, null=True)
    identificativo_dipendente = models.CharField(
        _('employee ID'),
        max_length=10,
        blank=True, null=True,
        help_text=_("Unique employee identifier.")
    )
    identificativo_utente = models.CharField(
        _('user ID'),
        max_length=10,
        blank=True, null=True,
        help_text=_("E.g. the taxpayer identification number.")
    )
    first_name = models.CharField(_('first name'), max_length=70,
                                  blank=True, null=True)
    last_name = models.CharField(_('last name'), max_length=70,
                                 blank=True, null=True)
    taxpayer_id = models.CharField(_('taxpayer ID (codice fiscale)'),
                                   max_length=50,
                                   blank=True, null=True)
    # Last change of the personal data made by the user. Not used at the
    # moment: the personal data page has been removed.
    manual_user_update = models.DateTimeField(_('last manual data update'), blank=True, null=True)
    # SAML authentication context of the last login (e.g. the SPID level).
    last_login_context = models.CharField(_("last login context"), default="", max_length=70, blank=True)

    class Meta:
        ordering = ['last_name', 'first_name']
        verbose_name = _("user")
        verbose_name_plural = _("users")

    def __str__(self):
        """Last and first name, or the username if both are empty."""
        full_name = " ".join(part for part in (self.last_name, self.first_name) if part)
        return full_name or self.username
