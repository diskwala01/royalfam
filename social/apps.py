from django.apps import AppConfig


class SocialConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "social"

    def ready(self):
        from django.db.models.signals import post_save
        from django.conf import settings
        from django.apps import apps

        def create_profile(sender, instance, created, **kwargs):
            if created:
                apps.get_model("social", "Profile").objects.get_or_create(user=instance)

        post_save.connect(create_profile, sender=settings.AUTH_USER_MODEL, weak=False,
                          dispatch_uid="social_create_profile")