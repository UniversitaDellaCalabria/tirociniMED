from django import forms
from django.contrib import admin
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin, TabularInline

from core.admin import UserStampedAdminMixin

from .models import Department, Organization, OrganizationType, Site


@admin.register(OrganizationType)
class OrganizationTypeAdmin(ModelAdmin):
    list_display = ["name", "department_label", "department_label_plural"]
    search_fields = ["name"]


class DepartmentInline(TabularInline):
    """Departments of a site (also nested in the organization page)."""

    model = Department
    extra = 0
    fields = ["name", "code", "email", "phone", "is_active"]
    show_change_link = True


class SiteInlineFormSet(forms.BaseInlineFormSet):
    """Rejects more than one headquarters among the sites edited together."""

    def clean(self):
        super().clean()
        headquarters = [
            form for form in self.forms
            if form.cleaned_data.get("is_headquarters") and not form.cleaned_data.get("DELETE")
        ]
        if len(headquarters) > 1:
            raise forms.ValidationError(_("This organization already has a headquarters."))


class SiteInline(TabularInline):
    model = Site
    formset = SiteInlineFormSet
    fk_name = "organization"
    extra = 0
    fields = ["name", "is_headquarters", "address", "postal_code", "city", "province", "is_active"]
    show_change_link = True
    # Nested inline (Unfold): the departments of each site, in the organization page.
    inlines = [DepartmentInline]


@admin.register(Organization)
class OrganizationAdmin(UserStampedAdminMixin, ModelAdmin):
    list_display = ["name", "acronym", "organization_type", "tax_code", "is_active"]
    list_filter = ["organization_type", "is_active"]
    search_fields = ["name", "acronym", "tax_code", "vat_number"]
    inlines = [SiteInline]
    readonly_fields = ["created_at", "updated_at"]
    fieldsets = [
        (None, {"fields": ["name", "acronym", "organization_type", "is_active"]}),
        (_("Tax data"), {"fields": ["tax_code", "vat_number"]}),
        (_("Contacts"), {"fields": ["email", "pec", "phone", "website"]}),
        (_("Other"), {"fields": ["notes", "created_at", "created_by", "updated_at", "updated_by"], "classes": ["collapse"]}),
    ]


@admin.register(Site)
class SiteAdmin(UserStampedAdminMixin, ModelAdmin):
    list_display = ["name", "organization", "city", "province", "is_headquarters", "is_active"]
    list_filter = ["is_headquarters", "is_active", "province", "organization__organization_type"]
    search_fields = ["name", "organization__name", "city", "address"]
    list_select_related = ["organization"]
    autocomplete_fields = ["organization"]
    inlines = [DepartmentInline]
    readonly_fields = ["created_at", "updated_at"]
    fieldsets = [
        (None, {"fields": ["organization", "name", "is_headquarters", "is_active"]}),
        (_("Address"), {"fields": ["address", "postal_code", "city", "province", "region", "country"]}),
        (_("Geolocation"), {"fields": ["latitude", "longitude"], "classes": ["collapse"]}),
        (_("Contacts"), {"fields": ["email", "phone"]}),
        (_("Other"), {"fields": ["notes", "created_at", "created_by", "updated_at", "updated_by"], "classes": ["collapse"]}),
    ]


@admin.register(Department)
class DepartmentAdmin(UserStampedAdminMixin, ModelAdmin):
    list_display = ["name", "site", "organization_display", "is_active"]
    list_filter = ["is_active", "site__organization__organization_type", "site__organization"]
    search_fields = ["name", "code", "site__name", "site__organization__name"]
    list_select_related = ["site__organization"]
    autocomplete_fields = ["site"]
    readonly_fields = ["created_at", "updated_at"]

    @admin.display(description=_("organization"), ordering="site__organization__name")
    def organization_display(self, obj):
        return obj.site.organization
