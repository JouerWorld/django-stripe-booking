from django.urls import path

from . import views

app_name = "shop"
urlpatterns = [
    path("", views.today, name="today"),
    path("bookings/", views.booking_list, name="bookings"),
    path("bookings.csv", views.booking_csv, name="bookings_csv"),
    path("bookings/<int:pk>/", views.booking_detail, name="booking"),
    path("bookings/<int:pk>/cancel/", views.booking_cancel, name="cancel"),
    path("customers/", views.customers, name="customers"),
    path("sales/", views.sales, name="sales"),
    path("events/", views.events, name="events"),
]
