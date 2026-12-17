from django.urls import path

from routing import views

urlpatterns = [
    path("", views.index, name="index"),
    path("api/health/", views.health, name="health"),
    path("api/route/", views.route_api, name="route-api"),
]
