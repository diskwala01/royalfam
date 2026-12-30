# social/views_extra.py - stories, block, saved, hashtags, mention suggestions, creator analytics
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response

from . import services as svc
from .models import (
    Block, Comment, Follow, Hashtag, Like, Post, PostView, Report, SavedPost, Story, StoryView,
)
from .serializers import mini, serialize_posts
from .views import paginate, err, visible_posts, get_post

User = get_user_model()


# ====================================================================
# STORIES (24 hours)
# ====================================================================
def active_stories():
    return (Story.objects.filter(expires_at__gt=timezone.now(), is_removed=False, user__is_active=True)
            .select_related("user", "user__social_profile"))


def story_groups(request, stories):
    me = request.user
    stories = list(stories)
    seen, counts = set(), {}
    if me.is_authenticated:
        seen = set(StoryView.objects.filter(user=me, story__in=stories).values_list("story_id", flat=True))
        counts = dict(StoryView.objects.filter(story__in=[s for s in stories if s.user_id == me.id])
                      .values_list("story_id").annotate(n=Count("id")))
    groups = {}
    for s in stories:
        g = groups.setdefault(s.user_id, {"user": mini(s.user), "is_me": s.user_id == me.id, "stories": []})
        g["stories"].append({"id": s.id, "media_url": s.media_url, "is_video": s.is_video, "caption": s.caption,
                             "created_at": s.created_at, "seen": s.id in seen or s.user_id == me.id,
                             "views": counts.get(s.id, 0)})
    out = list(groups.values())
    for g in out:
        g["all_seen"] = all(x["seen"] for x in g["stories"])
    out.sort(key=lambda g: (not g["is_me"], g["all_seen"]))
    return out


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def stories(request):
    me = request.user
    if request.method == "GET":
        ids = set(Follow.objects.filter(follower=me).values_list("following_id", flat=True)) - svc.blocked_ids(me)
        return Response(story_groups(request, active_stories().filter(user_id__in=ids | {me.id})))
    url = str(request.data.get("media_url") or "")
    if not url.startswith("https://") or len(url) > 500:
        return err("media_url is required")
    if active_stories().filter(user=me).count() >= 30:
        return err("You can have 30 active stories at most")
    caption = str(request.data.get("caption") or "")[:300]
    s = Story.objects.create(user=me, media_url=url, is_video=request.data.get("is_video") is True, caption=caption)
    svc.notify_mentions(me, caption, {"username": me.username}, where="a story")
    return Response({"id": s.id}, status=201)


@api_view(["GET"])
@permission_classes([AllowAny])
def user_stories(request, username):
    user = get_object_or_404(User, username=username, is_active=True)
    if user.id in svc.blocked_ids(request.user):
        return Response([])
    return Response(story_groups(request, active_stories().filter(user=user)))


def _visible_story(request, pk):
    s = get_object_or_404(active_stories(), pk=pk)
    if s.user_id in svc.blocked_ids(request.user):
        return None
    return s


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def story_delete(request, pk):
    s = get_object_or_404(Story, pk=pk)
    if not (s.user_id == request.user.id or request.user.is_superuser):
        return err("Forbidden", 403)
    s.delete()
    return Response({"message": "Deleted"})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def story_view(request, pk):
    s = _visible_story(request, pk)
    if not s:
        return err("Not found", 404)
    if s.user_id != request.user.id:
        StoryView.objects.get_or_create(story=s, user=request.user)
    return Response({"ok": True})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def story_viewers(request, pk):
    s = get_object_or_404(Story, pk=pk, user=request.user)
    views = s.views.select_related("user", "user__social_profile").order_by("-created_at")[:200]
    return Response([mini(v.user) for v in views])


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def story_report(request, pk):
    s = _visible_story(request, pk)
    if not s:
        return err("Not found", 404)
    reason = request.data.get("reason")
    Report.objects.get_or_create(
        reporter=request.user, story=s, target_type="story",
        defaults={"reason": reason if reason in dict(Report.REASON) else "other", "target_user": s.user})
    return Response({"message": "Report submitted. Thank you."}, status=201)


# ====================================================================
# BLOCK / UNBLOCK
# ====================================================================
@api_view(["POST", "DELETE"])
@permission_classes([IsAuthenticated])
def block_user(request, username):
    target = get_object_or_404(User, username=username)
    if target.id == request.user.id:
        return err("You cannot block yourself")
    if request.method == "POST":
        Block.objects.get_or_create(blocker=request.user, blocked=target)
        Follow.objects.filter(Q(follower=request.user, following=target) |
                              Q(follower=target, following=request.user)).delete()
        svc.recount_follow(request.user, target)
    else:
        Block.objects.filter(blocker=request.user, blocked=target).delete()
    return Response({"blocked": request.method == "POST"})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def blocked_list(request):
    qs = (Block.objects.filter(blocker=request.user)
          .select_related("blocked", "blocked__social_profile").order_by("-created_at"))
    return Response([mini(b.blocked) for b in qs[:200]])


# ====================================================================
# SAVED POSTS / HASHTAGS / MENTION SUGGESTIONS
# ====================================================================
@api_view(["POST", "DELETE"])
@permission_classes([IsAuthenticated])
def save_post(request, short_code):
    post = get_post(request, short_code, status="active")
    if request.method == "POST":
        SavedPost.objects.get_or_create(user=request.user, post=post)
    else:
        SavedPost.objects.filter(user=request.user, post=post).delete()
    return Response({"saved": request.method == "POST"})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def saved_posts(request):
    qs = visible_posts(request.user).filter(saves__user=request.user).order_by("-saves__created_at")
    items, meta = paginate(request, qs, default=18)
    return Response({"results": serialize_posts(items, request), **meta})


@api_view(["GET"])
@permission_classes([AllowAny])
def hashtag_posts(request, tag):
    qs = visible_posts(request.user).filter(hashtags__name=tag.lower()).order_by("-views", "-created_at")
    items, meta = paginate(request, qs, default=18)
    return Response({"results": serialize_posts(items, request), **meta})


@api_view(["GET"])
@permission_classes([AllowAny])
def trending_hashtags(request):
    since = timezone.now() - timedelta(days=14)
    tags = (Hashtag.objects.annotate(n=Count("posts", filter=Q(posts__status="active", posts__created_at__gte=since)))
            .filter(n__gt=0).order_by("-n")[:15])
    return Response([{"name": t.name, "posts": t.n} for t in tags])


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def suggest_users(request):
    q = (request.query_params.get("q") or "").strip()
    if not q:
        return Response([])
    users = (User.objects.filter(is_active=True, username__istartswith=q)
             .exclude(pk=request.user.pk).exclude(pk__in=svc.blocked_ids(request.user))
             .select_related("social_profile")[:8])
    return Response([mini(u) for u in users])


# ====================================================================
# CREATOR ANALYTICS
# ====================================================================
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def my_analytics(request):
    try:
        days = int(request.query_params.get("days", 7))
    except ValueError:
        days = 7
    days = days if days in (7, 28, 90) else 7
    today = timezone.now().date()
    start = today - timedelta(days=days - 1)
    me = request.user
    views = PostView.objects.filter(post__user=me, counted=True, view_date__gte=start)
    per_day = dict(views.values_list("view_date").annotate(n=Count("id")))
    follows = Follow.objects.filter(following=me, created_at__date__gte=start)
    top = list(Post.objects.filter(user=me).select_related("user", "user__social_profile", "channel")
               .order_by("-views", "-created_at")[:5])
    top_data = serialize_posts(top, request)
    for d, p in zip(top_data, top):
        d["earnings"] = str(p.earnings)
    totals = Post.objects.filter(user=me).aggregate(v=Sum("views"), w=Sum("watch_seconds"), e=Sum("earnings"), n=Count("id"))
    return Response({
        "days": days,
        "period": {
            "views": sum(per_day.values()),
            "viewers": views.values("viewer_key").distinct().count(),
            "watch_hours": round((views.aggregate(s=Sum("watch_seconds"))["s"] or 0) / 3600, 2),
            "likes": Like.objects.filter(post__user=me, created_at__date__gte=start).exclude(user=me).count(),
            "comments": Comment.objects.filter(post__user=me, created_at__date__gte=start, is_deleted=False)
                        .exclude(user=me).count(),
            "saves": SavedPost.objects.filter(post__user=me, created_at__date__gte=start).count(),
            "new_followers": follows.count(),
        },
        "lifetime": {
            "posts": totals["n"], "views": totals["v"] or 0,
            "watch_hours": round((totals["w"] or 0) / 3600, 2),
            "followers": Follow.objects.filter(following=me).count(),
            "earnings": str(totals["e"] or 0),
        },
        "daily": [{"date": start + timedelta(days=i), "views": per_day.get(start + timedelta(days=i), 0)}
                  for i in range(days)],
        "countries": list(views.exclude(country="").values("country").annotate(views=Count("id")).order_by("-views")[:8]),
        "top_posts": top_data,
    })