# social/services.py - business logic (coins, payments, views, monetization)
import hashlib
import hmac
import logging
import os
import re
from datetime import timedelta
from decimal import Decimal, ROUND_DOWN

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from .models import (
    SocialSettings, Profile, Channel, MonetizationApplication, Post, PostView, Follow,
    CoinTransaction, PaymentOrder, Subscription, Notification, ExclusiveUnlock, Withdrawal, CoinWithdrawal, Block, Hashtag, Like, Comment,
)

User = get_user_model()


class InsufficientCoins(Exception):
    pass


class RazorpayError(Exception):
    pass


class BadRequest(Exception):
    pass


def calculate_earnings_per_1000_views(views, rate_per_1000):
    if views <= 0:
        return Decimal("0")
    return Decimal(views) * Decimal(rate_per_1000) / Decimal("1000")


# ----------------------------------------------------------------------
# withdrawals (balance is HELD on request, refunded on reject)
# ----------------------------------------------------------------------
@transaction.atomic
def request_withdrawal(user, amount, method, details):
    cfg = SocialSettings.get_settings()
    u = User.objects.select_for_update().get(pk=user.pk)
    if amount < cfg.min_earning_withdrawal or amount <= 0:
        raise BadRequest(f"Minimum withdrawal is ₹{cfg.min_earning_withdrawal}")
    if amount > u.pending_earnings:
        raise BadRequest("Not enough balance")
    u.pending_earnings -= amount
    u.save(update_fields=["pending_earnings"])
    return Withdrawal.objects.create(user=u, amount=amount, payment_method=method, payment_details=details)


@transaction.atomic
def process_withdrawal(pk, approve, note=""):
    w = Withdrawal.objects.select_for_update().get(pk=pk)
    if w.status != "pending":
        raise BadRequest(f"Already {w.status}")
    w.status = "paid" if approve else "rejected"
    w.processed_at = timezone.now()
    w.admin_note = note[:200]
    w.save()
    field = "paid_earnings" if approve else "pending_earnings"
    User.objects.filter(pk=w.user_id).update(**{field: F(field) + w.amount})
    notify(w.user, "withdrawal", f"Your withdrawal of ₹{w.amount} was {w.status}.")
    return w


@transaction.atomic
def process_coin_withdrawal(pk, approve, note=""):
    w = CoinWithdrawal.objects.select_for_update().get(pk=pk)
    if w.status != "pending":
        raise BadRequest(f"Already {w.status}")
    w.status = "paid" if approve else "rejected"
    w.processed_at = timezone.now()
    w.admin_note = note[:200]
    w.save()
    if not approve:
        adjust_coins(w.user, w.coins, "withdrawal_refund", note="Withdrawal rejected")
    notify(w.user, "withdrawal", f"Your coin withdrawal of {w.coins} coins was {w.status}.")
    return w


def set_banned(user, banned):
    from rest_framework.authtoken.models import Token
    user.is_banned = banned
    user.is_active = not banned
    user.save(update_fields=["is_banned", "is_active"])
    if banned:
        Token.objects.filter(user=user).delete()


# ----------------------------------------------------------------------
# request helpers
# ----------------------------------------------------------------------
def client_ip(request):
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def get_country(request):
    """Country code from CDN/proxy header (Cloudflare etc.) or app-sent header."""
    for h in ("HTTP_CF_IPCOUNTRY", "HTTP_X_VERCEL_IP_COUNTRY", "HTTP_X_COUNTRY_CODE"):
        v = (request.META.get(h) or "").strip().upper()
        if len(v) == 2 and v not in ("XX", "T1"):
            return v
    return ""


def get_profile(user):
    return Profile.objects.get_or_create(user=user)[0]


def notify(user, type_, text, data=None):
    Notification.objects.create(user=user, type=type_, text=text[:300], data=data or {})


# ----------------------------------------------------------------------
# coins
# ----------------------------------------------------------------------
@transaction.atomic
def adjust_coins(user, amount, kind, note="", ref=""):
    p = Profile.objects.select_for_update().get(pk=get_profile(user).pk)
    new_balance = p.coin_balance + amount
    if new_balance < 0:
        raise InsufficientCoins()
    p.coin_balance = new_balance
    p.save(update_fields=["coin_balance"])
    CoinTransaction.objects.create(user=user, kind=kind, amount=amount,
                                   balance_after=new_balance, note=note[:200], ref=str(ref)[:80])
    return p


@transaction.atomic
def pay_creator(sender, receiver, coins, out_kind, in_kind, note=""):
    """sender pays `coins`; receiver gets coins minus platform commission."""
    cfg = SocialSettings.get_settings()
    adjust_coins(sender, -coins, out_kind, note)
    net = coins - (coins * cfg.platform_commission_percent) // 100
    adjust_coins(receiver, net, in_kind, note)
    return net


@transaction.atomic
def credit_earning(user, amount):
    """
    User.pending_earnings has only 2 decimals but one view earns ~0.0005, so a plain
    `+=` is rounded away by the database. We accumulate the fraction in Profile and
    move only whole paise/cents into the withdrawable balance.
    """
    p = Profile.objects.select_for_update().get(pk=get_profile(user).pk)
    total = p.earning_remainder + Decimal(amount)
    whole = total.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    p.earning_remainder = total - whole
    p.save(update_fields=["earning_remainder"])
    if whole > 0:
        User.objects.filter(pk=user.pk).update(
            pending_earnings=F("pending_earnings") + whole,
            total_earnings=F("total_earnings") + whole)


# ----------------------------------------------------------------------
# follow counters
# ----------------------------------------------------------------------
def recount_follow(*users):
    for u in users:
        Profile.objects.filter(user=u).update(
            followers_count=Follow.objects.filter(following=u).count(),
            following_count=Follow.objects.filter(follower=u).count(),
        )


# ----------------------------------------------------------------------
# monetization
# ----------------------------------------------------------------------
def monetization_snapshot(channel):
    cfg = SocialSettings.get_settings()
    followers = Follow.objects.filter(following=channel.user).count()
    hours = channel.watch_hours
    blocked = channel.copyright_strikes >= cfg.copyright_strikes_limit
    return {
        "followers": followers,
        "watch_hours": hours,
        "short_views": channel.short_views,
        "copyright_strikes": channel.copyright_strikes,
        "long": {
            "eligible": (not blocked) and followers >= cfg.long_min_followers and hours >= cfg.long_min_watch_hours,
            "required": {"followers": cfg.long_min_followers, "watch_hours": cfg.long_min_watch_hours},
        },
        "short": {
            "eligible": (not blocked) and followers >= cfg.short_min_followers and channel.short_views >= cfg.short_min_views,
            "required": {"followers": cfg.short_min_followers, "views": cfg.short_min_views},
        },
    }


def is_monetized(channel, kind):
    """kind: 'long' or 'short'"""
    return bool(channel) and MonetizationApplication.objects.filter(
        channel=channel, kind=kind, status="approved").exists()


# ----------------------------------------------------------------------
# watch heartbeat -> valid view + watch time + earnings (fake-view safe)
# ----------------------------------------------------------------------
MAX_BEAT = 20  # seconds accepted per heartbeat


def register_watch(post, request, seconds):
    cfg = SocialSettings.get_settings()
    user = request.user if request.user.is_authenticated else None
    ip = client_ip(request)
    if user and user.id == post.user_id:
        return {"counted": False, "reason": "owner"}

    now = timezone.now()
    viewer_key = f"u{user.id}" if user else f"ip{ip}"
    kind_key = {"short": "short", "photo": "photo"}.get(post.kind, "long")

    # IP flood protection
    recent = PostView.objects.filter(ip_address=ip, counted=True,
                                     counted_at__gte=now - timedelta(hours=1)).count()
    limited = recent >= cfg.max_counted_views_per_ip_per_hour

    with transaction.atomic():
        pv, created = PostView.objects.select_for_update().get_or_create(
            post=post, viewer_key=viewer_key, view_date=now.date(),
            defaults={"user": user, "ip_address": ip, "country": get_country(request)})

        # a client cannot claim more watch time than real elapsed time
        if pv.last_beat_at is None:
            allowed = 5
        else:
            allowed = int((now - pv.last_beat_at).total_seconds()) + 1
        delta = max(0, min(int(seconds), MAX_BEAT, allowed))
        if limited:
            delta = 0
        pv.last_beat_at = now
        pv.watch_seconds += delta

        newly_counted = False
        threshold = cfg.long_view_min_seconds if kind_key == "long" else cfg.short_view_min_seconds
        if post.duration_seconds:
            threshold = min(threshold, max(1, post.duration_seconds // 2))
        if not pv.counted and not limited and pv.watch_seconds >= threshold:
            pv.counted = True
            pv.counted_at = now
            newly_counted = True
        pv.save()

        if delta:
            Post.objects.filter(pk=post.pk).update(watch_seconds=F("watch_seconds") + delta)
            if post.kind == "video" and post.channel_id:
                Channel.objects.filter(pk=post.channel_id).update(watch_seconds=F("watch_seconds") + delta)

        if newly_counted:
            Post.objects.filter(pk=post.pk).update(views=F("views") + 1)
            if post.channel_id:
                upd = {"total_views": F("total_views") + 1}
                if kind_key != "photo":
                    field = "short_views" if kind_key == "short" else "long_views"
                    upd[field] = F(field) + 1
                Channel.objects.filter(pk=post.channel_id).update(**upd)
                if kind_key != "photo" and is_monetized(post.channel, kind_key):
                    rate = cfg.short_earning_per_1000_views if kind_key == "short" else cfg.long_earning_per_1000_views
                    earn = calculate_earnings_per_1000_views(1, rate)
                    Post.objects.filter(pk=post.pk).update(earnings=F("earnings") + earn)
                    credit_earning(post.user, earn)
    return {"counted": newly_counted, "watch_seconds": pv.watch_seconds, "limited": limited}


# ----------------------------------------------------------------------
# Razorpay
# ----------------------------------------------------------------------
def _rz_keys():
    return os.environ.get("RAZORPAY_KEY_ID", ""), os.environ.get("RAZORPAY_KEY_SECRET", "")


def razorpay_key_id():
    return _rz_keys()[0]


def razorpay_create_order(amount_inr, receipt, notes=None):
    key, secret = _rz_keys()
    if not key or not secret:
        raise RazorpayError("Payment gateway not configured")
    try:
        r = requests.post(
            "https://api.razorpay.com/v1/orders", auth=(key, secret), timeout=15,
            json={"amount": int(Decimal(amount_inr) * 100), "currency": "INR",
                  "receipt": receipt[:40], "notes": notes or {}})
        r.raise_for_status()
        return r.json()
    except requests.RequestException as e:
        raise RazorpayError(f"Razorpay error: {e}")


def razorpay_verify_signature(order_id, payment_id, signature):
    _, secret = _rz_keys()
    if not secret:
        return False
    expected = hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")


def razorpay_verify_webhook(raw_body, signature):
    secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
    if not secret:
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")


# ----------------------------------------------------------------------
# pricing + fulfilment
# ----------------------------------------------------------------------
def blue_tick_price_for(user):
    cfg = SocialSettings.get_settings()
    already = (Subscription.objects.filter(user=user, plan="blue_tick").exists()
               or PaymentOrder.objects.filter(user=user, purpose="blue_tick", status="paid").exists())
    if already:
        return cfg.blue_tick_price, False
    return cfg.blue_tick_first_month_price, True


def extend_subscription(user, plan, amount=Decimal("0"), order=None, days=None, source="payment"):
    cfg = SocialSettings.get_settings()
    days = days or cfg.subscription_days
    p = Profile.objects.select_for_update().get(pk=get_profile(user).pk)
    field = "blue_tick_until" if plan == "blue_tick" else "ads_free_until"
    current = getattr(p, field)
    start = current if current and current > timezone.now() else timezone.now()
    end = start + timedelta(days=days)
    setattr(p, field, end)
    p.save(update_fields=[field])
    Subscription.objects.create(user=user, plan=plan, amount_paid=amount, starts_at=start,
                                expires_at=end, order=order, source=source)
    return end


@transaction.atomic
def fulfill_order(order_id, payment_id=""):
    """Idempotent: safe to call from verify endpoint AND webhook."""
    order = PaymentOrder.objects.select_for_update().get(pk=order_id)
    if order.status == "paid":
        return order
    order.status = "paid"
    order.paid_at = timezone.now()
    if payment_id:
        order.razorpay_payment_id = payment_id
    order.save()
    if order.purpose == "coins":
        adjust_coins(order.user, order.coins, "purchase",
                     note=order.coin_pack.name if order.coin_pack else "Coin pack",
                     ref=order.razorpay_order_id)
    else:
        extend_subscription(order.user, order.purpose, amount=order.amount_inr, order=order)
    notify(order.user, "payment", "Payment successful. Thank you!", {"order": order.razorpay_order_id})
    return order


# ----------------------------------------------------------------------
# block / hashtags / mentions
# ----------------------------------------------------------------------
def blocked_ids(user):
    """Everyone this user blocked + everyone who blocked this user."""
    if not user or not user.is_authenticated:
        return set()
    made = Block.objects.filter(blocker=user).values_list("blocked_id", flat=True)
    received = Block.objects.filter(blocked=user).values_list("blocker_id", flat=True)
    return set(made) | set(received)


def is_blocked(a, b):
    return b.pk in blocked_ids(a)


TAG_RE = re.compile(r"(?<![\w&#])#([^\s#@.,!?;:()\[\]{}\"'<>/]{1,50})")
MENTION_RE = re.compile(r"(?<![\w.@])@([A-Za-z0-9_.]{3,30})")


def sync_hashtags(post):
    names = []
    for raw in TAG_RE.findall(f"{post.title} {post.description}"):
        name = raw.lower()
        if name not in names:
            names.append(name)
    post.hashtags.set([Hashtag.objects.get_or_create(name=n)[0] for n in names[:20]])


def mentioned_names(text):
    return {m.rstrip(".").lower() for m in MENTION_RE.findall(text or "")}


def notify_mentions(actor, text, data, where="a post", old_text=""):
    names = list(mentioned_names(text) - mentioned_names(old_text))[:10]
    if not names:
        return
    hidden = blocked_ids(actor)
    query = Q()
    for n in names:
        query |= Q(username__iexact=n)
    for user in User.objects.filter(query, is_active=True).exclude(pk=actor.pk).exclude(pk__in=hidden):
        notify(user, "mention", f"{actor.username} mentioned you in {where}", data)


# ----------------------------------------------------------------------
# account deletion
# ----------------------------------------------------------------------
def delete_user_files(user_id):
    """Best effort removal of the user's uploads from R2."""
    env = os.environ
    if not all(env.get(k) for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")):
        return
    try:
        import boto3

        client = boto3.client(
            "s3", endpoint_url=f"https://{env['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
            aws_access_key_id=env["R2_ACCESS_KEY_ID"], aws_secret_access_key=env["R2_SECRET_ACCESS_KEY"],
            region_name="auto")
        bucket = env.get("R2_BUCKET_NAME", "royalfam")
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"uploads/{user_id}/"):
            keys = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if keys:
                client.delete_objects(Bucket=bucket, Delete={"Objects": keys})
    except Exception:  # account deletion must not fail because storage is down
        logging.getLogger(__name__).exception("Could not delete files of user %s", user_id)


def delete_account(user):
    if user.is_superuser:
        raise BadRequest("Admin accounts cannot be deleted here")
    if (Withdrawal.objects.filter(user=user, status="pending").exists()
            or CoinWithdrawal.objects.filter(user=user, status="pending").exists()):
        raise BadRequest("You have a pending withdrawal. Delete your account after it is processed.")
    user_id = user.pk
    with transaction.atomic():
        friends = list(User.objects.filter(
            Q(follower_set__follower=user) | Q(following_set__following=user)).distinct())
        post_ids = set(Like.objects.filter(user=user).values_list("post_id", flat=True))
        post_ids |= set(Comment.objects.filter(user=user).values_list("post_id", flat=True))
        PostView.objects.filter(user=user).delete()
        user.delete()
        recount_follow(*friends)
        for post in Post.objects.filter(pk__in=post_ids):
            Post.objects.filter(pk=post.pk).update(
                likes_count=post.likes.count(), comments_count=post.comments.filter(is_deleted=False).count())
    delete_user_files(user_id)