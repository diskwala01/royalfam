# social/serializers.py
import re

from rest_framework import serializers

from .models import (
    Profile, Channel, Post, Like, Follow, SavedPost, Comment, ExclusiveUnlock, Report, CopyrightClaim,
    Notification, CoinPack, CoinTransaction, CoinWithdrawal, FeedAd,
    SocialSettings, MonetizationApplication, PaymentOrder, Withdrawal, Announcement,
)


def mini(user):
    """Small public author card."""
    try:
        p = user.social_profile
    except Exception:
        p = None
    return {
        "id": user.id,
        "username": user.username,
        "display_name": (p.display_name if p and p.display_name else user.username),
        "avatar_url": p.avatar_url if p else "",
        "blue_tick": p.has_blue_tick if p else False,
    }


# ---------------------------------------------------------------- profile
class MyProfileSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username", read_only=True)
    email = serializers.CharField(source="user.email", read_only=True)
    blue_tick = serializers.BooleanField(source="has_blue_tick", read_only=True)
    ads_free = serializers.BooleanField(source="is_ads_free", read_only=True)

    class Meta:
        model = Profile
        fields = ["username", "email", "display_name", "avatar_url", "bio", "mobile", "country",
                  "blue_tick", "blue_tick_until", "ads_free", "ads_free_until",
                  "coin_balance", "followers_count", "following_count"]
        read_only_fields = ["country", "blue_tick_until", "ads_free_until", "coin_balance",
                            "followers_count", "following_count"]


class ChannelSerializer(serializers.ModelSerializer):
    subscribers = serializers.SerializerMethodField()
    watch_hours = serializers.FloatField(read_only=True)
    owner = serializers.SerializerMethodField()

    class Meta:
        model = Channel
        fields = ["id", "handle", "name", "description", "avatar_url", "banner_url", "subscribers",
                  "total_views", "watch_hours", "copyright_strikes", "created_at", "owner"]
        read_only_fields = ["total_views", "copyright_strikes", "created_at"]

    def get_subscribers(self, obj):
        try:
            return obj.user.social_profile.followers_count
        except Exception:
            return 0

    def get_owner(self, obj):
        return mini(obj.user)

    def validate_handle(self, v):
        v = v.lower()
        if not re.match(r"^[a-z0-9_.]{3,30}$", v):
            raise serializers.ValidationError("3-30 chars: a-z, 0-9, _ or .")
        qs = Channel.objects.filter(handle=v)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("Handle already taken")
        return v


# ---------------------------------------------------------------- posts
class PostSerializer(serializers.ModelSerializer):
    author = serializers.SerializerMethodField()
    channel = serializers.SerializerMethodField()
    video_url = serializers.SerializerMethodField()
    locked = serializers.SerializerMethodField()
    is_liked = serializers.SerializerMethodField()
    is_saved = serializers.SerializerMethodField()
    thumbnail_url = serializers.SerializerMethodField()

    class Meta:
        model = Post
        fields = ["id", "short_code", "kind", "title", "description", "video_url", "thumbnail_url",
                  "duration_seconds", "is_exclusive", "coin_price", "locked", "status", "views",
                  "likes_count", "comments_count", "created_at", "author", "channel", "is_liked", "is_saved"]

    def _can_see(self, obj):
        req = self.context.get("request")
        u = getattr(req, "user", None)
        if not obj.is_exclusive:
            return True
        if u and u.is_authenticated and (u.id == obj.user_id or u.is_superuser):
            return True
        return obj.id in self.context.get("unlocked", set())

    def get_author(self, obj):
        d = mini(obj.user)
        d["is_following"] = obj.user_id in self.context.get("following", set())
        return d

    def get_channel(self, obj):
        c = obj.channel
        return {"handle": c.handle, "name": c.name, "avatar_url": c.avatar_url} if c else None

    def get_video_url(self, obj):
        return obj.video_url if self._can_see(obj) else None

    def get_locked(self, obj):
        return not self._can_see(obj)

    def get_is_saved(self, obj):
        return obj.id in self.context.get("saved", set())

    def get_thumbnail_url(self, obj):
        # for a photo the thumbnail IS the content, so never leak it while locked
        if obj.kind == "photo":
            return (obj.thumbnail_url or obj.video_url) if self._can_see(obj) else ""
        return obj.thumbnail_url

    def get_is_liked(self, obj):
        return obj.id in self.context.get("liked", set())


def serialize_posts(posts, request):
    ids = [p.id for p in posts]
    liked, unlocked, following, saved = set(), set(), set(), set()
    u = request.user
    if u.is_authenticated and ids:
        liked = set(Like.objects.filter(user=u, post_id__in=ids).values_list("post_id", flat=True))
        unlocked = set(ExclusiveUnlock.objects.filter(user=u, post_id__in=ids).values_list("post_id", flat=True))
        saved = set(SavedPost.objects.filter(user=u, post_id__in=ids).values_list("post_id", flat=True))
        following = set(Follow.objects.filter(follower=u, following_id__in={p.user_id for p in posts})
                        .values_list("following_id", flat=True))
    return PostSerializer(posts, many=True,
                          context={"request": request, "liked": liked, "unlocked": unlocked,
                                   "following": following, "saved": saved}).data


class PostWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = Post
        fields = ["kind", "title", "description", "video_url", "thumbnail_url",
                  "duration_seconds", "is_exclusive", "coin_price"]

    def validate(self, data):
        inst = self.instance
        kind = data.get("kind", inst.kind if inst else "video")
        excl = data.get("is_exclusive", inst.is_exclusive if inst else False)
        price = data.get("coin_price", inst.coin_price if inst else 0)
        dur = data.get("duration_seconds", inst.duration_seconds if inst else None)
        if excl and price < 1:
            raise serializers.ValidationError({"coin_price": "Exclusive content needs coin_price >= 1"})
        if kind == "short" and dur and dur > 180:
            raise serializers.ValidationError({"duration_seconds": "Shorts can be max 180 seconds"})
        return data


class CommentSerializer(serializers.ModelSerializer):
    author = serializers.SerializerMethodField()

    class Meta:
        model = Comment
        fields = ["id", "text", "parent", "created_at", "author"]

    def get_author(self, obj):
        return mini(obj.user)


# ---------------------------------------------------------------- notifications
class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = ["id", "type", "text", "data", "is_read", "created_at"]


# ---------------------------------------------------------------- money
class CoinPackSerializer(serializers.ModelSerializer):
    class Meta:
        model = CoinPack
        fields = "__all__"


class CoinTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = CoinTransaction
        fields = ["id", "kind", "amount", "balance_after", "note", "created_at"]


class CoinWithdrawalSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username", read_only=True)

    class Meta:
        model = CoinWithdrawal
        fields = "__all__"
        read_only_fields = ["user", "status", "inr_amount", "requested_at", "processed_at", "admin_note"]


class FeedAdSerializer(serializers.ModelSerializer):
    class Meta:
        model = FeedAd
        fields = "__all__"


class PublicAdSerializer(serializers.ModelSerializer):
    class Meta:
        model = FeedAd
        fields = ["id", "title", "advertiser", "media_url", "is_video", "cta_text", "link_url"]


# ---------------------------------------------------------------- moderation (admin side)
class ReportSerializer(serializers.ModelSerializer):
    reporter_name = serializers.CharField(source="reporter.username", read_only=True)
    post_code = serializers.CharField(source="post.short_code", read_only=True, default=None)
    target_username = serializers.CharField(source="target_user.username", read_only=True, default=None)

    class Meta:
        model = Report
        fields = "__all__"


class CopyrightClaimSerializer(serializers.ModelSerializer):
    claimant_name = serializers.CharField(source="claimant.username", read_only=True)
    post_code = serializers.CharField(source="post.short_code", read_only=True)
    post_title = serializers.CharField(source="post.title", read_only=True)

    class Meta:
        model = CopyrightClaim
        fields = "__all__"
        read_only_fields = ["claimant", "status", "post"]


class MonetizationAppSerializer(serializers.ModelSerializer):
    channel_handle = serializers.CharField(source="channel.handle", read_only=True)
    username = serializers.CharField(source="channel.user.username", read_only=True)

    class Meta:
        model = MonetizationApplication
        fields = "__all__"


class SocialSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = SocialSettings
        fields = "__all__"


class PaymentOrderSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username", read_only=True)

    class Meta:
        model = PaymentOrder
        fields = "__all__"


class WithdrawalSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username", read_only=True)

    class Meta:
        model = Withdrawal
        fields = "__all__"


class AnnouncementSerializer(serializers.ModelSerializer):
    class Meta:
        model = Announcement
        fields = "__all__"