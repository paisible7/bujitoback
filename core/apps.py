from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'core'
    verbose_name = 'Core'

    def ready(self):
        # Lecture des photos HEIC (iPhone) par Pillow / ImageField.
        from .images import register_heif_opener

        register_heif_opener()
