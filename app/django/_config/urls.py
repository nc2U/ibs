"""_config URL Configuration

The `urlpatterns` list routes URLs to views. For more information, please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import logout
from django.db import connections, OperationalError
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import path, include
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from django.views.generic import TemplateView
from rest_framework.throttling import SimpleRateThrottle
from rest_framework_simplejwt.views import (
    TokenObtainPairView,
    TokenVerifyView,
    TokenRefreshView,
)

from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from apiV1.permissions.auth_perms import IsSuperUserOnly
from ibs.views import CustomHandler404, PrivacyPolicyView, install_check

handler404 = CustomHandler404.as_view()
handler500 = 'ibs.views.handler500'

admin.site.site_header = '관리자 페이지'  # default: "Django Administration"
admin.site.site_title = 'IBS 사이트 관리'  # default: "Django site admin"


def health_live(request):
    """Liveness probe: 프로세스 자체의 생존 여부만 검사 (외부 의존성 없음)."""
    return JsonResponse({"status": "ok"})


def health_ready(request):
    """Readiness probe: 데이터베이스 등 핵심 서비스 의존성 연결 상태 검사."""
    try:
        with connections['default'].cursor() as cursor:
            cursor.execute("SELECT 1")
    except (OperationalError, Exception):
        return JsonResponse({"status": "db_error"}, status=500)
    return JsonResponse({"status": "ok"})


def health_check(request):
    """하위 호환성을 위한 기본 헬스체크 엔드포인트 (Readiness와 동일하게 작동)."""
    return health_ready(request)


class JWTTokenObtainThrottle(SimpleRateThrottle):
    """사내 NAT 단일 IP 환경의 로그인 스로틀 버킷 분리"""
    scope = 'jwt_token_obtain'

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}


class JWTTokenRefreshThrottle(SimpleRateThrottle):
    """모바일/웹 토큰 갱신 전용 스로틀 버킷 분리"""
    scope = 'jwt_token_refresh'

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}


class JWTTokenVerifyThrottle(SimpleRateThrottle):
    """토큰 검증 전용 스로틀 버킷 분리"""
    scope = 'jwt_token_verify'

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}


class ThrottledTokenObtainPairView(TokenObtainPairView):
    throttle_classes = [JWTTokenObtainThrottle]


class ThrottledTokenRefreshView(TokenRefreshView):
    throttle_classes = [JWTTokenRefreshThrottle]


class ThrottledTokenVerifyView(TokenVerifyView):
    throttle_classes = [JWTTokenVerifyThrottle]


@require_POST
def custom_logout(request):
    next_url = (
        request.POST.get('next')
        or request.POST.get('redirect')
        or request.GET.get('next')
        or request.GET.get('redirect')
        or '/accounts/login/'
    )
    allowed_hosts = {h for h in settings.ALLOWED_HOSTS if h != '*'} | {request.get_host()}
    if not url_has_allowed_host_and_scheme(
        url=next_url,
        allowed_hosts=allowed_hosts,
        require_https=request.is_secure(),
    ):
        next_url = '/accounts/login/'  # fallback to a single safe URL
    logout(request)
    return redirect(next_url)


urlpatterns = [
    path("healthz/", health_check),
    path("healthz/live/", health_live),
    path("healthz/ready/", health_ready),
    path('install/', include('accounts.urls')),

    path('book/', include('book.urls')),

    path('admin/', admin.site.urls),
    path('api/v1/', include('apiV1.urls')),
    # OpenAPI 스키마/문서: 슈퍼유저 전용
    path('api/schema/', SpectacularAPIView.as_view(permission_classes=[IsSuperUserOnly]), name='schema'),
    path('api/docs/', SpectacularSwaggerView.as_view(url_name='schema', permission_classes=[IsSuperUserOnly]), name='swagger-ui'),
    path('api/v1/token/', ThrottledTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('api/v1/token/verify/', ThrottledTokenVerifyView.as_view(), name='token_verify'),
    path('api/v1/token/refresh/', ThrottledTokenRefreshView.as_view(), name='token_refresh'),

    path('pdf/', include('_pdf.urls')),
    path('excel/', include('_excel.urls')),

    path('accounts/', include('allauth.urls')),
    path('logout/', custom_logout, name='custom_logout'),
    path('robots.txt', TemplateView.as_view(template_name='robots.txt', content_type='text/plain')),
    path('privacy/', PrivacyPolicyView.as_view(), name='privacy_policy'),

    path('', include('django.contrib.auth.urls')),  # 로그아웃 등 페이지 코드에 필요
    path('', install_check, name='home'),
]

# DEBUG 모드에서 DRF Browsable API 및 MEDIA 파일 제공
if settings.DEBUG:
    urlpatterns += [path('api-auth/', include('rest_framework.urls'))]
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
