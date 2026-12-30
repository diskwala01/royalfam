# /api/...  (same paths the app already uses)
from django.urls import path

from . import views_auth as a

urlpatterns = [
    path("signup/", a.signup),
    path("signup/verify/", a.signup_verify),
    path("login/otp/request/", a.login_otp_request),
    path("login/otp/verify/", a.login_otp_verify),
    path("admin/login/", a.admin_login),
    path("r2/presign/", a.r2_presign),
    path("withdraw/", a.withdraw),
    path("withdrawals/", a.my_withdrawals),
    path("health/", a.health),
]