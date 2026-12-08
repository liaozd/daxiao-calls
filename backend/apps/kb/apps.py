from django.apps import AppConfig


class KbConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.kb"
    label = "kb"
    verbose_name = "语料知识库"
