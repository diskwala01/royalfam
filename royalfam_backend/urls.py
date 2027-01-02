from django.contrib import admin
from django.urls import include, path

from social import views_auth

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("social.urls_auth")),
    path("api/social/", include("social.urls")),
    path("p/<str:short_code>/", views_auth.share_page),
    path("u/<str:username>/", views_auth.share_profile),
    path("app/", views_auth.app_page),
    path("terms/", views_auth.terms),
    path("delete-account/", views_auth.delete_account_page),
    path("privacy/", views_auth.privacy),
    path("", views_auth.health),
]