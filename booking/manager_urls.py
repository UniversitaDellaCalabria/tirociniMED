from django.urls import path

from . import manager_views as views
from . import tutor_views

app_name = "manager"

urlpatterns = [
    path("", views.home, name="home"),
    path("diari/", tutor_views.diary_history, name="history"),
    # The diary page, in the manager area (same view as the tutor one).
    path("prenotazioni/<int:booking_id>/diario/", tutor_views.diary, name="diary"),
    path("prenotazioni/<int:booking_id>/diario/<int:entry_id>/modifica/", tutor_views.diary, name="diary_edit"),
    path("diario/<int:entry_id>/prendi-in-carico/", views.take, name="take"),
    path("diario/<int:entry_id>/valida/", views.validate, name="validate"),
    path("diario/<int:entry_id>/restituisci/", views.return_entry, name="return"),
    path("diario/<int:entry_id>/annulla-validazione/", views.cancel_validation, name="cancel_validation"),
    path("diario/gruppo/<uuid:group>/", tutor_views.diary_group, name="diary_group"),
]
