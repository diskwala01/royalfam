# social/views_auth.py - signup/login OTP, username change, account delete, upload presign,
# earnings withdrawal, share pages, terms page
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
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError
from django.db.models import F
from django.http import HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import escape
from django.views.decorators.http import require_http_methods
from rest_framework.authtoken.models import Token
from rest_framework.decorators import api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle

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


# ====================================================================
# ACCOUNT: change username, delete account, terms page
# ====================================================================
class SecureThrottle(UserRateThrottle):
    scope = "secure"


def identity_ok(user, data):
    """The person proves who they are with the password OR an email OTP."""
    password, otp = data.get("password"), data.get("otp")
    if password:
        return user.check_password(str(password))
    if otp:
        return consume_otp(user, otp)
    return False


@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([SecureThrottle])
def send_my_otp(request):
    return issue_otp(request.user) or Response({"message": "OTP sent to your email"})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([SecureThrottle])
def change_username(request):
    name = str(request.data.get("username") or "").strip()
    user = request.user
    if not re.match(r"^[A-Za-z0-9_.]{3,30}$", name):
        return err("Username: 3-30 letters, numbers, _ or .")
    if name == user.username:
        return err("This is already your username")
    if User.objects.filter(username__iexact=name).exclude(pk=user.pk).exists():
        return err("Username already taken")
    if not identity_ok(user, request.data):
        return err("Wrong password or OTP")
    user.username = name
    try:
        user.save(update_fields=["username"])
    except IntegrityError:
        return err("Username already taken")
    return Response({"username": name})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([SecureThrottle])
def delete_my_account(request):
    if not identity_ok(request.user, request.data):
        return err("Wrong password or OTP")
    try:
        svc.delete_account(request.user)
    except svc.BadRequest as e:
        return err(str(e))
    return Response({"message": "Your account has been deleted"})


# ---------------------------------------------------------------- public web pages
def _page(title, body):
    return HttpResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} - RoyalFam</title>
<style>body{{font-family:system-ui,sans-serif;max-width:720px;margin:0 auto;padding:24px;line-height:1.6;color:#111}}
h1{{font-size:26px}}h2{{font-size:18px;margin-top:28px}}input,button{{font-size:16px;padding:12px;width:100%;
box-sizing:border-box;margin:6px 0;border-radius:8px;border:1px solid #ccc}}button{{background:#0095F6;color:#fff;border:0}}</style>
</head><body>{body}</body></html>""")


def _owner():
    return (escape(os.environ.get("DEVELOPER_NAME", "Trending dev")),
            escape(os.environ.get("SUPPORT_EMAIL", "royalfam.app@gmail.com")))


def terms(request):
    name, email = _owner()
    return _page("Terms of Use", f"""
<h1>RoyalFam Terms of Use</h1><p>By creating an account you agree to these terms. The service is operated by {name}. You must be at least 13.</p>
<h2>Not allowed</h2><ul><li>Sexual content, nudity, or anything that exploits or endangers children.</li>
<li>Violence, hate, harassment, bullying, threats or dangerous acts.</li>
<li>Content you do not have the right to share (copyright).</li>
<li>Spam, scams, impersonation, fake views, likes or followers.</li><li>Anything illegal.</li></ul>
<h2>Moderation</h2><p>You can report content and users and block accounts. We may remove content, suspend monetization or ban accounts that break these terms.</p>
<h2>Your content</h2><p>You keep ownership. You give us permission to store, display and distribute it within RoyalFam so the service works.</p>
<h2>Coins, subscriptions and earnings</h2><p>Coins have no value outside the rules shown in the app. Earnings from fake or invalid activity can be withheld. Prices and monetization rules can change.</p>
<h2>Contact</h2><p><a href="mailto:{email}">{email}</a></p>""")


def privacy(request):
    """Privacy policy + data safety page (Google Play listing)."""
    name, email = _owner()
    return _page("Privacy Policy and Data Safety", f"""
<h1>RoyalFam Privacy Policy and Data Safety</h1>
<p>RoyalFam is operated by {name}. Last updated: 2 January 2027.</p>

<h2>Data we collect</h2><ul>
<li><b>Account:</b> email, username, password (stored only as a hash).</li>
<li><b>Profile (optional):</b> display name, photo, bio, mobile number.</li>
<li><b>Content:</b> videos, photos, stories, titles, descriptions and comments.</li>
<li><b>Activity:</b> likes, follows, saves, blocks, reports, views and watch time.</li>
<li><b>Technical:</b> IP address, and approximate country derived from your connection.</li>
<li><b>Money:</b> coin and subscription history, payment order IDs, and the UPI or bank details you enter for withdrawals.</li></ul>

<h2>Why we use it</h2>
<p>To run your account and show content, send verification codes, process payments and withdrawals,
count views and creator earnings, prevent fraud and abuse, and moderate content.</p>

<h2>Who processes it</h2>
<p>We do not sell your data. These providers process it to run the service:</p><ul>
<li>Render (server hosting)</li><li>Cloudflare R2 (photo and video storage)</li>
<li>Brevo (verification emails)</li><li>Razorpay (payments; card and bank checkout details are handled by Razorpay)</li></ul>
<p>Your public profile and public posts are visible to others. We may disclose data when the law requires it.</p>

<h2>Security</h2>
<p>Data is sent over HTTPS. No system is completely secure.</p>

<h2>Deletion and retention</h2>
<p>You can delete your account in the app or on the <a href="/delete-account/">account deletion page</a>.
We keep data while your account is active. After deletion, limited records may remain in server logs,
backups, or where the law requires us to keep them.</p>

<h2>Your choices</h2>
<p>You can edit your profile, delete your posts, or ask us for access, correction or deletion of your data.</p>

<h2>Children</h2><p>RoyalFam is not for anyone under 13.</p>
<h2>Changes</h2><p>We will post any change to this policy on this page.</p>
<h2>Contact</h2><p><a href="mailto:{email}">{email}</a></p>""")


@require_http_methods(["GET", "POST"])
def delete_account_page(request):
    """Web account deletion (required by Google Play): email -> OTP -> delete."""
    token = f'<input type="hidden" name="csrfmiddlewaretoken" value="{get_token(request)}">'
    email = str(request.POST.get("email") or "").strip().lower()
    code = str(request.POST.get("otp") or "").strip()
    name, support = _owner()
    email_form = f"""<h1>Delete your RoyalFam account</h1>
<p>RoyalFam is operated by {name}. You can delete your account here without installing the app.</p>
<h2>Steps</h2><ol><li>Enter your account email.</li><li>Enter the 6 digit code we send you.</li>
<li>Your account is deleted immediately.</li></ol>
<form method="post">{token}
<input type="email" name="email" placeholder="Your account email" required><button>Send code</button></form>
<h2>What gets deleted</h2><p>Your account, profile, posts, stories, uploaded files, comments, likes,
follows, coins and earnings. This cannot be undone, so withdraw any balance first.
Deletion is not possible while a withdrawal is pending.</p>
<h2>What may be kept</h2><p>Limited records may remain in server logs, backups, or where the law requires it.</p>
<h2>Need help?</h2><p>If you cannot receive the code or your account is blocked, email
<a href="mailto:{support}">{support}</a> from your account email and ask for deletion.</p>
<p><a href="/privacy/">Privacy Policy and Data Safety</a></p>"""
    code_form = f"""<h1>Enter the code</h1><p>If an account exists for that email, a 6 digit code was sent.</p>
<form method="post">{token}<input type="hidden" name="email" value="{escape(email)}">
<input name="otp" inputmode="numeric" maxlength="6" placeholder="6 digit code" required>
<button>Delete my account permanently</button></form>"""
    if request.method == "GET" or not email:
        return _page("Delete account", email_form)

    ip = svc.client_ip(request)
    tries = cache.get_or_set(f"del:{ip}", 0, 3600)
    if tries >= 20:
        return _page("Delete account", "<p>Too many attempts. Please try again in an hour.</p>")
    cache.set(f"del:{ip}", tries + 1, 3600)

    user = User.objects.filter(email=email, is_active=True).first()
    if not code:
        if user:
            issue_otp(user)
        return _page("Delete account", code_form)
    if not user or not consume_otp(user, code):
        return _page("Delete account", "<p>Invalid or expired code.</p>" + code_form)
    try:
        svc.delete_account(user)
    except svc.BadRequest as e:
        return _page("Delete account", f"<p>{escape(str(e))}</p>")
    return _page("Delete account", "<h1>Account deleted</h1><p>Your account and data have been removed.</p>")