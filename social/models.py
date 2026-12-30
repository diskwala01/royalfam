# social/models.py
from decimal import Decimal

import secrets
import string
from datetime import timedelta

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone


def generate_short_code():
    return "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))


# ======================================================================
# USER
# ======================================================================
class User(AbstractUser):
    email = models.EmailField(unique=True)
    email_verified = models.BooleanField(default=False)
    is_banned = models.BooleanField(default=False)

    otp_hash = models.CharField(max_length=128, blank=True)
    otp_expiry = models.DateTimeField(null=True, blank=True)
    otp_sent_at = models.DateTimeField(null=True, blank=True)
    otp_attempts = models.PositiveSmallIntegerField(default=0)

    total_earnings = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    pending_earnings = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"),
                                           help_text="Withdraw ke liye available balance")
    paid_earnings = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))

    def __str__(self):
        return self.username


# ======================================================================
# ADMIN-CONTROLLED SETTINGS (singleton) - prices, criteria, ads, limits
# ======================================================================
class SocialSettings(models.Model):
    # --- Subscription prices (INR) ---
    blue_tick_price = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("299.00"))
    blue_tick_first_month_price = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("49.00"))
    ads_free_price = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("399.00"))
    subscription_days = models.PositiveIntegerField(default=30)

    # --- Coins ---
    coin_payout_rate_inr = models.DecimalField(
        max_digits=8, decimal_places=4, default=Decimal("0.1000"),
        help_text="1 coin = kitne INR (withdrawal ke time)")
    min_coin_withdrawal = models.PositiveIntegerField(default=500, help_text="Minimum coins withdraw karne ke liye")
    platform_commission_percent = models.PositiveSmallIntegerField(
        default=20, help_text="Tips / exclusive unlock par platform ka cut (%)")

    # --- Monetization criteria ---
    long_min_followers = models.PositiveIntegerField(default=500)
    long_min_watch_hours = models.PositiveIntegerField(default=100)
    short_min_followers = models.PositiveIntegerField(default=500)
    short_min_views = models.PositiveBigIntegerField(default=100000)
    long_earning_per_1000_views = models.DecimalField(max_digits=8, decimal_places=4, default=Decimal("1.0000"))
    short_earning_per_1000_views = models.DecimalField(max_digits=8, decimal_places=4, default=Decimal("0.5000"))

    # --- Fake view protection ---
    long_view_min_seconds = models.PositiveIntegerField(default=30)
    short_view_min_seconds = models.PositiveIntegerField(default=3)
    max_counted_views_per_ip_per_hour = models.PositiveIntegerField(default=30)

    # --- Ads ---
    ads_enabled = models.BooleanField(default=True)
    reel_ad_every_n = models.PositiveSmallIntegerField(default=5, help_text="Har N reels ke baad 1 ad")

    # --- Earnings withdrawal ---
    min_earning_withdrawal = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("100.00"))

    # --- AdMob (app inhe server se leti hai) ---
    admob_banner_id = models.CharField(max_length=100, blank=True, default="ca-app-pub-3940256099942544/6300978111")
    admob_interstitial_id = models.CharField(max_length=100, blank=True, default="ca-app-pub-3940256099942544/1033173712")
    feed_ad_every_n = models.PositiveSmallIntegerField(default=4, help_text="Home feed: har N post ke baad AdMob banner")

    app_download_url = models.URLField(blank=True, help_text="Play Store / APK link jo invite share mein khulega")

    # --- Moderation ---
    report_auto_hide_threshold = models.PositiveIntegerField(default=10)
    copyright_strikes_limit = models.PositiveSmallIntegerField(default=3)

    class Meta:
        verbose_name = "Social Setting"
        verbose_name_plural = "Social Settings"

    def __str__(self):
        return "Social Settings"

    @classmethod
    def get_settings(cls):
        return cls.objects.first() or cls.objects.create()


# ======================================================================
# PROFILE / CHANNEL
# ======================================================================
class Profile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="social_profile")
    display_name = models.CharField(max_length=80, blank=True)
    avatar_url = models.URLField(max_length=500, blank=True, default="")
    bio = models.TextField(blank=True, max_length=500)
    mobile = models.CharField(max_length=20, blank=True)
    country = models.CharField(max_length=2, blank=True, db_index=True)

    blue_tick_until = models.DateTimeField(null=True, blank=True)
    ads_free_until = models.DateTimeField(null=True, blank=True)
    blue_tick_lifetime = models.BooleanField(default=False, help_text="Admin ne permanent blue tick diya")

    coin_balance = models.BigIntegerField(default=0)
    earning_remainder = models.DecimalField(
        max_digits=10, decimal_places=6, default=Decimal("0"),
        help_text="Sub-paisa view earnings jo abhi user.pending_earnings (2 decimals) mein add nahi hui")
    followers_count = models.PositiveIntegerField(default=0)
    following_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Profile<{self.user_id}>"

    @property
    def has_blue_tick(self):
        return self.blue_tick_lifetime or bool(self.blue_tick_until and self.blue_tick_until > timezone.now())

    @property
    def is_ads_free(self):
        return bool(self.ads_free_until and self.ads_free_until > timezone.now())


class Channel(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="channel")
    handle = models.SlugField(max_length=30, unique=True)
    name = models.CharField(max_length=80)
    description = models.TextField(blank=True)
    avatar_url = models.URLField(max_length=500, blank=True, default="")
    banner_url = models.URLField(max_length=500, blank=True, default="")
    is_active = models.BooleanField(default=True)

    total_views = models.PositiveBigIntegerField(default=0)
    long_views = models.PositiveBigIntegerField(default=0)
    short_views = models.PositiveBigIntegerField(default=0)
    watch_seconds = models.PositiveBigIntegerField(default=0)
    copyright_strikes = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"@{self.handle}"

    @property
    def watch_hours(self):
        return round(self.watch_seconds / 3600, 2)


class MonetizationApplication(models.Model):
    KIND = (("long", "Long video"), ("short", "Short / Reel"))
    STATUS = (("pending", "Pending"), ("approved", "Approved"),
              ("rejected", "Rejected"), ("suspended", "Suspended"))

    channel = models.ForeignKey(Channel, on_delete=models.CASCADE, related_name="monetization")
    kind = models.CharField(max_length=5, choices=KIND)
    status = models.CharField(max_length=10, choices=STATUS, default="pending")
    snapshot = models.JSONField(default=dict, blank=True)
    admin_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ("channel", "kind")


# ======================================================================
# POSTS (long video / short reel)
# ======================================================================
class Post(models.Model):
    KIND = (("video", "Long video"), ("short", "Short / Reel"), ("photo", "Photo"))
    STATUS = (("active", "Active"), ("under_review", "Under review"),
              ("removed", "Removed by admin"), ("copyright_blocked", "Copyright blocked"))

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="posts")
    channel = models.ForeignKey(Channel, on_delete=models.SET_NULL, null=True, blank=True, related_name="posts")
    kind = models.CharField(max_length=6, choices=KIND, default="video", db_index=True)
    short_code = models.CharField(max_length=12, unique=True, default=generate_short_code)
    title = models.CharField(max_length=220)
    description = models.TextField(blank=True)
    video_url = models.URLField(max_length=500)
    thumbnail_url = models.URLField(max_length=500, blank=True, default="")
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)

    hashtags = models.ManyToManyField("Hashtag", blank=True, related_name="posts")
    is_exclusive = models.BooleanField(default=False)
    coin_price = models.PositiveIntegerField(default=0)

    status = models.CharField(max_length=20, choices=STATUS, default="active", db_index=True)
    views = models.PositiveBigIntegerField(default=0)
    likes_count = models.PositiveIntegerField(default=0)
    comments_count = models.PositiveIntegerField(default=0)
    watch_seconds = models.PositiveBigIntegerField(default=0)
    earnings = models.DecimalField(max_digits=12, decimal_places=4, default=Decimal("0"))

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["kind", "status", "-created_at"]),
            models.Index(fields=["user", "-created_at"]),
        ]

    def __str__(self):
        return f"{self.title} ({self.kind})"


class PostView(models.Model):
    """One row per viewer per post per day - used for fake-view protection."""
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name="view_logs")
    viewer_key = models.CharField(max_length=64)          # "u<id>" or "ip<addr>"
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    country = models.CharField(max_length=2, blank=True, db_index=True)
    view_date = models.DateField()
    watch_seconds = models.PositiveIntegerField(default=0)
    last_beat_at = models.DateTimeField(null=True, blank=True)
    counted = models.BooleanField(default=False)
    counted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ("post", "viewer_key", "view_date")
        indexes = [models.Index(fields=["ip_address", "counted_at"])]


class Like(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="likes")
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name="likes")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "post")


class Comment(models.Model):
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name="comments")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="comments")
    parent = models.ForeignKey("self", on_delete=models.CASCADE, null=True, blank=True, related_name="replies")
    text = models.TextField(max_length=1000)
    is_deleted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class Follow(models.Model):
    follower = models.ForeignKey(User, on_delete=models.CASCADE, related_name="following_set")
    following = models.ForeignKey(User, on_delete=models.CASCADE, related_name="follower_set")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("follower", "following")


class ExclusiveUnlock(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="unlocks")
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name="unlocks")
    coins_paid = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "post")


# ======================================================================
# MODERATION
# ======================================================================
class Report(models.Model):
    TARGET = (("post", "Post"), ("comment", "Comment"), ("user", "User"), ("story", "Story"))
    REASON = (("spam", "Spam"), ("nudity", "Nudity / sexual"), ("violence", "Violence"),
              ("hate", "Hate / harassment"), ("fake", "Fake / misleading"),
              ("copyright", "Copyright"), ("other", "Other"))
    STATUS = (("open", "Open"), ("resolved", "Resolved"), ("dismissed", "Dismissed"))

    reporter = models.ForeignKey(User, on_delete=models.CASCADE, related_name="reports_made")
    target_type = models.CharField(max_length=10, choices=TARGET)
    post = models.ForeignKey(Post, on_delete=models.CASCADE, null=True, blank=True, related_name="reports")
    comment = models.ForeignKey(Comment, on_delete=models.CASCADE, null=True, blank=True)
    target_user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True, related_name="reports_received")
    story = models.ForeignKey("Story", on_delete=models.CASCADE, null=True, blank=True, related_name="reports")
    reason = models.CharField(max_length=20, choices=REASON, default="other")
    details = models.TextField(blank=True, max_length=1000)
    status = models.CharField(max_length=10, choices=STATUS, default="open", db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class CopyrightClaim(models.Model):
    STATUS = (("pending", "Pending"), ("upheld", "Upheld (video blocked)"), ("rejected", "Rejected"))

    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name="copyright_claims")
    claimant = models.ForeignKey(User, on_delete=models.CASCADE, related_name="copyright_claims")
    owner_name = models.CharField(max_length=150)
    proof_url = models.URLField(max_length=500, blank=True)
    details = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="pending", db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


# ======================================================================
# NOTIFICATIONS
# ======================================================================
class Notification(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="social_notifications")
    type = models.CharField(max_length=20, default="system")
    text = models.CharField(max_length=300)
    data = models.JSONField(default=dict, blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


# ======================================================================
# COINS / PAYMENTS / SUBSCRIPTIONS / WITHDRAWALS
# ======================================================================
class CoinPack(models.Model):
    name = models.CharField(max_length=60)
    coins = models.PositiveIntegerField()
    bonus_coins = models.PositiveIntegerField(default=0)
    price_inr = models.DecimalField(max_digits=8, decimal_places=2)
    is_active = models.BooleanField(default=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "price_inr"]

    def __str__(self):
        return f"{self.name} - {self.coins}+{self.bonus_coins} coins @ ₹{self.price_inr}"


class CoinTransaction(models.Model):
    KIND = (("purchase", "Purchase"), ("tip_sent", "Tip sent"), ("tip_received", "Tip received"),
            ("unlock_spent", "Unlock spent"), ("unlock_earned", "Unlock earned"),
            ("withdrawal_hold", "Withdrawal hold"), ("withdrawal_refund", "Withdrawal refund"),
            ("admin_adjust", "Admin adjust"))

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="coin_txns")
    kind = models.CharField(max_length=20, choices=KIND)
    amount = models.BigIntegerField(help_text="+ credit / - debit")
    balance_after = models.BigIntegerField()
    note = models.CharField(max_length=200, blank=True)
    ref = models.CharField(max_length=80, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class PaymentOrder(models.Model):
    PURPOSE = (("blue_tick", "Blue tick"), ("ads_free", "Ads free"), ("coins", "Coin pack"))
    STATUS = (("created", "Created"), ("paid", "Paid"), ("failed", "Failed"))

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="payment_orders")
    purpose = models.CharField(max_length=12, choices=PURPOSE)
    coin_pack = models.ForeignKey(CoinPack, on_delete=models.SET_NULL, null=True, blank=True)
    coins = models.PositiveIntegerField(default=0, help_text="Coins credited on success (pack snapshot)")
    amount_inr = models.DecimalField(max_digits=8, decimal_places=2)
    is_first_month_offer = models.BooleanField(default=False)
    razorpay_order_id = models.CharField(max_length=80, unique=True)
    razorpay_payment_id = models.CharField(max_length=80, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="created", db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class Subscription(models.Model):
    PLAN = (("blue_tick", "Blue tick"), ("ads_free", "Ads free"))

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="subscriptions")
    plan = models.CharField(max_length=10, choices=PLAN)
    amount_paid = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0"))
    starts_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    order = models.ForeignKey(PaymentOrder, on_delete=models.SET_NULL, null=True, blank=True)
    source = models.CharField(max_length=10, default="payment")  # payment / admin
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class CoinWithdrawal(models.Model):
    STATUS = (("pending", "Pending"), ("paid", "Paid"), ("rejected", "Rejected"))

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="coin_withdrawals")
    coins = models.PositiveIntegerField()
    inr_amount = models.DecimalField(max_digits=10, decimal_places=2)
    payment_method = models.CharField(max_length=20, default="upi")
    payment_details = models.JSONField(default=dict)
    status = models.CharField(max_length=10, choices=STATUS, default="pending", db_index=True)
    admin_note = models.CharField(max_length=200, blank=True)
    requested_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-requested_at"]


# ======================================================================
# ADS (Instagram-style in-feed ads on reels)
# ======================================================================
class FeedAd(models.Model):
    PLACEMENT = (("reel", "Reel feed"), ("feed", "Video feed"))

    title = models.CharField(max_length=120)
    advertiser = models.CharField(max_length=120, blank=True)
    placement = models.CharField(max_length=6, choices=PLACEMENT, default="reel")
    media_url = models.URLField(max_length=500, help_text="Image or video URL")
    is_video = models.BooleanField(default=False)
    cta_text = models.CharField(max_length=30, default="Learn more")
    link_url = models.URLField(max_length=500)
    is_active = models.BooleanField(default=True)
    impressions = models.PositiveBigIntegerField(default=0)
    clicks = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.title


# ======================================================================
# EARNINGS WITHDRAWAL + ANNOUNCEMENT POPUP
# ======================================================================
class Withdrawal(models.Model):
    STATUS = (("pending", "Pending"), ("paid", "Paid"), ("rejected", "Rejected"))

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="withdrawals")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    payment_method = models.CharField(max_length=20, default="upi")
    payment_details = models.JSONField(default=dict)
    status = models.CharField(max_length=10, choices=STATUS, default="pending", db_index=True)
    admin_note = models.CharField(max_length=200, blank=True)
    requested_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-requested_at"]

    def __str__(self):
        return f"{self.user} - {self.amount} - {self.status}"


class Announcement(models.Model):
    """App khulte hi dikhne wala popup. duration_days = 0 -> hamesha."""
    message = models.TextField()
    link_url = models.URLField(blank=True)
    link_text = models.CharField(max_length=50, blank=True, default="Open")
    duration_days = models.PositiveSmallIntegerField(default=7)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        base = self.created_at or timezone.now()
        self.expires_at = base + timedelta(days=self.duration_days) if self.duration_days else None
        super().save(*args, **kwargs)

    def __str__(self):
        return self.message[:50]


# ======================================================================
# HASHTAGS / SAVED / BLOCK / STORIES
# ======================================================================
class Hashtag(models.Model):
    name = models.CharField(max_length=50, unique=True)

    def __str__(self):
        return f"#{self.name}"


class SavedPost(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="saved")
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name="saves")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "post")


class Block(models.Model):
    blocker = models.ForeignKey(User, on_delete=models.CASCADE, related_name="blocks_made")
    blocked = models.ForeignKey(User, on_delete=models.CASCADE, related_name="blocks_received")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("blocker", "blocked")


class Story(models.Model):
    """Disappears after 24 hours."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="stories")
    media_url = models.URLField(max_length=500)
    is_video = models.BooleanField(default=False)
    caption = models.CharField(max_length=300, blank=True)
    is_removed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ["created_at"]
        verbose_name_plural = "Stories"

    def save(self, *args, **kwargs):
        if not self.expires_at:
            self.expires_at = timezone.now() + timedelta(hours=24)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Story {self.pk} by {self.user}"


class StoryView(models.Model):
    story = models.ForeignKey(Story, on_delete=models.CASCADE, related_name="views")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="story_views")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("story", "user")