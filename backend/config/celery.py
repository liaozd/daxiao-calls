from celery import Celery

from config.bootstrap import setup

setup()

app = Celery("daxiao_calls")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
