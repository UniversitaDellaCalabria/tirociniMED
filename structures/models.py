from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.models import ActivableModel, TimeStampedModel, UserStampedModel


class OrganizationType(models.Model):
    """Type of organization (hospital, school, company, ...).

    `department_label` allows naming departments according to the
    organization type (e.g. "Ward" for hospitals).
    """

    name = models.CharField(_("name"), max_length=100, unique=True)
    department_label = models.CharField(
        _("department label"),
        max_length=50,
        default="Department",
        help_text=_('How departments are called for this type (e.g. "Ward" for hospitals).'),
    )
    department_label_plural = models.CharField(
        _("department label (plural)"), max_length=50, default="Departments"
    )

    class Meta:
        verbose_name = _("organization type")
        verbose_name_plural = _("organization types")
        ordering = ["name"]

    def __str__(self):
        return self.name


class Organization(TimeStampedModel, ActivableModel, UserStampedModel):
    """Host organization (hospital, institute, company, ...)."""

    name = models.CharField(_("name"), max_length=255)
    acronym = models.CharField(_("acronym"), max_length=50, blank=True)
    organization_type = models.ForeignKey(
        OrganizationType,
        on_delete=models.PROTECT,
        related_name="organizations",
        verbose_name=_("type"),
    )
    # NULL when empty: several organizations without tax code, unique otherwise
    # (a plain unique index, portable on every database).
    tax_code = models.CharField(
        _("tax code"),
        max_length=16,
        blank=True,
        null=True,
        unique=True,
        validators=[RegexValidator(r"^[A-Z0-9]{11}$|^[A-Z0-9]{16}$", _("Invalid tax code."))],
    )
    vat_number = models.CharField(
        _("VAT number"),
        max_length=11,
        blank=True,
        validators=[RegexValidator(r"^\d{11}$", _("VAT number must be 11 digits."))],
    )
    email = models.EmailField(_("email"), blank=True)
    pec = models.EmailField(_("certified email (PEC)"), blank=True)
    phone = models.CharField(_("phone"), max_length=30, blank=True)
    website = models.URLField(_("website"), blank=True)
    notes = models.TextField(_("notes"), blank=True)

    class Meta:
        verbose_name = _("organization")
        verbose_name_plural = _("organizations")
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        """Stores an empty tax code as NULL (see tax_code)."""
        if not self.tax_code:
            self.tax_code = None
        super().save(*args, **kwargs)

    @property
    def headquarters(self):
        return self.sites.filter(is_headquarters=True).first()


class Site(TimeStampedModel, ActivableModel, UserStampedModel):
    """Physical site of an organization."""

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="sites",
        verbose_name=_("organization"),
    )
    name = models.CharField(
        _("name"),
        max_length=255,
        help_text=_('E.g. "Rende Hospital", "Main building".'),
    )
    is_headquarters = models.BooleanField(_("headquarters"), default=False)
    # Set by save(): the organization when is_headquarters, else NULL. Being
    # unique, it allows a single headquarters per organization with a plain
    # unique index (portable: MariaDB/MySQL have no conditional constraints).
    headquarters_of = models.OneToOneField(
        Organization,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        editable=False,
        related_name="+",
        verbose_name=_("headquarters of"),
    )
    address = models.CharField(_("address"), max_length=255)
    postal_code = models.CharField(
        _("postal code"),
        max_length=5,
        blank=True,
        validators=[RegexValidator(r"^\d{5}$", _("Postal code must be 5 digits."))],
    )
    city = models.CharField(_("city"), max_length=100)
    province = models.CharField(
        _("province"),
        max_length=2,
        blank=True,
        help_text=_("Province code (e.g. CS)."),
        validators=[RegexValidator(r"^[A-Z]{2}$", _("Use the 2 uppercase letters code."))],
    )
    region = models.CharField(_("region"), max_length=50, blank=True)
    country = models.CharField(_("country"), max_length=100, default="Italia")
    latitude = models.DecimalField(_("latitude"), max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(_("longitude"), max_digits=9, decimal_places=6, null=True, blank=True)
    email = models.EmailField(_("email"), blank=True)
    phone = models.CharField(_("phone"), max_length=30, blank=True)
    notes = models.TextField(_("notes"), blank=True)

    class Meta:
        verbose_name = _("site")
        verbose_name_plural = _("sites")
        ordering = ["organization__name", "-is_headquarters", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"],
                name="structures_site_organization_name_unique",
            ),
        ]

    def __str__(self):
        return f"{self.organization} - {self.name}"

    def clean(self):
        """Allows a single headquarters per organization (see headquarters_of)."""
        super().clean()
        if self.is_headquarters and self.organization_id:
            others = Site.objects.filter(organization_id=self.organization_id, is_headquarters=True)
            if self.pk:
                others = others.exclude(pk=self.pk)
            if others.exists():
                raise ValidationError(
                    {"is_headquarters": _("This organization already has a headquarters.")}
                )

    def save(self, *args, **kwargs):
        """Keeps headquarters_of in line with is_headquarters."""
        self.headquarters_of_id = self.organization_id if self.is_headquarters else None
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "is_headquarters" in update_fields:
            kwargs["update_fields"] = {*update_fields, "headquarters_of"}
        super().save(*args, **kwargs)

    @property
    def full_address(self):
        locality = " ".join(p for p in [self.postal_code, self.city] if p)
        if self.province:
            locality += f" ({self.province})"
        return ", ".join(p for p in [self.address, locality] if p)


class Department(TimeStampedModel, ActivableModel, UserStampedModel):
    """Department of a site (ward, in case of healthcare facilities)."""

    site = models.ForeignKey(
        Site, on_delete=models.CASCADE, related_name="departments", verbose_name=_("site")
    )
    name = models.CharField(_("name"), max_length=255)
    code = models.CharField(_("code"), max_length=50, blank=True)
    description = models.TextField(_("description"), blank=True)
    email = models.EmailField(_("email"), blank=True)
    phone = models.CharField(_("phone"), max_length=30, blank=True)

    class Meta:
        verbose_name = _("department")
        verbose_name_plural = _("departments")
        ordering = ["site__organization__name", "site__name", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["site", "name"],
                name="structures_department_site_name_unique",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.site})"

    @property
    def organization(self):
        return self.site.organization

    @property
    def label(self):
        """Department label according to the organization type (e.g. "Ward")."""
        return self.site.organization.organization_type.department_label
