# social/urls.py  ->  /api/social/...
from django.http import HttpResponse
from django.urls import path, re_path
from . import views as v
from . import views_admin as a
from . import views_extra as x
from . import views_auth as acc



def health(request):
    """Keep-alive ping: no database, no auth, no DRF."""
    return HttpResponse("ok", content_type="text/plain")


urlpatterns = [
    re_path(r"^health/?$", health),   # /api/social/health  (slash ho ya na ho)
    # ---- profile / follow / search
    path("me/", v.me),
    path("u/<str:username>/", v.public_profile),
    path("u/<str:username>/posts/", v.user_posts),
    path("u/<str:username>/follow/", v.follow_user),
    path("u/<str:username>/followers/", v.followers_list),
    path("u/<str:username>/following/", v.following_list),
    path("u/<str:username>/report/", v.report_user),
    path("search/", v.search),

    # ---- account
    path("me/otp/", acc.send_my_otp),
    path("me/username/", acc.change_username),
    path("me/delete/", acc.delete_my_account),

    # ---- stories / block / saved / hashtags / analytics
    path("stories/", x.stories),
    path("stories/<int:pk>/", x.story_delete),
    path("stories/<int:pk>/view/", x.story_view),
    path("stories/<int:pk>/viewers/", x.story_viewers),
    path("stories/<int:pk>/report/", x.story_report),
    path("u/<str:username>/stories/", x.user_stories),
    path("u/<str:username>/block/", x.block_user),
    path("me/blocked/", x.blocked_list),
    path("me/saved/", x.saved_posts),
    path("posts/<str:short_code>/save/", x.save_post),
    path("hashtags/trending/", x.trending_hashtags),
    path("hashtags/<str:tag>/", x.hashtag_posts),
    path("users/suggest/", x.suggest_users),
    path("analytics/me/", x.my_analytics),
    path("config/", v.app_config),
    path("announcement/", v.active_announcement),

    # ---- channel + monetization
    path("channel/", v.my_channel),
    path("channels/<str:handle>/", v.public_channel),
    path("monetization/status/", v.monetization_status),
    path("monetization/apply/", v.monetization_apply),

    # ---- posts / feeds
    path("posts/", v.create_post),
    path("posts/mine/", v.my_posts),
    path("posts/<str:short_code>/", v.post_detail),
    path("posts/<str:short_code>/watch/", v.watch),
    path("posts/<str:short_code>/like/", v.like_post),
    path("posts/<str:short_code>/comments/", v.comments),
    path("posts/<str:short_code>/unlock/", v.unlock_post),
    path("posts/<str:short_code>/tip/", v.tip_post),
    path("posts/<str:short_code>/report/", v.report_post),
    path("posts/<str:short_code>/copyright/", v.copyright_claim),
    path("comments/<int:pk>/", v.delete_comment),
    path("feed/reels/", v.feed_reels),
    path("feed/videos/", v.feed_videos),
    path("feed/following/", v.feed_following),

    # ---- wallet / subscriptions / payments
    path("wallet/", v.wallet),
    path("plans/", v.plans),
    path("payments/create-order/", v.create_order),
    path("payments/verify/", v.verify_payment),
    path("payments/webhook/", v.razorpay_webhook),
    path("wallet/coins/withdraw/", v.coin_withdraw),
    path("wallet/coins/withdrawals/", v.coin_withdrawals),

    # ---- notifications / ads tracking
    path("notifications/", v.notifications),
    path("notifications/read/", v.notifications_read),
    path("ads/<int:pk>/impression/", v.ad_impression),
    path("ads/<int:pk>/click/", v.ad_click),

    # ================= ADMIN (superuser) =================
    path("admin/analytics/", a.analytics),
    path("admin/settings/", a.settings_view),
    path("admin/users/", a.users),
    path("admin/users/<int:pk>/blue-tick/", a.user_blue_tick),
    path("admin/users/<int:pk>/ads-free/", a.user_ads_free),
    path("admin/users/<int:pk>/coins/", a.user_coins),
    path("admin/posts/", a.posts),
    path("admin/posts/<int:pk>/", a.post_manage),
    path("admin/reports/", a.reports),
    path("admin/reports/<int:pk>/resolve/", a.report_resolve),
    path("admin/copyright/", a.copyright_claims),
    path("admin/copyright/<int:pk>/resolve/", a.copyright_resolve),
    path("admin/monetization/", a.monetization_list),
    path("admin/monetization/force/", a.monetization_force),
    path("admin/monetization/<int:pk>/review/", a.monetization_review),
    path("admin/coin-packs/", a.coin_packs),
    path("admin/coin-packs/<int:pk>/", a.coin_pack_detail),
    path("admin/ads/", a.ads),
    path("admin/ads/<int:pk>/", a.ad_detail),
    path("admin/payments/", a.payments),
    path("admin/coin-withdrawals/", a.coin_withdrawals),
    path("admin/coin-withdrawals/<int:pk>/<str:action>/", a.coin_withdrawal_action),
    path("admin/notify/", a.send_notification),
    path("admin/users/<int:pk>/ban/", a.user_ban),
    path("admin/withdrawals/", a.withdrawals),
    path("admin/withdrawals/<int:pk>/<str:action>/", a.withdrawal_action),
    path("admin/announcements/", a.announcements),
    path("admin/announcements/<int:pk>/", a.announcement_detail),
]