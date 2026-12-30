# social/views.py - user-facing APIs
import json
import random
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F, Q, Count
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes, authentication_classes
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response

from .models import (
    SocialSettings, Profile, Channel, MonetizationApplication, Post, Like, Comment, Follow,
    ExclusiveUnlock, Report, CopyrightClaim, Notification, CoinPack,
    CoinTransaction, PaymentOrder, CoinWithdrawal, FeedAd, Announcement, Block, Hashtag,
)
from .serializers import (
    mini, MyProfileSerializer, ChannelSerializer, PostWriteSerializer, serialize_posts,
    CommentSerializer, NotificationSerializer, CoinPackSerializer,
    CoinTransactionSerializer, CoinWithdrawalSerializer, PublicAdSerializer,
)
from . import services as svc

User = get_user_model()


# ------------------------------------------------------------------ helpers
def paginate(request, qs, default=20, maximum=50):
    try:
        page = max(int(request.query_params.get("page", 1)), 1)
    except ValueError:
        page = 1
    try:
        size = min(max(int(request.query_params.get("page_size", default)), 1), maximum)
    except ValueError:
        size = default
    start = (page - 1) * size
    items = list(qs[start:start + size + 1])
    return items[:size], {"page": page, "has_next": len(items) > size}


def visible_posts(viewer=None):
    qs = (Post.objects.filter(status="active", user__is_active=True)
          .select_related("user", "user__social_profile", "channel"))
    hidden = svc.blocked_ids(viewer)
    return qs.exclude(user_id__in=hidden) if hidden else qs


def get_post(request, short_code, **filters):
    """404 when either side has blocked the other."""
    post = get_object_or_404(Post.objects.select_related("user", "user__social_profile", "channel"),
                             short_code=short_code, **filters)
    if post.user_id in svc.blocked_ids(request.user):
        raise Http404
    return post


def err(msg, code=400):
    return Response({"error": msg}, status=code)


def own_post_or_404(request, short_code):
    return get_object_or_404(Post, short_code=short_code, user=request.user)


# ====================================================================
# PROFILE
# ====================================================================
@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def me(request):
    p = svc.get_profile(request.user)
    if not p.country:
        c = svc.get_country(request)
        if c:
            p.country = c
            p.save(update_fields=["country"])
    if request.method == "PATCH":
        ser = MyProfileSerializer(p, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
    data = MyProfileSerializer(p).data
    ch = Channel.objects.filter(user=request.user).first()
    data["channel"] = ChannelSerializer(ch).data if ch else None
    data["email_verified"] = request.user.email_verified
    return Response(data)


@api_view(["GET"])
@permission_classes([AllowAny])
def public_profile(request, username):
    user = get_object_or_404(User, username=username, is_active=True)
    i_blocked = False
    if request.user.is_authenticated:
        if Block.objects.filter(blocker=user, blocked=request.user).exists():
            return err("User not found", 404)
        i_blocked = Block.objects.filter(blocker=request.user, blocked=user).exists()
    p = svc.get_profile(user)
    ch = Channel.objects.filter(user=user, is_active=True).first()
    is_following = request.user.is_authenticated and Follow.objects.filter(
        follower=request.user, following=user).exists()
    return Response({
        **mini(user),
        "bio": p.bio,
        "followers_count": p.followers_count,
        "following_count": p.following_count,
        "posts_count": Post.objects.filter(user=user, status="active").count(),
        "channel": ChannelSerializer(ch).data if ch else None,
        "is_following": is_following,
        "is_blocked": i_blocked,
        "is_me": request.user.is_authenticated and request.user.id == user.id,
    })


@api_view(["GET"])
@permission_classes([AllowAny])
def user_posts(request, username):
    user = get_object_or_404(User, username=username, is_active=True)
    qs = visible_posts(request.user).filter(user=user)
    kind = request.query_params.get("kind")
    if kind in ("video", "short"):
        qs = qs.filter(kind=kind)
    items, meta = paginate(request, qs, default=18)
    return Response({"results": serialize_posts(items, request), **meta})


@api_view(["POST", "DELETE"])
@permission_classes([IsAuthenticated])
def follow_user(request, username):
    target = get_object_or_404(User, username=username, is_active=True)
    if target.id == request.user.id:
        return err("You cannot follow yourself")
    if svc.is_blocked(request.user, target):
        return err("You cannot follow this user", 403)
    if request.method == "POST":
        _, created = Follow.objects.get_or_create(follower=request.user, following=target)
        if created:
            svc.notify(target, "follow", f"{request.user.username} started following you",
                       {"username": request.user.username})
    else:
        Follow.objects.filter(follower=request.user, following=target).delete()
    svc.recount_follow(request.user, target)
    return Response({"following": request.method == "POST",
                     "followers_count": svc.get_profile(target).followers_count})


def _follow_list(request, username, outgoing):
    user = get_object_or_404(User, username=username, is_active=True)
    qs = (Follow.objects.filter(follower=user) if outgoing else Follow.objects.filter(following=user))
    qs = qs.select_related("following__social_profile" if outgoing else "follower__social_profile")
    field = "following_id" if outgoing else "follower_id"
    qs = qs.exclude(**{f"{field}__in": svc.blocked_ids(request.user)})
    items, meta = paginate(request, qs.order_by("-created_at"), default=30)
    return Response({"results": [mini(f.following if outgoing else f.follower) for f in items], **meta})


@api_view(["GET"])
@permission_classes([AllowAny])
def followers_list(request, username):
    return _follow_list(request, username, outgoing=False)


@api_view(["GET"])
@permission_classes([AllowAny])
def following_list(request, username):
    return _follow_list(request, username, outgoing=True)


@api_view(["GET"])
@permission_classes([AllowAny])
def search(request):
    q = (request.query_params.get("q") or "").strip()
    if len(q) < 2:
        return Response({"users": [], "posts": [], "hashtags": []})
    users = User.objects.filter(is_active=True).filter(
        Q(username__icontains=q) | Q(social_profile__display_name__icontains=q)
    ).exclude(pk__in=svc.blocked_ids(request.user)).select_related("social_profile")[:15]
    posts = visible_posts(request.user).filter(Q(title__icontains=q) | Q(description__icontains=q))[:20]
    tags = (Hashtag.objects.filter(name__icontains=q.lstrip("#").lower())
            .annotate(n=Count("posts", filter=Q(posts__status="active"))).filter(n__gt=0).order_by("-n")[:10])
    return Response({"users": [mini(u) for u in users], "posts": serialize_posts(list(posts), request),
                     "hashtags": [{"name": t.name, "posts": t.n} for t in tags]})


# ====================================================================
# CHANNEL
# ====================================================================
@api_view(["GET", "POST", "PATCH"])
@permission_classes([IsAuthenticated])
def my_channel(request):
    ch = Channel.objects.filter(user=request.user).first()
    if request.method == "GET":
        if not ch:
            return err("No channel yet", 404)
        data = ChannelSerializer(ch).data
        data["monetization"] = svc.monetization_snapshot(ch)
        return Response(data)
    if request.method == "POST":
        if ch:
            return err("You already have a channel")
        ser = ChannelSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ch = ser.save(user=request.user)
        Post.objects.filter(user=request.user, channel__isnull=True).update(channel=ch)
        return Response(ChannelSerializer(ch).data, status=201)
    if not ch:
        return err("No channel yet", 404)
    ser = ChannelSerializer(ch, data=request.data, partial=True)
    ser.is_valid(raise_exception=True)
    ser.save()
    return Response(ser.data)


@api_view(["GET"])
@permission_classes([AllowAny])
def public_channel(request, handle):
    ch = get_object_or_404(Channel, handle=handle.lower(), is_active=True)
    return Response(ChannelSerializer(ch).data)


# ====================================================================
# MONETIZATION
# ====================================================================
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def monetization_status(request):
    ch = Channel.objects.filter(user=request.user).first()
    if not ch:
        return err("Create a channel first", 404)
    apps = {a.kind: {"status": a.status, "note": a.admin_note}
            for a in MonetizationApplication.objects.filter(channel=ch)}
    return Response({"criteria": svc.monetization_snapshot(ch), "applications": apps})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def monetization_apply(request):
    kind = request.data.get("kind")
    if kind not in ("long", "short"):
        return err("kind must be 'long' or 'short'")
    ch = Channel.objects.filter(user=request.user).first()
    if not ch:
        return err("Create a channel first")
    snap = svc.monetization_snapshot(ch)
    if not snap[kind]["eligible"]:
        return Response({"error": "Not eligible yet", "criteria": snap}, status=400)
    app, created = MonetizationApplication.objects.get_or_create(
        channel=ch, kind=kind, defaults={"snapshot": snap})
    if not created:
        if app.status in ("pending", "approved"):
            return err(f"Application already {app.status}")
        if app.status == "suspended":
            return err("Monetization is suspended. Contact support.")
        app.status, app.snapshot, app.reviewed_at = "pending", snap, None
        app.save()
    return Response({"message": "Application submitted", "status": app.status}, status=201)


# ====================================================================
# POSTS
# ====================================================================
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_post(request):
    ser = PostWriteSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    ch = Channel.objects.filter(user=request.user, is_active=True).first()
    post = ser.save(user=request.user, channel=ch)
    svc.sync_hashtags(post)
    svc.notify_mentions(request.user, f"{post.title} {post.description}", {"post": post.short_code})
    return Response(serialize_posts([post], request)[0], status=201)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def my_posts(request):
    qs = Post.objects.filter(user=request.user).select_related("user", "user__social_profile", "channel")
    kind = request.query_params.get("kind")
    if kind in ("video", "short"):
        qs = qs.filter(kind=kind)
    items, meta = paginate(request, qs)
    data = serialize_posts(items, request)
    for d, p in zip(data, items):
        d["earnings"] = str(p.earnings)
        d["watch_seconds"] = p.watch_seconds
    return Response({"results": data, **meta})


@api_view(["GET", "PATCH", "DELETE"])
@permission_classes([AllowAny])
def post_detail(request, short_code):
    post = get_post(request, short_code)
    is_owner = request.user.is_authenticated and request.user.id == post.user_id
    if request.method == "GET":
        if post.status != "active" and not (is_owner or request.user.is_superuser):
            return err("This content is not available", 404)
        return Response(serialize_posts([post], request)[0])
    if not request.user.is_authenticated or not (is_owner or request.user.is_superuser):
        return err("Forbidden", 403)
    if request.method == "DELETE":
        post.delete()
        return Response({"message": "Post deleted"})
    old_text = f"{post.title} {post.description}"
    ser = PostWriteSerializer(post, data=request.data, partial=True)
    ser.is_valid(raise_exception=True)
    ser.save()
    svc.sync_hashtags(post)
    if is_owner:
        svc.notify_mentions(request.user, f"{post.title} {post.description}", {"post": post.short_code}, old_text=old_text)
    return Response(serialize_posts([post], request)[0])


# ---------------------------------------------------------------- feeds
def _feed(request, kind, following_only=False, with_ads=False):
    qs = visible_posts(request.user)
    if kind:
        qs = qs.filter(kind__in=kind)
    if following_only:
        if not request.user.is_authenticated:
            return err("Login required", 401)
        qs = qs.filter(user__in=Follow.objects.filter(follower=request.user).values("following"))
    qs = qs.order_by("-views", "-created_at") if request.query_params.get("sort") == "trending" \
        else qs.order_by("-created_at")
    items, meta = paginate(request, qs, default=10)
    data = [{"type": "post", **d} for d in serialize_posts(items, request)]

    if with_ads:
        cfg = SocialSettings.get_settings()
        ads_free = request.user.is_authenticated and svc.get_profile(request.user).is_ads_free
        if cfg.ads_enabled and not ads_free and cfg.reel_ad_every_n:
            ads = list(FeedAd.objects.filter(is_active=True, placement="reel"))
            if ads:
                out, n = [], cfg.reel_ad_every_n
                for i, d in enumerate(data, 1):
                    out.append(d)
                    if i % n == 0:
                        out.append({"type": "ad", **PublicAdSerializer(random.choice(ads)).data})
                data = out
    return Response({"results": data, **meta})


@api_view(["GET"])
@permission_classes([AllowAny])
def feed_reels(request):
    return _feed(request, ["short"], with_ads=True)      # ads only on reels


@api_view(["GET"])
@permission_classes([AllowAny])
def feed_videos(request):
    return _feed(request, ["video", "photo"], with_ads=False)     # NO ads when opening long videos


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def feed_following(request):
    return _feed(request, None, following_only=True)


# ---------------------------------------------------------------- engagement
@api_view(["POST"])
@permission_classes([AllowAny])
def watch(request, short_code):
    """
    Heartbeat from the player every ~5s while video is actually playing:
      POST {"seconds": 5}
    Views, watch-hours and earnings are only counted from these server-checked beats.
    """
    post = get_post(request, short_code, status="active")
    try:
        seconds = int(request.data.get("seconds", 0))
    except (TypeError, ValueError):
        return err("seconds must be integer")
    if post.is_exclusive and not (request.user.is_authenticated and (
            request.user.id == post.user_id or
            ExclusiveUnlock.objects.filter(user=request.user, post=post).exists())):
        return err("Locked content", 403)
    return Response(svc.register_watch(post, request, seconds))


@api_view(["POST", "DELETE"])
@permission_classes([IsAuthenticated])
def like_post(request, short_code):
    post = get_post(request, short_code, status="active")
    with transaction.atomic():
        if request.method == "POST":
            _, created = Like.objects.get_or_create(user=request.user, post=post)
            if created:
                Post.objects.filter(pk=post.pk).update(likes_count=F("likes_count") + 1)
                if post.user_id != request.user.id:
                    svc.notify(post.user, "like", f"{request.user.username} liked your post",
                               {"post": post.short_code})
        else:
            deleted, _ = Like.objects.filter(user=request.user, post=post).delete()
            if deleted:
                Post.objects.filter(pk=post.pk, likes_count__gt=0).update(likes_count=F("likes_count") - 1)
    post.refresh_from_db()
    return Response({"liked": request.method == "POST", "likes_count": post.likes_count})


@api_view(["GET", "POST"])
@permission_classes([AllowAny])
def comments(request, short_code):
    post = get_post(request, short_code, status="active")
    if request.method == "GET":
        qs = (post.comments.filter(is_deleted=False).exclude(user_id__in=svc.blocked_ids(request.user))
              .select_related("user", "user__social_profile"))
        parent = request.query_params.get("parent")
        qs = qs.filter(parent_id=parent) if parent else qs.filter(parent__isnull=True)
        items, meta = paginate(request, qs, default=20)
        return Response({"results": CommentSerializer(items, many=True).data, **meta})
    if not request.user.is_authenticated:
        return err("Login required", 401)
    text = (request.data.get("text") or "").strip()
    if not text or len(text) > 1000:
        return err("Comment must be 1-1000 characters")
    parent = None
    if request.data.get("parent"):
        parent = get_object_or_404(Comment, pk=request.data["parent"], post=post, is_deleted=False)
    c = Comment.objects.create(post=post, user=request.user, text=text, parent=parent)
    Post.objects.filter(pk=post.pk).update(comments_count=F("comments_count") + 1)
    if post.user_id != request.user.id:
        svc.notify(post.user, "comment", f"{request.user.username} commented: {text[:60]}",
                   {"post": post.short_code})
    svc.notify_mentions(request.user, text, {"post": post.short_code}, where="a comment")
    return Response(CommentSerializer(c).data, status=201)


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def delete_comment(request, pk):
    c = get_object_or_404(Comment.objects.select_related("post"), pk=pk, is_deleted=False)
    if not (request.user.id in (c.user_id, c.post.user_id) or request.user.is_superuser):
        return err("Forbidden", 403)
    c.is_deleted = True
    c.save(update_fields=["is_deleted"])
    Post.objects.filter(pk=c.post_id, comments_count__gt=0).update(comments_count=F("comments_count") - 1)
    return Response({"message": "Comment deleted"})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def unlock_post(request, short_code):
    post = get_post(request, short_code, status="active", is_exclusive=True)
    if post.user_id == request.user.id or ExclusiveUnlock.objects.filter(user=request.user, post=post).exists():
        return Response({"message": "Already unlocked", "video_url": post.video_url})
    try:
        with transaction.atomic():
            svc.pay_creator(request.user, post.user, post.coin_price, "unlock_spent", "unlock_earned",
                            note=f"Unlock: {post.title[:60]}")
            ExclusiveUnlock.objects.create(user=request.user, post=post, coins_paid=post.coin_price)
    except svc.InsufficientCoins:
        return err("Not enough coins", 402)
    svc.notify(post.user, "unlock", f"{request.user.username} unlocked your exclusive post",
               {"post": post.short_code})
    return Response({"message": "Unlocked", "video_url": post.video_url,
                     "coin_balance": svc.get_profile(request.user).coin_balance})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def tip_post(request, short_code):
    post = get_post(request, short_code, status="active")
    try:
        coins = int(request.data.get("coins"))
    except (TypeError, ValueError):
        return err("coins required")
    if coins < 1 or coins > 100000:
        return err("Invalid coin amount")
    if post.user_id == request.user.id:
        return err("You cannot tip yourself")
    try:
        svc.pay_creator(request.user, post.user, coins, "tip_sent", "tip_received",
                        note=f"Tip: {post.title[:60]}")
    except svc.InsufficientCoins:
        return err("Not enough coins", 402)
    svc.notify(post.user, "tip", f"{request.user.username} sent you a tip", {"post": post.short_code})
    return Response({"message": "Tip sent", "coin_balance": svc.get_profile(request.user).coin_balance})


# ---------------------------------------------------------------- reports / copyright
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def report_post(request, short_code):
    post = get_object_or_404(Post, short_code=short_code)
    reason = request.data.get("reason", "other")
    if reason not in dict(Report.REASON):
        reason = "other"
    _, created = Report.objects.get_or_create(
        reporter=request.user, post=post, target_type="post",
        defaults={"reason": reason, "details": (request.data.get("details") or "")[:1000]})
    if created:
        cfg = SocialSettings.get_settings()
        if post.status == "active" and post.reports.filter(status="open").count() >= cfg.report_auto_hide_threshold:
            post.status = "under_review"
            post.save(update_fields=["status"])
    return Response({"message": "Report submitted. Thank you."}, status=201)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def report_user(request, username):
    target = get_object_or_404(User, username=username)
    if target.id == request.user.id:
        return err("Invalid")
    reason = request.data.get("reason", "other")
    Report.objects.get_or_create(
        reporter=request.user, target_user=target, target_type="user",
        defaults={"reason": reason if reason in dict(Report.REASON) else "other",
                  "details": (request.data.get("details") or "")[:1000]})
    return Response({"message": "Report submitted. Thank you."}, status=201)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def copyright_claim(request, short_code):
    post = get_object_or_404(Post, short_code=short_code)
    owner = (request.data.get("owner_name") or "").strip()
    if not owner:
        return err("owner_name is required")
    CopyrightClaim.objects.create(post=post, claimant=request.user, owner_name=owner[:150],
                                  proof_url=request.data.get("proof_url", "")[:500],
                                  details=(request.data.get("details") or "")[:2000])
    return Response({"message": "Copyright claim submitted. Our team will review it."}, status=201)


# ====================================================================
# WALLET / SUBSCRIPTIONS / PAYMENTS
# ====================================================================
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def wallet(request):
    p = svc.get_profile(request.user)
    cfg = SocialSettings.get_settings()
    u = request.user
    txns = CoinTransaction.objects.filter(user=u)[:20]
    return Response({
        "coins": {
            "balance": p.coin_balance,
            "value_inr": str((Decimal(p.coin_balance) * cfg.coin_payout_rate_inr).quantize(Decimal("0.01"))),
            "payout_rate_inr": str(cfg.coin_payout_rate_inr),
            "min_withdrawal": cfg.min_coin_withdrawal,
        },
        "earnings": {
            "total": str(u.total_earnings), "pending": str(u.pending_earnings), "paid": str(u.paid_earnings),
            "accruing": str(p.earning_remainder),
            "min_withdrawal": str(cfg.min_earning_withdrawal),
        },
        "recent_transactions": CoinTransactionSerializer(txns, many=True).data,
    })


@api_view(["GET"])
@permission_classes([AllowAny])
def plans(request):
    """Prices for blue tick / ads-free / coin packs (all admin-controlled)."""
    cfg = SocialSettings.get_settings()
    bt_price, first = (svc.blue_tick_price_for(request.user) if request.user.is_authenticated
                       else (cfg.blue_tick_first_month_price, True))
    data = {
        "blue_tick": {"price": str(bt_price), "regular_price": str(cfg.blue_tick_price),
                      "first_month_offer": first, "days": cfg.subscription_days},
        "ads_free": {"price": str(cfg.ads_free_price), "days": cfg.subscription_days},
        "coin_packs": CoinPackSerializer(CoinPack.objects.filter(is_active=True), many=True).data,
    }
    if request.user.is_authenticated:
        p = svc.get_profile(request.user)
        data["my"] = {"blue_tick_until": p.blue_tick_until, "ads_free_until": p.ads_free_until,
                      "blue_tick": p.has_blue_tick, "ads_free": p.is_ads_free}
    return Response(data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_order(request):
    purpose = request.data.get("purpose")
    cfg = SocialSettings.get_settings()
    pack, coins, first = None, 0, False
    if purpose == "blue_tick":
        amount, first = svc.blue_tick_price_for(request.user)
    elif purpose == "ads_free":
        amount = cfg.ads_free_price
    elif purpose == "coins":
        pack = get_object_or_404(CoinPack, pk=request.data.get("pack_id"), is_active=True)
        amount, coins = pack.price_inr, pack.coins + pack.bonus_coins
    else:
        return err("purpose must be blue_tick, ads_free or coins")
    try:
        rz = svc.razorpay_create_order(amount, f"u{request.user.id}-{int(timezone.now().timestamp())}",
                                       {"user_id": str(request.user.id), "purpose": purpose})
    except svc.RazorpayError as e:
        return err(str(e), 503)
    order = PaymentOrder.objects.create(
        user=request.user, purpose=purpose, coin_pack=pack, coins=coins, amount_inr=amount,
        is_first_month_offer=first, razorpay_order_id=rz["id"])
    return Response({"order_id": rz["id"], "amount": rz["amount"], "currency": "INR",
                     "key_id": svc.razorpay_key_id(), "internal_id": order.id})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def verify_payment(request):
    oid = request.data.get("razorpay_order_id")
    pid = request.data.get("razorpay_payment_id")
    sig = request.data.get("razorpay_signature")
    order = get_object_or_404(PaymentOrder, razorpay_order_id=oid, user=request.user)
    if not svc.razorpay_verify_signature(oid, pid, sig):
        return err("Invalid payment signature", 400)
    svc.fulfill_order(order.pk, pid)
    p = svc.get_profile(request.user)
    return Response({"message": "Payment verified", "coin_balance": p.coin_balance,
                     "blue_tick": p.has_blue_tick, "ads_free": p.is_ads_free})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def razorpay_webhook(request):
    """Set this URL in Razorpay dashboard -> Webhooks (events: payment.captured, order.paid)."""
    raw = request.body
    if not svc.razorpay_verify_webhook(raw, request.META.get("HTTP_X_RAZORPAY_SIGNATURE", "")):
        return Response(status=400)
    payload = json.loads(raw or b"{}")
    if payload.get("event") in ("payment.captured", "order.paid"):
        pay = payload.get("payload", {}).get("payment", {}).get("entity", {})
        order = PaymentOrder.objects.filter(razorpay_order_id=pay.get("order_id")).first()
        if order:
            svc.fulfill_order(order.pk, pay.get("id", ""))
    return Response({"ok": True})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def coin_withdraw(request):
    user = request.user
    if not user.email_verified:
        return err("Please verify your email before withdrawing")
    cfg = SocialSettings.get_settings()
    try:
        coins = int(request.data.get("coins"))
    except (TypeError, ValueError):
        return err("coins required")
    method, details = request.data.get("payment_method"), request.data.get("payment_details")
    if not method or not details:
        return err("payment_method and payment_details are required")
    if coins < cfg.min_coin_withdrawal:
        return err(f"Minimum withdrawal is {cfg.min_coin_withdrawal} coins")
    inr = (Decimal(coins) * cfg.coin_payout_rate_inr).quantize(Decimal("0.01"))
    try:
        with transaction.atomic():
            svc.adjust_coins(user, -coins, "withdrawal_hold", note="Coin withdrawal request")
            w = CoinWithdrawal.objects.create(user=user, coins=coins, inr_amount=inr,
                                              payment_method=method, payment_details=details)
    except svc.InsufficientCoins:
        return err("Not enough coins", 402)
    return Response({"message": "Withdrawal request submitted", "withdrawal": CoinWithdrawalSerializer(w).data},
                    status=201)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def coin_withdrawals(request):
    qs = CoinWithdrawal.objects.filter(user=request.user)
    return Response(CoinWithdrawalSerializer(qs, many=True).data)


# ====================================================================
# NOTIFICATIONS + ADS TRACKING
# ====================================================================
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def notifications(request):
    items, meta = paginate(request, Notification.objects.filter(user=request.user), default=30)
    return Response({"results": NotificationSerializer(items, many=True).data, **meta,
                     "unread": Notification.objects.filter(user=request.user, is_read=False).count()})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def notifications_read(request):
    Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
    return Response({"message": "ok"})


@api_view(["POST"])
@permission_classes([AllowAny])
def ad_impression(request, pk):
    FeedAd.objects.filter(pk=pk).update(impressions=F("impressions") + 1)
    return Response({"ok": True})


@api_view(["POST"])
@permission_classes([AllowAny])
def ad_click(request, pk):
    FeedAd.objects.filter(pk=pk).update(clicks=F("clicks") + 1)
    return Response({"ok": True})


# ====================================================================
# APP CONFIG (ads) + ANNOUNCEMENT POPUP
# ====================================================================
@api_view(["GET"])
@authentication_classes([])
@permission_classes([AllowAny])
def app_config(request):
    cfg = SocialSettings.get_settings()
    return Response({
        "ads_enabled": cfg.ads_enabled,
        "admob_banner_id": cfg.admob_banner_id,
        "admob_interstitial_id": cfg.admob_interstitial_id,
        "feed_ad_every_n": cfg.feed_ad_every_n,
        "reel_ad_every_n": cfg.reel_ad_every_n,
        "app_download_url": cfg.app_download_url,
    })


@api_view(["GET"])
@authentication_classes([])
@permission_classes([AllowAny])
def active_announcement(request):
    a = Announcement.objects.filter(is_active=True).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())).first()
    if not a:
        return Response({"is_active": False})
    return Response({"is_active": True, "id": a.id, "message": a.message,
                     "link_url": a.link_url, "link_text": a.link_text or "Open"})