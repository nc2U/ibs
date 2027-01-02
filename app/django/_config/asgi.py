"""
ASGI config for _config project.

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/6.1/howto/deployment/asgi/
"""

import os
from django.core.asgi import get_asgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', '_config.settings')
django_asgi_app = get_asgi_application()

from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import AllowedHostsOriginValidator
from chat.middleware import JWTAuthMiddleware
import chat.routing


class OptionalOriginValidator:
    """브라우저(Origin 헤더 존재)만 ALLOWED_HOSTS 기준으로 검증하고, 네이티브 앱(Origin 없음)은 허용합니다."""

    def __init__(self, inner):
        self.inner = inner
        self.strict = AllowedHostsOriginValidator(inner)

    async def __call__(self, scope, receive, send):
        has_origin = any(k.lower() == b'origin' for k, _ in scope.get('headers', ()))
        app = self.strict if has_origin else self.inner
        return await app(scope, receive, send)


application = ProtocolTypeRouter({
    'http': django_asgi_app,
    'websocket': OptionalOriginValidator(
        JWTAuthMiddleware(
            URLRouter(
                chat.routing.websocket_urlpatterns
            )
        )
    ),
})
