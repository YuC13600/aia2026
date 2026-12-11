"""專案 URL 設定。"""

from django.contrib import admin
from django.urls import include, path

from accounts.views import legal, robots_txt

urlpatterns = [
    path("robots.txt", robots_txt),
    path("legal/", legal, name="legal"),
    path("admin/", admin.site.urls),
    path("accounts/", include("accounts.urls")),
    path("", include("core.urls")),
]
