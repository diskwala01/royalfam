# Django admin = RoyalFam web admin panel  ->  https://<server>/admin/
from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin
from django.utils import timezone

from . import models as m
from . import services as svc

admin.site.site_header = "RoyalFam Admin"
admin.site.site_title = "RoyalFam"


@admin.register(m.User)
class RoyalUserAdmin(UserAdmin):
    list_display = ("username", "email", "country", "coins", "pending_earnings", "is_banned", "date_joined")
    list_filter = ("is_banned", "email_verified", "social_profile__country")
    readonly_fields = ("total_earnings", "pending_earnings", "paid_earnings")
    fieldsets = UserAdmin.fieldsets + (
        ("RoyalFam", {"fields": ("email_verified", "is_banned", "total_earnings", "pending_earnings", "paid_earnings")}),)
    actions = ["ban", "unban", "give_blue_tick"]

    @admin.display(description="Country")
    def country(self, u):
        return getattr(getattr(u, "social_profile", None), "country", "")

    @admin.display(description="Coins")
    def coins(self, u):
        return getattr(getattr(u, "social_profile", None), "coin_balance", 0)

    @admin.action(description="Ban selected users")
    def ban(self, request, qs):
        for u in qs.filter(is_superuser=False):
            svc.set_banned(u, True)

    @admin.action(description="Unban selected users")
    def unban(self, request, qs):
        for u in qs:
            svc.set_banned(u, False)

    @admin.action(description="Give lifetime blue tick")
    def give_blue_tick(self, request, qs):
        for u in qs:
            m.Profile.objects.filter(pk=svc.get_profile(u).pk).update(blue_tick_lifetime=True)


@admin.register(m.Post)
class PostAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "kind", "status", "views", "likes_count", "earnings", "created_at")
    list_filter = ("status", "kind", "is_exclusive")
    search_fields = ("title", "short_code", "user__username")
    actions = ["remove", "restore"]

    @admin.action(description="Remove selected posts")
    def remove(self, request, qs):
        qs.update(status="removed")

    @admin.action(description="Restore selected posts")
    def restore(self, request, qs):
        qs.update(status="active")


@admin.register(m.MonetizationApplication)
class MonetizationAdmin(admin.ModelAdmin):
    list_display = ("channel", "kind", "status", "created_at")
    list_filter = ("status", "kind")
    actions = ["approve", "reject", "suspend"]

    def _set(self, qs, status):
        for app in qs.select_related("channel__user"):
            app.status, app.reviewed_at = status, timezone.now()
            app.save()
            svc.notify(app.channel.user, "monetization", f"Your {app.get_kind_display()} monetization was {status}.")

    @admin.action(description="Approve")
    def approve(self, request, qs):
        self._set(qs, "approved")

    @admin.action(description="Reject")
    def reject(self, request, qs):
        self._set(qs, "rejected")

    @admin.action(description="Suspend")
    def suspend(self, request, qs):
        self._set(qs, "suspended")


@admin.register(m.CopyrightClaim)
class CopyrightAdmin(admin.ModelAdmin):
    list_display = ("post", "owner_name", "claimant", "status", "created_at")
    list_filter = ("status",)
    readonly_fields = ("status",)
    actions = ["uphold", "reject"]

    @admin.action(description="Uphold: block video + strike")
    def uphold(self, request, qs):
        limit = m.SocialSettings.get_settings().copyright_strikes_limit
        for claim in qs.filter(status="pending").select_related("post__channel", "post__user"):
            claim.status = "upheld"
            claim.save(update_fields=["status"])
            post = claim.post
            post.status = "copyright_blocked"
            post.save(update_fields=["status"])
            ch = post.channel
            if ch:
                ch.refresh_from_db()
                ch.copyright_strikes += 1
                ch.save(update_fields=["copyright_strikes"])
                if ch.copyright_strikes >= limit:
                    ch.monetization.filter(status="approved").update(status="suspended")
            svc.notify(post.user, "copyright", f"'{post.title[:40]}' was blocked due to a copyright claim.")

    @admin.action(description="Reject claim")
    def reject(self, request, qs):
        qs.filter(status="pending").update(status="rejected")


class _WithdrawalBase(admin.ModelAdmin):
    """Status can only change through actions so balances stay correct."""
    list_filter = ("status", "payment_method")
    actions = ["approve", "reject"]
    process = None

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields if f.name != "admin_note"]

    def _run(self, request, qs, approve):
        for w in qs:
            try:
                self.process(w.pk, approve, w.admin_note)
            except svc.BadRequest as e:
                self.message_user(request, f"#{w.pk}: {e}", messages.WARNING)

    @admin.action(description="Mark as PAID (pehle payment bhej do)")
    def approve(self, request, qs):
        self._run(request, qs, True)

    @admin.action(description="Reject and refund")
    def reject(self, request, qs):
        self._run(request, qs, False)


@admin.register(m.Withdrawal)
class WithdrawalAdmin(_WithdrawalBase):
    list_display = ("user", "amount", "payment_method", "payment_details", "status", "requested_at")
    process = staticmethod(svc.process_withdrawal)


@admin.register(m.CoinWithdrawal)
class CoinWithdrawalAdmin(_WithdrawalBase):
    list_display = ("user", "coins", "inr_amount", "payment_method", "payment_details", "status", "requested_at")
    process = staticmethod(svc.process_coin_withdrawal)


@admin.register(m.Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = ("target_type", "post", "target_user", "reason", "reporter", "status", "created_at")
    list_filter = ("status", "reason", "target_type")
    actions = ["remove_content", "dismiss"]

    @admin.action(description="Remove reported post / story")
    def remove_content(self, request, qs):
        for r in qs.select_related("post", "story"):
            if r.post:
                r.post.status = "removed"
                r.post.save(update_fields=["status"])
            if r.story:
                r.story.is_removed = True
                r.story.save(update_fields=["is_removed"])
        qs.update(status="resolved")

    @admin.action(description="Dismiss")
    def dismiss(self, request, qs):
        qs.update(status="dismissed")


@admin.register(m.PaymentOrder)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("user", "purpose", "amount_inr", "status", "created_at")
    list_filter = ("status", "purpose")

    def has_add_permission(self, request):
        return False


@admin.register(m.CoinTransaction)
class CoinTxnAdmin(admin.ModelAdmin):
    list_display = ("user", "kind", "amount", "balance_after", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(m.Story)
class StoryAdmin(admin.ModelAdmin):
    list_display = ("user", "is_video", "is_removed", "created_at", "expires_at")
    list_filter = ("is_removed", "is_video")


for model in (m.Hashtag, m.Block, m.SocialSettings, m.Profile, m.Channel, m.CoinPack, m.Subscription, m.FeedAd,
              m.Notification, m.Announcement, m.Comment):
    admin.site.register(model)