import logging
from datetime import datetime

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import DataError, IntegrityError, transaction
from django.db.models import Sum, F, Case, When, DecimalField, IntegerField, Prefetch, Q, ProtectedError
from django.db.models.functions import Coalesce
from django.utils import timezone
from django_filters.rest_framework import FilterSet
from rest_framework import viewsets, mixins
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError, PermissionDenied
from rest_framework.response import Response

from apiV1.permissions._utils import (
    get_project_ids_with_permission,
    get_issue_project_ids_with_permission,
    get_member_project_ids,
    _parse_bounded_int,
    is_project_locked,
    is_project_closed,
)
from apiV1.permissions.auth_perms import permissions, IsProjectStaffOrReadOnly
from apiV1.permissions.ibs_perms import IbsModulePermission
from ibs.models import AccountSort
from ledger.models import ProjectAccountingEntry, ProjectBankTransaction
from project.models import Project, ProjectIncBudget, ProjectOutBudget, Site, SiteOwner, \
    SiteOwnshipRelationship, SiteContract, SiteOwnerConsultationLogs
from ..pagination import PageNumberPaginationFifty, PageNumberPaginationOneHundred, \
    PageNumberPaginationFiveHundred, PageNumberPaginationOneThousand
from ..serializers.project import ProjectSerializer, ProjectIncBudgetSerializer, ProjectOutBudgetSerializer, \
    StatusOutBudgetSerializer, LedgerExecAmountToBudgetSerializer, TotalSiteAreaSerializer, SiteSerializer, \
    AllSiteSerializer, TotalOwnerAreaSerializer, SiteOwnerSerializer, AllOwnerSerializer, \
    SiteOwnshipRelationshipSerializer, TotalContractedAreaSerializer, SiteContractSerializer, \
    SiteOwnerConsultationLogsSerializer

logger = logging.getLogger(__name__)


def get_accessible_project_ids(user, required_perm='project.public'):
    """[RLS] 사용자가 특정 권한(단일 문자열 또는 권한 튜플)을 보유한 프로젝트 ID 목록 반환"""
    perms = (required_perm,) if isinstance(required_perm, str) else tuple(required_perm)
    allowed = set()
    for perm in perms:
        allowed.update(get_project_ids_with_permission(user, perm))
    return list(allowed)


def _check_project_write_access(issue_project):
    """잠금보관(9) 또는 닫힘(2) 워크스페이스에 대한 쓰기 요청 차단"""
    if is_project_locked(issue_project):
        raise PermissionDenied('잠금 처리된 프로젝트는 수정하거나 삭제할 수 없습니다.')
    if is_project_closed(issue_project):
        raise PermissionDenied('종료된 프로젝트는 수정하거나 삭제할 수 없습니다.')


class _ProjectModelErrorMixin:
    """모델/DB 예외(ValidationError, DataError, IntegrityError, ProtectedError)를 400 응답으로 변환"""

    def perform_create(self, serializer):
        try:
            with transaction.atomic():
                return super().perform_create(serializer)
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        except (DataError, IntegrityError):
            raise ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})

    def perform_update(self, serializer):
        try:
            with transaction.atomic():
                return super().perform_update(serializer)
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        except (DataError, IntegrityError):
            raise ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})

    def perform_destroy(self, instance):
        try:
            with transaction.atomic():
                return super().perform_destroy(instance)
        except ProtectedError:
            raise ValidationError({'detail': '연결된 하위 데이터가 존재하여 삭제할 수 없습니다.'})
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        except (DataError, IntegrityError):
            raise ValidationError({'detail': '삭제 처리 중 데이터 무결성 오류가 발생했습니다.'})

    def handle_exception(self, exc):
        if isinstance(exc, ProtectedError):
            exc = ValidationError({'detail': '연결된 하위 데이터가 존재하여 삭제할 수 없습니다.'})
        elif isinstance(exc, DjangoValidationError):
            exc = ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        elif isinstance(exc, (DataError, IntegrityError)):
            exc = ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})
        return super().handle_exception(exc)


# 프로젝트 액션별 권한 매핑 (Option A: 활성 멤버 조회 허용, 생성 project.create)
_PROJECT_ACTION_PERMISSION_MAP = {
    'list': 'project.member_read',
    'retrieve': 'project.member_read',
    'create': 'project.create',
    'update': 'project.update',
    'partial_update': 'project.update',
    'destroy': 'project.delete',
}

# 예산 액션별 권한 매핑 (Option A: ledger + project 상호 지원)
_BUDGET_ACTION_PERMISSION_MAP = {
    'list': ('ledger.read', 'project.public'),
    'retrieve': ('ledger.read', 'project.public'),
    'create': ('project.update', 'ledger.update', 'ledger.manage'),
    'update': ('project.update', 'ledger.update', 'ledger.manage'),
    'partial_update': ('project.update', 'ledger.update', 'ledger.manage'),
    'destroy': ('project.delete', 'project.update', 'ledger.manage'),
}

# 사이트 액션별 권한 매핑 (SiteOwnerViewSet, SiteContractViewSet 공통)
_SITE_ACTION_PERMISSION_MAP = {
    'list': 'site.read',
    'retrieve': 'site.read',
    'find_page': 'site.read',
    'create': 'site.create',
    'update': 'site.update',
    'partial_update': 'site.update',
    'destroy': 'site.delete',
}


# Project --------------------------------------------------------------------------
class ProjectFilterSet(FilterSet):
    class Meta:
        model = Project
        fields = ('issue_project', 'kind', 'start_year', 'is_direct_manage', 'is_returned_area',
                  'is_unit_set', 'issue_project__status')


class ProjectViewSet(_ProjectModelErrorMixin, viewsets.ModelViewSet):
    # N+1 방지: 관계 필드 eager loading (잠금보관 프로젝트 제외)
    queryset = Project.objects.exclude(issue_project__status='9').select_related(
        'issue_project__company', 'salesbillissue__creator__profile'
    ).all()
    serializer_class = ProjectSerializer
    pagination_class = PageNumberPaginationFiveHundred
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filterset_class = ProjectFilterSet

    @property
    def required_permission(self):
        return _PROJECT_ACTION_PERMISSION_MAP.get(self.action, 'project.member_read')

    def get_serializer_context(self):
        context = super().get_serializer_context()
        user = getattr(self.request, 'user', None)
        if user and user.is_authenticated and not (user.is_superuser or getattr(user, 'work_manager', False)):
            context['readable_notice_project_ids'] = set(
                get_issue_project_ids_with_permission(user, 'notice.read')
            )
        return context

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(pk__in=get_member_project_ids(user))

    def perform_update(self, serializer):
        _check_project_write_access(getattr(serializer.instance, 'issue_project', None))
        return super().perform_update(serializer)

    def perform_destroy(self, instance):
        _check_project_write_access(getattr(instance, 'issue_project', None))
        return super().perform_destroy(instance)


class ProjectIncBudgetViewSet(_ProjectModelErrorMixin, viewsets.ModelViewSet):
    queryset = ProjectIncBudget.objects.exclude(project__issue_project__status='9').select_related(
        'project__issue_project', 'account', 'account_d2', 'account_d3', 'order_group', 'unit_type'
    ).all()
    serializer_class = ProjectIncBudgetSerializer
    pagination_class = PageNumberPaginationFifty
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filterset_fields = ('project', 'unit_type__sort')

    @property
    def required_permission(self):
        return _BUDGET_ACTION_PERMISSION_MAP.get(self.action, ('ledger.read', 'project.public'))

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user, ('ledger.read', 'project.public')))

    def perform_create(self, serializer):
        project = serializer.validated_data.get('project')
        _check_project_write_access(getattr(project, 'issue_project', None))
        return super().perform_create(serializer)

    def perform_update(self, serializer):
        _check_project_write_access(getattr(serializer.instance.project, 'issue_project', None))
        return super().perform_update(serializer)

    def perform_destroy(self, instance):
        _check_project_write_access(getattr(instance.project, 'issue_project', None))
        return super().perform_destroy(instance)


class ProjectOutBudgetViewSet(_ProjectModelErrorMixin, viewsets.ModelViewSet):
    queryset = ProjectOutBudget.objects.exclude(project__issue_project__status='9').select_related(
        'project__issue_project', 'account', 'account_d2', 'account_d3'
    ).all()
    serializer_class = ProjectOutBudgetSerializer
    pagination_class = PageNumberPaginationFifty
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filterset_fields = ('project',)

    @property
    def required_permission(self):
        return _BUDGET_ACTION_PERMISSION_MAP.get(self.action, ('ledger.read', 'project.public'))

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user, ('ledger.read', 'project.public')))

    def perform_create(self, serializer):
        project = serializer.validated_data.get('project')
        _check_project_write_access(getattr(project, 'issue_project', None))
        return super().perform_create(serializer)

    def perform_update(self, serializer):
        _check_project_write_access(getattr(serializer.instance.project, 'issue_project', None))
        return super().perform_update(serializer)

    def perform_destroy(self, instance):
        _check_project_write_access(getattr(instance.project, 'issue_project', None))
        return super().perform_destroy(instance)


class StatusOutBudgetViewSet(ProjectOutBudgetViewSet):
    serializer_class = StatusOutBudgetSerializer
    pagination_class = PageNumberPaginationFiveHundred

    def get_queryset(self):
        queryset = super().get_queryset().prefetch_related('account_d2__pro_d3s')
        use_ledger = self.request.query_params.get('use_ledger', 'false').lower() == 'true'

        if use_ledger:
            # ledger 기반: account가 있고, depth=2, is_category_only=False인 예산만
            queryset = queryset.select_related(
                'account', 'account__parent', 'account_d2', 'account_d3'
            ).prefetch_related(
                'account__parent__children',
                'account_d2__pro_d3s',
            ).filter(
                account__isnull=False,
                account__depth=2,
                account__category='expense',
                account__is_category_only=False
            )
        return queryset


class ExecAmountToBudgetViewSet(_ProjectModelErrorMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = LedgerExecAmountToBudgetSerializer
    pagination_class = PageNumberPaginationFiveHundred
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    required_permission = ('ledger.read', 'project.public')
    filter_backends = ()

    def get_queryset(self):
        project = self.request.query_params.get('project')
        request_date = self.request.query_params.get('date')

        # date 파라미터 유효성 검증 및 단일 파싱 (로컬 타임존 기준)
        try:
            parsed_date = datetime.strptime(request_date, '%Y-%m-%d').date() if request_date else timezone.localdate()
        except ValueError:
            raise ValidationError({'date': '날짜 형식이 잘못되었습니다. YYYY-MM-DD 형식으로 입력하세요.'})

        date = parsed_date.strftime('%Y-%m-%d')
        month_first = parsed_date.replace(day=1).strftime('%Y-%m-%d')

        user = self.request.user
        # depth=2 직접 계정 + depth=3/4 하위 계정의 depth=2 상위 계정 롤업 집계
        budget_account_expr = Case(
            When(account__depth=2, then=F('account_id')),
            When(account__depth=3, account__parent__depth=2, then=F('account__parent_id')),
            When(account__depth=4, account__parent__parent__depth=2, then=F('account__parent__parent_id')),
            output_field=IntegerField(),
        )
        queryset = ProjectAccountingEntry.objects.filter(
            Q(account__depth=2)
            | Q(account__depth=3, account__parent__depth=2)
            | Q(account__depth=4, account__parent__parent__depth=2),
            account__is_category_only=False,
            account__category='expense',
        ).exclude(project__issue_project__status='9')

        # 출금 거래만 (AccountSort '출금' 기준, 미존재 시 레거시 sort_id=2 폴백)
        withdraw_sort_ids = list(AccountSort.objects.filter(name='출금').values_list('pk', flat=True)) or [2]
        valid_transactions = ProjectBankTransaction.objects.filter(
            sort_id__in=withdraw_sort_ids,
            deal_date__lte=date
        ).exclude(project__issue_project__status='9')

        # 당월 거래 ID
        month_transactions = ProjectBankTransaction.objects.filter(
            sort_id__in=withdraw_sort_ids,
            deal_date__gte=month_first,
            deal_date__lte=date
        ).exclude(project__issue_project__status='9')

        # RLS: 비관리자일 경우 접근 권한 있는 프로젝트로 필터링
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            accessible_pids = get_accessible_project_ids(user, ('ledger.read', 'project.public'))
            queryset = queryset.filter(project_id__in=accessible_pids)
            valid_transactions = valid_transactions.filter(project_id__in=accessible_pids)
            month_transactions = month_transactions.filter(project_id__in=accessible_pids)

        if project:
            proj_int = _parse_bounded_int(project)
            if proj_int is None:
                return queryset.none()
            queryset = queryset.filter(project_id=proj_int)
            valid_transactions = valid_transactions.filter(project_id=proj_int)
            month_transactions = month_transactions.filter(project_id=proj_int)

        valid_transaction_ids = valid_transactions.values_list('transaction_id', flat=True)
        queryset = queryset.filter(transaction_id__in=valid_transaction_ids)
        month_transaction_ids = month_transactions.values_list('transaction_id', flat=True)

        return (
            queryset.annotate(budget_account=budget_account_expr)
            .values('budget_account')
            .annotate(
                all_sum=Sum('amount'),
                month_sum=Sum(
                    Case(
                        When(transaction_id__in=month_transaction_ids, then=F('amount')),
                        default=0,
                    )
                ),
            )
            .order_by('budget_account')
        )


class TotalSiteAreaViewSet(_ProjectModelErrorMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = TotalSiteAreaSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    required_permission = 'site.read'
    filterset_fields = ('project',)

    def get_queryset(self):
        user = self.request.user
        qs = Site.objects.exclude(project__issue_project__status='9')
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            qs = qs.filter(project_id__in=get_accessible_project_ids(user, 'site.read'))
        return qs.values('project') \
            .annotate(
                official=Sum('official_area'),
                returned=Sum('returned_area'),
                incorporated=Sum(
                    Coalesce(
                        'incorporated_area',
                        Case(
                            When(project__is_returned_area=True, then=Coalesce('returned_area', 'official_area')),
                            default=F('official_area'),
                            output_field=DecimalField(max_digits=12, decimal_places=7),
                        ),
                    )
                ),
            ) \
            .order_by('project')


class SiteViewSet(_ProjectModelErrorMixin, viewsets.ModelViewSet):
    # N+1 방지: 관계 필드 eager loading (잠금보관 프로젝트 제외)
    queryset = Site.objects.exclude(project__issue_project__status='9').select_related(
        'creator__profile', 'updator__profile', 'project__issue_project'
    ).prefetch_related(
        'owners', 'site_info_files__creator__profile'
    ).all()
    serializer_class = SiteSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('project',)
    search_fields = ('district', 'lot_number', 'site_purpose', 'owners__owner')

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset()
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            queryset = queryset.filter(project_id__in=get_accessible_project_ids(user, 'site.read'))
        # M2M(owners) 역방향 검색 시 중복 결과 방지
        if self.request.query_params.get('search'):
            return queryset.distinct()
        return queryset

    @property
    def required_permission(self):
        return _SITE_ACTION_PERMISSION_MAP.get(self.action, 'site.read')

    def perform_create(self, serializer):
        project = serializer.validated_data.get('project')
        _check_project_write_access(getattr(project, 'issue_project', None))
        try:
            with transaction.atomic():
                serializer.save(creator=self.request.user)
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        except (DataError, IntegrityError):
            raise ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})

    def perform_update(self, serializer):
        _check_project_write_access(getattr(serializer.instance.project, 'issue_project', None))
        try:
            with transaction.atomic():
                serializer.save(updator=self.request.user)
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        except (DataError, IntegrityError):
            raise ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})

    def perform_destroy(self, instance):
        _check_project_write_access(getattr(instance.project, 'issue_project', None))
        return super().perform_destroy(instance)


class AllSiteViewSet(_ProjectModelErrorMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    queryset = Site.objects.exclude(project__issue_project__status='9').select_related('project').order_by('order', 'id')
    serializer_class = AllSiteSerializer
    pagination_class = PageNumberPaginationOneThousand
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    required_permission = 'site.read'
    filterset_fields = ('project',)

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user, 'site.read'))


class TotalOwnerAreaViewSet(_ProjectModelErrorMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = TotalOwnerAreaSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    required_permission = 'site.read'
    filterset_fields = ('project',)

    def get_queryset(self):
        user = self.request.user
        qs = Site.objects.exclude(project__issue_project__status='9')
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            qs = qs.filter(project_id__in=get_accessible_project_ids(user, 'site.read'))
        return qs.values('project') \
            .annotate(owned_area=Sum('siteownshiprelationship__owned_area')) \
            .order_by('project')


class FindPageMixin:
    """특정 ID의 항목이 몇 번째 페이지에 있는지 찾는 공통 액션 Mixin
    (SiteOwnerViewSet, SiteContractViewSet에서 공유)
    """

    @action(detail=False, methods=['get'])
    def find_page(self, request):
        """특정 ID의 항목이 몇 번째 페이지에 있는지 찾기"""
        raw_highlight_id = request.query_params.get('highlight_id')
        if not raw_highlight_id:
            return Response({'error': 'highlight_id parameter required'}, status=400)

        highlight_id = _parse_bounded_int(raw_highlight_id)
        if highlight_id is None:
            return Response({'error': 'highlight_id must be positive integer'}, status=400)

        # 현재 필터 조건을 적용한 queryset 가져오기
        queryset = self.filter_queryset(self.get_queryset()).order_by('-id')

        # 해당 ID가 존재하는지 확인 (model-agnostic, DoesNotExist 개별 처리 불필요)
        if not queryset.filter(pk=highlight_id).exists():
            return Response({'error': 'Item not found'}, status=404)

        # 기본 정렬이 -id 순(최신순)이므로 해당 항목보다 id가 큰 고유 항목 개수 계산
        items_before = queryset.filter(id__gt=highlight_id).values('id').distinct().count()

        # 페이지 크기 파라미터 읽기 (기본값: 10, 최대 1000 제한)
        parsed_limit = _parse_bounded_int(request.query_params.get('limit'))
        page_size = min(parsed_limit, 1000) if parsed_limit else 10

        return Response({'page': (items_before // page_size) + 1})


class SiteOwnerViewSet(_ProjectModelErrorMixin, FindPageMixin, viewsets.ModelViewSet):
    # N+1 방지: 관계 필드 eager loading (잠금보관 프로젝트 제외)
    queryset = SiteOwner.objects.exclude(project__issue_project__status='9').select_related(
        'creator__profile', 'updator__profile', 'project__issue_project'
    ).prefetch_related(
        'relations__site',
        'consultation_logs__consultant__profile',
        'consultation_logs__creator__profile',
        'consultation_logs__updator__profile',
    ).all()
    serializer_class = SiteOwnerSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationOneHundred

    @property
    def required_permission(self):
        return _SITE_ACTION_PERMISSION_MAP.get(self.action, 'site.read')

    filterset_fields = ('project', 'own_sort', 'use_consent')
    search_fields = ('owner', 'phone1', 'phone2', 'sites__lot_number', 'note')

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset()
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            queryset = queryset.filter(project_id__in=get_accessible_project_ids(user, 'site.read'))
        if self.request.query_params.get('search'):
            return queryset.distinct()
        return queryset

    def perform_create(self, serializer):
        project = serializer.validated_data.get('project')
        _check_project_write_access(getattr(project, 'issue_project', None))
        try:
            with transaction.atomic():
                serializer.save(creator=self.request.user)
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        except (DataError, IntegrityError):
            raise ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})

    def perform_update(self, serializer):
        _check_project_write_access(getattr(serializer.instance.project, 'issue_project', None))
        try:
            with transaction.atomic():
                serializer.save(updator=self.request.user)
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        except (DataError, IntegrityError):
            raise ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})

    def perform_destroy(self, instance):
        _check_project_write_access(getattr(instance.project, 'issue_project', None))
        return super().perform_destroy(instance)


class AllOwnerViewSet(_ProjectModelErrorMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    """조회 전용 ViewSet: 드롭다운 등 단순 목록 조회 용도로 쓰기 엔드포인트 미노출"""
    queryset = SiteOwner.objects.exclude(project__issue_project__status='9').order_by('id')
    serializer_class = AllOwnerSerializer
    pagination_class = PageNumberPaginationOneThousand
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    required_permission = 'site.read'
    filterset_fields = ('project',)

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user, 'site.read'))


class SiteRelationViewSet(_ProjectModelErrorMixin, viewsets.ModelViewSet):
    queryset = SiteOwnshipRelationship.objects.exclude(
        site__project__issue_project__status='9'
    ).select_related('site__project__issue_project', 'site_owner').all()
    serializer_class = SiteOwnshipRelationshipSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('site', 'site_owner', 'site__project')

    @property
    def required_permission(self):
        return _SITE_ACTION_PERMISSION_MAP.get(self.action, 'site.read')

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(site__project_id__in=get_accessible_project_ids(user, 'site.read'))

    def perform_create(self, serializer):
        site = serializer.validated_data.get('site')
        _check_project_write_access(getattr(getattr(site, 'project', None), 'issue_project', None))
        return super().perform_create(serializer)

    def perform_update(self, serializer):
        _check_project_write_access(getattr(serializer.instance.site.project, 'issue_project', None))
        return super().perform_update(serializer)

    def perform_destroy(self, instance):
        _check_project_write_access(getattr(instance.site.project, 'issue_project', None))
        return super().perform_destroy(instance)


class TotalContractedAreaViewSet(_ProjectModelErrorMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = TotalContractedAreaSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    required_permission = 'site.read'
    filterset_fields = ('project',)

    def get_queryset(self):
        user = self.request.user
        qs = SiteContract.objects.exclude(project__issue_project__status='9')
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            qs = qs.filter(project_id__in=get_accessible_project_ids(user, 'site.read'))
        return qs.values('project') \
            .annotate(
                contracted_area=Sum('contract_area'),
                total_price=Sum('total_price'),
            ) \
            .order_by('project')


class SiteContractViewSet(_ProjectModelErrorMixin, FindPageMixin, viewsets.ModelViewSet):
    # N+1 방지: 관계 필드 eager loading (잠금보관 프로젝트 제외)
    queryset = SiteContract.objects.exclude(project__issue_project__status='9').select_related(
        'owner', 'creator__profile', 'updator__profile', 'project__issue_project'
    ).prefetch_related(
        'site_cont_files__creator__profile'
    ).all()
    serializer_class = SiteContractSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationOneHundred

    @property
    def required_permission(self):
        return _SITE_ACTION_PERMISSION_MAP.get(self.action, 'site.read')

    filterset_fields = ('project', 'owner__own_sort')
    search_fields = ('owner__owner', 'owner__phone1', 'acc_bank', 'acc_owner', 'note')

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset()
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            queryset = queryset.filter(project_id__in=get_accessible_project_ids(user, 'site.read'))
        if self.request.query_params.get('search'):
            return queryset.distinct()
        return queryset

    def perform_create(self, serializer):
        project = serializer.validated_data.get('project')
        _check_project_write_access(getattr(project, 'issue_project', None))
        try:
            with transaction.atomic():
                serializer.save(creator=self.request.user)
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        except (DataError, IntegrityError):
            raise ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})

    def perform_update(self, serializer):
        _check_project_write_access(getattr(serializer.instance.project, 'issue_project', None))
        try:
            with transaction.atomic():
                serializer.save(updator=self.request.user)
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        except (DataError, IntegrityError):
            raise ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})

    def perform_destroy(self, instance):
        _check_project_write_access(getattr(instance.project, 'issue_project', None))
        return super().perform_destroy(instance)


class SiteOwnerConsultationLogsViewSet(_ProjectModelErrorMixin, viewsets.ModelViewSet):
    """토지 소유자 상담 내역 관리 ViewSet"""
    queryset = SiteOwnerConsultationLogs.objects.exclude(
        site_owner__project__issue_project__status='9'
    ).select_related(
        'site_owner__project__issue_project', 'consultant__profile', 'creator__profile', 'updator__profile'
    ).all()
    serializer_class = SiteOwnerConsultationLogsSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('site_owner', 'channel')
    ordering = ['-consultation_date', '-created']

    @property
    def required_permission(self):
        return _SITE_ACTION_PERMISSION_MAP.get(self.action, 'site.read')

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            qs = qs.filter(site_owner__project_id__in=get_accessible_project_ids(user, 'site.read'))
        return qs

    def perform_create(self, serializer):
        site_owner = serializer.validated_data.get('site_owner')
        _check_project_write_access(getattr(getattr(site_owner, 'project', None), 'issue_project', None))
        try:
            with transaction.atomic():
                serializer.save(creator=self.request.user, consultant=self.request.user)
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        except (DataError, IntegrityError):
            raise ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})

    def perform_update(self, serializer):
        _check_project_write_access(getattr(serializer.instance.site_owner.project, 'issue_project', None))
        try:
            with transaction.atomic():
                serializer.save(updator=self.request.user)
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        except (DataError, IntegrityError):
            raise ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})

    def perform_destroy(self, instance):
        _check_project_write_access(getattr(instance.site_owner.project, 'issue_project', None))
        return super().perform_destroy(instance)

