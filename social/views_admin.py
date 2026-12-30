# social/views_admin.py - admin panel APIs (superuser only)
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Sum, Q
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from .models import (
    SocialSettings, Profile, Channel, MonetizationApplication, Post, PostView, Report,
    CopyrightClaim, Notification, CoinPack, CoinTransaction, PaymentOrder, CoinWithdrawal, FeedAd, Withdrawal, Announcement,
)
from .serializers import (
    PostSerializer, ReportSerializer, CopyrightClaimSerializer, MonetizationAppSerializer,
    SocialSettingsSerializer, CoinPackSerializer, CoinWithdrawalSerializer, FeedAdSerializer,
    PaymentOrderSerializer, mini, WithdrawalSerializer, AnnouncementSerializer,
)
from .views import paginate
from . import services as svc

User = get_user_model()


class IsSuperuser(BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and request.user.is_superuser)


def err(msg, code=400):
    return Response({"error": msg}, status=code)


def _crud(request, model, serializer, pk=None, order="-id"):
    """Tiny generic list/create/update/delete used for packs and ads."""
    if pk is None:
        if request.method == "GET":
            return Response(serializer(model.objects.all().order_by(order), many=True).data)
        ser = serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ser.save()
        return Response(ser.data, status=201)
    obj = get_object_or_404(model, pk=pk)
    if request.method == "DELETE":
        obj.delete()
        return Response({"message": "Deleted"})
    ser = serializer(obj, data=request.data, partial=True)
    ser.is_valid(raise_exception=True)
    ser.save()
    return Response(ser.data)


# ------------------------------------------------------------ analytics
@api_view(["GET"])
@permission_classes([IsSuperuser])
def analytics(request):
    since = timezone.now().date() - timedelta(days=29)
    paid = PaymentOrder.objects.filter(status="paid")
    return Response({
        "totals": {
            "users": User.objects.count(),
            "banned_users": User.objects.filter(is_banned=True).count(),
            "channels": Channel.objects.count(),
            "videos": Post.objects.filter(kind="video").count(),
            "shorts": Post.objects.filter(kind="short").count(),
            "views": Post.objects.aggregate(v=Sum("views"))["v"] or 0,
            "open_reports": Report.objects.filter(status="open").count(),
            "pending_copyright": CopyrightClaim.objects.filter(status="pending").count(),
            "pending_monetization": MonetizationApplication.objects.filter(status="pending").count(),
            "pending_coin_withdrawals": CoinWithdrawal.objects.filter(status="pending").count(),
            "revenue_inr": str(paid.aggregate(s=Sum("amount_inr"))["s"] or 0),
        },
        "revenue_by_purpose": list(paid.values("purpose").annotate(total=Sum("amount_inr"), n=Count("id"))),
        # India / US / UK etc. - where users and views come from
        "users_by_country": list(Profile.objects.exclude(country="").values("country")
                                 .annotate(users=Count("id")).order_by("-users")[:20]),
        "views_by_country": list(PostView.objects.filter(counted=True).exclude(country="")
                                 .values("country").annotate(views=Count("id")).order_by("-views")[:20]),
        "daily_views": list(PostView.objects.filter(counted=True, view_date__gte=since)
                            .values("view_date").annotate(views=Count("id")).order_by("view_date")),
        "daily_signups": list(User.objects.filter(date_joined__date__gte=since)
                              .annotate(d=TruncDate("date_joined")).values("d")
                              .annotate(n=Count("id")).order_by("d")),
    })


# ------------------------------------------------------------ settings
@api_view(["GET", "PATCH"])
@permission_classes([IsSuperuser])
def settings_view(request):
    cfg = SocialSettings.get_settings()
    if request.method == "PATCH":
        ser = SocialSettingsSerializer(cfg, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        return Response(ser.data)
    return Response(SocialSettingsSerializer(cfg).data)


# ------------------------------------------------------------ users
@api_view(["GET"])
@permission_classes([IsSuperuser])
def users(request):
    qs = User.objects.select_related("social_profile").order_by("-date_joined")
    q = request.query_params.get("q")
    if q:
        qs = qs.filter(Q(username__icontains=q) | Q(email__icontains=q))
    country = request.query_params.get("country")
    if country:
        qs = qs.filter(social_profile__country=country.upper())
    items, meta = paginate(request, qs, default=30, maximum=100)
    out = []
    for u in items:
        p = getattr(u, "social_profile", None)
        out.append({**mini(u), "email": u.email, "is_active": u.is_active,
                    "country": p.country if p else "", "coins": p.coin_balance if p else 0,
                    "followers": p.followers_count if p else 0,
                    "blue_tick_until": p.blue_tick_until if p else None,
                    "blue_tick_lifetime": p.blue_tick_lifetime if p else False,
                    "ads_free_until": p.ads_free_until if p else None,
                    "total_earnings": str(u.total_earnings), "joined": u.date_joined})
    return Response({"results": out, **meta})


@api_view(["POST"])
@permission_classes([IsSuperuser])
def user_blue_tick(request, pk):
    """{"grant": true, "days": 30}  |  {"grant": true, "lifetime": true}  |  {"grant": false}"""
    user = get_object_or_404(User, pk=pk)
    with transaction.atomic():
        if request.data.get("grant", True):
            if request.data.get("lifetime"):
                Profile.objects.filter(pk=svc.get_profile(user).pk).update(blue_tick_lifetime=True)
            else:
                svc.extend_subscription(user, "blue_tick", days=int(request.data.get("days", 30)), source="admin")
        else:
            Profile.objects.filter(pk=svc.get_profile(user).pk).update(
                blue_tick_lifetime=False, blue_tick_until=None)
    return Response({"message": "Updated"})


@api_view(["POST"])
@permission_classes([IsSuperuser])
def user_ads_free(request, pk):
    user = get_object_or_404(User, pk=pk)
    if request.data.get("grant", True):
        with transaction.atomic():
            svc.extend_subscription(user, "ads_free", days=int(request.data.get("days", 30)), source="admin")
    else:
        Profile.objects.filter(pk=svc.get_profile(user).pk).update(ads_free_until=None)
    return Response({"message": "Updated"})


@api_view(["POST"])
@permission_classes([IsSuperuser])
def user_coins(request, pk):
    """{"amount": 100, "note": "..."}  (negative to deduct)"""
    user = get_object_or_404(User, pk=pk)
    try:
        amount = int(request.data.get("amount"))
        p = svc.adjust_coins(user, amount, "admin_adjust", note=request.data.get("note", "Admin adjustment"))
    except (TypeError, ValueError):
        return err("amount must be integer")
    except svc.InsufficientCoins:
        return err("User balance would go negative")
    return Response({"coin_balance": p.coin_balance})


# ------------------------------------------------------------ posts moderation
@api_view(["GET"])
@permission_classes([IsSuperuser])
def posts(request):
    qs = Post.objects.select_related("user", "user__social_profile", "channel")
    for f in ("status", "kind"):
        v = request.query_params.get(f)
        if v:
            qs = qs.filter(**{f: v})
    q = request.query_params.get("q")
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(user__username__icontains=q) | Q(short_code=q))
    items, meta = paginate(request, qs, default=30, maximum=100)
    data = PostSerializer(items, many=True, context={"request": request, "unlocked": {p.id for p in items}}).data
    for d, p in zip(data, items):
        d["video_url"] = p.video_url
        d["earnings"] = str(p.earnings)
        d["open_reports"] = p.reports.filter(status="open").count()
    return Response({"results": data, **meta})


@api_view(["PATCH", "DELETE"])
@permission_classes([IsSuperuser])
def post_manage(request, pk):
    post = get_object_or_404(Post, pk=pk)
    if request.method == "DELETE":
        post.delete()
        return Response({"message": "Post deleted permanently"})
    new = request.data.get("status")
    if new not in dict(Post.STATUS):
        return err("Invalid status")
    post.status = new
    post.save(update_fields=["status"])
    if new in ("removed", "copyright_blocked"):
        svc.notify(post.user, "moderation", f"Your post '{post.title[:40]}' was removed by admin.")
    return Response({"message": f"Post is now {new}"})


@api_view(["GET"])
@permission_classes([IsSuperuser])
def reports(request):
    qs = Report.objects.select_related("reporter", "post", "target_user")
    qs = qs.filter(status=request.query_params.get("status", "open"))
    items, meta = paginate(request, qs, default=30, maximum=100)
    return Response({"results": ReportSerializer(items, many=True).data, **meta})


@api_view(["POST"])
@permission_classes([IsSuperuser])
def report_resolve(request, pk):
    """{"action": "dismiss" | "remove_post" | "ban_user"}"""
    r = get_object_or_404(Report, pk=pk)
    action = request.data.get("action")
    with transaction.atomic():
        if action == "remove_post" and r.story:
            r.story.is_removed = True
            r.story.save(update_fields=["is_removed"])
        elif action == "remove_post" and r.post:
            r.post.status = "removed"
            r.post.save(update_fields=["status"])
            svc.notify(r.post.user, "moderation", "Your post was removed for violating guidelines.")
        elif action == "ban_user":
            target = r.target_user or (r.post.user if r.post else None)
            if not target or target.is_superuser:
                return err("Cannot ban this user")
            svc.set_banned(target, True)
        elif action != "dismiss":
            return err("action must be dismiss, remove_post or ban_user")
        r.status = "dismissed" if action == "dismiss" else "resolved"
        r.save(update_fields=["status"])
        if r.post:   # other open reports on same post are handled too
            Report.objects.filter(post=r.post, status="open").update(status=r.status)
    return Response({"message": "Done"})


@api_view(["GET"])
@permission_classes([IsSuperuser])
def copyright_claims(request):
    qs = CopyrightClaim.objects.select_related("post", "claimant").filter(
        status=request.query_params.get("status", "pending"))
    return Response(CopyrightClaimSerializer(qs, many=True).data)


@api_view(["POST"])
@permission_classes([IsSuperuser])
def copyright_resolve(request, pk):
    """{"action": "uphold" | "reject"}  - uphold blocks video + gives channel a strike."""
    claim = get_object_or_404(CopyrightClaim.objects.select_related("post__channel"), pk=pk)
    action = request.data.get("action")
    if action not in ("uphold", "reject"):
        return err("action must be uphold or reject")
    cfg = SocialSettings.get_settings()
    with transaction.atomic():
        claim.status = "upheld" if action == "uphold" else "rejected"
        claim.save(update_fields=["status"])
        if action == "uphold":
            post = claim.post
            post.status = "copyright_blocked"
            post.save(update_fields=["status"])
            ch = post.channel
            if ch:
                ch.copyright_strikes += 1
                ch.save(update_fields=["copyright_strikes"])
                if ch.copyright_strikes >= cfg.copyright_strikes_limit:
                    MonetizationApplication.objects.filter(channel=ch, status="approved").update(
                        status="suspended", admin_note="Suspended: copyright strikes limit reached")
            svc.notify(post.user, "copyright", f"'{post.title[:40]}' was blocked due to a copyright claim.")
    return Response({"message": "Claim " + claim.status})


# ------------------------------------------------------------ monetization
@api_view(["GET"])
@permission_classes([IsSuperuser])
def monetization_list(request):
    qs = MonetizationApplication.objects.select_related("channel__user").order_by("-created_at")
    st = request.query_params.get("status")
    if st:
        qs = qs.filter(status=st)
    return Response(MonetizationAppSerializer(qs[:200], many=True).data)


@api_view(["POST"])
@permission_classes([IsSuperuser])
def monetization_review(request, pk):
    """{"action": "approve|reject|suspend", "note": "..."}"""
    app = get_object_or_404(MonetizationApplication.objects.select_related("channel__user"), pk=pk)
    mapping = {"approve": "approved", "reject": "rejected", "suspend": "suspended"}
    action = request.data.get("action")
    if action not in mapping:
        return err("action must be approve, reject or suspend")
    app.status = mapping[action]
    app.admin_note = (request.data.get("note") or "")[:500]
    app.reviewed_at = timezone.now()
    app.save()
    svc.notify(app.channel.user, "monetization",
               f"Your {app.get_kind_display()} monetization was {app.status}.")
    return Response({"message": f"Monetization {app.status}"})


@api_view(["POST"])
@permission_classes([IsSuperuser])
def monetization_force(request):
    """Admin enables monetization for any channel without criteria: {"channel_id":1,"kind":"long"}"""
    ch = get_object_or_404(Channel, pk=request.data.get("channel_id"))
    kind = request.data.get("kind")
    if kind not in ("long", "short"):
        return err("kind must be long or short")
    app, _ = MonetizationApplication.objects.update_or_create(
        channel=ch, kind=kind,
        defaults={"status": "approved", "reviewed_at": timezone.now(), "admin_note": "Enabled by admin"})
    return Response({"message": "Monetization enabled", "id": app.id})


# ------------------------------------------------------------ packs / ads
@api_view(["GET", "POST"])
@permission_classes([IsSuperuser])
def coin_packs(request):
    return _crud(request, CoinPack, CoinPackSerializer, order="order")


@api_view(["PATCH", "DELETE"])
@permission_classes([IsSuperuser])
def coin_pack_detail(request, pk):
    return _crud(request, CoinPack, CoinPackSerializer, pk)


@api_view(["GET", "POST"])
@permission_classes([IsSuperuser])
def ads(request):
    return _crud(request, FeedAd, FeedAdSerializer)


@api_view(["PATCH", "DELETE"])
@permission_classes([IsSuperuser])
def ad_detail(request, pk):
    return _crud(request, FeedAd, FeedAdSerializer, pk)


# ------------------------------------------------------------ money
@api_view(["GET"])
@permission_classes([IsSuperuser])
def payments(request):
    qs = PaymentOrder.objects.select_related("user")
    if request.query_params.get("status"):
        qs = qs.filter(status=request.query_params["status"])
    items, meta = paginate(request, qs, default=30, maximum=100)
    return Response({"results": PaymentOrderSerializer(items, many=True).data, **meta})


@api_view(["GET"])
@permission_classes([IsSuperuser])
def coin_withdrawals(request):
    qs = CoinWithdrawal.objects.select_related("user").filter(
        status=request.query_params.get("status", "pending"))
    return Response(CoinWithdrawalSerializer(qs, many=True).data)


@api_view(["POST"])
@permission_classes([IsSuperuser])
def coin_withdrawal_action(request, pk, action):
    if action not in ("approve", "reject"):
        return err("action must be approve or reject", 404)
    get_object_or_404(CoinWithdrawal, pk=pk)
    try:
        w = svc.process_coin_withdrawal(pk, action == "approve", request.data.get("note") or "")
    except svc.BadRequest as e:
        return err(str(e))
    return Response({"message": f"Withdrawal {w.status}"})


@api_view(["GET"])
@permission_classes([IsSuperuser])
def withdrawals(request):
    qs = Withdrawal.objects.select_related("user").filter(status=request.query_params.get("status", "pending"))
    return Response(WithdrawalSerializer(qs, many=True).data)


@api_view(["POST"])
@permission_classes([IsSuperuser])
def withdrawal_action(request, pk, action):
    if action not in ("approve", "reject"):
        return err("action must be approve or reject", 404)
    get_object_or_404(Withdrawal, pk=pk)
    try:
        w = svc.process_withdrawal(pk, action == "approve", request.data.get("note") or "")
    except svc.BadRequest as e:
        return err(str(e))
    return Response({"message": f"Withdrawal {w.status}"})


@api_view(["POST", "DELETE"])
@permission_classes([IsSuperuser])
def user_ban(request, pk):
    """POST = ban, DELETE = unban"""
    user = get_object_or_404(User, pk=pk)
    if user.is_superuser:
        return err("Cannot ban an admin")
    svc.set_banned(user, request.method == "POST")
    return Response({"message": "User banned" if request.method == "POST" else "User unbanned"})


@api_view(["GET", "POST"])
@permission_classes([IsSuperuser])
def announcements(request):
    return _crud(request, Announcement, AnnouncementSerializer)


@api_view(["PATCH", "DELETE"])
@permission_classes([IsSuperuser])
def announcement_detail(request, pk):
    return _crud(request, Announcement, AnnouncementSerializer, pk)


# ------------------------------------------------------------ notify users
@api_view(["POST"])
@permission_classes([IsSuperuser])
def send_notification(request):
    """{"text": "...", "user_id": 5}  or  {"text": "...", "all": true}"""
    text = (request.data.get("text") or "").strip()
    if not text:
        return err("text required")
    if request.data.get("all"):
        ids = list(User.objects.filter(is_active=True).values_list("id", flat=True))
        Notification.objects.bulk_create([Notification(user_id=i, type="system", text=text[:300]) for i in ids],
                                         batch_size=1000)
        return Response({"message": f"Sent to {len(ids)} users"})
    user = get_object_or_404(User, pk=request.data.get("user_id"))
    svc.notify(user, "system", text)
    return Response({"message": "Sent"})