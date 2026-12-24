import calendar
import logging
from collections import defaultdict
from datetime import date, datetime

from dateutil.relativedelta import relativedelta

logger = logging.getLogger(__name__)

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction as db_transaction
from django.db.models import Sum, F, Case, When, Count, Q, ProtectedError
from django.utils import timezone
from django_filters import CharFilter, NumberFilter, UUIDFilter
from django_filters.rest_framework import FilterSet
from rest_framework import mixins, permissions, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response
from rest_framework.serializers import as_serializer_error

from apiV1.permissions._utils import (
    get_company_ids_with_permission,
    get_locked_hq_company_ids,
    get_project_ids_with_permission,
    has_company_ledger_manage_perm,
)
from apiV1.permissions.ibs_perms import IbsModulePermission, HqProjectModulePermission
from ledger.models import (
    BankCode, CompanyBankAccount, ProjectBankAccount,
    CompanyAccount, ProjectAccount, Affiliate,
    CompanyBankTransaction, ProjectBankTransaction,
    CompanyAccountingEntry, ProjectAccountingEntry,
    CompanyLedgerCalculation, ProjectLedgerCalculation,
    get_bank_sort_direction,
)
from ledger.services.company_monthly_summary import build_company_monthly_summary
from ledger.services.company_transaction import get_company_transactions, prefetch_company_transactions
from ledger.services.project_transaction import get_project_transactions, prefetch_project_transactions
from ..pagination import PageNumberPaginationFifteen, PageNumberPaginationFifty, PageNumberPaginationThreeHundred
from ..permissions import IsProjectStaffOrReadOnly
from ..serializers.ledger import (
    CompanyAccountSerializer, ProjectAccountSerializer, AffiliateSerializer,
    AccountSearchResultSerializer, LedgerBankCodeSerializer,
    LedgerCompanyBankAccountSerializer, LedgerProjectBankAccountSerializer,
    CompanyBankTransactionSerializer, ProjectBankTransactionSerializer,
    CompanyAccountingEntrySerializer, ProjectAccountingEntrySerializer,
    CompanyCompositeTransactionSerializer, ProjectCompositeTransactionSerializer,
    CompanyLedgerCalculationSerializer, ProjectLedgerCalculationSerializer, CompanyLedgerLastDealDateSerializer,
    ProjectLedgerLastDealDateSerializer,
)


def get_today_str():
    return timezone.localdate().strftime('%Y-%m-%d')


def _parse_int(val):
    try:
        return int(val)
    except (ValueError, TypeError):
        return None


def _parse_iso_date(val):
    try:
        return datetime.strptime(str(val), '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


def _save_serializer(serializer, **kwargs):
    """DjangoValidationError를 DRF 400 ValidationError로 변환하여 저장"""
    try:
        return serializer.save(**kwargs)
    except DjangoValidationError as e:
        raise serializers.ValidationError(as_serializer_error(e))


def _build_account_memory_helpers(model_cls):
    """계정과목 전체를 1회 벌크 조회해 full_path/computed_direction/ancestors를 메모리에서 계산"""
    all_accounts = list(model_cls.objects.order_by('code', 'order'))
    acc_map = {a.pk: a for a in all_accounts}
    children_map = {}
    for a in all_accounts:
        if a.parent_id is not None and a.is_active:
            children_map.setdefault(a.parent_id, []).append(a)

    path_cache = {}
    dir_cache = {}

    def get_full_path(acc_id):
        if acc_id in path_cache:
            return path_cache[acc_id]
        parts = []
        visited = set()
        curr = acc_map.get(acc_id)
        while curr is not None and curr.pk not in visited:
            visited.add(curr.pk)
            parts.append(curr.name)
            curr = acc_map.get(curr.parent_id)
        parts.reverse()
        res = ' > '.join(parts)
        path_cache[acc_id] = res
        return res

    def get_computed_direction(acc_id, visited=None):
        if acc_id in dir_cache:
            return dir_cache[acc_id]
        acc = acc_map.get(acc_id)
        if acc is None:
            return None
        if not acc.is_category_only:
            dir_cache[acc_id] = acc.direction
            return acc.direction
        seen = set(visited) if visited else set()
        if acc_id in seen:
            return None
        seen.add(acc_id)
        child_dirs = set()
        for child in children_map.get(acc_id, ()):
            cd = get_computed_direction(child.pk, seen)
            if cd == 'both':
                dir_cache[acc_id] = 'both'
                return 'both'
            if cd:
                child_dirs.add(cd)
        res = list(child_dirs)[0] if len(child_dirs) == 1 else ('both' if child_dirs else None)
        dir_cache[acc_id] = res
        return res

    def get_direction_display(acc_id):
        computed = get_computed_direction(acc_id)
        return {'deposit': '입금', 'withdraw': '출금', 'both': '입금/출금'}.get(computed, '-')

    def get_ancestor_ids(acc_id):
        ancestors = []
        visited = {acc_id}
        curr = acc_map.get(acc_id)
        curr = acc_map.get(curr.parent_id) if curr else None
        while curr is not None and curr.pk not in visited:
            visited.add(curr.pk)
            ancestors.append(curr)
            curr = acc_map.get(curr.parent_id)
        return ancestors

    return all_accounts, get_full_path, get_computed_direction, get_direction_display, get_ancestor_ids


class IsLedgerMasterManagerOrReadOnly(permissions.BasePermission):
    """은행 코드 등 공통 마스터는 인증 사용자 조회를 허용하고, 변경은 관리자/원장 관리 권한자에게만 허용"""

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if request.method in permissions.SAFE_METHODS:
            return True
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return True
        hq_perms = HqProjectModulePermission._get_all_hq_user_permissions(request.user, request=request)
        if 'hq.ledger.manage' in hq_perms:
            return True
        return bool(get_project_ids_with_permission(request.user, 'ledger.manage'))


class IsProjectAccountManagerOrReadOnly(permissions.BasePermission):
    """프로젝트 계정과목 조회는 워크스페이스 스태프에게 허용하고, 변경은 슈퍼유저·work_manager·ledger.manage 보유자에게만 허용"""

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return True
        if request.method in permissions.SAFE_METHODS:
            return request.user.member_set.exclude(project__status='9').exists()
        return bool(get_project_ids_with_permission(request.user, 'ledger.manage'))


# ============================================
# Bank Account ViewSets
# ============================================

class LedgerBankCodeViewSet(viewsets.ModelViewSet):
    """은행 코드 ViewSet"""
    queryset = BankCode.objects.all()
    serializer_class = LedgerBankCodeSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IsLedgerMasterManagerOrReadOnly)
    pagination_class = PageNumberPaginationFifty
    search_fields = ('code', 'name')

    def perform_create(self, serializer):
        _save_serializer(serializer)

    def perform_update(self, serializer):
        _save_serializer(serializer)

    def perform_destroy(self, instance):
        try:
            instance.delete()
        except ProtectedError:
            raise serializers.ValidationError('은행 계좌가 등록된 은행 코드는 삭제할 수 없습니다.')


class LedgerCompanyBankAccountViewSet(viewsets.ModelViewSet):
    """본사 은행 계좌 ViewSet"""
    queryset = CompanyBankAccount.objects.select_related('bankcode', 'company', 'depart').all()
    serializer_class = LedgerCompanyBankAccountSerializer
    permission_classes = (permissions.IsAuthenticated, HqProjectModulePermission)
    pagination_class = PageNumberPaginationFifty
    filterset_fields = ('company', 'depart', 'bankcode', 'is_hide', 'inactive')
    search_fields = ('alias_name', 'number', 'holder')

    @property
    def required_permission(self):
        return 'hq.ledger.read' if self.action in ('list', 'retrieve') else 'hq.ledger.manage'

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().exclude(company_id__in=get_locked_hq_company_ids())
        if user.is_superuser:
            return qs
        return qs.filter(company_id__in=get_company_ids_with_permission(user, 'hq.ledger.read'))

    def perform_create(self, serializer):
        _save_serializer(serializer)

    def perform_update(self, serializer):
        _save_serializer(serializer)

    def perform_destroy(self, instance):
        try:
            instance.delete()
        except ProtectedError:
            raise serializers.ValidationError('거래 내역이 존재하는 은행 계좌는 삭제할 수 없습니다. (비활성화 또는 숨김 처리하세요.)')


def get_accessible_project_ids(user, required_perm: str = 'ledger.read'):
    """[RLS] 사용자가 특정 권한(기본: ledger.read)을 보유한 프로젝트 ID 목록 반환"""
    return get_project_ids_with_permission(user, required_perm)


class LedgerProjectBankAccountViewSet(viewsets.ModelViewSet):
    """프로젝트 은행 계좌 ViewSet"""
    queryset = ProjectBankAccount.objects.select_related('bankcode', 'project').all()
    serializer_class = LedgerProjectBankAccountSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationFifty
    filterset_fields = ('project', 'bankcode', 'is_hide', 'inactive', 'directpay', 'is_imprest')
    search_fields = ('alias_name', 'number', 'holder', 'project__name')

    @property
    def required_permission(self):
        return {
            'list': 'ledger.read',
            'retrieve': 'ledger.read',
            'create': 'ledger.manage',
            'update': 'ledger.manage',
            'partial_update': 'ledger.manage',
            'destroy': 'ledger.manage',
        }.get(self.action, 'ledger.read')

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().exclude(project__issue_project__status='9')
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user))

    def perform_create(self, serializer):
        _save_serializer(serializer)

    def perform_update(self, serializer):
        _save_serializer(serializer)

    def perform_destroy(self, instance):
        try:
            instance.delete()
        except ProtectedError:
            raise serializers.ValidationError('거래 내역이 존재하는 은행 계좌는 삭제할 수 없습니다. (비활성화 또는 숨김 처리하세요.)')


# ============================================
# Account ViewSets
# ============================================

class CompanyAccountFilter(FilterSet):
    """본사 계정 과목 필터"""
    category = CharFilter(field_name='category', lookup_expr='exact')
    direction = CharFilter(field_name='direction', lookup_expr='exact')
    parent = NumberFilter(field_name='parent_id', lookup_expr='exact')

    class Meta:
        model = CompanyAccount
        fields = ['category', 'direction', 'parent', 'is_category_only', 'is_active']


class CompanyAccountViewSet(viewsets.ModelViewSet):
    """본사 계정 과목 ViewSet"""
    queryset = CompanyAccount.objects.select_related(
        'parent', 'parent__parent', 'parent__parent__parent'
    ).prefetch_related(
        'children', 'children__children'
    ).annotate(
        children_count_annotated=Count('children', filter=Q(children__is_active=True))
    ).all()
    serializer_class = CompanyAccountSerializer
    permission_classes = (permissions.IsAuthenticated, HqProjectModulePermission)
    pagination_class = PageNumberPaginationThreeHundred
    filterset_class = CompanyAccountFilter
    search_fields = ('code', 'name', 'description')
    ordering_fields = ('code', 'name', 'order', 'depth')
    ordering = ('code', 'order')

    @property
    def required_permission(self):
        return 'hq.ledger.read' if self.action in ('list', 'retrieve', 'search_with_parents', 'tree') else 'hq.ledger.manage'

    def perform_create(self, serializer):
        _save_serializer(serializer)

    def perform_update(self, serializer):
        _save_serializer(serializer)

    @action(detail=False, methods=['get'])
    def search_with_parents(self, request):
        """
        계정 검색 (부모 계정 포함, 단일 벌크 로딩)
        """
        query = request.query_params.get('q', '')
        direction = request.query_params.get('direction', '')

        if not query:
            return Response({'results': []})

        all_accounts, get_full_path, get_computed_direction, get_direction_display, get_ancestor_ids = (
            _build_account_memory_helpers(CompanyAccount)
        )
        q_lower = query.lower()
        matched_accounts = [
            acc for acc in all_accounts
            if acc.is_active and q_lower in (acc.name or '').lower()
        ]

        if direction:
            matched_accounts = [
                acc for acc in matched_accounts
                if direction == 'both' or get_computed_direction(acc.pk) in (direction, 'both')
            ]

        parent_accounts = {}
        for account in matched_accounts:
            for p in get_ancestor_ids(account.pk):
                parent_accounts[p.pk] = p

        unique_results = {}
        for parent in parent_accounts.values():
            computed = get_computed_direction(parent.pk)
            if direction and not (direction == 'both' or computed in (direction, 'both')):
                continue
            unique_results[parent.pk] = {
                'pk': parent.pk,
                'code': parent.code,
                'name': parent.name,
                'full_path': get_full_path(parent.pk),
                'computed_direction': computed,
                'computed_direction_display': get_direction_display(parent.pk),
                'is_category_only': parent.is_category_only,
                'is_parent_of_matches': True,
                'match_reason': '상위 계정',
            }

        for account in matched_accounts:
            unique_results[account.pk] = {
                'pk': account.pk,
                'code': account.code,
                'name': account.name,
                'full_path': get_full_path(account.pk),
                'computed_direction': get_computed_direction(account.pk),
                'computed_direction_display': get_direction_display(account.pk),
                'is_category_only': account.is_category_only,
                'is_parent_of_matches': False,
                'match_reason': '직접 매치',
            }

        final_results = sorted(unique_results.values(), key=lambda x: x['code'])
        return Response({
            'results': AccountSearchResultSerializer(final_results, many=True).data,
            'count': len(final_results)
        })

    @action(detail=False, methods=['get'])
    def tree(self, request):
        """계정 트리 구조 조회"""
        category = request.query_params.get('category')

        queryset = self.get_queryset().filter(is_active=True)
        if category:
            queryset = queryset.filter(category=category)

        accounts = queryset.order_by('code', 'order')
        return Response(self.get_serializer(accounts, many=True).data)

    def perform_destroy(self, instance):
        try:
            instance.delete()
        except ProtectedError:
            raise serializers.ValidationError('하위 계정 또는 거래 분개가 연결된 계정과목은 삭제할 수 없습니다. (비활성화 처리하세요.)')


class ProjectAccountFilter(FilterSet):
    """프로젝트 계정 과목 필터"""
    category = CharFilter(field_name='category', lookup_expr='exact')
    direction = CharFilter(field_name='direction', lookup_expr='exact')
    parent = NumberFilter(field_name='parent_id', lookup_expr='exact')

    class Meta:
        model = ProjectAccount
        fields = ('category', 'direction', 'parent', 'is_category_only', 'is_active',
                  'is_payment', 'requires_contract', 'is_related_contractor')


class ProjectAccountViewSet(viewsets.ModelViewSet):
    """프로젝트 계정 과목 ViewSet"""
    queryset = ProjectAccount.objects.select_related(
        'parent', 'parent__parent', 'parent__parent__parent'
    ).prefetch_related(
        'children', 'children__children'
    ).annotate(
        children_count_annotated=Count('children', filter=Q(children__is_active=True))
    ).all()
    serializer_class = ProjectAccountSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IsProjectAccountManagerOrReadOnly)
    pagination_class = PageNumberPaginationThreeHundred
    filterset_class = ProjectAccountFilter
    search_fields = ('code', 'name', 'description')
    ordering_fields = ('code', 'name', 'order', 'depth')
    ordering = ('code', 'order')

    def perform_create(self, serializer):
        _save_serializer(serializer)

    def perform_update(self, serializer):
        _save_serializer(serializer)

    @action(detail=False, methods=['get'])
    def search_with_parents(self, request):
        """
        계정 검색 (부모 계정 포함, 단일 벌크 로딩)
        """
        query = request.query_params.get('q', '')
        direction = request.query_params.get('direction', '')
        is_payment = request.query_params.get('is_payment')
        requires_contract = request.query_params.get('requires_contract')

        if not query:
            return Response({'results': []})

        all_accounts, get_full_path, get_computed_direction, get_direction_display, get_ancestor_ids = (
            _build_account_memory_helpers(ProjectAccount)
        )
        q_lower = query.lower()
        is_payment_bool = is_payment.lower() in ('true', '1', 'yes') if is_payment is not None else None
        requires_contract_bool = (
            requires_contract.lower() in ('true', '1', 'yes') if requires_contract is not None else None
        )

        matched_accounts = []
        for acc in all_accounts:
            if not acc.is_active or q_lower not in (acc.name or '').lower():
                continue
            if is_payment_bool is not None and acc.is_payment != is_payment_bool:
                continue
            if requires_contract_bool is not None and acc.requires_contract != requires_contract_bool:
                continue
            if direction and get_computed_direction(acc.pk) not in (direction, 'both') and direction != 'both':
                continue
            matched_accounts.append(acc)

        parent_accounts = {}
        for account in matched_accounts:
            for p in get_ancestor_ids(account.pk):
                parent_accounts[p.pk] = p

        unique_results = {}
        for parent in parent_accounts.values():
            computed = get_computed_direction(parent.pk)
            if direction and not (direction == 'both' or computed in (direction, 'both')):
                continue
            unique_results[parent.pk] = {
                'pk': parent.pk,
                'code': parent.code,
                'name': parent.name,
                'full_path': get_full_path(parent.pk),
                'computed_direction': computed,
                'computed_direction_display': get_direction_display(parent.pk),
                'is_category_only': parent.is_category_only,
                'is_parent_of_matches': True,
                'match_reason': '상위 계정',
                'is_payment': parent.is_payment,
                'requires_contract': parent.requires_contract,
            }

        for account in matched_accounts:
            unique_results[account.pk] = {
                'pk': account.pk,
                'code': account.code,
                'name': account.name,
                'full_path': get_full_path(account.pk),
                'computed_direction': get_computed_direction(account.pk),
                'computed_direction_display': get_direction_display(account.pk),
                'is_category_only': account.is_category_only,
                'is_parent_of_matches': False,
                'match_reason': '직접 매치',
                'is_payment': account.is_payment,
                'requires_contract': account.requires_contract,
            }

        final_results = sorted(unique_results.values(), key=lambda x: x['code'])
        return Response({
            'results': AccountSearchResultSerializer(final_results, many=True).data,
            'count': len(final_results)
        })

    @action(detail=False, methods=['get'])
    def tree(self, request):
        """계정 트리 구조 조회"""
        category = request.query_params.get('category')

        queryset = self.get_queryset().filter(is_active=True)
        if category:
            queryset = queryset.filter(category=category)

        accounts = queryset.order_by('code', 'order')
        return Response(self.get_serializer(accounts, many=True).data)

    def perform_destroy(self, instance):
        try:
            instance.delete()
        except ProtectedError:
            raise serializers.ValidationError('하위 계정 또는 거래 분개가 연결된 계정과목은 삭제할 수 없습니다. (비활성화 처리하세요.)')

    @action(detail=False, methods=['get'])
    def payment_accounts(self, request):
        """분양대금 관련 계정만 조회"""
        accounts = self.get_queryset().filter(
            is_payment=True,
            is_active=True
        ).order_by('code', 'order')

        return Response(self.get_serializer(accounts, many=True).data)

    @action(detail=False, methods=['get'])
    def contract_accounts(self, request):
        """공급계약 관련 계정만 조회"""
        accounts = self.get_queryset().filter(
            requires_contract=True,
            is_active=True
        ).order_by('code', 'order')

        return Response(self.get_serializer(accounts, many=True).data)


# ============================================
# Affiliate ViewSet
# ============================================

class AffiliateFilter(FilterSet):
    """관계회사/프로젝트 필터"""
    sort = CharFilter(field_name='sort', lookup_expr='exact')

    class Meta:
        model = Affiliate
        fields = ['sort', 'company', 'project']


class AffiliateViewSet(viewsets.ModelViewSet):
    """관계회사/프로젝트 ViewSet"""
    queryset = Affiliate.objects.select_related('company', 'project', 'project__issue_project').all()
    serializer_class = AffiliateSerializer
    permission_classes = (permissions.IsAuthenticated, HqProjectModulePermission)
    pagination_class = PageNumberPaginationThreeHundred
    filterset_class = AffiliateFilter
    search_fields = ('description', 'company__name', 'project__name')

    @property
    def required_permission(self):
        return 'hq.ledger.read' if self.action in ('list', 'retrieve') else 'hq.ledger.manage'

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().exclude(
            Q(sort='company', company_id__in=get_locked_hq_company_ids())
        ).exclude(
            Q(sort='project', project__issue_project__status='9')
        )
        if user.is_superuser:
            return qs
        company_ids = get_company_ids_with_permission(user, 'hq.ledger.read')
        project_ids = get_accessible_project_ids(user)
        return qs.filter(
            Q(sort='company', company_id__in=company_ids) |
            Q(sort='project', project_id__in=project_ids)
        )

    def _validate_affiliate_project_scope(self, serializer):
        sort = serializer.validated_data.get('sort', getattr(serializer.instance, 'sort', None))
        project = serializer.validated_data.get('project', getattr(serializer.instance, 'project', None))
        if sort == 'project' and project is not None:
            issue_project = getattr(project, 'issue_project', None)
            ip_status = getattr(issue_project, 'status', None)
            if ip_status == '9':
                raise PermissionDenied('잠금 보관된 프로젝트에는 관계 항목을 생성/수정할 수 없습니다.')
            if ip_status == '2':
                raise PermissionDenied('종료된 프로젝트에는 관계 항목을 생성/수정할 수 없습니다.')
            user = self.request.user
            if not (user.is_superuser or getattr(user, 'work_manager', False)):
                allowed_project_ids = set(get_accessible_project_ids(user, 'ledger.read'))
                if project.pk not in allowed_project_ids:
                    raise PermissionDenied('해당 프로젝트에 대한 접근 권한이 없습니다.')

    def perform_create(self, serializer):
        self._validate_affiliate_project_scope(serializer)
        _save_serializer(serializer)

    def perform_update(self, serializer):
        self._validate_affiliate_project_scope(serializer)
        _save_serializer(serializer)

    def perform_destroy(self, instance):
        if instance.sort == 'project' and instance.project_id:
            issue_project = getattr(instance.project, 'issue_project', None)
            if getattr(issue_project, 'status', None) in ('2', '9'):
                raise PermissionDenied('잠금 또는 종료된 프로젝트의 관계 항목은 삭제할 수 없습니다.')
        try:
            instance.delete()
        except ProtectedError:
            raise serializers.ValidationError('회계 분개에 사용 중인 관계회사/프로젝트 항목은 삭제할 수 없습니다.')


# ============================================
# Bank Transaction ViewSets
# ============================================


class CompanyBankTransactionViewSet(viewsets.ModelViewSet):
    """본사 은행 거래 ViewSet"""
    queryset = CompanyBankTransaction.objects.all()
    serializer_class = CompanyBankTransactionSerializer
    permission_classes = (permissions.IsAuthenticated, HqProjectModulePermission)
    pagination_class = PageNumberPaginationFifteen

    @property
    def required_permission(self):
        return {
            'list': 'hq.ledger.read',
            'retrieve': 'hq.ledger.read',
            'find_page': 'hq.ledger.read',
            'create': 'hq.ledger.create',
            'update': 'hq.ledger.update',
            'partial_update': 'hq.ledger.update',
            'destroy': 'hq.ledger.delete',
        }.get(self.action, 'hq.ledger.read')

    def get_queryset(self):
        """
        [C-1] 요청 action에 따라 쿼리셋을 분기하되, 잠금 HQ 제외 및 회사 권한 RLS 필터를 적용
        """
        user = self.request.user
        qs = super().get_queryset().select_related(
            'company', 'bank_account', 'sort', 'creator'
        ).exclude(company_id__in=get_locked_hq_company_ids())
        if not user.is_superuser:
            qs = qs.filter(company_id__in=get_company_ids_with_permission(user, 'hq.ledger.read'))

        if self.action in ('list', 'find_page'):
            return get_company_transactions(self.request.query_params, base_qs=qs)
        return qs

    def _has_hq_manage_perm(self, user, company_id):
        return has_company_ledger_manage_perm(user, company_id)

    def _validate_company_settlement_lock(self, company_id, deal_date, action_label):
        if not company_id or not deal_date:
            return
        try:
            cal = CompanyLedgerCalculation.objects.get(company_id=company_id)
            if cal.calculated and deal_date <= cal.calculated and not self._has_hq_manage_perm(
                self.request.user, company_id
            ):
                raise serializers.ValidationError(f'정산 마감일({cal.calculated}) 이전의 거래는 {action_label}할 수 없습니다.')
        except CompanyLedgerCalculation.DoesNotExist:
            pass

    def perform_create(self, serializer):
        company = serializer.validated_data.get('company')
        company_id = company.pk if hasattr(company, 'pk') else company
        deal_date = serializer.validated_data.get('deal_date')
        self._validate_company_settlement_lock(company_id, deal_date, '생성')
        _save_serializer(serializer, creator=self.request.user)

    def perform_update(self, serializer):
        instance = serializer.instance
        target_company = serializer.validated_data.get('company', instance.company)
        target_company_id = target_company.pk if hasattr(target_company, 'pk') else target_company
        self._validate_company_settlement_lock(instance.company_id, instance.deal_date, '수정')
        new_deal_date = serializer.validated_data.get('deal_date', instance.deal_date)
        self._validate_company_settlement_lock(target_company_id, new_deal_date, '수정')
        _save_serializer(serializer, updator=self.request.user)

    def perform_destroy(self, instance):
        self._validate_company_settlement_lock(instance.company_id, instance.deal_date, '삭제')
        instance.delete()

    def list(self, request, *args, **kwargs):
        """accounting_entries N+1 방지를 위한 수동 prefetch"""
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        instances = page if page is not None else list(queryset)

        prefetch_company_transactions(instances)

        serializer = self.get_serializer(instances, many=True)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def find_page(self, request):
        """특정 거래 ID(highlight_id)가 현재 필터 조건에서 몇 번째 페이지에 있는지 계산"""
        highlight_id = request.query_params.get('highlight_id')
        if not highlight_id:
            return Response(
                {'error': 'highlight_id parameter required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            highlight_id = int(highlight_id)
        except ValueError:
            return Response(
                {'error': 'highlight_id must be integer'},
                status=status.HTTP_400_BAD_REQUEST
            )

        page_size = request.query_params.get('limit', '15')
        try:
            page_size = int(page_size) if page_size else 15
            if page_size <= 0:
                page_size = 15
        except ValueError:
            page_size = 15

        queryset = self.filter_queryset(self.get_queryset())
        target = queryset.filter(pk=highlight_id).values('pk', 'deal_date', 'created_at').first()
        if not target:
            return Response({'error': 'Item not found'}, status=status.HTTP_404_NOT_FOUND)

        items_before = queryset.filter(
            Q(deal_date__gt=target['deal_date']) |
            Q(deal_date=target['deal_date'], created_at__gt=target['created_at'])
        ).count()

        return Response({'page': (items_before // page_size) + 1})

    @action(detail=True, methods=['get'])
    def validate_balance(self, request, pk=None):
        """거래 금액 균형 검증"""
        instance = self.get_object()
        result = instance.validate_accounting_entries()
        return Response(result)

    @action(detail=False, methods=['get'])
    def balance_by_account(self, request):
        """계좌별 잔액 조회 (누적 + 당일 입출금)"""
        raw_date = request.query_params.get('date')
        target_date = _parse_iso_date(raw_date) if (raw_date and raw_date != 'undefined') else timezone.localdate()
        if target_date is None:
            return Response({'error': 'date must be YYYY-MM-DD'}, status=status.HTTP_400_BAD_REQUEST)

        company = request.query_params.get('company')
        is_balance = request.query_params.get('is_balance', '')

        queryset = CompanyBankTransaction.objects.filter(
            deal_date__lte=target_date
        ).exclude(
            company_id__in=get_locked_hq_company_ids()
        ).order_by('bank_account')

        user = request.user
        allowed_companies = get_company_ids_with_permission(user, 'hq.ledger.read')
        if company:
            c_id = _parse_int(company)
            if c_id is None:
                return Response({'error': 'company must be integer'}, status=status.HTTP_400_BAD_REQUEST)
            if c_id not in allowed_companies:
                queryset = queryset.none()
            else:
                queryset = queryset.filter(company_id=c_id)
        else:
            queryset = queryset.filter(company_id__in=allowed_companies)

        result = queryset.values(
            'company_id',
            bank_id=F('bank_account_id'),
            bank_acc=F('bank_account__alias_name'),
            bank_num=F('bank_account__number')
        ).annotate(
            # 누적 합계
            inc_sum=Sum(Case(
                When(sort_id=1, then=F('amount')),  # 1 = 입금
                default=0
            )),
            out_sum=Sum(Case(
                When(sort_id=2, then=F('amount')),  # 2 = 출금
                default=0
            )),
            # 당일 합계
            date_inc=Sum(Case(
                When(sort_id=1, deal_date=target_date, then=F('amount')),
                default=0
            )),
            date_out=Sum(Case(
                When(sort_id=2, deal_date=target_date, then=F('amount')),
                default=0
            ))
        ).annotate(
            balance=F('inc_sum') - F('out_sum')
        )

        if str(is_balance).lower() in ('true', '1'):
            result = result.exclude(balance=0)

        return Response(list(result))

    @action(detail=False, methods=['get'])
    def monthly_summary(self, request):
        """월별 자금 집계 (수입: 수익/기타수입, 지출: 비용/기타지출, 전월·누계 비교)"""
        company = request.query_params.get('company')
        try:
            company_id = int(company)
            from_date = datetime.strptime(request.query_params.get('from_date', ''), '%Y-%m-%d').date()
            to_date = datetime.strptime(request.query_params.get('to_date', ''), '%Y-%m-%d').date()
        except (TypeError, ValueError):
            return Response(
                {'error': 'company, from_date(YYYY-MM-DD), to_date(YYYY-MM-DD) parameters are required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        if from_date > to_date:
            return Response({'error': 'from_date must not be after to_date'}, status=status.HTTP_400_BAD_REQUEST)

        user = request.user
        if company_id not in get_company_ids_with_permission(user, 'hq.ledger.read'):
            return Response({'error': '해당 회사의 원장 데이터를 조회할 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            return Response(build_company_monthly_summary(company_id, from_date, to_date))
        except ValueError as e:
            logger.warning(
                "Invalid input while building company monthly summary. company_id=%s, from_date=%s, to_date=%s, error=%s",
                company_id, from_date, to_date, str(e)
            )
            return Response(
                {'error': 'Invalid request parameters for monthly summary'},
                status=status.HTTP_400_BAD_REQUEST
            )

    @action(detail=False, methods=['get'])
    def daily_transactions(self, request):
        """특정일 거래 내역 조회"""
        raw_date = request.query_params.get('date')
        target_date = _parse_iso_date(raw_date) if raw_date else timezone.localdate()
        if target_date is None:
            return Response({'error': 'date must be YYYY-MM-DD'}, status=status.HTTP_400_BAD_REQUEST)

        company = request.query_params.get('company')
        c_id = _parse_int(company)
        if c_id is None:
            return Response(
                {'error': 'valid integer company parameter is required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        transactions = list(self.get_queryset().filter(
            company_id=c_id,
            deal_date=target_date
        ).select_related(
            'bank_account', 'sort', 'creator'
        ).order_by('sort_id', 'created_at'))

        prefetch_company_transactions(transactions)

        serializer = CompanyBankTransactionSerializer(transactions, many=True)
        return Response({'results': serializer.data})

    @action(detail=False, methods=['get'])
    def last_deal(self, request):
        """최종 거래 일자 조회"""
        company = request.query_params.get('company')
        c_id = _parse_int(company)
        if c_id is None:
            return Response(
                {'error': 'valid integer company parameter is required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        last_transaction = self.get_queryset().filter(
            company_id=c_id
        ).order_by('-deal_date', '-created_at').first()

        if last_transaction:
            return Response({'results': [{'deal_date': last_transaction.deal_date}]})
        return Response({'results': []})


class ProjectBankTransactionViewSet(viewsets.ModelViewSet):
    """프로젝트 거래 내역 ViewSet"""
    queryset = ProjectBankTransaction.objects.all()
    serializer_class = ProjectBankTransactionSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationFifteen

    @property
    def required_permission(self):
        return {
            'list': 'ledger.read',
            'retrieve': 'ledger.read',
            'create': 'ledger.create',
            'update': 'ledger.update',
            'partial_update': 'ledger.update',
            'destroy': 'ledger.delete',
            'validate_balance': 'ledger.read',
            'balance_by_account': 'ledger.read',
            'monthly_cashflow': 'ledger.read',
        }.get(self.action, 'ledger.read')

    def get_queryset(self):
        """기본 상세 조회 및 생성/수정용 쿼리셋 반환 (잠금 워크스페이스 무조건 제외)"""
        user = self.request.user
        qs = super().get_queryset().select_related(
            'project', 'bank_account', 'sort', 'creator'
        ).exclude(project__issue_project__status='9')
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user))

    def _has_project_manage_perm(self, user, project_id):
        if user.is_superuser or getattr(user, 'work_manager', False):
            return True
        try:
            from project.models import Project
            prj = Project.objects.select_related('issue_project').get(pk=project_id)
            if hasattr(prj, 'issue_project') and prj.issue_project:
                user_perms = set(prj.issue_project.get_user_permissions(user))
                return 'ledger.manage' in user_perms
        except Exception:
            pass
        return False

    def _validate_project_settlement_lock(self, project_id, deal_date, action_label):
        if not project_id or not deal_date:
            return
        try:
            cal = ProjectLedgerCalculation.objects.get(project_id=project_id)
            if cal.calculated and deal_date <= cal.calculated and not self._has_project_manage_perm(self.request.user, project_id):
                raise serializers.ValidationError(f'정산 마감일({cal.calculated}) 이전의 거래는 {action_label}할 수 없습니다.')
        except ProjectLedgerCalculation.DoesNotExist:
            pass

    def perform_create(self, serializer):
        project = serializer.validated_data.get('project')
        project_id = project.pk if hasattr(project, 'pk') else project
        deal_date = serializer.validated_data.get('deal_date')
        self._validate_project_settlement_lock(project_id, deal_date, '생성')
        _save_serializer(serializer, creator=self.request.user)

    def perform_update(self, serializer):
        instance = serializer.instance
        target_project = serializer.validated_data.get('project', instance.project)
        target_project_id = target_project.pk if hasattr(target_project, 'pk') else target_project
        self._validate_project_settlement_lock(instance.project_id, instance.deal_date, '수정')
        new_deal_date = serializer.validated_data.get('deal_date', instance.deal_date)
        self._validate_project_settlement_lock(target_project_id, new_deal_date, '수정')
        _save_serializer(serializer, updator=self.request.user)

    def perform_destroy(self, instance):
        self._validate_project_settlement_lock(instance.project_id, instance.deal_date, '삭제')
        instance.delete()

    def list(self, request, *args, **kwargs):
        """get_project_transactions 서비스가 필터링한 쿼리셋에 대해 페이징 처리된 instances만 prefetch 맵핑 후 직렬화합니다"""
        queryset = get_project_transactions(request.query_params, user=request.user)
        page = self.paginate_queryset(queryset)
        instances = page if page is not None else list(queryset)

        # 페이징 완료된 15건(instances)에 대해서만 분개 prefetch 결합 수행 (성능 극대화)
        prefetch_project_transactions(instances, request.query_params)

        serializer = self.get_serializer(instances, many=True)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def find_page(self, request):
        """특정 거래 ID(highlight_id)가 현재 필터 조건에서 몇 번째 페이지에 있는지 계산"""
        highlight_id = request.query_params.get('highlight_id')
        if not highlight_id:
            return Response(
                {'error': 'highlight_id parameter required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            highlight_id = int(highlight_id)
        except ValueError:
            return Response(
                {'error': 'highlight_id must be integer'},
                status=status.HTTP_400_BAD_REQUEST
            )

        page_size = request.query_params.get('limit', '15')
        try:
            page_size = int(page_size) if page_size else 15
            if page_size <= 0:
                page_size = 15
        except ValueError:
            page_size = 15

        queryset = get_project_transactions(request.query_params, user=request.user)
        target = queryset.filter(pk=highlight_id).values('pk', 'deal_date', 'created_at').first()
        if not target:
            return Response({'error': 'Item not found'}, status=status.HTTP_404_NOT_FOUND)

        items_before = queryset.filter(
            Q(deal_date__gt=target['deal_date']) |
            Q(deal_date=target['deal_date'], created_at__gt=target['created_at'])
        ).count()

        return Response({'page': (items_before // page_size) + 1})

    @action(detail=True, methods=['get'])
    def validate_balance(self, request, pk=None):
        """거래 금액 균형 검증"""
        instance = self.get_object()
        result = instance.validate_accounting_entries()
        return Response(result)

    @action(detail=False, methods=['get'])
    def balance_by_account(self, request):
        """계좌별 잔액 조회"""
        raw_date = request.query_params.get('date')
        target_date = _parse_iso_date(raw_date) if (raw_date and raw_date != 'undefined') else timezone.localdate()
        if target_date is None:
            return Response({'error': 'date must be YYYY-MM-DD'}, status=status.HTTP_400_BAD_REQUEST)

        project = request.query_params.get('project')
        is_balance = request.query_params.get('is_balance', '')
        directpay = (
            request.query_params.get('direct')
            or request.query_params.get('bank_account__directpay')
            or '0'
        )
        include_directpay = str(directpay).lower() in ('i', 'true', '1')

        queryset = ProjectBankTransaction.objects.filter(
            deal_date__lte=target_date
        ).exclude(
            project__issue_project__status='9'
        ).order_by('bank_account')
        if not include_directpay:
            queryset = queryset.filter(bank_account__directpay=False)

        user = request.user
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            accessible = list(get_accessible_project_ids(user))
            if project:
                p_id = _parse_int(project)
                if p_id is None:
                    return Response({'error': 'project must be integer'}, status=status.HTTP_400_BAD_REQUEST)
                if p_id not in accessible:
                    queryset = queryset.none()
                else:
                    queryset = queryset.filter(project_id=p_id)
            else:
                queryset = queryset.filter(project_id__in=accessible)
        elif project:
            p_id = _parse_int(project)
            if p_id is None:
                return Response({'error': 'project must be integer'}, status=status.HTTP_400_BAD_REQUEST)
            queryset = queryset.filter(project_id=p_id)

        result = queryset.values(
            bank_id=F('bank_account_id'),
            bank_acc=F('bank_account__alias_name'),
            bank_num=F('bank_account__number'),
            is_imprest=F('bank_account__is_imprest'),
        ).annotate(
            inc_sum=Sum(Case(
                When(sort_id=1, then=F('amount')),  # 1 = 입금
                default=0
            )),
            out_sum=Sum(Case(
                When(sort_id=2, then=F('amount')),  # 2 = 출금
                default=0
            )),
            # 당일 합계
            date_inc=Sum(Case(
                When(sort_id=1, deal_date=target_date, then=F('amount')),
                default=0
            )),
            date_out=Sum(Case(
                When(sort_id=2, deal_date=target_date, then=F('amount')),
                default=0
            ))
        ).annotate(
            balance=F('inc_sum') - F('out_sum')
        )

        if str(is_balance).lower() in ('true', '1'):
            result = result.exclude(balance=0)

        return Response(list(result))

    @action(detail=False, methods=['get'])
    def monthly_cashflow(self, request):
        """프로젝트 월별 캐시플로우 집계 (직불 계좌 기본 제외, transfer/cancel 분개 제외)"""
        project = request.query_params.get('project')
        p_id = _parse_int(project)
        if p_id is None:
            return Response(
                {'error': 'valid integer project parameter is required'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        raw_months = request.query_params.get('months')
        months = _parse_int(raw_months) if raw_months not in (None, '') else 6
        if months is None:
            return Response(
                {'error': 'months must be integer'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        months = max(1, min(months, 24))

        directpay = (
            request.query_params.get('direct')
            or request.query_params.get('bank_account__directpay')
            or '0'
        )
        include_directpay = str(directpay).lower() in ('i', 'true', '1')

        today = timezone.localdate()
        start_month = today.replace(day=1) - relativedelta(months=months - 1)
        end_date = date(today.year, today.month, calendar.monthrange(today.year, today.month)[1])

        buckets = {}
        month_keys = []
        for i in range(months):
            cur = start_month + relativedelta(months=i)
            ym = f'{cur.year:04d}-{cur.month:02d}'
            month_keys.append(ym)
            buckets[ym] = {
                'year_month': ym,
                'month_label': f'{cur.month}월',
                'income': 0,
                'expense': 0,
                'balance': 0,
            }

        user = request.user
        is_privileged = user.is_superuser or getattr(user, 'work_manager', False)
        if not is_privileged and p_id not in set(get_accessible_project_ids(user)):
            month_list = [buckets[k] for k in month_keys]
            return Response({
                'project': p_id,
                'months': month_list,
                'current_month': month_list[-1],
            })

        tx_qs = ProjectBankTransaction.objects.filter(
            project_id=p_id,
            deal_date__gte=start_month,
            deal_date__lte=end_date,
        ).exclude(
            project__issue_project__status='9'
        )
        if not include_directpay:
            tx_qs = tx_qs.filter(bank_account__directpay=False)

        tx_rows = list(tx_qs.values('transaction_id', 'deal_date', 'sort_id', 'amount'))
        tx_ids = [row['transaction_id'] for row in tx_rows if row['transaction_id']]

        excluded_by_tx = defaultdict(int)
        if tx_ids:
            excluded_entries = ProjectAccountingEntry.objects.filter(
                project_id=p_id,
                transaction_id__in=tx_ids,
                account__category__in=('transfer', 'cancel'),
            ).values('transaction_id').annotate(excluded_total=Sum('amount'))
            for row in excluded_entries:
                excluded_by_tx[row['transaction_id']] = row['excluded_total'] or 0

        for row in tx_rows:
            ym = row['deal_date'].strftime('%Y-%m')
            bucket = buckets.get(ym)
            if bucket is None:
                continue
            effective = max(0, (row['amount'] or 0) - excluded_by_tx.get(row['transaction_id'], 0))
            if row['sort_id'] == 1:
                bucket['income'] += effective
            elif row['sort_id'] == 2:
                bucket['expense'] += effective

        month_list = []
        for k in month_keys:
            b = buckets[k]
            b['balance'] = b['income'] - b['expense']
            month_list.append(b)

        return Response({
            'project': p_id,
            'months': month_list,
            'current_month': month_list[-1],
        })

    @action(detail=False, methods=['get'])
    def daily_transactions(self, request):
        """특정일 거래 내역 조회"""
        raw_date = request.query_params.get('date')
        target_date = _parse_iso_date(raw_date) if raw_date else timezone.localdate()
        if target_date is None:
            return Response({'error': 'date must be YYYY-MM-DD'}, status=status.HTTP_400_BAD_REQUEST)

        project = request.query_params.get('project')
        p_id = _parse_int(project)
        if p_id is None:
            return Response(
                {'error': 'valid integer project parameter is required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        transactions = list(self.get_queryset().filter(
            project_id=p_id,
            deal_date=target_date
        ).select_related(
            'bank_account', 'sort', 'creator'
        ).order_by('sort_id', 'created_at'))

        prefetch_project_transactions(transactions)

        serializer = ProjectBankTransactionSerializer(transactions, many=True)
        return Response({'results': serializer.data})

    @action(detail=False, methods=['get'])
    def last_deal(self, request):
        """최종 거래 일자 조회"""
        project = request.query_params.get('project')
        p_id = _parse_int(project)
        if p_id is None:
            return Response(
                {'error': 'valid integer project parameter is required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        last_transaction = self.get_queryset().filter(
            project_id=p_id
        ).order_by('-deal_date', '-created_at').first()

        if last_transaction:
            return Response({'results': [{'deal_date': last_transaction.deal_date}]})
        return Response({'results': []})


# ============================================
# Accounting Entry ViewSets
# ============================================


class BankTransactionPreloadMixin:
    """
    AccountingEntry 목록 조회 시 related BankTransaction을 단일 쿼리로 preload합니다.

    AccountingEntry는 transaction_id(UUID)로 BankTransaction과 느슨하게 연결되어 있어
    Django의 prefetch_related를 사용할 수 없으므로 수동 매핑 방식을 사용합니다.
    """
    bank_transaction_model = None  # 하위 클래스에서 지정

    def preload_bank_transactions(self, instances):
        if not self.bank_transaction_model:
            return
        tx_ids = [inst.transaction_id for inst in instances if inst.transaction_id]
        if not tx_ids:
            return
        db = self.get_queryset().db or 'default'
        tx_map = {
            tx.transaction_id: tx
            for tx in self.bank_transaction_model.objects.using(db)
            .filter(transaction_id__in=tx_ids)
            .select_related('sort')
        }
        for inst in instances:
            inst._related_transaction = tx_map.get(inst.transaction_id)

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            self.preload_bank_transactions(page)
            return self.get_paginated_response(self.get_serializer(page, many=True).data)
        instances = list(queryset)
        self.preload_bank_transactions(instances)
        return Response(self.get_serializer(instances, many=True).data)


class CompanyAccountingEntryFilterSet(FilterSet):
    """본사 회계 분개 필터셋"""
    transaction_id = UUIDFilter(field_name='transaction_id', lookup_expr='exact')

    class Meta:
        model = CompanyAccountingEntry
        fields = ('company', 'account', 'affiliate',
                  'evidence_type', 'transaction_id')


class CompanyAccountingEntryViewSet(BankTransactionPreloadMixin, viewsets.ModelViewSet):
    """본사 회계 분개 ViewSet"""
    queryset = CompanyAccountingEntry.objects.select_related(
        'company', 'account', 'account__parent', 'account__parent__parent', 'account__parent__parent__parent',
        'affiliate', 'affiliate__company', 'affiliate__project',
    ).all()
    serializer_class = CompanyAccountingEntrySerializer
    permission_classes = (permissions.IsAuthenticated, HqProjectModulePermission)
    pagination_class = PageNumberPaginationFifteen
    filterset_class = CompanyAccountingEntryFilterSet
    search_fields = ('account__code', 'trader')
    ordering = ['-created_at']
    bank_transaction_model = CompanyBankTransaction

    @property
    def required_permission(self):
        return {
            'list': 'hq.ledger.read',
            'retrieve': 'hq.ledger.read',
            'create': 'hq.ledger.create',
            'update': 'hq.ledger.update',
            'partial_update': 'hq.ledger.update',
            'destroy': 'hq.ledger.delete',
        }.get(self.action, 'hq.ledger.read')

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().exclude(company_id__in=get_locked_hq_company_ids())
        if user.is_superuser:
            return qs
        return qs.filter(company_id__in=get_company_ids_with_permission(user, 'hq.ledger.read'))

    def _check_company_entry_settlement_lock(self, company_id, deal_date, action_label, is_only_account_change=False):
        if is_only_account_change or not company_id or not deal_date:
            return
        try:
            cal = CompanyLedgerCalculation.objects.get(company_id=company_id)
            if cal.calculated and deal_date <= cal.calculated:
                if not has_company_ledger_manage_perm(self.request.user, company_id):
                    raise serializers.ValidationError(f'정산 마감일({cal.calculated}) 이전의 분개는 {action_label}할 수 없습니다.')
        except CompanyLedgerCalculation.DoesNotExist:
            pass

    def _validate_company_access_and_tx(self, company_id, tx_id, required_perm='hq.ledger.read'):
        user = self.request.user
        if company_id and company_id not in get_company_ids_with_permission(user, required_perm):
            raise PermissionDenied('해당 회사의 회계 분개를 생성/수정할 권한이 없습니다.')
        if not tx_id:
            raise serializers.ValidationError({'transaction_id': '은행 거래 ID가 필수입니다.'})
        tx = CompanyBankTransaction.objects.filter(transaction_id=tx_id).first()
        if tx is None:
            raise serializers.ValidationError({'transaction_id': '존재하지 않는 은행 거래 ID입니다.'})
        if company_id and tx.company_id != company_id:
            raise serializers.ValidationError({
                'transaction_id': '지정된 은행 거래의 소속 회사와 회계 분개의 소속 회사가 일치하지 않습니다.'
            })
        return tx

    def perform_create(self, serializer):
        company = serializer.validated_data.get('company')
        company_id = company.pk if hasattr(company, 'pk') else company
        tx_id = serializer.validated_data.get('transaction_id')
        tx = self._validate_company_access_and_tx(company_id, tx_id, required_perm='hq.ledger.create')
        deal_date = tx.deal_date if tx else None
        self._check_company_entry_settlement_lock(company_id, deal_date, '생성')
        _save_serializer(serializer)

    def perform_update(self, serializer):
        instance = serializer.instance
        vdata = serializer.validated_data
        target_company = vdata.get('company', instance.company)
        target_company_id = target_company.pk if hasattr(target_company, 'pk') else target_company
        target_tx_id = vdata.get('transaction_id', instance.transaction_id)
        target_tx = self._validate_company_access_and_tx(target_company_id, target_tx_id, required_perm='hq.ledger.update')

        old_deal_date = instance.related_transaction.deal_date if instance.related_transaction else None
        new_deal_date = target_tx.deal_date if target_tx else old_deal_date

        important_changed = any(
            (k in vdata and getattr(instance, k) != vdata[k])
            for k in ('amount', 'trader', 'evidence_type', 'affiliate', 'transaction_id', 'company')
        )
        account_changed = 'account' in vdata and instance.account != vdata['account']
        is_only_account_change = (not important_changed) and account_changed
        self._check_company_entry_settlement_lock(
            instance.company_id, old_deal_date, '수정', is_only_account_change=is_only_account_change
        )
        if (target_company_id, new_deal_date) != (instance.company_id, old_deal_date):
            self._check_company_entry_settlement_lock(
                target_company_id, new_deal_date, '수정', is_only_account_change=is_only_account_change
            )
        _save_serializer(serializer)

    def perform_destroy(self, instance):
        deal_date = instance.related_transaction.deal_date if instance.related_transaction else None
        self._check_company_entry_settlement_lock(instance.company_id, deal_date, '삭제')
        instance.delete()


class ProjectAccountingEntryFilterSet(FilterSet):
    """프로젝트 회계 분개 필터셋"""
    transaction_id = UUIDFilter(field_name='transaction_id', lookup_expr='exact')

    class Meta:
        model = ProjectAccountingEntry
        fields = ('project', 'account', 'contract', 'contractor', 'evidence_type', 'transaction_id')


class ProjectAccountingEntryViewSet(BankTransactionPreloadMixin, viewsets.ModelViewSet):
    """프로젝트 회계 분개 ViewSet"""
    queryset = ProjectAccountingEntry.objects.select_related(
        'project', 'account', 'account__parent', 'account__parent__parent', 'account__parent__parent__parent',
        'contract', 'contract__contractor', 'contractor', 'contract_payment', 'contract_payment__contract',
    ).all()
    serializer_class = ProjectAccountingEntrySerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationFifteen
    filterset_class = ProjectAccountingEntryFilterSet
    search_fields = ('account__code', 'trader', 'project__name')
    ordering = ['-created_at']
    bank_transaction_model = ProjectBankTransaction

    @property
    def required_permission(self):
        return {
            'list': 'ledger.read',
            'retrieve': 'ledger.read',
            'create': 'ledger.create',
            'update': 'ledger.update',
            'partial_update': 'ledger.update',
            'destroy': 'ledger.delete',
        }.get(self.action, 'ledger.read')

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().exclude(project__issue_project__status='9')
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user))

    def _check_project_entry_settlement_lock(self, project_id, deal_date, action_label, is_only_account_change=False):
        if is_only_account_change or not project_id or not deal_date:
            return
        try:
            cal = ProjectLedgerCalculation.objects.get(project_id=project_id)
            if cal.calculated and deal_date <= cal.calculated:
                user = self.request.user
                has_manage = user.is_superuser or getattr(user, 'work_manager', False)
                if not has_manage:
                    try:
                        from project.models import Project
                        prj = Project.objects.select_related('issue_project').get(pk=project_id)
                        if hasattr(prj, 'issue_project') and prj.issue_project:
                            user_perms = set(prj.issue_project.get_user_permissions(user))
                            if 'ledger.manage' in user_perms:
                                has_manage = True
                    except Exception:
                        pass
                if not has_manage:
                    raise serializers.ValidationError(f'정산 마감일({cal.calculated}) 이전의 분개는 {action_label}할 수 없습니다.')
        except ProjectLedgerCalculation.DoesNotExist:
            pass

    def _validate_project_access_and_tx(self, project_id, tx_id, required_perm='ledger.read'):
        user = self.request.user
        if project_id and not (user.is_superuser or getattr(user, 'work_manager', False)):
            if project_id not in get_accessible_project_ids(user, required_perm):
                raise PermissionDenied('해당 프로젝트의 회계 분개를 생성/수정할 권한이 없습니다.')
        if not tx_id:
            raise serializers.ValidationError({'transaction_id': '은행 거래 ID가 필수입니다.'})
        tx = ProjectBankTransaction.objects.filter(transaction_id=tx_id).first()
        if tx is None:
            raise serializers.ValidationError({'transaction_id': '존재하지 않는 은행 거래 ID입니다.'})
        if project_id and tx.project_id != project_id:
            raise serializers.ValidationError({
                'transaction_id': '지정된 은행 거래의 소속 프로젝트와 회계 분개의 소속 프로젝트가 일치하지 않습니다.'
            })
        return tx

    def perform_create(self, serializer):
        project = serializer.validated_data.get('project')
        project_id = project.pk if hasattr(project, 'pk') else project
        tx_id = serializer.validated_data.get('transaction_id')
        tx = self._validate_project_access_and_tx(project_id, tx_id, required_perm='ledger.create')
        deal_date = tx.deal_date if tx else None
        self._check_project_entry_settlement_lock(project_id, deal_date, '생성')
        _save_serializer(serializer)

    def perform_update(self, serializer):
        instance = serializer.instance
        vdata = serializer.validated_data
        target_project = vdata.get('project', instance.project)
        target_project_id = target_project.pk if hasattr(target_project, 'pk') else target_project
        target_tx_id = vdata.get('transaction_id', instance.transaction_id)
        target_tx = self._validate_project_access_and_tx(target_project_id, target_tx_id, required_perm='ledger.update')

        old_deal_date = instance.related_transaction.deal_date if instance.related_transaction else None
        new_deal_date = target_tx.deal_date if target_tx else old_deal_date

        important_changed = any(
            (k in vdata and getattr(instance, k) != vdata[k])
            for k in ('amount', 'trader', 'evidence_type', 'contract', 'contractor', 'transaction_id', 'project')
        )
        account_changed = 'account' in vdata and instance.account != vdata['account']
        is_only_account_change = (not important_changed) and account_changed
        if (
            account_changed
            and instance.account
            and vdata['account'].is_payment != instance.account.is_payment
        ):
            is_only_account_change = False
        self._check_project_entry_settlement_lock(
            instance.project_id, old_deal_date, '수정', is_only_account_change=is_only_account_change
        )
        if (target_project_id, new_deal_date) != (instance.project_id, old_deal_date):
            self._check_project_entry_settlement_lock(
                target_project_id, new_deal_date, '수정', is_only_account_change=is_only_account_change
            )
        _save_serializer(serializer)

    def perform_destroy(self, instance):
        deal_date = instance.related_transaction.deal_date if instance.related_transaction else None
        self._check_project_entry_settlement_lock(instance.project_id, deal_date, '삭제')
        instance.delete()


# ============================================
# Composite Transaction ViewSets
# ============================================

class CompanyCompositeTransactionViewSet(viewsets.ViewSet):
    """
    본사 복합 거래 ViewSet

    은행 거래와 회계 분개를 한 번에 생성/수정/관리합니다.
    프론트엔드 거래 관리 UI에서 사용합니다.
    """
    permission_classes = (permissions.IsAuthenticated, HqProjectModulePermission)

    @property
    def required_permission(self):
        return {
            'create': 'hq.ledger.create',
            'update': 'hq.ledger.update',
            'partial_update': 'hq.ledger.update',
            'destroy': 'hq.ledger.delete',
        }.get(self.action, 'hq.ledger.read')

    def _get_bank_transaction(self, request, pk, required_perm='hq.ledger.read'):
        """[C-1] 잠금 HQ 제외 및 회사 권한 RLS가 적용된 은행 거래 조회"""
        pk_int = _parse_int(pk)
        if pk_int is None:
            return None
        qs = CompanyBankTransaction.objects.exclude(company_id__in=get_locked_hq_company_ids())
        if not request.user.is_superuser:
            qs = qs.filter(company_id__in=get_company_ids_with_permission(request.user, required_perm))
        try:
            return qs.get(pk=pk_int)
        except CompanyBankTransaction.DoesNotExist:
            return None

    def create(self, request):
        """본사 거래 생성 (은행거래 + 회계분개)"""
        company_id = request.data.get('company')
        if company_id is not None and company_id != '':
            c_id_int = _parse_int(company_id)
            if c_id_int is None:
                return Response({'detail': '유효하지 않은 회사 식별자입니다.'}, status=status.HTTP_400_BAD_REQUEST)
            if c_id_int not in get_company_ids_with_permission(request.user, 'hq.ledger.create'):
                return Response({'detail': '해당 회사의 거래를 생성할 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = CompanyCompositeTransactionSerializer(
            data=request.data,
            context={'request': request}
        )
        if serializer.is_valid():
            try:
                result = serializer.save(creator=request.user)
            except DjangoValidationError as e:
                return Response(as_serializer_error(e), status=status.HTTP_400_BAD_REQUEST)
            return Response({
                'bank_transaction': CompanyBankTransactionSerializer(result['bank_transaction']).data,
                'accounting_entries': CompanyAccountingEntrySerializer(result['accounting_entries'], many=True).data,
            }, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def update(self, request, pk=None):
        """본사 거래 수정 (은행거래 + 회계분개)"""
        bank_transaction = self._get_bank_transaction(request, pk, required_perm='hq.ledger.update')
        if not bank_transaction:
            return Response({'error': '거래를 찾을 수 없습니다.'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, bank_transaction)

        serializer = CompanyCompositeTransactionSerializer(
            instance=bank_transaction,
            data=request.data,
            context={'request': request}
        )
        if serializer.is_valid():
            try:
                result = serializer.save()
            except DjangoValidationError as e:
                return Response(as_serializer_error(e), status=status.HTTP_400_BAD_REQUEST)
            return Response({
                'bank_transaction': CompanyBankTransactionSerializer(result['bank_transaction']).data,
                'accounting_entries': CompanyAccountingEntrySerializer(result['accounting_entries'], many=True).data,
            }, status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def partial_update(self, request, pk=None):
        """본사 거래 부분 수정 (은행거래 + 회계분개)"""
        bank_transaction = self._get_bank_transaction(request, pk, required_perm='hq.ledger.update')
        if not bank_transaction:
            return Response({'error': '거래를 찾을 수 없습니다.'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, bank_transaction)

        serializer = CompanyCompositeTransactionSerializer(
            instance=bank_transaction,
            data=request.data,
            partial=True,
            context={'request': request}
        )
        if serializer.is_valid():
            try:
                result = serializer.save()
            except DjangoValidationError as e:
                return Response(as_serializer_error(e), status=status.HTTP_400_BAD_REQUEST)
            return Response({
                'bank_transaction': CompanyBankTransactionSerializer(result['bank_transaction']).data,
                'accounting_entries': CompanyAccountingEntrySerializer(result['accounting_entries'], many=True).data,
            }, status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def destroy(self, request, pk=None):
        """본사 거래 삭제 (은행거래 + 회계분개 일괄 삭제, 원자적 잠금 검증)"""
        bank_transaction = self._get_bank_transaction(request, pk, required_perm='hq.ledger.delete')
        if not bank_transaction:
            return Response({'error': '거래를 찾을 수 없습니다.'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, bank_transaction)

        with db_transaction.atomic(using='default'):
            locked_tx = CompanyBankTransaction.objects.using('default').select_for_update().filter(
                pk=bank_transaction.pk
            ).first()
            if not locked_tx:
                return Response({'error': '거래를 찾을 수 없습니다.'}, status=status.HTTP_404_NOT_FOUND)

            transaction_id = locked_tx.transaction_id

            # 정산 마감일 검증 (본사 보안 격리 + 회사 스코프)
            try:
                cal = CompanyLedgerCalculation.objects.using('default').get(company_id=locked_tx.company_id)
                if cal.calculated and locked_tx.deal_date <= cal.calculated:
                    if not has_company_ledger_manage_perm(request.user, locked_tx.company_id):
                        return Response(
                            {'detail': f'정산 마감일({cal.calculated}) 이전의 거래는 삭제할 수 없습니다.'},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
            except CompanyLedgerCalculation.DoesNotExist:
                pass

            deleted_entries_count, _ = CompanyAccountingEntry.objects.using('default').filter(
                company_id=locked_tx.company_id,
                transaction_id=transaction_id,
            ).delete()
            locked_tx.delete(using='default')

        return Response({
            'message': '거래가 삭제되었습니다.',
            'transaction_id': str(transaction_id),
            'deleted_entries': deleted_entries_count
        }, status=status.HTTP_204_NO_CONTENT)


class ProjectCompositeTransactionViewSet(viewsets.ViewSet):
    """
    프로젝트 복합 거래 ViewSet

    은행 거래, 회계 분개, 계약 결제를 한 번에 생성/수정/관리합니다.
    프론트엔드 거래 관리 UI에서 사용합니다.
    """
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)

    @property
    def required_permission(self):
        return {
            'create': ('ledger.create', 'payment.create'),
            'update': ('ledger.update', 'payment.update'),
            'partial_update': ('ledger.update', 'payment.update'),
            'destroy': ('ledger.delete', 'payment.delete'),
        }.get(self.action, ('ledger.read', 'payment.read'))

    @staticmethod
    def _has_project_perm(request, project_id, perm_code: str) -> bool:
        user = request.user
        if user.is_superuser or getattr(user, 'work_manager', False):
            return True
        issue_project = IbsModulePermission._resolve_project_issue_project(project_id, request)
        if not issue_project:
            return False
        return perm_code in set(issue_project.get_user_permissions(user))

    @staticmethod
    def _to_int(val):
        try:
            return int(val)
        except (ValueError, TypeError):
            return None

    def _check_payment_scoped_write(self, request, action_name, project_id, data=None, bank_transaction=None, partial=False):
        """
        ledger.<action> 권한 없이 payment.<action> 권한만으로 복합거래 API를 호출하는 경우,
        입금(sort=1) 및 수납계정(is_payment=True) 분개 범위로 엄격히 제한합니다.
        """
        if self._has_project_perm(request, project_id, f'ledger.{action_name}'):
            return None

        if not self._has_project_perm(request, project_id, f'payment.{action_name}'):
            return Response({'detail': '이 작업을 수행할 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        if action_name == 'create':
            data = data or {}
            if 'sort' in data and get_bank_sort_direction(self._to_int(data.get('sort'))) != 'deposit':
                return Response(
                    {'detail': '일반 입출금 거래 등록은 원장 등록 권한(ledger.create)이 필요합니다.'},
                    status=status.HTTP_403_FORBIDDEN,
                )
            entries_data = data.get('accounting_entries')
            if isinstance(entries_data, list):
                if len(entries_data) == 0:
                    return Response(
                        {'detail': '수납 분개 항목이 없는 은행 거래 등록은 원장 등록 권한(ledger.create)이 필요합니다.'},
                        status=status.HTTP_403_FORBIDDEN,
                    )
                acc_ids = [self._to_int(e.get('account')) for e in entries_data if isinstance(e, dict) and e.get('account') is not None]
                non_payment_exists = ProjectAccount.objects.filter(pk__in=[a for a in acc_ids if a is not None], is_payment=False).exists()
                if non_payment_exists:
                    return Response(
                        {'detail': '비수납 계정 분개 등록은 원장 등록 권한(ledger.create)이 필요합니다.'},
                        status=status.HTTP_403_FORBIDDEN,
                    )
            return None

        if action_name == 'update':
            data = data or {}
            current_sort_dir = get_bank_sort_direction(bank_transaction.sort if bank_transaction.sort_id else None)
            if current_sort_dir != 'deposit' or (
                'sort' in data and get_bank_sort_direction(self._to_int(data.get('sort'))) != 'deposit'
            ):
                return Response(
                    {'detail': '수납(입금) 이외의 거래 수정은 원장 수정 권한(ledger.update)이 필요합니다.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

            existing_entries = {
                e.pk: e for e in ProjectAccountingEntry.objects.filter(
                    transaction_id=bank_transaction.transaction_id
                ).select_related('account')
            }
            non_payment_entries = {
                pk: e for pk, e in existing_entries.items()
                if not (e.account and e.account.is_payment)
            }

            if non_payment_entries and (
                ('bank_account' in data and self._to_int(data.get('bank_account')) != bank_transaction.bank_account_id)
                or ('deal_date' in data and str(data.get('deal_date')) != str(bank_transaction.deal_date))
                or ('amount' in data and self._to_int(data.get('amount')) != bank_transaction.amount)
                or ('content' in data and (data.get('content') or '') != (bank_transaction.content or ''))
                or ('note' in data and (data.get('note') or '') != (bank_transaction.note or ''))
            ):
                return Response(
                    {'detail': '비수납 분개가 포함된 거래의 은행 거래 정보 변경은 원장 수정 권한(ledger.update)이 필요합니다.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

            entries_data = data.get('accounting_entries')
            if isinstance(entries_data, list):
                if not partial and non_payment_entries:
                    incoming_pks = {
                        self._to_int(e.get('pk')) for e in entries_data
                        if isinstance(e, dict) and e.get('pk') is not None
                    }
                    if not set(non_payment_entries.keys()).issubset(incoming_pks):
                        return Response(
                            {'detail': '비수납 분개 삭제는 원장 수정 권한(ledger.update)이 필요합니다.'},
                            status=status.HTTP_403_FORBIDDEN,
                        )

                incoming_acc_ids = set()
                for entry_data in entries_data:
                    if not isinstance(entry_data, dict):
                        continue
                    entry_pk = self._to_int(entry_data.get('pk')) if entry_data.get('pk') is not None else None
                    if entry_pk and entry_pk in non_payment_entries:
                        existing = non_payment_entries[entry_pk]
                        if (
                            ('account' in entry_data and self._to_int(entry_data.get('account')) != existing.account_id)
                            or ('amount' in entry_data and self._to_int(entry_data.get('amount')) != existing.amount)
                            or ('trader' in entry_data and (entry_data.get('trader') or '') != (existing.trader or ''))
                            or ('evidence_type' in entry_data and entry_data.get('evidence_type') != existing.evidence_type)
                            or ('contract' in entry_data and self._to_int(entry_data.get('contract')) != existing.contract_id)
                            or ('contractor' in entry_data and self._to_int(entry_data.get('contractor')) != existing.contractor_id)
                        ):
                            return Response(
                                {'detail': '비수납 분개 변경은 원장 수정 권한(ledger.update)이 필요합니다.'},
                                status=status.HTTP_403_FORBIDDEN,
                            )
                    elif 'account' in entry_data:
                        if entry_data.get('account') is None:
                            return Response(
                                {'detail': '비수납 분개 변경은 원장 수정 권한(ledger.update)이 필요합니다.'},
                                status=status.HTTP_403_FORBIDDEN,
                            )
                        acc_id = self._to_int(entry_data.get('account'))
                        if acc_id is not None:
                            incoming_acc_ids.add(acc_id)

                if incoming_acc_ids and ProjectAccount.objects.filter(pk__in=incoming_acc_ids, is_payment=False).exists():
                    return Response(
                        {'detail': '비수납 계정 분개 수정은 원장 수정 권한(ledger.update)이 필요합니다.'},
                        status=status.HTTP_403_FORBIDDEN,
                    )
            return None

        if action_name == 'delete':
            has_non_payment = ProjectAccountingEntry.objects.filter(
                transaction_id=bank_transaction.transaction_id
            ).exclude(account__is_payment=True).exists()
            current_sort_dir = get_bank_sort_direction(bank_transaction.sort if bank_transaction.sort_id else None)
            if current_sort_dir != 'deposit' or has_non_payment:
                return Response(
                    {'detail': '일반 회계 분개가 포함된 거래 삭제는 원장 삭제 권한(ledger.delete)이 필요합니다.'},
                    status=status.HTTP_403_FORBIDDEN,
                )
            return None

        return None

    def create(self, request):
        """프로젝트 거래 생성 (은행거래 + 회계분개 + 계약결제)"""
        project_id = request.data.get('project')
        if project_id:
            try:
                p_id = int(project_id)
            except (ValueError, TypeError):
                return Response({'detail': '유효하지 않은 프로젝트 식별자입니다.'}, status=status.HTTP_400_BAD_REQUEST)

            if not (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
                allowed_ids = set(get_accessible_project_ids(request.user, 'ledger.create')) | set(
                    get_accessible_project_ids(request.user, 'payment.create')
                )
                if p_id not in allowed_ids:
                    return Response({'detail': '해당 프로젝트에 대한 접근 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

            perm_error = self._check_payment_scoped_write(request, 'create', p_id, data=request.data)
            if perm_error:
                return perm_error

        serializer = ProjectCompositeTransactionSerializer(
            data=request.data,
            context={'request': request}
        )
        if serializer.is_valid():
            try:
                result = serializer.save(creator=request.user)  # creator를 serializer.save()로 전달
            except DjangoValidationError as e:
                return Response(as_serializer_error(e), status=status.HTTP_400_BAD_REQUEST)
            response_data = {
                'bank_transaction': ProjectBankTransactionSerializer(result['bank_transaction']).data,
                'accounting_entries': ProjectAccountingEntrySerializer(result['accounting_entries'], many=True).data,
            }
            # 계약 결제 정보가 있는 경우 포함
            if 'contract_payments' in result:
                response_data['contract_payments'] = [
                    {'pk': cp.pk, 'contract': cp.contract_id, 'installment_order': cp.installment_order_id, }
                    for cp in result['contract_payments']]
            return Response(response_data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def _get_bank_transaction(self, request, pk, perm_prefix):
        pk_int = _parse_int(pk)
        if pk_int is None:
            return None
        qs = ProjectBankTransaction.objects.exclude(project__issue_project__status='9')
        if not (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
            allowed_ids = set(get_accessible_project_ids(request.user, f'ledger.{perm_prefix}')) | set(
                get_accessible_project_ids(request.user, f'payment.{perm_prefix}')
            )
            qs = qs.filter(project_id__in=allowed_ids)
        try:
            return qs.get(pk=pk_int)
        except ProjectBankTransaction.DoesNotExist:
            return None

    def update(self, request, pk=None):
        """프로젝트 거래 수정 (은행거래 + 회계분개 + 계약결제)"""
        bank_transaction = self._get_bank_transaction(request, pk, 'update')
        if not bank_transaction:
            return Response({'error': '거래를 찾을 수 없습니다.'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, bank_transaction)
        perm_error = self._check_payment_scoped_write(
            request, 'update', bank_transaction.project_id, data=request.data, bank_transaction=bank_transaction, partial=False
        )
        if perm_error:
            return perm_error

        serializer = ProjectCompositeTransactionSerializer(
            instance=bank_transaction,
            data=request.data,
            context={'request': request}
        )
        if serializer.is_valid():
            try:
                result = serializer.save()
            except DjangoValidationError as e:
                return Response(as_serializer_error(e), status=status.HTTP_400_BAD_REQUEST)
            response_data = {
                'bank_transaction': ProjectBankTransactionSerializer(result['bank_transaction']).data,
                'accounting_entries': ProjectAccountingEntrySerializer(result['accounting_entries'], many=True).data,
            }
            if 'contract_payments' in result:
                response_data['contract_payments'] = [
                    {'pk': cp.pk, 'contract': cp.contract_id, 'installment_order': cp.installment_order_id, } for cp in
                    result['contract_payments']]
            return Response(response_data, status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def partial_update(self, request, pk=None):
        """프로젝트 거래 부분 수정 (은행거래 + 회계분개 + 계약결제)"""
        bank_transaction = self._get_bank_transaction(request, pk, 'update')
        if not bank_transaction:
            return Response({'error': '거래를 찾을 수 없습니다.'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, bank_transaction)
        perm_error = self._check_payment_scoped_write(
            request, 'update', bank_transaction.project_id, data=request.data, bank_transaction=bank_transaction, partial=True
        )
        if perm_error:
            return perm_error

        serializer = ProjectCompositeTransactionSerializer(
            instance=bank_transaction,
            data=request.data,
            partial=True,
            context={'request': request}
        )
        if serializer.is_valid():
            try:
                result = serializer.save()
            except DjangoValidationError as e:
                return Response(as_serializer_error(e), status=status.HTTP_400_BAD_REQUEST)
            response_data = {
                'bank_transaction': ProjectBankTransactionSerializer(result['bank_transaction']).data,
                'accounting_entries': ProjectAccountingEntrySerializer(result['accounting_entries'], many=True).data,
            }
            if 'contract_payments' in result:
                response_data['contract_payments'] = [
                    {'pk': cp.pk, 'contract': cp.contract_id, 'installment_order': cp.installment_order_id, } for cp in
                    result['contract_payments']]
            return Response(response_data, status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def destroy(self, request, pk=None):
        """프로젝트 거래 삭제 (은행거래 + 회계분개 + 계약결제 일괄 삭제, 원자적 잠금 검증)"""
        bank_transaction = self._get_bank_transaction(request, pk, 'delete')
        if not bank_transaction:
            return Response({'error': '거래를 찾을 수 없습니다.'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, bank_transaction)
        perm_error = self._check_payment_scoped_write(
            request, 'delete', bank_transaction.project_id, bank_transaction=bank_transaction
        )
        if perm_error:
            return perm_error

        with db_transaction.atomic(using='default'):
            locked_tx = ProjectBankTransaction.objects.using('default').select_for_update().filter(
                pk=bank_transaction.pk
            ).first()
            if not locked_tx:
                return Response({'error': '거래를 찾을 수 없습니다.'}, status=status.HTTP_404_NOT_FOUND)

            transaction_id = locked_tx.transaction_id

            try:
                cal = ProjectLedgerCalculation.objects.using('default').get(project_id=locked_tx.project_id)
                if cal.calculated and locked_tx.deal_date <= cal.calculated:
                    user = request.user
                    has_manage_perm = user.is_superuser or getattr(user, 'work_manager', False)
                    if not has_manage_perm:
                        try:
                            from project.models import Project
                            prj = Project.objects.select_related('issue_project').get(pk=locked_tx.project_id)
                            if hasattr(prj, 'issue_project') and prj.issue_project:
                                user_perms = set(prj.issue_project.get_user_permissions(user))
                                if 'ledger.manage' in user_perms:
                                    has_manage_perm = True
                        except Exception:
                            pass

                    if not has_manage_perm:
                        return Response(
                            {'detail': f'정산 마감일({cal.calculated}) 이전의 거래는 삭제할 수 없습니다.'},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
            except ProjectLedgerCalculation.DoesNotExist:
                pass

            deleted_entries_count, _ = ProjectAccountingEntry.objects.using('default').filter(
                project_id=locked_tx.project_id,
                transaction_id=transaction_id,
            ).delete()
            locked_tx.delete(using='default')

        return Response({
            'message': '거래가 삭제되었습니다.',
            'transaction_id': str(transaction_id),
            'deleted_entries': deleted_entries_count
        }, status=status.HTTP_204_NO_CONTENT)


# ============================================
# Calculation ViewSets
# ============================================


class CompanyLedgerCalculationViewSet(viewsets.ModelViewSet):
    """본사 원장 정산 ViewSet"""
    queryset = CompanyLedgerCalculation.objects.select_related('company', 'creator')
    serializer_class = CompanyLedgerCalculationSerializer
    permission_classes = (permissions.IsAuthenticated, HqProjectModulePermission)
    pagination_class = PageNumberPaginationFifty
    filterset_fields = ('company',)

    @property
    def required_permission(self):
        return 'hq.ledger.read' if self.action in ('list', 'retrieve') else 'hq.ledger.manage'

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().exclude(company_id__in=get_locked_hq_company_ids())
        if user.is_superuser:
            return qs
        return qs.filter(company_id__in=get_company_ids_with_permission(user, 'hq.ledger.read'))

    def perform_create(self, serializer):
        _save_serializer(serializer, creator=self.request.user)

    def perform_update(self, serializer):
        _save_serializer(serializer)


class CompanyLedgerLastDealDateViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """본사 최종 거래 일자 ViewSet (슬라이스 QuerySet 오류 방지를 위해 list()에서 슬라이스)"""
    queryset = CompanyBankTransaction.objects.all()
    serializer_class = CompanyLedgerLastDealDateSerializer
    permission_classes = (permissions.IsAuthenticated, HqProjectModulePermission)
    filter_backends = []

    @property
    def required_permission(self):
        return 'hq.ledger.read'

    def get_queryset(self):
        user = self.request.user
        qs = CompanyBankTransaction.objects.exclude(company_id__in=get_locked_hq_company_ids())
        if not user.is_superuser:
            qs = qs.filter(company_id__in=get_company_ids_with_permission(user, 'hq.ledger.read'))
        return qs

    def list(self, request, *args, **kwargs):
        qs = self.get_queryset()
        company = request.query_params.get('company')
        if company:
            c_id = _parse_int(company)
            if c_id is None:
                return Response({'error': 'company must be integer'}, status=status.HTTP_400_BAD_REQUEST)
            qs = qs.filter(company_id=c_id)
        rows = list(qs.order_by('-deal_date', '-created_at')[:1])
        page = self.paginate_queryset(rows)
        if page is not None:
            return self.get_paginated_response(self.get_serializer(page, many=True).data)
        return Response(self.get_serializer(rows, many=True).data)


class ProjectLedgerCalculationViewSet(viewsets.ModelViewSet):
    """프로젝트 원장 정산 ViewSet"""
    queryset = ProjectLedgerCalculation.objects.select_related('project', 'creator')
    serializer_class = ProjectLedgerCalculationSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationFifty
    filterset_fields = ('project',)

    @property
    def required_permission(self):
        return 'ledger.read' if self.action in ('list', 'retrieve') else 'ledger.manage'

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().exclude(project__issue_project__status='9')
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user))

    def perform_create(self, serializer):
        _save_serializer(serializer, creator=self.request.user)

    def perform_update(self, serializer):
        _save_serializer(serializer)


class ProjectLedgerLastDealDateViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """프로젝트 최종 거래 일자 ViewSet (슬라이스 QuerySet 오류 방지를 위해 list()에서 슬라이스)"""
    queryset = ProjectBankTransaction.objects.all()
    serializer_class = ProjectLedgerLastDealDateSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filter_backends = []

    @property
    def required_permission(self):
        return 'ledger.read'

    def get_queryset(self):
        user = self.request.user
        qs = ProjectBankTransaction.objects.exclude(project__issue_project__status='9')
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            qs = qs.filter(project_id__in=get_accessible_project_ids(user))
        return qs

    def list(self, request, *args, **kwargs):
        qs = self.get_queryset()
        project = request.query_params.get('project')
        if project:
            p_id = _parse_int(project)
            if p_id is None:
                return Response({'error': 'project must be integer'}, status=status.HTTP_400_BAD_REQUEST)
            qs = qs.filter(project_id=p_id)
        rows = list(qs.order_by('-deal_date', '-created_at')[:1])
        page = self.paginate_queryset(rows)
        if page is not None:
            return self.get_paginated_response(self.get_serializer(page, many=True).data)
        return Response(self.get_serializer(rows, many=True).data)


