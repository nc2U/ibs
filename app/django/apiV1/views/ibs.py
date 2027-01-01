import copy

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django_filters import DateFilter, BooleanFilter
from django_filters.rest_framework import FilterSet
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from company.models import Staff
from ibs.models import (
    CalendarSchedule, AccountSort, AccountSubD1, AccountSubD2,
    AccountSubD3, ProjectAccountD2, ProjectAccountD3, UserWidgetConfig, WiseSaying,
    CompanyPhilosophy, DEFAULT_COMPANY_PHILOSOPHY,
)
from work.models.project import Member
from ..pagination import (
    PageNumberPaginationOneHundred,
    PageNumberPaginationFiveHundred,
    PageNumberPaginationThreeHundred,
)
from apiV1.permissions.auth_perms import (
    permissions, IsProjectStaffOrReadOnly, IsStaffOrReadOnly, IsCreatorOrReadOnly,
    IsSuperUserOnly, IsWorkManagerReadOnly,
)
from apiV1.permissions.ibs_perms import HqProjectModulePermission
from ..serializers.ibs import (
    CalendarScheduleSerializer, AccountSortSerializer, AccountSubD1Serializer,
    AccountSubD2Serializer, AccountSubD3Serializer, ProjectAccountD2Serializer,
    ProjectAccountD3Serializer, UserWidgetConfigSerializer, WiseSaySerializer,
    CompanyPhilosophySerializer,
)


# Ibs --------------------------------------------------------------------------
class CalendarScheduleFilterSet(FilterSet):
    start_date_from = DateFilter(field_name='start_date', lookup_expr='gte', label='시작일(이후)')
    start_date_to = DateFilter(field_name='start_date', lookup_expr='lte', label='시작일(이전)')
    end_date_from = DateFilter(field_name='end_date', lookup_expr='gte', label='종료일(이후)')
    end_date_to = DateFilter(field_name='end_date', lookup_expr='lte', label='종료일(이전)')
    all_day = BooleanFilter(field_name='all_day', label='종일 여부')

    class Meta:
        model = CalendarSchedule
        fields = ('start_date_from', 'start_date_to', 'end_date_from', 'end_date_to', 'all_day')


class CalendarScheduleViewSet(viewsets.ModelViewSet):
    queryset = CalendarSchedule.objects.select_related('creator__profile').all()
    serializer_class = CalendarScheduleSerializer
    permission_classes = (permissions.IsAuthenticated, IsCreatorOrReadOnly)
    pagination_class = PageNumberPaginationOneHundred
    filterset_class = CalendarScheduleFilterSet
    search_fields = ('title', 'creator__username', 'creator__profile__name', 'start_date', 'start_time', 'end_date', 'end_time')

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if not user or not user.is_authenticated:
            return qs.none()
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs

        company_ids = set(
            Staff.objects.filter(user=user, company__isnull=False)
            .exclude(status='4')
            .values_list('company_id', flat=True)
        )
        company_ids.update(
            Member.objects.filter(user=user, project__company__isnull=False)
            .exclude(project__status='9')
            .values_list('project__company_id', flat=True)
        )

        if not company_ids:
            return qs.filter(creator=user)

        return qs.filter(
            Q(creator=user)
            | Q(creator__is_superuser=True)
            | Q(creator__staff__company_id__in=company_ids, creator__staff__status__in=('1', '2', '3'))
            | Q(creator__member__project__company_id__in=company_ids, creator__member__project__status__in=('1', '2'))
        ).distinct()

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)


class AccountSortViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AccountSort.objects.all()
    serializer_class = AccountSortSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly)


class AccountSubD1ViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AccountSubD1.objects.prefetch_related('sorts').all()
    serializer_class = AccountSubD1Serializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly)
    filterset_fields = ('sorts',)


class AccountSubD2ViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AccountSubD2.objects.select_related('d1').all()
    serializer_class = AccountSubD2Serializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('d1__sorts', 'd1')


class IsHqLedgerUpdateOrReadOnly(permissions.BasePermission):
    """본사 세부계정 수정은 슈퍼유저 또는 본사 회계(hq.ledger.update / hq.ledger.manage) 권한 보유자에게만 허용"""

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        if not request.user or not request.user.is_authenticated:
            return False
        if request.user.is_superuser:
            return True
        hq_perms = HqProjectModulePermission._get_all_hq_user_permissions(request.user, request)
        return 'hq.ledger.manage' in hq_perms or 'hq.ledger.update' in hq_perms


class AccountSubD3ViewSet(viewsets.ModelViewSet):
    queryset = AccountSubD3.objects.select_related('sort', 'd2').all()
    serializer_class = AccountSubD3Serializer
    permission_classes = (permissions.IsAuthenticated, IsHqLedgerUpdateOrReadOnly)
    pagination_class = PageNumberPaginationFiveHundred
    filterset_fields = ('sort', 'd2__d1', 'd2', 'is_hide', 'is_special')
    http_method_names = ['get', 'patch', 'head', 'options']


class ProjectAccountD2ViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ProjectAccountD2.objects.select_related('d1').all()
    pagination_class = PageNumberPaginationOneHundred
    serializer_class = ProjectAccountD2Serializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly)
    filterset_fields = ('d1__sorts', 'd1')


class ProjectAccountD3ViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ProjectAccountD3.objects.select_related('sort', 'd2').all()
    pagination_class = PageNumberPaginationThreeHundred
    serializer_class = ProjectAccountD3Serializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly)
    filterset_fields = ('sort', 'd2__d1', 'd2')


class UserWidgetConfigViewSet(viewsets.ModelViewSet):
    queryset = UserWidgetConfig.objects.all()
    serializer_class = UserWidgetConfigSerializer
    permission_classes = (permissions.IsAuthenticated,)

    def get_queryset(self):
        return UserWidgetConfig.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        # [M-1] 동시성 요청 시 OneToOne 충돌을 방어하기 위해 select_for_update() + 세이브포인트 적용
        instance = UserWidgetConfig.objects.select_for_update().filter(user=request.user).first()
        if instance:
            serializer = self.get_serializer(instance, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return Response(serializer.data, status=status.HTTP_200_OK)
        try:
            with transaction.atomic():
                return super().create(request, *args, **kwargs)
        except IntegrityError:
            instance = UserWidgetConfig.objects.select_for_update().get(user=request.user)
            serializer = self.get_serializer(instance, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return Response(serializer.data, status=status.HTTP_200_OK)


class WiseSayViewSet(viewsets.ModelViewSet):
    queryset = WiseSaying.objects.all().order_by('id')
    serializer_class = WiseSaySerializer
    pagination_class = PageNumberPaginationThreeHundred
    permission_classes = (permissions.IsAuthenticated, IsWorkManagerReadOnly)


class CompanyPhilosophyPublicThrottle(SimpleRateThrottle):
    """공개 기업철학 조회 엔드포인트 전용 IP 기반 스로틀 (로그인 anon 버킷과 격리)"""
    scope = 'company_philosophy_public'

    def get_cache_key(self, request, view):
        return self.cache_format % {
            'scope': self.scope,
            'ident': self.get_ident(request),
        }


class CompanyPhilosophyViewSet(viewsets.ModelViewSet):
    queryset = CompanyPhilosophy.objects.all()
    serializer_class = CompanyPhilosophySerializer
    permission_classes = (IsSuperUserOnly,)

    @action(
        detail=False,
        methods=['get'],
        url_path='current',
        authentication_classes=[],
        permission_classes=[permissions.AllowAny],
        throttle_classes=[CompanyPhilosophyPublicThrottle],
    )
    def current(self, request):
        instance = CompanyPhilosophy.objects.filter(is_active=True).first()
        if instance:
            return Response(self.get_serializer(instance).data)
        return Response(copy.deepcopy(DEFAULT_COMPANY_PHILOSOPHY))


class AppVersionPublicThrottle(SimpleRateThrottle):
    """공개 모바일 앱 버전 정책 조회 엔드포인트 전용 IP 기반 스로틀"""
    scope = 'app_version_public'

    def get_cache_key(self, request, view):
        return self.cache_format % {
            'scope': self.scope,
            'ident': self.get_ident(request),
        }


class AppVersionView(APIView):
    """모바일 앱(IBS 웍스) 최소/권장 버전 및 스토어 주소 조회 (비인증 공개)"""
    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [AppVersionPublicThrottle]

    def get(self, request):
        return Response({
            'android': {
                'min_version': settings.MOBILE_APP_MIN_VERSION_ANDROID,
                'latest_version': settings.MOBILE_APP_LATEST_VERSION_ANDROID,
                'min_build': settings.MOBILE_APP_MIN_BUILD_ANDROID,
                'store_url': settings.MOBILE_APP_STORE_URL_ANDROID,
            },
            'ios': {
                'min_version': settings.MOBILE_APP_MIN_VERSION_IOS,
                'latest_version': settings.MOBILE_APP_LATEST_VERSION_IOS,
                'min_build': settings.MOBILE_APP_MIN_BUILD_IOS,
                'store_url': settings.MOBILE_APP_STORE_URL_IOS,
            },
            'message': settings.MOBILE_APP_UPDATE_MESSAGE,
        })

