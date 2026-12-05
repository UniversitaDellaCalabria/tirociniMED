from django.urls import path

from . import tutor_views as views

app_name = "tutor"

urlpatterns = [
    path("", views.day, name="day"),
    path("diari/", views.diary_history, name="history"),
    path("turni/<int:availability_id>/presenze/", views.attendance, name="attendance"),
    path("turni/<int:availability_id>/aggiungi/", views.walk_in, name="walk_in"),
    path("prenotazioni/<int:booking_id>/annulla/", views.cancel_booking, name="cancel_booking"),
    path("prenotazioni/<int:booking_id>/diario/", views.diary, name="diary"),
    path("prenotazioni/<int:booking_id>/diario/<int:entry_id>/modifica/", views.diary, name="diary_edit"),
    path("diario/<int:entry_id>/invia/", views.entry_submit, name="entry_submit"),
    path("diario/<int:entry_id>/ritira/", views.entry_withdraw, name="entry_withdraw"),
    path("diario/<int:entry_id>/elimina/", views.entry_delete, name="entry_delete"),
    path("diario/gruppo/<uuid:group>/", views.diary_group, name="diary_group"),
]
