"""读者侧路由（unify-django-app task 5.5 / 6.1）。

`/` 是公开的追踪首页；提问入口在 `/ask/`（需登录）。`ws/runs/<id>/` 由
apps.agent.routing 在 ASGI 层处理，不在这张表里。
"""

from django.urls import path

from . import views

app_name = "site"

urlpatterns = [
    path("", views.home, name="home"),
    path("healthz/", views.healthz, name="healthz"),
    path("ask/", views.ask, name="ask"),
    path("report/", views.report_index, name="report-index"),
    path("report/<int:year>/", views.report_year, name="report-year"),
    path("cards/<str:claim_id>/", views.card, name="card"),
    path("demo/", views.demo_page, name="demo-page"),
    path("runs/", views.run_history, name="run-history"),
    path("runs/<int:run_id>/", views.run_detail, name="run-detail"),
    path("runs/<int:run_id>/feedback/", views.run_feedback, name="run-feedback"),
    path("runs/<int:run_id>/trace/", views.run_trace, name="run-trace"),
    path("runs/<int:run_id>/steps/<int:seq>/", views.run_step, name="run-step"),
    path("runs/<int:run_id>/sources/<int:seq>/", views.citation_source, name="citation-source"),
]
