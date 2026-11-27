from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import Group
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin
from unfold.forms import AdminPasswordChangeForm, UserChangeForm, UserCreationForm

from .models import User


@admin.register(User)
class CustomUserAdmin(UserAdmin, ModelAdmin):
    """Admin for the custom User, with personal data and login info."""
    # Unfold styled forms (admin theme).
    form = UserChangeForm
    add_form = UserCreationForm
    change_password_form = AdminPasswordChangeForm
    readonly_fields = ('date_joined', 'last_login', 'manual_user_update','last_login_context')
    list_display = ('username', 'last_name', 'first_name',
                    'identificativo_dipendente', 'identificativo_utente',
                    'email',
                    'is_active', 'is_staff', 'is_superuser', )
    list_editable = ('is_active', 'is_staff',)
    fieldsets = (
        (None, {'fields': (('username', 'is_active', 'is_staff', 'is_superuser', ),
                           ('password'),
                           )
                }),
        (_('Personal data'), {'fields': (('first_name', 'last_name'),
                                     ('identificativo_dipendente',
                                      'identificativo_utente'),
                                     ('email',),
                                     ('taxpayer_id',),
                                        )
                          }),

        (_('Permissions'), {'fields': ('groups', 'user_permissions'),
                            'classes':('collapse',)
                            }),


        (_('Access dates'), {'fields': (('date_joined',
                                                 'last_login',
                                                 'manual_user_update',
                                                 'last_login_context'))
                                    }),
    )
    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': ('username', 'password1', 'password2'),
        }),
    )


# Django groups, re-registered with the admin theme.
admin.site.unregister(Group)


@admin.register(Group)
class GroupAdmin(BaseGroupAdmin, ModelAdmin):
    """Groups with the Unfold admin theme."""

