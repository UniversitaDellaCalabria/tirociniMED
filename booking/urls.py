from django.urls import path

from . import views

app_name = "booking"

urlpatterns = [
    path("", views.student_home, name="student_home"),
    path("tirocinio/<int:apprenticeship_id>/", views.student_dashboard, name="student_dashboard"),
    path("disponibilita/<int:availability_id>/prenota/", views.student_book, name="student_book"),
    path("prenotazioni/<int:booking_id>/annulla/", views.student_cancel, name="student_cancel"),
    path("prenotazioni/<int:booking_id>/conferma/", views.student_confirm, name="student_confirm"),
]
