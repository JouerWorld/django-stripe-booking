from django.urls import path

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("about/", views.about, name="about"),
    path("menu/<int:service_id>/", views.choose_time, name="choose_time"),
    path("menu/<int:service_id>/confirm/", views.confirm, name="confirm"),
    path("mypage/", views.mypage, name="mypage"),
    path("bookings/<uuid:public_id>/", views.booking_detail, name="booking_detail"),
    path("bookings/<uuid:public_id>/check/", views.booking_check, name="booking_check"),
    path("bookings/<uuid:public_id>/cancel/", views.booking_cancel, name="booking_cancel"),
]
