from django.apps import AppConfig


class VendorsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'vendors'

    def ready(self):
        from .menu_cache import connect
        connect()                         # keep home-list menus fresh when a dish changes
