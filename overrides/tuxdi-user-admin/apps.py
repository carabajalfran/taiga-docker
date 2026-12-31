from django.apps import AppConfig


class UserDeletionConfig(AppConfig):
    name = "tuxdi_user_admin"
    verbose_name = "Tuxdi user administration"

    def ready(self):
        from django.contrib import admin
        from django.contrib.auth import get_user_model
        from .admin import TracedUserAdmin

        model = get_user_model()
        admin.site.unregister(model)
        admin.site.register(model, TracedUserAdmin)
