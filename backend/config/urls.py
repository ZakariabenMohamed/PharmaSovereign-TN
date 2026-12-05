from django.contrib import admin
from django.urls import include, path
from django.views.decorators.csrf import csrf_exempt
from rest_framework_simplejwt.views import TokenRefreshView

from tunisovereign_core.api_rest import (
    RegisterView, SovereignTokenObtainPairView, router, darja_intent_webhook,
)
from tunisovereign_core.realtime import stream_events
from tunisovereign_core.schema_graphql import SovereignGraphQLView, schema

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/auth/register/", RegisterView.as_view(), name="auth-register"),
    path("api/auth/login/", SovereignTokenObtainPairView.as_view(), name="auth-login"),
    path("api/auth/refresh/", TokenRefreshView.as_view(), name="auth-refresh"),
    path("api/v1/darja-intent/", darja_intent_webhook, name="darja-intent"),
    path("api/v1/stream/events/", stream_events, name="stream-events"),
    path("api/v1/", include(router.urls)),
    path("graphql/", csrf_exempt(SovereignGraphQLView.as_view(schema=schema)), name="graphql"),
]
