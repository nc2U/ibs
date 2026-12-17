import logging
import operator
from collections import defaultdict
from datetime import datetime
from functools import reduce

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, connection
from django.db.models import Count, Q, Sum
from django.db.utils import DataError
from django.utils import timezone
from django_filters import BooleanFilter, CharFilter, DateFilter
from django_filters.rest_framework import DjangoFilterBackend, FilterSet
from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.response import Response
from rest_framework.serializers import as_serializer_error

from _utils.contract_price import (
    build_project_pricing_context,
    get_contract_payment_plan,
    get_contract_price,
)
from apiV1.permissions._utils import (
    get_project_ids_with_permission,
    is_project_closed,
    is_project_locked,
)
from apiV1.permissions.auth_perms import IsProjectStaffOrReadOnly, permissions
from apiV1.permissions.ibs_perms import IbsModulePermission
from contract.models import Contract, ContractPrice, OrderGroup
from items.models import HouseUnit, KeyUnit, UnitType
from ledger.models import ProjectAccountingEntry, ProjectBankTransaction
from payment.models import (
    ContractPayment,
    DownPayment,
    InstallmentPaymentOrder,
    OverDueRule,
    PaymentPerInstallment,
    SalesPriceByGT,
)
from project.models import Project, ProjectIncBudget
from ..pagination import (
    PageNumberPaginationFifty,
    PageNumberPaginationOneHundred,
    PageNumberPaginationTen,
    PageNumberPaginationTwenty,
)
from ..serializers.payment import (
    ContractPaymentListSerializer,
    ContractPaymentSerializer,
    DownPaymentSerializer,
    InstallmentOrderSerializer,
    OverallSummarySerializer,
    OverDueRuleSerializer,
    PaymentPerInstallmentSerializer,
    PaymentStatusByUnitTypeSerializer,
    PaymentSummaryComponentSerializer,
    SalesPriceSerializer,
)

logger = logging.getLogger(__name__)

_MAX_BIGINT = 9_223_372_036_854_775_807

_CONFIG_READ_PERMS = ('payment.read', 'project.read', 'contract.read')
_STATUS_BY_UNIT_READ_PERMS = ('payment.read', 'contract.read')


def get_today_str():
    return timezone.localdate().strftime('%Y-%m-%d')


def _parse_int_id(raw_val):
    if raw_val is None or isinstance(raw_val, bool):
        return None
    try:
        parsed = int(raw_val)
    except (ValueError, TypeError):
        return None
    if not (1 <= parsed <= _MAX_BIGINT):
        return None
    return parsed


def _normalize_date_str(date_val, default_today: bool = False):
    """날짜 쿼리 파라미터 정규화 ('null', 'undefined', 빈 문자열 및 잘못된 형식 방어)"""
    if date_val is not None:
        s = str(date_val).strip()
        if s and s.lower() not in ('null', 'none', 'undefined'):
            try:
                datetime.strptime(s, '%Y-%m-%d')
                return s
            except ValueError:
                pass
    return get_today_str() if default_today else None


def get_accessible_project_ids(user, required_perm: str | tuple[str, ...] = 'payment.read'):
    """[RLS] 사용자가 특정 권한(단일/복수 허용)을 보유한 프로젝트 ID 목록 반환"""
    if isinstance(required_perm, (tuple, list, set, frozenset)):
        allowed = set()
        for perm_code in required_perm:
            allowed.update(get_project_ids_with_permission(user, perm_code))
        return list(allowed)
    return get_project_ids_with_permission(user, required_perm)


def _check_project_write_access(user, project_obj_or_id, perm: str | tuple[str, ...]):
    """생성/수정/삭제 시 잠금('9')·닫힘('2') 상태 및 프로젝트 권한(RLS)을 검증합니다."""
    if not project_obj_or_id:
        return
    if hasattr(project_obj_or_id, 'pk'):
        proj = project_obj_or_id
        project_id = proj.pk
        issue_project = getattr(proj, 'issue_project', None)
    else:
        project_id = _parse_int_id(project_obj_or_id)
        if project_id is None:
            raise ValidationError({'project': '유효하지 않은 프로젝트 ID입니다.'})
        proj = Project.objects.select_related('issue_project').filter(pk=project_id).first()
        issue_project = getattr(proj, 'issue_project', None) if proj else None

    if is_project_locked(issue_project) or is_project_closed(issue_project):
        raise PermissionDenied('잠금 또는 닫힘 상태의 프로젝트 데이터는 변경할 수 없습니다.')
    if user.is_superuser or getattr(user, 'work_manager', False):
        return
    if project_id not in get_accessible_project_ids(user, perm):
        raise PermissionDenied('해당 프로젝트에 대한 작업 권한이 없습니다.')


def _resolve_and_authorize_agg_project(request, required_perm: str | tuple[str, ...] = 'payment.read'):
    """집계 ViewSet 공통 프로젝트 파라미터 검증, 잠금 차단 및 RLS 검증"""
    raw_project = request.query_params.get('project')
    if not raw_project:
        return None, Response({'error': 'project parameter is required'}, status=400)
    project_id = _parse_int_id(raw_project)
    if project_id is None:
        return None, Response({'error': 'invalid project parameter'}, status=400)

    proj = Project.objects.select_related('issue_project').filter(pk=project_id).first()
    issue_project = getattr(proj, 'issue_project', None) if proj else None
    if is_project_locked(issue_project):
        return None, Response({'error': '잠금 보관된 프로젝트에는 접근할 수 없습니다.'}, status=403)

    user = request.user
    if not (user.is_superuser or getattr(user, 'work_manager', False)):
        if project_id not in get_accessible_project_ids(user, required_perm):
            return None, Response({'error': '해당 프로젝트에 대한 열람 권한이 없습니다.'}, status=403)

    return project_id, None


class _PaymentModelViewSetHardeningMixin:
    """7개 수납 ModelViewSet 공통: 잠금('9') 제외, 다중 권한 RLS, 닫힘/잠금 쓰기 차단, ValidationError/IntegrityError 400 변환"""

    project_lookup = 'project'
    read_perms: str | tuple[str, ...] = _CONFIG_READ_PERMS
    create_perms: str | tuple[str, ...] = ('payment.create', 'project.update')
    update_perms: str | tuple[str, ...] = ('payment.update', 'project.update')
    delete_perms: str | tuple[str, ...] = ('payment.delete', 'project.update')

    @property
    def required_permission(self):
        return {
            'list': self.read_perms,
            'retrieve': self.read_perms,
            'create': self.create_perms,
            'update': self.update_perms,
            'partial_update': self.update_perms,
            'destroy': self.delete_perms,
        }.get(self.action, self.read_perms)

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().exclude(**{f'{self.project_lookup}__issue_project__status': '9'})
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(**{f'{self.project_lookup}_id__in': get_accessible_project_ids(user, self.read_perms)})

    def _get_instance_project(self, instance):
        if hasattr(instance, 'project'):
            return instance.project
        if hasattr(instance, 'sales_price') and instance.sales_price:
            return instance.sales_price.project
        return None

    def _execute_save(self, serializer):
        try:
            serializer.save()
        except DjangoValidationError as exc:
            raise ValidationError(as_serializer_error(exc))
        except IntegrityError:
            raise ValidationError({'detail': '이미 등록되어 있거나 유효하지 않은 데이터입니다.'})

    def perform_create(self, serializer):
        target_proj = serializer.validated_data.get('project')
        if target_proj is None and 'sales_price' in serializer.validated_data:
            target_proj = serializer.validated_data['sales_price'].project
        _check_project_write_access(self.request.user, target_proj, self.create_perms)
        self._execute_save(serializer)

    def perform_update(self, serializer):
        target_proj = serializer.validated_data.get('project')
        if target_proj is None and 'sales_price' in serializer.validated_data:
            target_proj = serializer.validated_data['sales_price'].project
        if target_proj is None:
            target_proj = self._get_instance_project(serializer.instance)
        _check_project_write_access(self.request.user, target_proj, self.update_perms)
        self._execute_save(serializer)

    def perform_destroy(self, instance):
        target_proj = self._get_instance_project(instance)
        _check_project_write_access(self.request.user, target_proj, self.delete_perms)
        try:
            instance.delete()
        except DjangoValidationError as exc:
            raise ValidationError(as_serializer_error(exc))
        except IntegrityError:
            raise ValidationError({'detail': '참조 중인 데이터가 있어 삭제할 수 없습니다.'})


# Payment --------------------------------------------------------------------------


class InstallmentOrderFilterSet(FilterSet):
    pay_sort__in = CharFilter(method='filter_pay_sort_in', label='납부 종류 다중 선택')

    class Meta:
        model = InstallmentPaymentOrder
        fields = ['project', 'pay_sort']

    @staticmethod
    def filter_pay_sort_in(queryset, name, value):
        """
        pay_sort__in 파라미터로 다중 선택 필터링
        예: '?pay_sort__in=1,4,5,6,7'
        """
        if value:
            pay_sorts = [sort.strip() for sort in value.split(',') if sort.strip()]
            if pay_sorts:
                return queryset.filter(pay_sort__in=pay_sorts)
        return queryset


class InstallmentOrderViewSet(_PaymentModelViewSetHardeningMixin, viewsets.ModelViewSet):
    queryset = (
        InstallmentPaymentOrder.objects
        .select_related('project__issue_project')
        .prefetch_related('excluded_order_groups')
        .all()
    )
    serializer_class = InstallmentOrderSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_class = InstallmentOrderFilterSet
    search_fields = ('pay_name', 'alias_name')


class SalesPriceViewSet(_PaymentModelViewSetHardeningMixin, viewsets.ModelViewSet):
    queryset = SalesPriceByGT.objects.select_related(
        'project__issue_project', 'order_group', 'unit_type', 'unit_floor_type'
    ).all()
    serializer_class = SalesPriceSerializer
    pagination_class = PageNumberPaginationFifty
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filterset_fields = ('project', 'order_group', 'unit_type')


class PaymentPerInstallmentViewSet(_PaymentModelViewSetHardeningMixin, viewsets.ModelViewSet):
    project_lookup = 'sales_price__project'
    queryset = PaymentPerInstallment.objects.select_related(
        'sales_price__project__issue_project',
        'sales_price__order_group',
        'sales_price__unit_type',
        'sales_price__unit_floor_type',
        'pay_order',
    ).all()
    serializer_class = PaymentPerInstallmentSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationTwenty
    filterset_fields = (
        'sales_price', 'sales_price__project', 'sales_price__order_group',
        'sales_price__unit_type', 'pay_order',
    )


class DownPaymentViewSet(_PaymentModelViewSetHardeningMixin, viewsets.ModelViewSet):
    queryset = DownPayment.objects.select_related(
        'project__issue_project', 'order_group', 'unit_type'
    ).all()
    serializer_class = DownPaymentSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationTwenty
    filterset_fields = ('project', 'order_group', 'unit_type')


class OverDueRuleViewSet(_PaymentModelViewSetHardeningMixin, viewsets.ModelViewSet):
    queryset = OverDueRule.objects.select_related('project__issue_project').all()
    serializer_class = OverDueRuleSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationFifty
    filterset_fields = ('project',)


# Helper Functions for Unit Type Payment status calculations -----------------------

def get_commercial_fallback_amount(project_id, order_group_id, unit_type_id):
    """근린생활시설 전용 fallback 로직"""
    try:
        try:
            budget = ProjectIncBudget.objects.get(
                project_id=project_id,
                order_group_id=order_group_id,
                unit_type_id=unit_type_id,
            )
            if budget.budget and budget.budget > 0:
                return budget.budget
        except ProjectIncBudget.DoesNotExist:
            pass

        try:
            unit_type = UnitType.objects.get(pk=unit_type_id)
            if hasattr(unit_type, 'average_price') and unit_type.average_price and unit_type.average_price > 0:
                return unit_type.average_price
        except UnitType.DoesNotExist:
            pass

        return 0
    except Exception as e:
        logger.error(f"Error in get_commercial_fallback_amount: {e}")
        return 0


def get_sales_amount_by_unit_type(project_id, order_group_id, unit_type_id, project=None, default_og=None):
    """하위 호환용 단일 (order_group, unit_type) 매출액 조회"""
    rows = calculate_payment_status_by_unit_type_core(project_id, use_ledger_join=False)
    for item in rows:
        if item['order_group_id'] == order_group_id and item['unit_type_id'] == unit_type_id:
            return item['total_sales_amount']
    return 0


def get_contract_data_by_unit_type(project_id, order_group_id, unit_type_id):
    """하위 호환용 단일 (order_group, unit_type) 계약 현황 조회"""
    rows = calculate_payment_status_by_unit_type_core(project_id, use_ledger_join=False)
    for item in rows:
        if item['order_group_id'] == order_group_id and item['unit_type_id'] == unit_type_id:
            return {'contract_units': item['contract_units'], 'contract_amount': item['contract_amount']}
    return {'contract_units': 0, 'contract_amount': 0}


def get_paid_amount_by_unit_type(project_id, order_group_id, unit_type_id, date, use_ledger_join=False):
    """하위 호환용 단일 (order_group, unit_type) 실수납액 조회"""
    rows = calculate_payment_status_by_unit_type_core(project_id, date=date, use_ledger_join=use_ledger_join)
    for item in rows:
        if item['order_group_id'] == order_group_id and item['unit_type_id'] == unit_type_id:
            return item['paid_amount']
    return 0


def get_non_contract_amount_by_unit_type(project_id, order_group_id, unit_type_id, project=None, default_og=None):
    """하위 호환용 단일 (order_group, unit_type) 미계약 금액 조회"""
    rows = calculate_payment_status_by_unit_type_core(project_id, use_ledger_join=False)
    for item in rows:
        if item['order_group_id'] == order_group_id and item['unit_type_id'] == unit_type_id:
            return item['non_contract_amount']
    return 0


def get_non_contract_units_by_unit_type(project_id, order_group_id, unit_type_id, project=None, default_og=None):
    """하위 호환용 단일 (order_group, unit_type) 미계약 세대수 조회"""
    rows = calculate_payment_status_by_unit_type_core(project_id, use_ledger_join=False)
    for item in rows:
        if item['order_group_id'] == order_group_id and item['unit_type_id'] == unit_type_id:
            return item['non_contract_units']
    return 0


def calculate_payment_status_by_unit_type_core(project_id, date=None, use_ledger_join=False):
    """
    PaymentStatus 요약 현황 계산 코어 로직 (O(1) 배치 집계 + 공급가 불포함 제외 + 캐시 무효 폴백).
    """
    try:
        project = Project.objects.get(pk=project_id)
    except Project.DoesNotExist:
        logger.error(f"calculate_payment_status_by_unit_type_core: Project {project_id} not found")
        return []
    default_og = OrderGroup.get_default_for_project(project)
    default_og_id = default_og.pk if default_og else None
    normalized_date = _normalize_date_str(date, default_today=False)

    # 공급가 불포함(is_except_price=True) (type_sort, pay_time) 쌍 수집
    except_pairs = {
        (t_sort, str(pt))
        for t_sort, pt in InstallmentPaymentOrder.objects.filter(
            project_id=project_id, is_except_price=True
        ).values_list('type_sort', 'pay_time')
    }

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT pib.order_group_id,
                   og.name,
                   pib.unit_type_id,
                   ut.name,
                   ut.color,
                   pib.quantity,
                   pib.budget,
                   pib.average_price,
                   ut.sort
            FROM project_projectincbudget pib
                     INNER JOIN items_unittype ut ON pib.unit_type_id = ut.id
                     INNER JOIN contract_ordergroup og ON pib.order_group_id = og.id
            WHERE pib.project_id = %s
            ORDER BY pib.order_group_id, pib.unit_type_id
            """,
            [project_id],
        )
        rows = cursor.fetchall()

        if not rows:
            return []

        # 1. 유효 캐시 기반 계약별 payment_amounts 배치 집계
        cursor.execute(
            """
            SELECT c.order_group_id,
                   c.unit_type_id,
                   ut.sort,
                   j.key,
                   COALESCE(SUM(CAST(j.value AS BIGINT)), 0)
            FROM contract_contractprice cp
                     CROSS JOIN jsonb_each_text(cp.payment_amounts) AS j(key, value)
                     INNER JOIN contract_contract c ON cp.contract_id = c.id
                     INNER JOIN items_unittype ut ON c.unit_type_id = ut.id
            WHERE c.project_id = %s
              AND c.is_active = true
              AND cp.is_cache_valid = true
            GROUP BY c.order_group_id, c.unit_type_id, ut.sort, j.key
            """,
            [project_id],
        )
        contract_sales_map = defaultdict(int)
        for og_id, ut_id, ut_sort, key, amt in cursor.fetchall():
            if (ut_sort, str(key)) not in except_pairs:
                contract_sales_map[(og_id, ut_id)] += amt or 0

        # 2. 유효 캐시 기반 계약 세대수·공급가격 합계 배치 집계
        cursor.execute(
            """
            SELECT c.order_group_id,
                   c.unit_type_id,
                   COUNT(*),
                   COALESCE(SUM(cp.price), 0)
            FROM contract_contract c
                     INNER JOIN contract_contractprice cp ON cp.contract_id = c.id
            WHERE c.project_id = %s
              AND c.is_active = true
              AND cp.is_cache_valid = true
            GROUP BY c.order_group_id, c.unit_type_id
            """,
            [project_id],
        )
        contract_units_map = defaultdict(int)
        contract_amount_map = defaultdict(int)
        for og_id, ut_id, cnt, amt in cursor.fetchall():
            contract_units_map[(og_id, ut_id)] += cnt or 0
            contract_amount_map[(og_id, ut_id)] += amt or 0

        # 3. 실수납액 배치 집계 (use_ledger_join 여부 일관 반영)
        paid_params = [project_id]
        date_filter = ''
        if normalized_date:
            date_filter = 'AND pbt.deal_date <= %s' if use_ledger_join else 'AND cp.deal_date <= %s'
            paid_params.append(normalized_date)

        join_pbt = (
            'INNER JOIN ledger_projectbanktransaction pbt ON pae.transaction_id = pbt.transaction_id'
            if use_ledger_join
            else ''
        )
        cursor.execute(
            f"""
            SELECT c.order_group_id,
                   c.unit_type_id,
                   COALESCE(SUM(pae.amount), 0)
            FROM payment_contractpayment cp
                     INNER JOIN ledger_projectaccountingentry pae ON cp.accounting_entry_id = pae.id
                     {join_pbt}
                     INNER JOIN contract_contract c ON cp.contract_id = c.id
                     INNER JOIN ledger_projectaccount pa ON pae.account_id = pa.id
            WHERE cp.project_id = %s
              AND c.is_active = true
              AND pae.amount IS NOT NULL
              AND pa.is_payment = true
              AND cp.is_payment_mismatch = false
              {date_filter}
            GROUP BY c.order_group_id, c.unit_type_id
            """,
            paid_params,
        )
        paid_map = {(og_id, ut_id): (amt or 0) for og_id, ut_id, amt in cursor.fetchall()}

        # 4. 미계약 세대수 & 금액 배치 집계 (default_og 기준)
        non_contract_amt_by_ut = defaultdict(int)
        non_contract_units_by_ut = defaultdict(int)
        if default_og_id is not None:
            cursor.execute(
                """
                SELECT hu.unit_type_id,
                       ut.sort,
                       j.key,
                       COALESCE(SUM(CAST(j.value AS BIGINT)), 0)
                FROM contract_contractprice cp
                         CROSS JOIN jsonb_each_text(cp.payment_amounts) AS j(key, value)
                         INNER JOIN items_houseunit hu ON cp.house_unit_id = hu.id
                         INNER JOIN items_unittype ut ON hu.unit_type_id = ut.id
                WHERE cp.contract_id IS NULL
                  AND ut.project_id = %s
                  AND cp.is_cache_valid = true
                GROUP BY hu.unit_type_id, ut.sort, j.key
                """,
                [project_id],
            )
            for ut_id, ut_sort, key, amt in cursor.fetchall():
                if (ut_sort, str(key)) not in except_pairs:
                    non_contract_amt_by_ut[ut_id] += amt or 0

            cursor.execute(
                """
                SELECT hu.unit_type_id, COUNT(*)
                FROM contract_contractprice cp
                         INNER JOIN items_houseunit hu ON cp.house_unit_id = hu.id
                         INNER JOIN items_unittype ut ON hu.unit_type_id = ut.id
                WHERE cp.contract_id IS NULL
                  AND ut.project_id = %s
                  AND cp.is_cache_valid = true
                GROUP BY hu.unit_type_id
                """,
                [project_id],
            )
            for ut_id, cnt in cursor.fetchall():
                non_contract_units_by_ut[ut_id] += cnt or 0

    # 5. 캐시 무효화/미생성 계약에 대한 동적 폴백 합산 (유효 캐시 누락으로 인한 0 붕괴 방지)
    invalid_contracts = list(
        Contract.objects.filter(project_id=project_id, is_active=True)
        .filter(Q(contractprice__isnull=True) | Q(contractprice__is_cache_valid=False))
        .select_related('contractprice', 'order_group', 'unit_type', 'key_unit__houseunit__floor_type')
    )
    pricing_ctx = None
    if invalid_contracts:
        pricing_ctx = build_project_pricing_context(project)
        for contract in invalid_contracts:
            key = (contract.order_group_id, contract.unit_type_id)
            contract_units_map[key] += 1
            contract._project_pricing_ctx = pricing_ctx
            c_price = get_contract_price(contract)[0] or 0
            contract_amount_map[key] += c_price
            plan = get_contract_payment_plan(contract)
            if plan:
                contract_sales_map[key] += sum(
                    item['amount']
                    for item in plan
                    if item.get('installment_order') and not item['installment_order'].is_except_price
                )
            else:
                contract_sales_map[key] += c_price

    # 미계약 세대 중 캐시 무효(is_cache_valid=False) 폴백
    if default_og_id is not None:
        invalid_non_cont_cps = list(
            ContractPrice.objects.filter(
                contract__isnull=True,
                house_unit__unit_type__project_id=project_id,
                is_cache_valid=False,
            ).select_related('house_unit__unit_type')
        )
        for cp in invalid_non_cont_cps:
            ut = cp.house_unit.unit_type if cp.house_unit else None
            if not ut:
                continue
            non_contract_units_by_ut[ut.pk] += 1
            if cp.payment_amounts and isinstance(cp.payment_amounts, dict):
                for k, v in cp.payment_amounts.items():
                    if (ut.sort, str(k)) not in except_pairs:
                        try:
                            non_contract_amt_by_ut[ut.pk] += int(v)
                        except (TypeError, ValueError):
                            pass
            elif cp.price:
                non_contract_amt_by_ut[ut.pk] += cp.price

    # 근린생활시설(sort='5') 존재 여부 일괄 로드
    commercial_unit_type_ids = {row[2] for row in rows if row[8] == '5'}
    if commercial_unit_type_ids:
        house_unit_exists_ids = set(
            HouseUnit.objects.filter(unit_type_id__in=commercial_unit_type_ids)
            .values_list('unit_type_id', flat=True)
            .distinct()
        )
        sales_price_exists_set = set(
            SalesPriceByGT.objects.filter(
                project_id=project_id,
                unit_type_id__in=commercial_unit_type_ids,
            ).values_list('order_group_id', 'unit_type_id')
        )
    else:
        house_unit_exists_ids = set()
        sales_price_exists_set = set()

    results = []
    for row in rows:
        order_group_id = row[0]
        unit_type_id = row[2]
        planned_units = row[5]
        unit_type_sort = row[8]
        key = (order_group_id, unit_type_id)

        contract_sales = contract_sales_map.get(key, 0)
        non_contract_amount = non_contract_amt_by_ut.get(unit_type_id, 0) if order_group_id == default_og_id else 0
        non_contract_units = non_contract_units_by_ut.get(unit_type_id, 0) if order_group_id == default_og_id else 0
        total_sales_amount = contract_sales + non_contract_amount

        is_commercial_fallback = (
            unit_type_sort == '5'
            and unit_type_id in house_unit_exists_ids
            and (order_group_id, unit_type_id) not in sales_price_exists_set
        )
        fallback_val = 0
        if (total_sales_amount == 0 or (contract_amount_map.get(key, 0) + non_contract_amount) == 0) and is_commercial_fallback:
            fallback_val = row[6] if (row[6] and row[6] > 0) else (row[7] or 0)
            if fallback_val == 0:
                fallback_val = get_commercial_fallback_amount(project_id, order_group_id, unit_type_id)

        if total_sales_amount == 0 and fallback_val > 0:
            total_sales_amount = fallback_val

        contract_units = contract_units_map.get(key, 0)
        contract_amount = contract_amount_map.get(key, 0)
        paid_amount = paid_map.get(key, 0)
        unpaid_amount = contract_amount - paid_amount
        total_amount = contract_amount + non_contract_amount
        if total_amount == 0 and fallback_val > 0:
            total_amount = fallback_val

        results.append({
            'order_group_id': order_group_id,
            'order_group_name': row[1],
            'unit_type_id': unit_type_id,
            'unit_type_name': row[3],
            'unit_type_color': row[4],
            'total_sales_amount': total_sales_amount,
            'planned_units': planned_units,
            'contract_units': contract_units,
            'non_contract_units': non_contract_units,
            'contract_amount': contract_amount,
            'paid_amount': paid_amount,
            'unpaid_amount': unpaid_amount,
            'non_contract_amount': non_contract_amount,
            'total_budget': total_amount,
        })
    return results


def is_due_period(order, date_str):
    """납부 회차의 기간도래 여부 판단"""
    normalized = _normalize_date_str(date_str, default_today=True)
    current_date = datetime.strptime(normalized, '%Y-%m-%d').date()

    if order.pay_sort == '1':
        if order.pay_due_date is None:
            return True
        return order.pay_due_date <= current_date
    if order.pay_due_date is None:
        return False
    return order.pay_due_date <= current_date


def _build_payment_summary_components(payment_status_data):
    """unit_type_id 기준으로 PaymentStatus 행들을 집계하여 PaymentSummary 응답 리스트 생성"""
    unit_type_aggregates = defaultdict(lambda: {
        'unit_type_id': 0,
        'unit_type_name': '',
        'unit_type_color': '',
        'total_budget': 0,
        'total_contract_amount': 0,
        'total_paid_amount': 0,
        'unpaid_amount': 0,
        'non_contract_amount': 0,
    })

    for item in payment_status_data:
        unit_type_id = item['unit_type_id']
        agg = unit_type_aggregates[unit_type_id]
        agg['unit_type_id'] = unit_type_id
        agg['unit_type_name'] = item['unit_type_name']
        agg['unit_type_color'] = item['unit_type_color']
        agg['total_budget'] += item['total_budget']
        agg['total_contract_amount'] += item['contract_amount']
        agg['total_paid_amount'] += item['paid_amount']
        agg['unpaid_amount'] += item['unpaid_amount']
        agg['non_contract_amount'] += item['non_contract_amount']

    results = []
    for agg in unit_type_aggregates.values():
        unsold_amount = max(0, agg['total_budget'] - agg['total_contract_amount'])
        results.append({
            'unit_type_id': agg['unit_type_id'],
            'unit_type_name': agg['unit_type_name'],
            'unit_type_color': agg['unit_type_color'],
            'total_budget': agg['total_budget'],
            'total_contract_amount': agg['total_contract_amount'],
            'total_paid_amount': agg['total_paid_amount'],
            'unpaid_amount': agg['unpaid_amount'],
            'unsold_amount': unsold_amount,
        })

    results.sort(key=lambda x: x['unit_type_id'])
    return results


class PaymentSummaryViewSet(viewsets.ViewSet):
    """PaymentSummary 컴포넌트용 unit_type별 요약 현황 ViewSet"""
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)

    @property
    def required_permission(self):
        return 'payment.read'

    @staticmethod
    def list(request):
        project_id, err_resp = _resolve_and_authorize_agg_project(request, 'payment.read')
        if err_resp is not None:
            return err_resp
        date = request.query_params.get('date')

        try:
            payment_status_data = calculate_payment_status_by_unit_type_core(
                project_id, date, use_ledger_join=False
            )
            results = _build_payment_summary_components(payment_status_data)
            serializer = PaymentSummaryComponentSerializer(results, many=True)
            return Response(serializer.data)
        except Exception as e:
            logger.error(f"Error in PaymentSummaryViewSet.list: {e}")
            return Response({'error': 'An internal server error has occurred.'}, status=500)


class PaymentStatusByUnitTypeViewSet(viewsets.ViewSet):
    """ContractPrice 모델 기반의 unit_type별 결제 현황 ViewSet"""
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)

    @property
    def required_permission(self):
        return _STATUS_BY_UNIT_READ_PERMS

    @staticmethod
    def list(request):
        project_id, err_resp = _resolve_and_authorize_agg_project(request, _STATUS_BY_UNIT_READ_PERMS)
        if err_resp is not None:
            return err_resp
        date = request.query_params.get('date')

        try:
            results = calculate_payment_status_by_unit_type_core(project_id, date, use_ledger_join=False)
            serializer = PaymentStatusByUnitTypeSerializer(results, many=True)
            return Response(serializer.data)
        except Exception as e:
            logger.error(f"Error in PaymentStatusByUnitTypeViewSet.list: {e}")
            return Response({'error': 'An internal server error has occurred.'}, status=500)


class _BaseOverallSummaryViewSet(viewsets.ViewSet):
    """InstallmentPaymentOrder별 총괄 집계 공통 베이스 ((type_sort, pay_time) 기반)"""
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)

    @property
    def required_permission(self):
        return 'payment.read'

    def list(self, request):
        project_id, err_resp = _resolve_and_authorize_agg_project(request, 'payment.read')
        if err_resp is not None:
            return err_resp
        date = _normalize_date_str(request.query_params.get('date'), default_today=True)

        pay_orders = list(
            InstallmentPaymentOrder.objects.filter(project_id=project_id).order_by('pay_code', 'pay_time')
        )

        payment_amounts_cache = self._get_payment_amounts_cache(project_id, pay_orders)
        non_contract_amounts_cache = self._get_non_contract_amounts_cache(project_id, pay_orders)
        collection_cache = self._get_all_collection_data(project_id, date, pay_orders)
        not_due_unpaid_cache = self._get_not_due_unpaid_cache(
            project_id, date, pay_orders, payment_amounts_cache, collection_cache
        )

        result_pay_orders = []
        for order in pay_orders:
            key = (order.type_sort, order.pay_time)
            contract_amount = payment_amounts_cache.get(key, 0)
            non_contract_amount = non_contract_amounts_cache.get(key, 0)

            collection_data = collection_cache.get(order.pk, {
                'collected_amount': 0,
                'discount_amount': 0,
                'overdue_fee': 0,
                'actual_collected': 0,
                'collection_rate': 0,
            })

            collection_rate = (
                collection_data['actual_collected'] / contract_amount * 100
            ) if contract_amount > 0 else 0
            collection_data['collection_rate'] = round(collection_rate, 2)

            due_period_data = self._get_due_period_data_optimized(order, contract_amount, collection_data, date)
            due_unpaid = due_period_data['unpaid_amount']
            not_due_unpaid = not_due_unpaid_cache.get(order.pk, 0)

            total_unpaid = due_unpaid + not_due_unpaid
            total_unpaid_rate = (total_unpaid / contract_amount * 100) if contract_amount > 0 else 0

            order_total_amount = contract_amount + non_contract_amount
            order_contract_rate = (contract_amount / order_total_amount * 100) if order_total_amount > 0 else 0

            result_pay_orders.append({
                'pk': order.pk,
                'type_sort': order.type_sort,
                'pay_name': order.pay_name,
                'pay_due_date': order.pay_due_date,
                'pay_sort': order.pay_sort,
                'pay_code': order.pay_code,
                'pay_time': order.pay_time,
                'contract_amount': contract_amount,
                'non_contract_amount': non_contract_amount,
                'contract_rate': round(order_contract_rate, 2),
                'collection': collection_data,
                'due_period': due_period_data,
                'not_due_unpaid': not_due_unpaid,
                'total_unpaid': total_unpaid,
                'total_unpaid_rate': round(total_unpaid_rate, 2),
            })

        total_overall_unpaid = sum(order['total_unpaid'] for order in result_pay_orders)
        total_all_contract_amount = sum(payment_amounts_cache.values())
        total_all_non_contract_amount = sum(non_contract_amounts_cache.values())

        total_overall_unpaid_rate = (
            total_overall_unpaid / total_all_contract_amount * 100
        ) if total_all_contract_amount > 0 else 0

        if result_pay_orders:
            last_order = result_pay_orders[-1]
            last_order['total_overall_unpaid'] = total_overall_unpaid
            last_order['total_overall_unpaid_rate'] = round(total_overall_unpaid_rate, 2)

        aggregate_data = self._get_aggregate_data(
            project_id,
            total_contract_amount=total_all_contract_amount,
            total_non_contract_amount=total_all_non_contract_amount,
        )

        result = {
            'pay_orders': result_pay_orders,
            'aggregate': aggregate_data,
        }
        serializer = OverallSummarySerializer(result)
        return Response(serializer.data)

    @staticmethod
    def _get_contract_amount(order, project_id):
        """특정 (type_sort, pay_time)의 계약 금액 합계 계산 (단일 회차 폴백용)"""
        cache_map = _BaseOverallSummaryViewSet._get_payment_amounts_cache(project_id, [order])
        return cache_map.get((order.type_sort, order.pay_time), 0)

    @staticmethod
    def _get_payment_amounts_cache(project_id, pay_orders):
        """PostgreSQL JSON 집계를 사용한 (type_sort, pay_time)별 계약 금액 캐시 (캐시 무효 폴백 포함)"""
        pay_times = {str(order.pay_time) for order in pay_orders}
        payment_amounts_cache = {(order.type_sort, order.pay_time): 0 for order in pay_orders}

        if not pay_times:
            return payment_amounts_cache

        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT ut.sort,
                           j.key,
                           COALESCE(SUM(CAST(j.value AS BIGINT)), 0) as total_amount
                    FROM contract_contractprice cp
                             CROSS JOIN jsonb_each_text(cp.payment_amounts) AS j(key, value)
                             INNER JOIN contract_contract c ON cp.contract_id = c.id
                             INNER JOIN items_unittype ut ON c.unit_type_id = ut.id
                    WHERE c.project_id = %s
                      AND c.is_active = %s
                      AND cp.is_cache_valid = %s
                      AND j.key = ANY(%s)
                    GROUP BY ut.sort, j.key
                    """,
                    [project_id, True, True, list(pay_times)],
                )
                for ut_sort, key, total_amount in cursor.fetchall():
                    cache_key = (ut_sort, int(key))
                    if cache_key in payment_amounts_cache:
                        payment_amounts_cache[cache_key] = total_amount or 0

            # 캐시 무효화 또는 ContractPrice 미생성 활성 계약 동적 계산 폴백
            invalid_contracts = list(
                Contract.objects.filter(project_id=project_id, is_active=True)
                .filter(Q(contractprice__isnull=True) | Q(contractprice__is_cache_valid=False))
                .select_related('contractprice', 'order_group', 'unit_type', 'key_unit__houseunit__floor_type')
            )
            if invalid_contracts:
                project = Project.objects.get(pk=project_id)
                pricing_ctx = build_project_pricing_context(project)
                for contract in invalid_contracts:
                    try:
                        contract._project_pricing_ctx = pricing_ctx
                        ut_sort = getattr(contract.unit_type, 'sort', None)
                        for plan_item in get_contract_payment_plan(contract):
                            inst = plan_item.get('installment_order')
                            if not inst:
                                continue
                            cache_key = (inst.type_sort or ut_sort, inst.pay_time)
                            if cache_key in payment_amounts_cache:
                                payment_amounts_cache[cache_key] += plan_item['amount']
                    except Exception:
                        continue
        except Exception as e:
            logger.error(f"Error in _BaseOverallSummaryViewSet._get_payment_amounts_cache: {e}")

        return payment_amounts_cache

    @staticmethod
    def _get_non_contract_amounts_cache(project_id, pay_orders):
        """(type_sort, pay_time)별 미계약 세대 납부 금액 캐시 (사전 로딩된 근린생활시설 fallback 포함)"""
        pay_times = {str(order.pay_time) for order in pay_orders}
        non_contract_amounts_cache = {(order.type_sort, order.pay_time): 0 for order in pay_orders}

        if not pay_times:
            return non_contract_amounts_cache

        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT ut.sort,
                           j.key,
                           COALESCE(SUM(CAST(j.value AS BIGINT)), 0) as total
                    FROM contract_contractprice cp
                             CROSS JOIN jsonb_each_text(cp.payment_amounts) AS j(key, value)
                             INNER JOIN items_houseunit hu ON cp.house_unit_id = hu.id
                             INNER JOIN items_unittype ut ON hu.unit_type_id = ut.id
                    WHERE cp.contract_id IS NULL
                      AND ut.project_id = %s
                      AND cp.is_cache_valid = %s
                      AND j.key = ANY(%s)
                    GROUP BY ut.sort, j.key
                    """,
                    [project_id, True, list(pay_times)],
                )
                for ut_sort, key, total in cursor.fetchall():
                    cache_key = (ut_sort, int(key))
                    if cache_key in non_contract_amounts_cache:
                        non_contract_amounts_cache[cache_key] = total or 0

            commercial_map = _BaseOverallSummaryViewSet._get_commercial_fallback_map_for_overall(
                project_id, pay_orders
            )
            for key, fallback_amt in commercial_map.items():
                if key in non_contract_amounts_cache:
                    non_contract_amounts_cache[key] += fallback_amt

        except Exception as e:
            logger.error(f"Error in _BaseOverallSummaryViewSet._get_non_contract_amounts_cache: {e}")

        return non_contract_amounts_cache

    @staticmethod
    def _get_commercial_fallback_map_for_overall(project_id, pay_orders):
        """총괄 집계용 근린생활시설 fallback 일괄 계산 (루프 외부 사전 로딩, 마지막 잔금 단일 반영)"""
        fallback_by_key = defaultdict(int)
        try:
            project = Project.objects.get(pk=project_id)
            default_og = OrderGroup.get_default_for_project(project)
            if not default_og:
                return fallback_by_key

            commercial_unit_types = list(UnitType.objects.filter(project_id=project_id, sort='5'))
            if not commercial_unit_types:
                return fallback_by_key

            ut_ids = [ut.pk for ut in commercial_unit_types]
            house_unit_counts = dict(
                HouseUnit.objects.filter(unit_type_id__in=ut_ids, key_unit__contract__isnull=True)
                .values('unit_type_id')
                .annotate(cnt=Count('id'))
                .values_list('unit_type_id', 'cnt')
            )
            all_hu_ut_ids = set(
                HouseUnit.objects.filter(unit_type_id__in=ut_ids).values_list('unit_type_id', flat=True).distinct()
            )
            sp_exists_ut_ids = set(
                SalesPriceByGT.objects.filter(
                    project_id=project_id,
                    order_group_id=default_og.pk,
                    unit_type_id__in=ut_ids,
                ).values_list('unit_type_id', flat=True)
            )
            budget_map = {
                b.unit_type_id: b.budget
                for b in ProjectIncBudget.objects.filter(
                    project_id=project_id,
                    order_group_id=default_og.pk,
                    unit_type_id__in=ut_ids,
                )
            }

            type5_orders = [o for o in pay_orders if o.type_sort == '5']
            remain_all_orders = [o for o in pay_orders if o.pay_sort == '3']
            final_remain_order = remain_all_orders[-1] if remain_all_orders else None

            for unit_type in commercial_unit_types:
                if unit_type.pk not in all_hu_ut_ids or unit_type.pk in sp_exists_ut_ids:
                    continue

                base_amount = budget_map.get(unit_type.pk) or 0
                if not base_amount:
                    avg_p = getattr(unit_type, 'average_price', 0) or 0
                    base_amount = avg_p
                if base_amount <= 0:
                    continue

                uncontracted_cnt = house_unit_counts.get(unit_type.pk, 0)
                if not type5_orders:
                    if final_remain_order is not None:
                        fallback_by_key[(final_remain_order.type_sort, final_remain_order.pay_time)] += base_amount
                else:
                    used_ratio = sum(
                        (o.pay_ratio or 0) for o in type5_orders if o.pay_sort != '3'
                    )
                    for pay_order in type5_orders:
                        key = (pay_order.type_sort, pay_order.pay_time)
                        if pay_order.pay_amt is not None and pay_order.pay_amt > 0:
                            unit_mult = uncontracted_cnt if uncontracted_cnt > 0 else 1
                            fallback_by_key[key] += pay_order.pay_amt * unit_mult
                        elif pay_order.pay_ratio is not None and pay_order.pay_ratio > 0:
                            fallback_by_key[key] += int(base_amount * (pay_order.pay_ratio / 100))
                        elif pay_order.pay_sort == '3':
                            remaining_ratio = 100 - used_ratio
                            if remaining_ratio > 0:
                                fallback_by_key[key] += int(base_amount * (remaining_ratio / 100))
        except Exception as e:
            logger.error(f"Error in _BaseOverallSummaryViewSet._get_commercial_fallback_map_for_overall: {e}")
        return fallback_by_key

    @staticmethod
    def _get_commercial_fallback_for_overall(project_id, pay_time):
        """하위 호환용 단일 pay_time 근린생활시설 fallback 합계"""
        pay_orders = list(
            InstallmentPaymentOrder.objects.filter(project_id=project_id).order_by('pay_code', 'pay_time')
        )
        fb_map = _BaseOverallSummaryViewSet._get_commercial_fallback_map_for_overall(project_id, pay_orders)
        return sum(amt for (_, pt), amt in fb_map.items() if pt == pay_time)

    @staticmethod
    def _get_all_collection_data(project_id, date, pay_orders):
        """회차별 수납 데이터를 배치로 조회하여 캐시"""
        collection_cache = {}
        try:
            order_ids = [order.pk for order in pay_orders]
            payments_data = (
                ContractPayment.objects.valid_payments()
                .filter(
                    project_id=project_id,
                    installment_order__in=order_ids,
                    contract__isnull=False,
                    contract__is_active=True,
                    deal_date__lte=date,
                )
                .values('installment_order')
                .annotate(total_collected=Sum('accounting_entry__amount'))
            )
            payments_dict = {
                item['installment_order']: item['total_collected'] or 0
                for item in payments_data
            }

            for order in pay_orders:
                collected_amount = payments_dict.get(order.pk, 0)
                discount_amount = 0
                overdue_fee = 0
                actual_collected = collected_amount + overdue_fee - discount_amount
                collection_cache[order.pk] = {
                    'collected_amount': collected_amount,
                    'discount_amount': discount_amount,
                    'overdue_fee': overdue_fee,
                    'actual_collected': actual_collected,
                    'collection_rate': 0,
                }
        except Exception as e:
            logger.error(f"Error in _BaseOverallSummaryViewSet._get_all_collection_data: {e}")
            for order in pay_orders:
                collection_cache[order.pk] = {
                    'collected_amount': 0,
                    'discount_amount': 0,
                    'overdue_fee': 0,
                    'actual_collected': 0,
                    'collection_rate': 0,
                }
        return collection_cache

    @staticmethod
    def _get_not_due_unpaid_cache(project_id, date, pay_orders, payment_amounts_cache, collection_cache):
        """기간미도래 미수금 캐시 생성"""
        not_due_unpaid_cache = {}
        for order in pay_orders:
            if is_due_period(order, date):
                not_due_unpaid_cache[order.pk] = 0
            else:
                contract_amount = payment_amounts_cache.get((order.type_sort, order.pay_time), 0)
                actual_collected = collection_cache.get(order.pk, {}).get('actual_collected', 0)
                not_due_unpaid_cache[order.pk] = contract_amount - actual_collected
        return not_due_unpaid_cache

    @staticmethod
    def _get_due_period_data_optimized(order, contract_amount, collection_data, date):
        """기간도래 관련 집계"""
        if not is_due_period(order, date):
            return {
                'contract_amount': 0,
                'unpaid_amount': 0,
                'unpaid_rate': 0,
                'overdue_fee': 0,
                'subtotal': 0,
            }
        actual_collected = collection_data['actual_collected']
        unpaid_amount = contract_amount - actual_collected
        unpaid_rate = (unpaid_amount / contract_amount * 100) if contract_amount > 0 else 0
        overdue_fee = collection_data.get('overdue_fee', 0)
        subtotal = unpaid_amount + overdue_fee
        return {
            'contract_amount': contract_amount,
            'unpaid_amount': unpaid_amount,
            'unpaid_rate': round(unpaid_rate, 2),
            'overdue_fee': overdue_fee,
            'subtotal': subtotal,
        }

    @staticmethod
    def _is_due_period(order, date_str):
        return is_due_period(order, date_str)

    @staticmethod
    def _get_aggregate_data(project_id, total_contract_amount=None, total_non_contract_amount=None):
        """집계 데이터 조회 (이미 계산된 총액 재사용으로 중복 N+1 쿼리 제거)"""
        conts_num = Contract.objects.filter(
            project_id=project_id,
            is_active=True,
            contractor__status='2',
        ).count()
        total_units = KeyUnit.objects.filter(project_id=project_id, unit_type__main_or_sub='1').count()
        non_conts_num = total_units - conts_num

        if total_contract_amount is not None and total_non_contract_amount is not None:
            total_sales_amount = total_contract_amount + total_non_contract_amount
            contract_rate = (total_contract_amount / total_sales_amount * 100) if total_sales_amount > 0 else 0
        else:
            try:
                payment_status_data = calculate_payment_status_by_unit_type_core(project_id, use_ledger_join=False)
                t_contract = sum(item['contract_amount'] for item in payment_status_data)
                t_sales = sum(item['total_sales_amount'] for item in payment_status_data)
                contract_rate = (t_contract / t_sales * 100) if t_sales > 0 else 0
            except Exception as e:
                logger.error(f"Error in _BaseOverallSummaryViewSet._get_aggregate_data: {e}")
                contract_rate = 0

        return {
            'conts_num': conts_num,
            'non_conts_num': non_conts_num,
            'total_units': total_units,
            'contract_rate': round(contract_rate, 2),
        }


# will be deprecated - use ProjectCashBook
class OverallSummaryViewSet(_BaseOverallSummaryViewSet):
    pass


# --------------------------------------------------------------------
# ledger based new api
# --------------------------------------------------------------------

class ContractPaymentFilterSet(FilterSet):
    """ContractPayment 필터셋"""
    from_deal_date = DateFilter(field_name='deal_date', lookup_expr='gte', label='거래일자 시작')
    to_deal_date = DateFilter(field_name='deal_date', lookup_expr='lte', label='거래일자 종료')
    no_contract = BooleanFilter(field_name='contract', lookup_expr='isnull', label='계약 미등록')
    no_install = BooleanFilter(field_name='installment_order', lookup_expr='isnull', label='회차 미등록')
    bank_account = CharFilter(method='filter_bank_account', label='은행 계좌')

    class Meta:
        model = ContractPayment
        fields = {
            'project': ['exact'],
            'contract': ['exact'],
            'contract__order_group': ['exact'],
            'contract__unit_type': ['exact'],
            'installment_order': ['exact'],
            'deal_date': ['exact'],
            'is_payment_mismatch': ['exact'],
        }

    def filter_bank_account(self, queryset, name, value):
        if not value:
            return queryset
        bank_acc_id = _parse_int_id(value)
        if bank_acc_id is None:
            return queryset.none()

        tx_qs = ProjectBankTransaction.objects.filter(bank_account_id=bank_acc_id)
        request = getattr(self, 'request', None)
        proj_id = _parse_int_id(request.query_params.get('project')) if request else None
        if proj_id is not None:
            tx_qs = tx_qs.filter(project_id=proj_id)
        transaction_ids = tx_qs.values_list('transaction_id', flat=True)
        return queryset.filter(accounting_entry__transaction_id__in=transaction_ids)


class ContractPaymentSearchFilter(SearchFilter):
    """ContractPayment 검색 필터 (프로젝트 범위 내 ProjectBankTransaction 계좌별칭/적요/비고 통합 검색)"""

    def filter_queryset(self, request, queryset, view):
        search_terms = self.get_search_terms(request)
        if not search_terms:
            return queryset

        proj_id = _parse_int_id(request.query_params.get('project'))
        tx_base_qs = ProjectBankTransaction.objects.exclude(project__issue_project__status='9')
        if proj_id is not None:
            tx_base_qs = tx_base_qs.filter(project_id=proj_id)
        elif not (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
            tx_base_qs = tx_base_qs.filter(project_id__in=get_accessible_project_ids(request.user))

        orm_lookups = [
            'contract__contractor__name__icontains',
            'contract__serial_number__icontains',
            'contract__key_unit__houseunit__name__icontains',
            'contract__key_unit__houseunit__building_unit__name__icontains',
            'accounting_entry__trader__icontains',
        ]
        conditions = []
        for term in search_terms:
            queries = [Q(**{lookup: term}) for lookup in orm_lookups]
            tx_ids = tx_base_qs.filter(
                Q(bank_account__alias_name__icontains=term)
                | Q(note__icontains=term)
                | Q(content__icontains=term)
            ).values_list('transaction_id', flat=True)
            queries.append(Q(accounting_entry__transaction_id__in=tx_ids))
            conditions.append(reduce(operator.or_, queries))

        return queryset.filter(reduce(operator.and_, conditions)).distinct()


class ContractPaymentViewSet(_PaymentModelViewSetHardeningMixin, viewsets.ModelViewSet):
    """
    ContractPayment 기본 CRUD ViewSet

    계약별 납부 내역 조회, 수정 (생성과 삭제는 ProjectAccountingEntry를 통해 자동 동기화됨)
    """
    http_method_names = ['get', 'put', 'patch', 'head', 'options']
    read_perms = 'payment.read'
    create_perms = 'payment.create'
    update_perms = 'payment.update'
    delete_perms = 'payment.delete'
    queryset = ContractPayment.objects.select_related(
        'accounting_entry',
        'accounting_entry__account',
        'contract',
        'contract__unit_type',
        'contract__order_group',
        'contract__contractor',
        'contract__key_unit',
        'contract__key_unit__houseunit',
        'contract__key_unit__houseunit__building_unit',
        'installment_order',
        'project__issue_project',
    ).all()
    serializer_class = ContractPaymentSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filter_backends = (DjangoFilterBackend, ContractPaymentSearchFilter, OrderingFilter)
    filterset_class = ContractPaymentFilterSet
    pagination_class = PageNumberPaginationTen
    search_fields = [
        'contract__contractor__name',
        'contract__serial_number',
        'contract__key_unit__houseunit__name',
        'contract__key_unit__houseunit__building_unit__name',
        'accounting_entry__trader',
    ]
    ordering_fields = ['deal_date', 'created_at', 'installment_order']
    ordering = ['-deal_date', '-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return ContractPaymentListSerializer
        return ContractPaymentSerializer

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        self._prefetch_related_transactions([instance], include_siblings=True)
        serializer = self.get_serializer(instance)
        return Response(serializer.data)

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            self._prefetch_related_transactions(page)
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        instances = list(queryset)
        self._prefetch_related_transactions(instances)
        serializer = self.get_serializer(instances, many=True)
        return Response(serializer.data)

    def _prefetch_related_transactions(self, items, include_siblings=False):
        """related_transaction 및 선택적 sibling_entries 프로퍼티 조회를 배치 쿼리로 사전 캐싱 (N+1 제거)"""
        transaction_ids = [
            item.accounting_entry.transaction_id
            for item in items
            if getattr(item, 'accounting_entry_id', None) and getattr(item.accounting_entry, 'transaction_id', None)
        ]
        if not transaction_ids:
            return

        transactions = ProjectBankTransaction.objects.filter(
            transaction_id__in=transaction_ids
        ).select_related('bank_account')
        trans_map = {t.transaction_id: t for t in transactions}
        for item in items:
            if getattr(item, 'accounting_entry_id', None):
                entry = item.accounting_entry
                entry._related_transaction = trans_map.get(entry.transaction_id)
                item._cached_related_transaction = entry._related_transaction

        if include_siblings:
            sibling_entries = ProjectAccountingEntry.objects.filter(
                transaction_id__in=transaction_ids
            ).select_related(
                'account',
                'contract',
                'contract__order_group',
                'contract__unit_type',
            ).order_by('pk')

            cps = ContractPayment.objects.select_related('installment_order').filter(
                accounting_entry__in=sibling_entries
            )
            cp_map = {cp.accounting_entry_id: cp for cp in cps}

            tx_to_entries = defaultdict(list)
            for entry in sibling_entries:
                tx_to_entries[entry.transaction_id].append(entry)

            for item in items:
                tx_id = (
                    getattr(item.accounting_entry, 'transaction_id', None)
                    if getattr(item, 'accounting_entry_id', None)
                    else None
                )
                s_entries = tx_to_entries.get(tx_id, [])
                result = []
                for entry in s_entries:
                    is_payment_account = getattr(entry.account, 'is_payment', False) if entry.account else False
                    contract_payment = cp_map.get(entry.pk) if is_payment_account else None
                    entry_data = {
                        'pk': entry.pk,
                        'amount': entry.amount,
                        'trader': entry.trader,
                        'contract': entry.contract.pk if entry.contract else None,
                        'account': {
                            'pk': entry.account.pk if entry.account else None,
                            'name': entry.account.name if entry.account else None,
                            'is_payment': is_payment_account,
                        },
                        'is_contract_payment': is_payment_account,
                        'contract_payment_pk': contract_payment.pk if (is_payment_account and contract_payment) else None,
                        'installment_order': (
                            contract_payment.installment_order.pk
                            if (is_payment_account and contract_payment and contract_payment.installment_order)
                            else None
                        ),
                        'installment_order_display': (
                            str(contract_payment.installment_order)
                            if (is_payment_account and contract_payment and contract_payment.installment_order)
                            else None
                        ),
                    }
                    result.append(entry_data)
                item._cached_sibling_entries = result


class AllContractPaymentViewSet(ContractPaymentViewSet):
    http_method_names = ['get', 'head', 'options']
    pagination_class = PageNumberPaginationOneHundred
    ordering = ['installment_order', 'deal_date', 'created_at']
    serializer_class = ContractPaymentSerializer

    def get_serializer_class(self):
        return ContractPaymentSerializer

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            self._prefetch_related_transactions(page, include_siblings=True)
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        instances = list(queryset)
        self._prefetch_related_transactions(instances, include_siblings=True)
        serializer = self.get_serializer(instances, many=True)
        return Response(serializer.data)


# Aggregation ViewSets ----------------------------------------------------------------

class ContractPaymentSummaryViewSet(viewsets.ViewSet):
    """PaymentSummary 컴포넌트용 unit_type별 요약 현황 ViewSet (Ledger 기반)"""
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)

    @property
    def required_permission(self):
        return 'payment.read'

    @staticmethod
    def list(request):
        project_id, err_resp = _resolve_and_authorize_agg_project(request, 'payment.read')
        if err_resp is not None:
            return err_resp
        date = request.query_params.get('date')

        try:
            payment_status_data = calculate_payment_status_by_unit_type_core(
                project_id, date, use_ledger_join=True
            )
            results = _build_payment_summary_components(payment_status_data)
            serializer = PaymentSummaryComponentSerializer(results, many=True)
            return Response(serializer.data)
        except Exception as e:
            logger.error(f"Error in ContractPaymentSummaryViewSet.list: {e}")
            return Response({'error': 'An internal server error has occurred.'}, status=500)


class ContractPaymentStatusByUnitTypeViewSet(viewsets.ViewSet):
    """ContractPrice 모델 기반의 unit_type별 결제 현황 ViewSet (Ledger 기반)"""
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)

    @property
    def required_permission(self):
        return _STATUS_BY_UNIT_READ_PERMS

    @staticmethod
    def list(request):
        project_id, err_resp = _resolve_and_authorize_agg_project(request, _STATUS_BY_UNIT_READ_PERMS)
        if err_resp is not None:
            return err_resp
        date = request.query_params.get('date')

        try:
            results = calculate_payment_status_by_unit_type_core(project_id, date, use_ledger_join=True)
            serializer = PaymentStatusByUnitTypeSerializer(results, many=True)
            return Response(serializer.data)
        except Exception as e:
            logger.error(f"Error in ContractPaymentStatusByUnitTypeViewSet.list: {e}")
            return Response({'error': 'An internal server error has occurred.'}, status=500)


class ContractPaymentOverallSummaryViewSet(_BaseOverallSummaryViewSet):
    """InstallmentPaymentOrder별 총괄 집계 ViewSet (Ledger 기반)"""
    pass
