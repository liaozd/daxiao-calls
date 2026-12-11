"""读者侧路由（挂载点见 config/urls.py）。

`ws/runs/<id>/` 由 `apps.agent.routing` 在 ASGI 层处理，不在这张表里。
"""

from django.urls import path

from . import views

app_name = "site"

urlpatterns = [
    path("", views.home, name="home"),
    path("runs/<int:run_id>/", views.run_detail, name="run-detail"),
    path("runs/<int:run_id>/sources/<int:seq>/", views.citation_source, name="citation-source"),
]
