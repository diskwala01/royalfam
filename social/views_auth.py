# social/views_auth.py - signup/login OTP, upload presign, earnings withdrawal, share page
import logging
import os
import re
import secrets
import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation

import requests
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError
from django.db.models import F
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import escape
from rest_framework.authtoken.models import Token
from rest_framework.decorators import api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle

from . import services as svc
from .models import Post, SocialSettings
from .serializers import WithdrawalSerializer

User = get_user_model()
log = logging.getLogger(__name__)


class OtpThrottle(AnonRateThrottle):
    scope = "otp"


def err(msg, code=400):
    return Response({"error": msg}, status=code)


# ---------------------------------------------------------------- email OTP
def send_email(to, subject, html):
    key = os.environ.get("BREVO_API_KEY")
    if not key:
        return False
    try:
        r = requests.post(
            "https://api.brevo.com/v3/smtp/email", timeout=15,
            headers={"api-key": key, "accept": "application/json"},
            json={"sender": {"name": "RoyalFam", "email": os.environ.get("SENDER_EMAIL", "diskwala01@gmail.com")},
                  "to": [{"email": to}], "subject": subject, "htmlContent": html})
        r.raise_for_status()
        return True
    except requests.RequestException as e:
        body = getattr(e.response, "text", "") if getattr(e, "response", None) is not None else ""
        log.error("Brevo error: %s %s", e, body)
        return False


def issue_otp(user):
    """Returns an error Response, or None when the OTP went out."""
    now = timezone.now()
    if user.otp_sent_at and now - user.otp_sent_at < timedelta(seconds=30):
        return err("Please wait 30 seconds before requesting another OTP", 429)
    code = f"{secrets.randbelow(1_000_000):06d}"
    if os.environ.get("OTP_CONSOLE") == "True":      # testing only: OTP shows in server logs
        print(f"*** OTP for {user.email}: {code} ***", flush=True)
    elif not send_email(user.email, "Your RoyalFam code",
                        f"<p>Your RoyalFam verification code is</p><h1>{code}</h1><p>Valid for 10 minutes.</p>"):
        return err("Could not send OTP email. Please try again later.", 503)
    user.otp_hash = make_password(code)
    user.otp_expiry = now + timedelta(minutes=10)
    user.otp_sent_at = now
    user.otp_attempts = 0
    user.save(update_fields=["otp_hash", "otp_expiry", "otp_sent_at", "otp_attempts"])
    return None


def consume_otp(user, code):
    if not user or not user.otp_hash or not user.otp_expiry or user.otp_expiry < timezone.now():
        return False
    # atomic attempt counter -> max 5 guesses per OTP
    if not User.objects.filter(pk=user.pk, otp_attempts__lt=5).update(otp_attempts=F("otp_attempts") + 1):
        return False
    if not check_password(str(code or ""), user.otp_hash):
        return False
    return bool(User.objects.filter(pk=user.pk, otp_hash=user.otp_hash).update(otp_hash="", otp_expiry=None))


def public(view):
    return api_view(["POST"])(authentication_classes([])(permission_classes([AllowAny])(
        throttle_classes([OtpThrottle])(view))))


@public
def signup(request):
    username = (request.data.get("username") or "").strip()
    email = (request.data.get("email") or "").strip().lower()
    password = request.data.get("password") or ""
    if not re.match(r"^[A-Za-z0-9_.]{3,30}$", username):
        return err("Username: 3-30 letters, numbers, _ or .")
    try:
        validate_email(email)
        validate_password(password)
    except ValidationError as e:
        return err(e.messages[0])
    user = User.objects.filter(email=email).first()
    if user and (user.email_verified or user.is_banned):
        return err("This email is already registered. Please login.")
    if User.objects.filter(username__iexact=username).exclude(pk=user.pk if user else None).exists():
        return err("Username already taken")
    user = user or User(email=email, is_active=False)
    user.username = username
    user.set_password(password)
    try:
        user.save()
    except IntegrityError:
        return err("Username or email already taken")
    return issue_otp(user) or Response({"message": "OTP sent"}, status=201)


@public
def signup_verify(request):
    email = (request.data.get("email") or "").strip().lower()
    user = User.objects.filter(email=email, is_banned=False, email_verified=False).first()
    if not consume_otp(user, request.data.get("otp")):
        return err("Invalid or expired OTP")
    User.objects.filter(pk=user.pk).update(is_active=True, email_verified=True)
    return Response({"token": Token.objects.get_or_create(user=user)[0].key})


@public
def login_otp_request(request):
    email = (request.data.get("email") or "").strip().lower()
    user = User.objects.filter(email=email).first()
    if user and user.is_banned:
        return err("This account has been banned", 403)
    if not user or not user.is_active:
        return err("No account found with this email. Please sign up.", 404)
    return issue_otp(user) or Response({"message": "OTP sent"})


@public
def login_otp_verify(request):
    email = (request.data.get("email") or "").strip().lower()
    user = User.objects.filter(email=email, is_active=True).first()
    if not consume_otp(user, request.data.get("otp")):
        return err("Invalid or expired OTP")
    User.objects.filter(pk=user.pk).update(email_verified=True)
    return Response({"token": Token.objects.get_or_create(user=user)[0].key})


@public
def admin_login(request):
    user = authenticate(username=request.data.get("username"), password=request.data.get("password"))
    if not user or not user.is_superuser:
        return err("Invalid admin credentials", 401)
    return Response({"token": Token.objects.get_or_create(user=user)[0].key})


# ---------------------------------------------------------------- uploads (Cloudflare R2)
ALLOWED_TYPES = {"video/mp4": "mp4", "video/quicktime": "mov", "video/x-matroska": "mkv",
                 "video/webm": "webm", "image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def r2_presign(request):
    ctype = request.data.get("file_type")
    if ctype not in ALLOWED_TYPES:
        return err("Only video (mp4, mov, mkv, webm) and image (jpg, png, webp) files are allowed")
    env = os.environ
    needed = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_PUBLIC_URL")
    if not all(env.get(k) for k in needed):
        return err("Storage is not configured on the server", 503)
    import boto3
    from botocore.config import Config

    client = boto3.client(
        "s3", endpoint_url=f"https://{env['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
        aws_access_key_id=env["R2_ACCESS_KEY_ID"], aws_secret_access_key=env["R2_SECRET_ACCESS_KEY"],
        region_name="auto", config=Config(signature_version="s3v4"))
    key = f"uploads/{request.user.id}/{uuid.uuid4().hex}.{ALLOWED_TYPES[ctype]}"
    url = client.generate_presigned_url(
        "put_object", Params={"Bucket": env.get("R2_BUCKET_NAME", "royalfam"), "Key": key, "ContentType": ctype},
        ExpiresIn=3600)
    return Response({"presigned_url": url, "public_url": f"{env['R2_PUBLIC_URL'].rstrip('/')}/{key}"})


# ---------------------------------------------------------------- earnings withdrawal
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def withdraw(request):
    if not request.user.email_verified:
        return err("Please verify your email before withdrawing")
    try:
        amount = Decimal(str(request.data.get("amount"))).quantize(Decimal("0.01"))
        if not amount.is_finite():
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        return err("Enter a valid amount")
    method, details = request.data.get("payment_method"), request.data.get("payment_details")
    if method not in ("upi", "bank") or not isinstance(details, dict) or not details:
        return err("payment_method (upi/bank) and payment_details are required")
    try:
        w = svc.request_withdrawal(request.user, amount, method, details)
    except svc.BadRequest as e:
        return err(str(e))
    return Response({"message": "Withdrawal request submitted", "withdrawal": WithdrawalSerializer(w).data}, status=201)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def my_withdrawals(request):
    return Response(WithdrawalSerializer(request.user.withdrawals.all(), many=True).data)


# ---------------------------------------------------------------- misc
def health(request):
    return JsonResponse({"status": "ok"})


def _landing(title, image, app_link, button="Open in RoyalFam", extra=""):
    """Small page behind shared links. All arguments must already be HTML-escaped."""
    return HttpResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} - RoyalFam</title>
<meta property="og:title" content="{title}"><meta property="og:site_name" content="RoyalFam">
<meta property="og:image" content="{image}"></head>
<body style="font-family:sans-serif;text-align:center;padding:48px 20px">
<h1 style="font-style:italic">RoyalFam</h1><p>{title}</p>
<a href="{app_link}" style="display:inline-block;background:#0095F6;color:#fff;
padding:14px 28px;border-radius:10px;text-decoration:none;font-weight:600">{button}</a>{extra}
</body></html>""")


def _download_link():
    url = SocialSettings.get_settings().app_download_url
    return f'<p><a href="{escape(url)}">Get the app</a></p>' if url else ""


def share_page(request, short_code):
    post = get_object_or_404(Post, short_code=short_code, status="active")
    image = post.thumbnail_url or (post.video_url if post.kind == "photo" else "")
    return _landing(escape(post.title), "" if post.is_exclusive else escape(image),
                    f"royalfam://post/{escape(post.short_code)}", extra=_download_link())


def share_profile(request, username):
    user = get_object_or_404(User, username=username, is_active=True)
    avatar = getattr(getattr(user, "social_profile", None), "avatar_url", "")
    return _landing(f"@{escape(user.username)}", escape(avatar), f"royalfam://user/{escape(user.username)}",
                    extra=_download_link())


def app_page(request):
    url = SocialSettings.get_settings().app_download_url
    if url:
        return _landing("Join me on RoyalFam", "", escape(url), button="Download the app")
    return _landing("Join me on RoyalFam", "", "#", button="Coming soon")