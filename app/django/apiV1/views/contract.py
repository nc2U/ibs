import logging

import django_filters
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction, models
from django.db.models import Case, When, Value, IntegerField, Count, Sum, Q, Prefetch
from django.http import Http404
from django.shortcuts import get_object_or_404
from django_filters import ChoiceFilter, ModelChoiceFilter, DateFilter, BooleanFilter
from django_filters.rest_framework import FilterSet
from rest_framework import viewsets, mixins, status, serializers
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from _utils.contract_price import (
    build_project_pricing_context,
    get_project_payment_summary,
    get_multiple_projects_payment_summary,
    get_contract_price,
    get_contract_payment_plan,
    get_payment_summary_cache_version,
)
from _utils.rrn_crypto import get_client_ip
from apiV1.permissions._utils import get_project_ids_with_permission, is_project_closed, is_project_locked
from apiV1.permissions.auth_perms import permissions, IsProjectStaffOrReadOnly, IsWorkManagerOnly, IsWorkManagerReadOnly
from apiV1.permissions.ibs_perms import IbsModulePermission
from contract.models import OrderGroup, DocumentType, RequiredDocument, Contractor, Contract, ContractPrice, \
    ContractFile, ContractDocument, ContractDocumentFile, ContractorAddress, ContractorContact, \
    ContractorConsultationLogs, Succession, ContractorRelease, ContractorSensitiveAccessLog
from contract.services import ContractPriceBulkUpdateService, ContractorSensitiveService
from items.models import BuildingUnit, UnitType
from ledger.models import ProjectBankTransaction
from payment.models import ContractPayment
from project.models import Project
from work.models import IssueProject
from ..pagination import PageNumberPaginationThreeThousand, PageNumberPaginationFifteen, PageNumberPaginationFifty
from ..serializers.contract import OrderGroupSerializer, DocumentTypeSerializer, RequiredDocumentSerializer, \
    ContractSerializer, PaymentSummarySerializer, ContractPriceWithPaymentPlanSerializer, \
    MultiProjectPaymentSummarySerializer, ContractSetSerializer, SimpleContractSerializer, ContractPriceSerializer, \
    SubsSummarySerializer, ContSummarySerializer, ContractAggregateSerializer, ContractorSerializer, \
    SimpleContractorSerializer, ContractFileSerializer, ContractDocumentSerializer, ContractDocumentFileSerializer, \
    ContractorAddressSerializer, ContractorContactSerializer, ContractorConsultationLogsSerializer, \
    SuccessionSerializer, ContractorReleaseSerializer, SimpleContractLogSerializer, \
    ContractorSensitiveUpsertSerializer, ContractorSensitiveRevealSerializer, ContractorSensitiveAccessLogSerializer


logger = logging.getLogger(__name__)


def get_accessible_project_ids(user, required_perm: str = 'contract.read'):
    """[RLS] 사용자가 특정 권한(기본: contract.read)을 보유한 프로젝트 ID 목록 반환"""
    return get_project_ids_with_permission(user, required_perm)


def _ensure_project_write_access(user, project, required_perm: str):
    """[RLS] 대상 프로젝트의 잠금/닫힘 여부 및 사용자 쓰기 권한 검증"""
    if not project:
        raise serializers.ValidationError({'project': '유효한 프로젝트 정보가 필요합니다.'})
    issue_project = getattr(project, 'issue_project', None)
    if is_project_locked(issue_project):
        raise PermissionDenied('잠금보관 상태의 프로젝트 데이터는 변경할 수 없습니다.')
    if is_project_closed(issue_project):
        raise PermissionDenied('닫힘 상태의 프로젝트 데이터는 변경할 수 없습니다.')
    if user.is_superuser or getattr(user, 'work_manager', False):
        return
    if project.pk not in get_accessible_project_ids(user, required_perm):
        raise PermissionDenied('해당 프로젝트의 데이터를 변경할 권한이 없습니다.')


def ensure_contractor_project_access(user, contractor, required_perm: str):
    """[RLS] 대상 계약자(contractor)의 소속 프로젝트에 대해 잠금/닫힘 및 요청 사용자의 권한 검증"""
    if not contractor:
        raise serializers.ValidationError({'contractor': '유효한 계약자 정보가 필요합니다.'})
    c_rel = contractor.contract or contractor.prev_contract
    if not c_rel:
        try:
            curr_suc = getattr(contractor, 'curr_contractor', None)
            c_rel = curr_suc.contract if curr_suc else None
        except ObjectDoesNotExist:
            c_rel = None
    project_id = getattr(c_rel, 'project_id', None)
    if project_id:
        issue_project = getattr(getattr(c_rel, 'project', None), 'issue_project', None)
        if is_project_locked(issue_project):
            raise PermissionDenied('잠금보관 상태의 프로젝트 데이터는 변경할 수 없습니다.')
        if is_project_closed(issue_project):
            raise PermissionDenied('닫힘 상태의 프로젝트 데이터는 변경할 수 없습니다.')
    if user.is_superuser or getattr(user, 'work_manager', False):
        return
    allowed_ids = get_accessible_project_ids(user, required_perm)
    if not project_id or project_id not in allowed_ids:
        raise PermissionDenied('해당 프로젝트의 계약자 데이터를 변경할 권한이 없습니다.')


# Contract --------------------------------------------------------------------------
class OrderGroupViewSet(viewsets.ModelViewSet):
    queryset = OrderGroup.objects.all()
    serializer_class = OrderGroupSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filterset_fields = ('project', 'sort')
    search_fields = ('name',)

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().exclude(project__issue_project__status='9')
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user))

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return None
        if self.action == 'create':
            return 'contract.create'
        if self.action in ('update', 'partial_update'):
            return 'contract.update'
        if self.action == 'destroy':
            return 'contract.delete'
        return 'contract.read'


class DocumentTypeViewSet(viewsets.ModelViewSet):
    queryset = DocumentType.objects.all()
    serializer_class = DocumentTypeSerializer
    permission_classes = (permissions.IsAuthenticated, IsWorkManagerReadOnly)
    pagination_class = PageNumberPaginationFifty

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)

    def perform_update(self, serializer):
        serializer.save(updator=self.request.user)


class RequiredDocumentFilter(FilterSet):
    class Meta:
        model = RequiredDocument
        fields = ('project', 'sort')


class RequiredDocumentViewSet(viewsets.ModelViewSet):
    queryset = RequiredDocument.objects.all()
    serializer_class = RequiredDocumentSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationFifty
    filterset_class = RequiredDocumentFilter

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().select_related('document_type').exclude(project__issue_project__status='9')
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user))

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return None
        if self.action == 'create':
            return 'contract.create'
        if self.action in ('update', 'partial_update'):
            return 'contract.update'
        if self.action == 'destroy':
            return 'contract.delete'
        return 'contract.read'

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)

    def perform_update(self, serializer):
        serializer.save(updator=self.request.user)


class ContractFilter(FilterSet):
    houseunit__isnull = BooleanFilter(field_name='key_unit__houseunit', lookup_expr='isnull', label='동호미지정 여부')
    key_unit__houseunit__building_unit = ModelChoiceFilter(queryset=BuildingUnit.objects.all(), label='동(건물)')
    contractor__status = ChoiceFilter(field_name='contractor__status', choices=Contractor.STATUS_CHOICES, label='현재상태')
    contractor__change_type = ChoiceFilter(field_name='contractor__change_type', choices=Contractor.CHANGE_TYPE_CHOICES,
                                           label='변경유형')
    contractor__qualification = ChoiceFilter(field_name='contractor__qualification',
                                             choices=Contractor.QUA_CHOICES, label='등록상태')
    from_contract_date = DateFilter(field_name='contractor__contract_date', lookup_expr='gte', label='계약일자부터')
    to_contract_date = DateFilter(field_name='contractor__contract_date', lookup_expr='lte', label='계약일자까지')
    # 계약 탭 전용: status '2'(계약) + '3'(변경처리중) 동시 조회
    is_contract = django_filters.BooleanFilter(method='filter_is_contract', label='계약자여부')

    def filter_is_contract(self, queryset, name, value):
        if value is True:
            # 계약 탭: '2'(계약) + '3'(변경처리중) 모두 유효한 계약자
            return queryset.filter(contractor__status__in=['2', '3'])
        elif value is False:
            # 청약 탭: '1'(청약)
            return queryset.filter(contractor__status='1')
        return queryset

    class Meta:
        model = Contract
        fields = ('project', 'is_active', 'is_completed', 'contractor__status', 'contractor__change_type',
                  'order_group', 'unit_type', 'key_unit__houseunit__building_unit', 'houseunit__isnull',
                  'is_sup_cont', 'contractor__qualification', 'from_contract_date', 'to_contract_date',
                  'is_contract')


class ContractViewSet(viewsets.ModelViewSet):
    queryset = Contract.objects.all()
    serializer_class = ContractSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationFifteen

    def get_queryset(self):
        user = self.request.user
        qs = Contract.objects.select_related('project', 'order_group', 'unit_type').exclude(
            project__issue_project__status='9'
        )
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user))

    @property
    def required_permission(self):
        return 'contract.read' if self.action in ('list', 'retrieve', 'recent_logs', 'find_page', 'payment_summary',
                                                  'payment_plan', 'price_payment_plan',
                                                  'multi_project_payment_summary') else 'contract.create' if self.action == 'create' else 'contract.update' if self.action in (
            'update', 'partial_update') else 'contract.delete' if self.action == 'destroy' else 'contract.read'

    filterset_class = ContractFilter
    search_fields = ('serial_number', 'contractor__name',
                     'contractor__note', 'succession__seller__name',
                     'contractor__addresses__id_address1',
                     'contractor__addresses__id_address2',
                     'contractor__addresses__id_address3',
                     'contractor__addresses__dm_address1',
                     'contractor__addresses__dm_address2',
                     'contractor__addresses__dm_address3',
                     'contractor__contractorcontact__cell_phone',
                     'contractor__contractorcontact__home_phone',
                     'contractor__contractorcontact__other_phone',
                     'contractor__contractorcontact__email')
    ordering_fields = ('created', 'contractor__contract_date',
                       'serial_number', 'contractor__name')
    ordering = ['-created', '-pk']  # 기본 정렬 + pk로 안정적인 정렬 보장

    def filter_queryset(self, queryset):
        """정렬 안정성을 위해 pk를 보조 정렬 키로 항상 추가"""
        queryset = super().filter_queryset(queryset)
        # 현재 정렬 조건 가져오기
        current_ordering = list(queryset.query.order_by) if queryset.query.order_by else []
        # pk가 이미 정렬 조건에 없으면 추가 (정렬 안정성 보장)
        if current_ordering and 'pk' not in current_ordering and '-pk' not in current_ordering:
            return queryset.order_by(*current_ordering, '-pk')
        return queryset

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)

    def perform_update(self, serializer):
        # from_page 정보를 임시로 저장 (save 전에 설정하여 시그널 등에서 참조 가능)
        from_page = self.request.data.get('from_page')
        if from_page and serializer.instance:
            setattr(serializer.instance, '_from_page', from_page)
        instance = serializer.save(updator=self.request.user)
        if from_page:
            setattr(instance, '_from_page', from_page)
        return instance

    def perform_destroy(self, instance):
        raise serializers.ValidationError({'detail': '계약 정보는 직접 삭제할 수 없습니다. 계약 해지 절차(ContractorRelease)를 이용하십시오.'})

    @action(detail=False, methods=['get'], url_path='recent-logs')
    def recent_logs(self, request):
        """대시보드 위젯용 최근 10개 계약 로그 조회 (RLS 권한 적용 및 가벼운 직렬화)"""
        queryset = self.filter_queryset(self.get_queryset()).filter(is_active=True).select_related(
            'project',
            'contractor',
            'unit_type',
            'key_unit__houseunit__building_unit',
            'contractprice'
        ).order_by('-created')[:10]

        serializer = SimpleContractLogSerializer(queryset, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def find_page(self, request):
        """특정 ID의 항목이 몇 번째 페이지에 있는지 찾기"""
        highlight_id = request.query_params.get('highlight_id')
        if not highlight_id:
            return Response({'error': 'highlight_id parameter required'}, status=400)

        try:
            highlight_id = int(highlight_id)
        except ValueError:
            return Response({'error': 'highlight_id must be integer'}, status=400)

        # 현재 필터 및 정렬 조건을 적용한 queryset 가져오기
        queryset = self.filter_queryset(self.get_queryset())

        if not queryset.filter(pk=highlight_id).exists():
            return Response({'error': 'Item not found'}, status=404)

        try:
            limit = max(1, min(500, int(request.query_params.get('limit', 15))))
        except (ValueError, TypeError):
            limit = 15

        ordered_pks = list(queryset.values_list('pk', flat=True))
        try:
            items_before = ordered_pks.index(highlight_id)
        except ValueError:
            return Response({'error': 'Item not found'}, status=404)

        page_number = (items_before // limit) + 1
        return Response({'page': page_number})

    @action(detail=False, methods=['get'], url_path='payment-summary')
    def payment_summary(self, request):
        """
        Get a payment summary for contracts with installment-wise totals.

        Query Parameters:
            - project: Project ID (required)
            - order_group: OrderGroup ID (optional)
            - unit_type: UnitType ID (optional)
            - use_cache: Boolean (default: true)
        """
        project_id = request.query_params.get('project')
        order_group_id = request.query_params.get('order_group')
        unit_type_id = request.query_params.get('unit_type')
        use_cache = request.query_params.get('use_cache', 'true').lower() == 'true'

        if not project_id:
            return Response(
                {'error': 'project parameter is required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            pid_int = int(project_id)
            og_int = int(order_group_id) if order_group_id else None
            ut_int = int(unit_type_id) if unit_type_id else None
        except (ValueError, TypeError):
            return Response({'error': 'Invalid ID parameter'}, status=status.HTTP_400_BAD_REQUEST)

        user = request.user
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            if pid_int not in get_accessible_project_ids(user):
                return Response({'detail': '해당 프로젝트에 대한 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            project = Project.objects.select_related('issue_project').get(id=pid_int)
            if is_project_locked(getattr(project, 'issue_project', None)):
                return Response({'detail': '잠금보관 상태의 프로젝트에는 접근할 수 없습니다.'}, status=status.HTTP_403_FORBIDDEN)
            order_group = OrderGroup.objects.get(id=og_int, project=project) if og_int else None
            unit_type = UnitType.objects.get(id=ut_int, project=project) if ut_int else None

        except (Project.DoesNotExist, OrderGroup.DoesNotExist, UnitType.DoesNotExist):
            return Response(
                {'error': 'Invalid ID provided.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Generate versioned cache key (invalidated when project contracts/prices change)
        ver = get_payment_summary_cache_version(project.pk)
        cache_key = f'payment_summary_{project.pk}_v{ver}_{og_int}_{ut_int}'

        if use_cache:
            cached_result = cache.get(cache_key)
            if cached_result:
                return Response(cached_result)

        # Get payment summary
        summary_data = get_project_payment_summary(project, order_group, unit_type)
        summary_data['project'] = project
        summary_data['order_group'] = order_group
        summary_data['unit_type'] = unit_type

        # Serialize result
        serializer = PaymentSummarySerializer(summary_data)
        result = serializer.data

        if use_cache:
            cache.set(cache_key, result, timeout=3600)  # Cache for 1 hour

        return Response(result)

    @action(detail=True, methods=['get'], url_path='payment-plan')
    def payment_plan(self, request, pk=None):
        """
        Get a payment plan for a specific contract using get_contract_payment_plan.

        Returns:
            List of installment orders with calculated amounts for the contract.
        """
        contract = self.get_object()
        try:
            payment_plan = get_contract_payment_plan(contract)

            # Serialize the data
            result = []
            for plan_item in payment_plan:
                installment_order = plan_item['installment_order']
                result.append({
                    'installment_order': {
                        'pk': installment_order.pk,
                        'pay_sort': installment_order.pay_sort,
                        'pay_code': installment_order.pay_code,
                        'pay_time': installment_order.pay_time,
                        'pay_name': installment_order.pay_name,
                        'alias_name': installment_order.alias_name,
                        'pay_amt': installment_order.pay_amt,
                        'pay_ratio': installment_order.pay_ratio,
                        'pay_due_date': installment_order.pay_due_date,
                        'days_since_prev': installment_order.days_since_prev,
                        'is_except_price': installment_order.is_except_price,
                    },
                    'amount': plan_item['amount'],
                    'source': plan_item['source']
                })

            return Response(result)

        except (Http404, APIException):
            raise
        except Exception:
            logger.exception('payment_plan 조회 실패 (contract_pk=%s)', getattr(contract, 'pk', None))
            return Response(
                {'error': 'Failed to get payment plan due to an internal error.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['get'], url_path='price-payment-plan')
    def price_payment_plan(self, request, pk=None):
        """
        Contract의 ContractPrice JSON 기반 납부 계획 조회 (고성능)
        기존 get_contract_payment_plan 함수 대비 6.7x 성능 향상 (0.004164s vs 0.027694s)
        """
        contract = self.get_object()
        try:
            # Contract의 ContractPrice 조회
            try:
                contract_price = contract.contractprice
            except ObjectDoesNotExist:
                return Response(
                    {'error': 'ContractPrice not found for this contract'},
                    status=status.HTTP_404_NOT_FOUND
                )

            # JSON 방식으로 빠른 응답
            serializer = ContractPriceWithPaymentPlanSerializer(contract_price)
            return Response(serializer.data)

        except (Http404, APIException):
            raise
        except Exception:
            logger.exception('price_payment_plan 조회 실패 (contract_pk=%s)', getattr(contract, 'pk', None))
            return Response(
                {'error': 'Failed to get payment plan due to an internal error.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=False, methods=['get'], url_path='multi-project-payment-summary')
    def multi_project_payment_summary(self, request):
        """
        Get a payment summary for multiple projects.

        Query Parameters:
            - projects: Comma-separated project IDs (required)
            - order_group: OrderGroup ID (optional)
            - unit_type: UnitType ID (optional)
        """
        project_ids_str = request.query_params.get('projects', '')
        order_group_id = request.query_params.get('order_group')
        unit_type_id = request.query_params.get('unit_type')

        if not project_ids_str:
            return Response(
                {'error': 'projects parameter is required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            project_ids = list(dict.fromkeys(int(pid.strip()) for pid in project_ids_str.split(',') if pid.strip()))
            if not project_ids:
                return Response(
                    {'error': 'projects parameter must contain valid project IDs'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            if len(project_ids) > 50:
                return Response(
                    {'error': 'At most 50 projects can be summarized at once'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            og_int = int(order_group_id) if order_group_id else None
            ut_int = int(unit_type_id) if unit_type_id else None

            user = request.user
            if not (user.is_superuser or getattr(user, 'work_manager', False)):
                allowed_ids = set(get_accessible_project_ids(user))
                if not set(project_ids).issubset(allowed_ids):
                    return Response({'detail': '접근 권한이 없는 프로젝트가 포함되어 있습니다.'}, status=status.HTTP_403_FORBIDDEN)

            projects = list(Project.objects.select_related('issue_project').filter(id__in=project_ids))
            if len(projects) != len(project_ids):
                return Response(
                    {'error': 'Some project IDs are invalid'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            if any(is_project_locked(getattr(p, 'issue_project', None)) for p in projects):
                return Response(
                    {'detail': '잠금보관 상태의 프로젝트가 포함되어 있습니다.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

            order_group = OrderGroup.objects.get(id=og_int, project_id__in=project_ids) if og_int else None
            unit_type = UnitType.objects.get(id=ut_int, project_id__in=project_ids) if ut_int else None

        except (ValueError, TypeError, OrderGroup.DoesNotExist, UnitType.DoesNotExist):
            return Response(
                {'error': 'Invalid parameter provided'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Get combined payment summary
        summary_data = get_multiple_projects_payment_summary(projects, order_group, unit_type)
        summary_data['projects'] = [p.id for p in projects]
        summary_data['order_group'] = order_group
        summary_data['unit_type'] = unit_type

        # Serialize result
        serializer = MultiProjectPaymentSummarySerializer(summary_data)
        return Response(serializer.data)


class ContractSetViewSet(ContractViewSet):
    serializer_class = ContractSetSerializer

    def get_queryset(self):
        """ContractSetSerializer에서 요구하는 모든 관계들을 미리 select/prefetch하여 N+1 쿼리 방지"""
        user = self.request.user
        qs = Contract.objects.select_related(
            'project',
            'order_group',
            'unit_type',
            'key_unit__houseunit__floor_type',
            'key_unit__houseunit__building_unit',
            'contractprice',
            'contractor__contractorcontact',
            'contractor__sensitive_info',
            'updator',
        ).prefetch_related(
            'contractor__addresses',  # contractoraddress property N+1 방지
            'contractor__contractor_files__creator',
            Prefetch(
                'payments',
                queryset=ContractPayment.objects.select_related(
                    'accounting_entry',
                    'installment_order',
                ).order_by('deal_date', 'created_at')
            )
        ).exclude(project__issue_project__status='9')
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user))

    @staticmethod
    def _batch_inject_payment_transactions(contracts):
        """목록 내 모든 계약의 납부 분개에 대해 related_transaction을 단일 쿼리로 일괄 주입 (N+1 방지)"""
        tx_ids = set()
        entries = []
        for contract in contracts:
            payments = getattr(contract, '_prefetched_objects_cache', {}).get('payments', [])
            for payment in payments:
                entry = getattr(payment, 'accounting_entry', None)
                if entry and not hasattr(entry, '_related_transaction') and entry.transaction_id:
                    tx_ids.add(entry.transaction_id)
                    entries.append(entry)
        if tx_ids:
            tx_map = {
                tx.transaction_id: tx
                for tx in ProjectBankTransaction.objects.filter(transaction_id__in=tx_ids).select_related('bank_account')
            }
            for entry in entries:
                entry._related_transaction = tx_map.get(entry.transaction_id)

    @staticmethod
    def _batch_inject_pricing_contexts(contracts):
        """목록 내 계약들의 프로젝트별 pricing context를 일괄 주입하여 get_last_paid_order N+1 방지"""
        ctx_by_project_id = {}
        for contract in contracts:
            proj = getattr(contract, 'project', None)
            if proj and contract.project_id:
                if contract.project_id not in ctx_by_project_id:
                    ctx_by_project_id[contract.project_id] = build_project_pricing_context(proj)
                contract._project_pricing_ctx = ctx_by_project_id[contract.project_id]

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            self._batch_inject_payment_transactions(page)
            self._batch_inject_pricing_contexts(page)
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        instances = list(queryset)
        self._batch_inject_payment_transactions(instances)
        self._batch_inject_pricing_contexts(instances)
        serializer = self.get_serializer(instances, many=True)
        return Response(serializer.data)

    def perform_update(self, serializer):
        from_page = self.request.data.get('from_page')
        if from_page and serializer.instance:
            setattr(serializer.instance, '_from_page', from_page)
        instance = serializer.save(updator=self.request.user)
        if from_page:
            setattr(instance, '_from_page', from_page)
        return instance

    @action(detail=False, methods=['get'])
    def find_page(self, request):
        """특정 ID의 항목이 몇 번째 페이지에 있는지 찾기"""
        highlight_id = request.query_params.get('highlight_id')
        if not highlight_id:
            return Response({'error': 'highlight_id parameter required'}, status=400)

        try:
            highlight_id = int(highlight_id)
        except ValueError:
            return Response({'error': 'highlight_id must be integer'}, status=400)

        # heavy select/prefetch를 제외한 가벼운 쿼리셋에 동일 필터/정렬 적용
        user = self.request.user
        base_qs = Contract.objects.exclude(project__issue_project__status='9')
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            base_qs = base_qs.filter(project_id__in=get_accessible_project_ids(user))
        queryset = self.filter_queryset(base_qs)

        if not queryset.filter(pk=highlight_id).exists():
            return Response({'error': 'Item not found'}, status=404)

        try:
            limit = max(1, min(500, int(request.query_params.get('limit', 10))))
        except (ValueError, TypeError):
            limit = 10

        ordered_pks = list(queryset.values_list('pk', flat=True))
        try:
            items_before = ordered_pks.index(highlight_id)
        except ValueError:
            return Response({'error': 'Item not found'}, status=404)

        page_number = (items_before // limit) + 1
        return Response({'page': page_number})


class SimpleContractViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = SimpleContractSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    required_permission = 'contract.read'
    pagination_class = PageNumberPaginationThreeThousand
    filterset_class = ContractFilter
    search_fields = ('serial_number', 'contractor__name')
    ordering_fields = ('created', 'contractor__contract_date', 'serial_number', 'contractor__name')
    ordering = ['-created', '-pk']

    def get_queryset(self):
        user = self.request.user
        qs = Contract.objects.select_related('contractor').filter(
            is_active=True, contractor__is_active=True
        ).exclude(project__issue_project__status='9')
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user))


class ContractPriceViewSet(viewsets.ModelViewSet):
    queryset = ContractPrice.objects.all()
    serializer_class = ContractPriceSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filterset_fields = ('contract__project', 'contract__order_group',
                        'contract__unit_type', 'contract__is_active',
                        'contract__contractor__status')

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return 'contract.read'
        if self.action == 'create':
            return 'contract.create'
        if self.action in ('update', 'partial_update'):
            return 'contract.update'
        if self.action == 'destroy':
            return 'contract.delete'
        return 'contract.read'

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().select_related(
            'contract__project',
            'contract__order_group',
            'contract__unit_type',
            'house_unit__unit_type',
            'order_group'
        ).exclude(
            Q(contract__project__issue_project__status='9')
            | Q(contract__isnull=True, house_unit__unit_type__project__issue_project__status='9')
        )
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        allowed_ids = get_accessible_project_ids(user)
        return qs.filter(
            Q(contract__project_id__in=allowed_ids) |
            Q(contract__isnull=True, house_unit__unit_type__project_id__in=allowed_ids)
        )

    @staticmethod
    def _resolve_target_project(serializer, instance=None):
        contract = serializer.validated_data.get('contract') or (instance.contract if instance else None)
        if contract:
            return contract.project
        house_unit = serializer.validated_data.get('house_unit') or (instance.house_unit if instance else None)
        if house_unit and house_unit.unit_type_id:
            return house_unit.unit_type.project
        return None

    def perform_create(self, serializer):
        project = self._resolve_target_project(serializer)
        _ensure_project_write_access(self.request.user, project, 'contract.create')
        serializer.save()

    def perform_update(self, serializer):
        project = self._resolve_target_project(serializer, serializer.instance)
        _ensure_project_write_access(self.request.user, project, 'contract.update')
        serializer.save()


class SubsSummaryViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = SubsSummarySerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    required_permission = 'contract.read'
    filterset_fields = ('project',)

    def get_queryset(self):
        user = self.request.user
        qs = Contract.objects.filter(is_active=True, contractor__status=1).exclude(
            project__issue_project__status='9'
        )
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            qs = qs.filter(project_id__in=get_accessible_project_ids(user))
        return qs.values('unit_type').annotate(num_cont=Count('pk'))


class ContSumFilter(FilterSet):
    to_contract_date = DateFilter(field_name='contractor__contract_date', lookup_expr='lte', label='계약일자까지')

    class Meta:
        model = Contract
        fields = ('project', 'to_contract_date')


class ContSummaryViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = ContSummarySerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    required_permission = 'contract.read'
    filterset_class = ContSumFilter

    def get_queryset(self):
        # status '2'(계약) 및 '3'(변경처리중) 모두 유효한 계약자 상태임
        user = self.request.user
        qs = Contract.objects.filter(is_active=True, contractor__status__in=['2', '3']).exclude(
            project__issue_project__status='9'
        )
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            qs = qs.filter(project_id__in=get_accessible_project_ids(user))
        return qs.values('order_group', 'unit_type') \
            .annotate(conts_num=Count('order_group')) \
            .annotate(price_sum=Sum('contractprice__price'))


class ContractAggreateView(APIView):
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    required_permission = 'contract.read'

    def get(self, request, project_id):
        try:
            pid_int = int(project_id)
        except (ValueError, TypeError):
            return Response({'detail': 'Invalid project ID'}, status=status.HTTP_400_BAD_REQUEST)

        user = request.user
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            if pid_int not in get_accessible_project_ids(user):
                return Response({'detail': '해당 프로젝트에 대한 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            project = Project.objects.select_related('issue_project').get(pk=pid_int)
        except Project.DoesNotExist:
            return Response({'detail': 'Project not found'}, status=status.HTTP_404_NOT_FOUND)

        if is_project_locked(getattr(project, 'issue_project', None)):
            return Response({'detail': '잠금보관 상태의 프로젝트에는 접근할 수 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        counts = Contractor.objects.filter(
            contract__project=project,
            contract__is_active=True,
        ).aggregate(
            subs_num=Count('id', filter=Q(status='1')),
            conts_num=Count('id', filter=Q(status__in=['2', '3'])),
        )
        subs_num = counts['subs_num'] or 0
        conts_num = counts['conts_num'] or 0
        non_conts_num = project.num_unit - conts_num if project.num_unit else 0

        data = {
            'total_units': project.num_unit or 0,
            'subs_num': subs_num,
            'conts_num': conts_num,
            'non_conts_num': non_conts_num
        }

        serializer = ContractAggregateSerializer(data)
        return Response(serializer.data)


class ContractorViewSet(viewsets.ModelViewSet):
    queryset = Contractor.objects.all()
    serializer_class = ContractorSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filterset_fields = ('contract__project', 'gender', 'qualification', 'status', 'is_active')
    search_fields = ('name', 'note', 'contract__serial_number', 'contract__succession__seller__name',
                     'addresses__id_address1', 'addresses__id_address2',
                     'addresses__id_address3', 'addresses__dm_address1',
                     'addresses__dm_address2', 'addresses__dm_address3',
                     'contractorcontact__cell_phone', 'contractorcontact__home_phone',
                     'contractorcontact__other_phone', 'contractorcontact__email')
    ordering = ['-id']

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve', 'reveal_rrn', 'sensitive_logs'):
            return 'contract.read'
        if self.action == 'create':
            return 'contract.create'
        if self.action in ('update', 'partial_update', 'sensitive_info'):
            return 'contract.update'
        if self.action == 'destroy':
            return 'contract.delete'
        return 'contract.read'

    def get_queryset(self):
        user = self.request.user
        # [H-4] ContractorSerializer 직렬화 시 contract, project, 연락처 접근으로 발생하는 N+1 방지
        qs = Contractor.objects.select_related(
            'contract__project',
            'contract__order_group',
            'contract__unit_type',
            'prev_contract__project',
            'curr_contractor',
            'prev_contractor',
            'contractorrelease',
            'contractorcontact',
            'sensitive_info',
        ).prefetch_related(
            'addresses',
        )
        if self.action not in ('reveal_rrn', 'sensitive_info'):
            qs = qs.exclude(
                Q(contract__project__issue_project__status='9')
                | Q(prev_contract__project__issue_project__status='9')
                | Q(curr_contractor__contract__project__issue_project__status='9')
            )
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        allowed_ids = get_accessible_project_ids(user)
        return qs.filter(Q(contract__project_id__in=allowed_ids) | Q(prev_contract__project_id__in=allowed_ids))

    def perform_create(self, serializer):
        contract = serializer.validated_data.get('contract')
        if contract:
            _ensure_project_write_access(self.request.user, contract.project, 'contract.create')
        serializer.save(creator=self.request.user)

    def perform_update(self, serializer):
        contract = serializer.validated_data.get('contract') or getattr(serializer.instance, 'contract', None) or getattr(serializer.instance, 'prev_contract', None)
        if contract:
            _ensure_project_write_access(self.request.user, contract.project, 'contract.update')
        serializer.save()

    def perform_destroy(self, instance):
        raise serializers.ValidationError({
            'detail': '계약자 정보는 직접 삭제할 수 없습니다. 계약 해지(ContractorRelease) 또는 권리의무승계를 이용하십시오.'
        })

    @action(detail=True, methods=['post', 'delete'], url_path='sensitive-info')
    def sensitive_info(self, request, pk=None):
        """
        계약자 고유식별정보(주민등록번호) 등록/갱신(POST) 및 파기(DELETE)
        - 계약 담당자(contract.update) 이상 입력 가능, 응답에는 마스킹 값만 반환(Write-Only)
        """
        contractor = self.get_object()
        ensure_contractor_project_access(request.user, contractor, 'contract.update')

        if request.method == 'DELETE':
            purpose = str(request.data.get('purpose') or request.query_params.get('purpose') or '담당자 요청에 의한 식별정보 파기')
            ContractorSensitiveService.purge_rrn(
                contractor=contractor,
                actor=request.user,
                purpose=purpose,
                ip_address=get_client_ip(request),
            )
            return Response({
                'pk': contractor.pk,
                'has_rrn': False,
                'rrn_masked': '',
                'rrn_legal_basis': '',
            }, status=status.HTTP_200_OK)

        req_serializer = ContractorSensitiveUpsertSerializer(data=request.data)
        req_serializer.is_valid(raise_exception=True)
        info = ContractorSensitiveService.upsert_rrn(
            contractor=contractor,
            raw_rrn=req_serializer.validated_data['rrn'],
            legal_basis=req_serializer.validated_data.get('legal_basis', '1'),
            actor=request.user,
            purpose=req_serializer.validated_data.get('purpose') or '계약자 식별정보 등록/갱신',
            ip_address=get_client_ip(request),
        )
        contractor.refresh_from_db()
        return Response({
            'pk': contractor.pk,
            'birth_date': contractor.birth_date,
            'gender': contractor.gender,
            'has_rrn': True,
            'rrn_masked': info.rrn_masked,
            'rrn_legal_basis': info.legal_basis,
        }, status=status.HTTP_200_OK)

    @action(
        detail=True,
        methods=['post'],
        url_path='reveal-rrn',
        permission_classes=[permissions.IsAuthenticated, IsWorkManagerOnly, IbsModulePermission],
    )
    def reveal_rrn(self, request, pk=None):
        """
        계약자 주민등록번호 평문 단건 열람
        - 슈퍼유저(is_superuser) 및 업무관리자(work_manager)만 허용
        - 열람 사유(purpose) 필수 및 감사 로그 영구 기록
        """
        contractor = self.get_object()
        req_serializer = ContractorSensitiveRevealSerializer(data=request.data)
        req_serializer.is_valid(raise_exception=True)
        plain_rrn = ContractorSensitiveService.reveal_rrn(
            contractor=contractor,
            actor=request.user,
            purpose=req_serializer.validated_data['purpose'],
            ip_address=get_client_ip(request),
        )
        info = contractor.sensitive_info
        return Response({
            'pk': contractor.pk,
            'rrn': plain_rrn,
            'rrn_masked': info.rrn_masked,
            'legal_basis': info.legal_basis,
            'legal_basis_display': info.get_legal_basis_display(),
        }, status=status.HTTP_200_OK)

    @action(
        detail=False,
        methods=['get'],
        url_path='sensitive-logs',
        permission_classes=[permissions.IsAuthenticated, IsWorkManagerOnly, IbsModulePermission],
    )
    def sensitive_logs(self, request):
        """고유식별정보 열람/등록/출력/파기 감사 로그 조회 (슈퍼유저/업무관리자 전용)"""
        locked_project_ids = list(
            IssueProject.objects.filter(status='9', project__isnull=False).values_list('project_id', flat=True)
        )
        qs = ContractorSensitiveAccessLog.objects.select_related('actor__profile')
        if locked_project_ids:
            qs = qs.exclude(project_id_snapshot__in=locked_project_ids)
        project_id = request.query_params.get('project')
        contractor_id = request.query_params.get('contractor')
        if project_id:
            try:
                pid_int = int(project_id)
            except (TypeError, ValueError):
                return Response({'detail': 'project 파라미터는 정수여야 합니다.'}, status=status.HTTP_400_BAD_REQUEST)
            if pid_int in locked_project_ids:
                return Response({'detail': '잠금보관 상태의 프로젝트에는 접근할 수 없습니다.'}, status=status.HTTP_403_FORBIDDEN)
            qs = qs.filter(project_id_snapshot=pid_int)
        if contractor_id:
            try:
                qs = qs.filter(contractor_id=int(contractor_id))
            except (TypeError, ValueError):
                return Response({'detail': 'contractor 파라미터는 정수여야 합니다.'}, status=status.HTTP_400_BAD_REQUEST)
        page = self.paginate_queryset(qs)
        if page is not None:
            return self.get_paginated_response(ContractorSensitiveAccessLogSerializer(page, many=True).data)
        return Response(ContractorSensitiveAccessLogSerializer(qs[:200], many=True).data)


class SimpleContractorViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = SimpleContractorSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    required_permission = 'contract.read'
    pagination_class = PageNumberPaginationThreeThousand
    filterset_fields = ('contract__project', 'gender', 'qualification', 'status', 'is_active')
    search_fields = ('name', 'contract__serial_number')
    ordering = ['-id']

    def get_queryset(self):
        user = self.request.user
        qs = Contractor.objects.select_related('contract', 'prev_contract').exclude(
            Q(contract__project__issue_project__status='9')
            | Q(prev_contract__project__issue_project__status='9')
        )
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        allowed_ids = get_accessible_project_ids(user)
        return qs.filter(Q(contract__project_id__in=allowed_ids) | Q(prev_contract__project_id__in=allowed_ids))


class ContractFileViewSet(viewsets.ModelViewSet):
    """계약서 파일 업로드 관리"""
    queryset = ContractFile.objects.all()
    serializer_class = ContractFileSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    parser_classes = [MultiPartParser, FormParser]
    filterset_fields = ('contractor',)

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return 'contract.read'
        if self.action == 'upload_file':
            return ('contract.create', 'contract.update')
        if self.action == 'create':
            return 'contract.create'
        if self.action in ('update', 'partial_update'):
            return 'contract.update'
        if self.action == 'destroy':
            return 'contract.delete'
        return 'contract.read'

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().select_related('contractor', 'creator').exclude(
            Q(contractor__contract__project__issue_project__status='9')
            | Q(contractor__prev_contract__project__issue_project__status='9')
        )
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            allowed_ids = get_accessible_project_ids(user)
            queryset = queryset.filter(
                Q(contractor__contract__project_id__in=allowed_ids) |
                Q(contractor__prev_contract__project_id__in=allowed_ids)
            )
        return queryset

    def perform_create(self, serializer):
        contractor = serializer.validated_data.get('contractor')
        ensure_contractor_project_access(self.request.user, contractor, self.required_permission or 'contract.create')
        serializer.save(creator=self.request.user)

    def perform_update(self, serializer):
        # 파일 업데이트 시 creator는 유지하고 기타 필요한 로직 수행
        contractor = serializer.validated_data.get('contractor') or getattr(serializer.instance, 'contractor', None)
        ensure_contractor_project_access(self.request.user, contractor, self.required_permission or 'contract.update')
        serializer.save()

    @action(detail=False, methods=['post'], url_path='upload/(?P<contractor_id>[0-9]+)')
    def upload_file(self, request, contractor_id=None):
        """특정 계약자에 대한 파일 업로드"""
        qs = Contractor.objects.select_related(
            'contract__project__issue_project', 'prev_contract__project__issue_project'
        )
        if not (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
            allowed_ids = (
                set(get_accessible_project_ids(request.user, 'contract.create'))
                | set(get_accessible_project_ids(request.user, 'contract.update'))
            )
            qs = qs.filter(Q(contract__project_id__in=allowed_ids) | Q(prev_contract__project_id__in=allowed_ids))
        contractor = get_object_or_404(qs, pk=contractor_id)

        c_rel = contractor.contract or contractor.prev_contract
        issue_project = getattr(getattr(c_rel, 'project', None), 'issue_project', None)
        if issue_project and issue_project.status in ('2', '9'):
            return Response(
                {'detail': '닫힘 또는 잠금 상태의 프로젝트에는 파일을 업로드할 수 없습니다.'},
                status=status.HTTP_403_FORBIDDEN
            )

        if 'file' not in request.FILES:
            return Response(
                {'error': '파일이 제공되지 않았습니다.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        serializer = self.get_serializer(data=request.data)
        if serializer.is_valid():
            serializer.save(contractor=contractor, creator=request.user)
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class ContractDocumentViewSet(viewsets.ModelViewSet):
    """계약자 제출 서류 관리"""
    queryset = ContractDocument.objects.all()
    serializer_class = ContractDocumentSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filterset_fields = ('contractor', 'required_document__sort', 'required_document', 'contractor__contract__project')

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return 'contract.read'
        if self.action == 'create':
            return 'contract.create'
        if self.action in ('update', 'partial_update'):
            return 'contract.update'
        if self.action == 'destroy':
            return 'contract.delete'
        return 'contract.read'

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().select_related(
            'contractor', 'required_document__document_type'
        ).prefetch_related('files__uploader').exclude(
            Q(contractor__contract__project__issue_project__status='9')
            | Q(contractor__prev_contract__project__issue_project__status='9')
        )
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            allowed_ids = get_accessible_project_ids(user)
            queryset = queryset.filter(
                Q(contractor__contract__project_id__in=allowed_ids) |
                Q(contractor__prev_contract__project_id__in=allowed_ids)
            )
        return queryset

    def _validate_document_contractor(self, serializer, perm_code: str):
        contractor = serializer.validated_data.get('contractor') or getattr(serializer.instance, 'contractor', None)
        req_doc = serializer.validated_data.get('required_document') or getattr(serializer.instance, 'required_document', None)
        ensure_contractor_project_access(self.request.user, contractor, perm_code)
        if contractor and req_doc:
            c_rel = contractor.contract or contractor.prev_contract
            c_proj_id = getattr(c_rel, 'project_id', None)
            if c_proj_id and req_doc.project_id != c_proj_id:
                raise serializers.ValidationError({
                    'required_document': '계약자의 소속 프로젝트와 구비서류의 프로젝트가 일치하지 않습니다.'
                })

    def perform_create(self, serializer):
        self._validate_document_contractor(serializer, self.required_permission or 'contract.create')
        serializer.save(creator=self.request.user)

    def perform_update(self, serializer):
        self._validate_document_contractor(serializer, self.required_permission or 'contract.update')
        serializer.save(updator=self.request.user)


class ContractDocumentFileViewSet(viewsets.ModelViewSet):
    """계약자 제출 서류 첨부 파일 관리"""
    queryset = ContractDocumentFile.objects.all()
    serializer_class = ContractDocumentFileSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    parser_classes = [MultiPartParser, FormParser]
    filterset_fields = ('contract_document',)

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return 'contract.read'
        if self.action == 'upload_file':
            return ('contract.create', 'contract.update')
        if self.action == 'create':
            return 'contract.create'
        if self.action in ('update', 'partial_update'):
            return 'contract.update'
        if self.action == 'destroy':
            return 'contract.delete'
        return 'contract.read'

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().select_related('contract_document', 'uploader').exclude(
            Q(contract_document__contractor__contract__project__issue_project__status='9')
            | Q(contract_document__contractor__prev_contract__project__issue_project__status='9')
        )
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            allowed_ids = get_accessible_project_ids(user)
            queryset = queryset.filter(
                Q(contract_document__contractor__contract__project_id__in=allowed_ids) |
                Q(contract_document__contractor__prev_contract__project_id__in=allowed_ids)
            )
        return queryset

    def perform_create(self, serializer):
        doc = serializer.validated_data.get('contract_document')
        if not doc:
            raise serializers.ValidationError({'contract_document': '제출 서류(contract_document) 정보가 필요합니다.'})
        contractor = getattr(doc, 'contractor', None)
        ensure_contractor_project_access(self.request.user, contractor, self.required_permission or 'contract.create')
        serializer.save(uploader=self.request.user)

    def perform_update(self, serializer):
        doc = serializer.validated_data.get('contract_document') or getattr(serializer.instance, 'contract_document', None)
        contractor = getattr(doc, 'contractor', None)
        ensure_contractor_project_access(self.request.user, contractor, self.required_permission or 'contract.update')
        serializer.save()

    @action(detail=False, methods=['post'], url_path='upload/(?P<contract_document_id>[0-9]+)')
    def upload_file(self, request, contract_document_id=None):
        """특정 제출 서류에 대한 파일 업로드"""
        qs = ContractDocument.objects.select_related(
            'contractor__contract__project__issue_project',
            'contractor__prev_contract__project__issue_project'
        )
        if not (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
            allowed_ids = (
                set(get_accessible_project_ids(request.user, 'contract.create'))
                | set(get_accessible_project_ids(request.user, 'contract.update'))
            )
            qs = qs.filter(
                Q(contractor__contract__project_id__in=allowed_ids) |
                Q(contractor__prev_contract__project_id__in=allowed_ids)
            )
        contract_document = get_object_or_404(qs, pk=contract_document_id)

        contractor = contract_document.contractor
        c_rel = (contractor.contract or contractor.prev_contract) if contractor else None
        issue_project = getattr(getattr(c_rel, 'project', None), 'issue_project', None)
        if issue_project and issue_project.status in ('2', '9'):
            return Response(
                {'detail': '닫힘 또는 잠금 상태의 프로젝트에는 파일을 업로드할 수 없습니다.'},
                status=status.HTTP_403_FORBIDDEN
            )

        if 'file' not in request.FILES:
            return Response(
                {'error': '파일이 제공되지 않았습니다.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        serializer = self.get_serializer(data=request.data)
        if serializer.is_valid():
            serializer.save(contract_document=contract_document, uploader=request.user)
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class ContAddressViewSet(viewsets.ModelViewSet):
    queryset = ContractorAddress.objects.all()
    serializer_class = ContractorAddressSerializer
    filterset_fields = ('contractor', 'is_current')
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    ordering = ['-id']

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return 'contract.read'
        if self.action == 'create':
            return 'contract.create'
        if self.action in ('update', 'partial_update'):
            return 'contract.update'
        if self.action == 'destroy':
            return 'contract.delete'
        return 'contract.read'

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().exclude(
            Q(contractor__contract__project__issue_project__status='9')
            | Q(contractor__prev_contract__project__issue_project__status='9')
        )
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            allowed_ids = get_accessible_project_ids(user)
            queryset = queryset.filter(
                Q(contractor__contract__project_id__in=allowed_ids) |
                Q(contractor__prev_contract__project_id__in=allowed_ids)
            )
        return queryset

    def perform_create(self, serializer):
        contractor = serializer.validated_data.get('contractor')
        ensure_contractor_project_access(self.request.user, contractor, self.required_permission or 'contract.create')
        serializer.save(creator=self.request.user)

    def perform_update(self, serializer):
        # 업데이트 시 최초 등록자(creator) 정보 유지
        contractor = serializer.validated_data.get('contractor') or getattr(serializer.instance, 'contractor', None)
        ensure_contractor_project_access(self.request.user, contractor, self.required_permission or 'contract.update')
        serializer.save()


class ContContactViewSet(viewsets.ModelViewSet):
    queryset = ContractorContact.objects.all()
    serializer_class = ContractorContactSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    ordering = ['-id']

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return 'contract.read'
        if self.action == 'create':
            return 'contract.create'
        if self.action in ('update', 'partial_update'):
            return 'contract.update'
        if self.action == 'destroy':
            return 'contract.delete'
        return 'contract.read'

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().exclude(
            Q(contractor__contract__project__issue_project__status='9')
            | Q(contractor__prev_contract__project__issue_project__status='9')
        )
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            allowed_ids = get_accessible_project_ids(user)
            queryset = queryset.filter(
                Q(contractor__contract__project_id__in=allowed_ids) |
                Q(contractor__prev_contract__project_id__in=allowed_ids)
            )
        return queryset

    def perform_create(self, serializer):
        contractor = serializer.validated_data.get('contractor')
        ensure_contractor_project_access(self.request.user, contractor, self.required_permission or 'contract.create')
        serializer.save(creator=self.request.user)

    def perform_update(self, serializer):
        # 업데이트 시 최초 등록자(creator) 정보 유지
        contractor = serializer.validated_data.get('contractor') or getattr(serializer.instance, 'contractor', None)
        ensure_contractor_project_access(self.request.user, contractor, self.required_permission or 'contract.update')
        serializer.save()


class ContractorConsultationLogsViewSet(viewsets.ModelViewSet):
    """계약자 상담 내역 관리"""
    queryset = ContractorConsultationLogs.objects.select_related(
        'contractor', 'consultant', 'creator', 'updator'
    ).all()
    serializer_class = ContractorConsultationLogsSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filterset_fields = ('contractor', 'status', 'category', 'channel')
    ordering = ['-consultation_date', '-created']

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return 'contract.read'
        if self.action == 'create':
            return 'contract.create'
        if self.action in ('update', 'partial_update'):
            return 'contract.update'
        if self.action == 'destroy':
            return 'contract.delete'
        return 'contract.read'

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().select_related(
            'contractor__contract__project',
            'consultant',
            'creator',
            'updator'
        ).exclude(
            Q(contractor__contract__project__issue_project__status='9')
            | Q(contractor__prev_contract__project__issue_project__status='9')
        )
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            allowed_ids = get_accessible_project_ids(user)
            queryset = queryset.filter(
                Q(contractor__contract__project_id__in=allowed_ids) |
                Q(contractor__prev_contract__project_id__in=allowed_ids)
            )
        return queryset

    def perform_create(self, serializer):
        contractor = serializer.validated_data.get('contractor')
        ensure_contractor_project_access(self.request.user, contractor, self.required_permission or 'contract.create')
        serializer.save(creator=self.request.user, consultant=self.request.user)

    def perform_update(self, serializer):
        contractor = serializer.validated_data.get('contractor') or getattr(serializer.instance, 'contractor', None)
        ensure_contractor_project_access(self.request.user, contractor, self.required_permission or 'contract.update')
        serializer.save(updator=self.request.user)


class SuccessionViewSet(viewsets.ModelViewSet):
    queryset = Succession.objects.all()
    serializer_class = SuccessionSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filterset_fields = ('contract__project',)
    search_fields = ('contract__serial_number', 'seller__name', 'buyer__name', 'note')

    @property
    def required_permission(self):
        return 'contract.read' if self.action in ('list', 'retrieve', 'find_page') else 'contract.succession'

    def get_queryset(self):
        user = self.request.user
        # [M-2] SuccessionSerializer 직렬화 시 seller/buyer/contract/project 접근으로 발생하는 N+1 방지
        queryset = Succession.objects.select_related(
            'seller',
            'buyer__sensitive_info',
            'buyer__contractorcontact',
            'contract__project',
            'contract__order_group',
            'contract__unit_type',
        ).prefetch_related(
            'buyer__addresses',
        ).exclude(contract__project__issue_project__status='9')
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            allowed_ids = get_accessible_project_ids(user)
            queryset = queryset.filter(contract__project_id__in=allowed_ids)
        return queryset.annotate(
            is_ongoing=Case(
                When(status__in=['1', '2'], then=Value(1)),
                default=Value(0),
                output_field=IntegerField()
            )
        ).order_by('-is_ongoing', '-apply_date', '-id')

    def perform_create(self, serializer):
        raw_cid = self.request.data.get('contract')
        try:
            contract = Contract.objects.select_related('project__issue_project').filter(
                pk=int(raw_cid)
            ).first() if raw_cid else None
        except (TypeError, ValueError):
            contract = None
        user = self.request.user
        if contract:
            _ensure_project_write_access(user, contract.project, self.required_permission or 'contract.succession')
        serializer.save(creator=user)

    @transaction.atomic
    def perform_update(self, serializer):
        instance = Succession.objects.select_for_update().get(pk=serializer.instance.pk)
        old_status = instance.status
        new_status = serializer.validated_data.get('status', old_status)

        # 종결 상태('3' 승계완료, '9' 승계취소)에서의 상태 변경/부활 전면 차단
        if old_status == '3' and new_status != '3':
            raise serializers.ValidationError({'detail': '이미 변경인가(승계 완료)가 처리된 건의 상태는 변경할 수 없습니다.'})
        if old_status == '9' and new_status != '9':
            raise serializers.ValidationError({'detail': '이미 취소된 승계 건의 상태는 복원할 수 없습니다.'})

        # 취소('9') 상태 전이 시 양도인 복구 및 양수인 비활성화는 SuccessionSerializer.update()에서 일괄 처리됨
        serializer.save(updator=self.request.user)

    @transaction.atomic
    def perform_destroy(self, instance):
        if instance.status == '3':
            raise serializers.ValidationError({'detail': '이미 변경인가(승계 완료)가 처리된 건은 삭제할 수 없습니다.'})

        seller = instance.seller
        buyer = instance.buyer

        # 1. 진행 중('1', '2')인 경우에만 양도인(seller) 계약 상태 원상 복구
        if instance.status in ('1', '2') and seller:
            seller.contract = instance.contract
            seller.prev_contract = None
            seller.status = '2'  # 정상 계약자
            seller.change_type = None
            seller.is_active = True
            seller.save()
            ContractorSensitiveService.clear_retention(seller)

        # 2. Succession 레코드 삭제
        instance.delete()

        # 3. 양수인(buyer) 개인정보 완전 파기 (미연결 양수인만 정리)
        if buyer and not buyer.contract_id:
            ContractorSensitiveService.purge_rrn(
                contractor=buyer,
                actor=self.request.user,
                purpose='권리의무승계 진행 중 건 삭제로 인한 양수인 식별정보 파기',
                ip_address=get_client_ip(self.request),
            )
            buyer.delete()

    @action(detail=False, methods=['get'], url_path='find-page')
    def find_page(self, request):
        """특정 ID의 Succession 항목이 몇 번째 페이지에 있는지 찾기"""
        highlight_id = request.query_params.get('highlight_id')
        project_id = request.query_params.get('project')

        if not highlight_id:
            return Response({'error': 'highlight_id parameter required'}, status=400)
        if not project_id:
            return Response({'error': 'project parameter required'}, status=400)

        try:
            highlight_id = int(highlight_id)
            project_id = int(project_id)
        except ValueError:
            return Response({'error': 'highlight_id and project must be integers'}, status=400)

        # 프로젝트별 전체 Succession 목록 및 필터 적용
        queryset = self.filter_queryset(self.get_queryset().filter(contract__project_id=project_id))

        # 해당 ID가 존재하는지 확인
        try:
            target_item = queryset.get(pk=highlight_id)
        except Succession.DoesNotExist:
            return Response({'error': 'Item not found'}, status=404)

        # limit 파라미터 가져오기 (기본값은 10)
        try:
            limit = max(1, int(request.query_params.get('limit', 10)))
        except (ValueError, TypeError):
            limit = 10

        # Succession 모델의 정확한 신규 ordering: ['-is_ongoing', '-apply_date', '-id']
        target_is_ongoing = 1 if target_item.status in ('1', '2') else 0
        if target_is_ongoing == 1:
            items_before = queryset.filter(
                status__in=['1', '2']
            ).filter(
                Q(apply_date__gt=target_item.apply_date) |
                Q(apply_date=target_item.apply_date, id__gt=target_item.id)
            ).count()
        else:
            ongoing_count = queryset.filter(status__in=['1', '2']).count()
            finished_before_count = queryset.exclude(
                status__in=['1', '2']
            ).filter(
                Q(apply_date__gt=target_item.apply_date) |
                Q(apply_date=target_item.apply_date, id__gt=target_item.id)
            ).count()
            items_before = ongoing_count + finished_before_count

        page_number = (items_before // limit) + 1

        return Response({'page': page_number})


class ContReleaseViewSet(viewsets.ModelViewSet):
    queryset = ContractorRelease.objects.all()
    serializer_class = ContractorReleaseSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filterset_fields = ('project', 'status')
    search_fields = (
        'contractor__name',
        'contractor__contract__serial_number',
        'contractor__prev_contract__serial_number',
        'refund_account_depositor',
        'note',
    )

    @property
    def required_permission(self):
        return 'contract.read' if self.action in ('list', 'retrieve', 'find_page') else 'contract.release'

    def get_queryset(self):
        user = self.request.user
        # [M-3] ContractorReleaseSerializer 직렬화 시 contractor/project 및 contract 접근으로 발생하는 N+1 방지
        queryset = ContractorRelease.objects.select_related(
            'contractor__contract',
            'contractor__prev_contract',
            'project',
        ).exclude(project__issue_project__status='9')
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            allowed_ids = get_accessible_project_ids(user)
            queryset = queryset.filter(project_id__in=allowed_ids)
        return queryset.annotate(
            is_ongoing=Case(
                When(status__in=['1', '2', '3'], then=Value(1)),
                default=Value(0),
                output_field=IntegerField()
            )
        ).order_by('-is_ongoing', '-request_date', '-id')

    def perform_create(self, serializer):
        project = serializer.validated_data.get('project')
        _ensure_project_write_access(self.request.user, project, self.required_permission or 'contract.release')
        serializer.save(creator=self.request.user)

    @transaction.atomic
    def perform_update(self, serializer):
        instance = ContractorRelease.objects.select_for_update().get(pk=serializer.instance.pk)
        old_status = instance.status
        new_status = serializer.validated_data.get('status', old_status)

        # 1. 종결 상태('4' 해지확정, '9' 신청취소)에서의 상태 변경/부활 전면 차단
        if old_status == '4' and new_status != '4':
            raise serializers.ValidationError({'detail': '이미 해지가 확정 완료된 건의 상태는 변경할 수 없습니다.'})
        if old_status == '9' and new_status != '9':
            raise serializers.ValidationError({'detail': '이미 취소된 해지 신청 건의 상태는 복원할 수 없습니다.'})

        # 2. 신청/진행 중('1', '2', '3')에서 신청취소('9')로 변경 시 계약자 원래 상태('1' 또는 '2')로 정밀 복구
        if old_status in ('1', '2', '3') and new_status == '9':
            contractor = instance.contractor
            if contractor:
                contractor.status = '2' if contractor.contract_date else '1'
                contractor.change_type = None
                contractor.is_active = True
                contractor.save()
                if contractor.status == '2':
                    ContractorSensitiveService.clear_retention(contractor)

        serializer.save(updator=self.request.user)

    @transaction.atomic
    def perform_destroy(self, instance):
        # 1. 해지 확정건(status='4') 삭제 직접 차단
        if instance.status == '4':
            raise serializers.ValidationError({'detail': '이미 해지가 확정 완료된 건은 직접 삭제할 수 없습니다.'})

        contractor = instance.contractor

        # 2. 진행 중('1', '2', '3') 해지 신청 건 삭제 시에만 계약자 원래 상태('1' 또는 '2')로 복구
        if instance.status in ('1', '2', '3') and contractor:
            contractor.status = '2' if contractor.contract_date else '1'
            contractor.change_type = None
            contractor.is_active = True
            contractor.save()
            if contractor.status == '2':
                ContractorSensitiveService.clear_retention(contractor)

        # 3. ContractorRelease 레코드 삭제 (contractor, project는 PROTECT로 DB 안전 보존)
        instance.delete()

    @action(detail=False, methods=['get'], url_path='find-page')
    def find_page(self, request):
        """특정 ID의 ContractorRelease 항목이 몇 번째 페이지에 있는지 찾기"""
        highlight_id = request.query_params.get('highlight_id')
        project_id = request.query_params.get('project')

        if not highlight_id:
            return Response({'error': 'highlight_id parameter required'}, status=400)
        if not project_id:
            return Response({'error': 'project parameter required'}, status=400)

        try:
            highlight_id = int(highlight_id)
            project_id = int(project_id)
        except ValueError:
            return Response({'error': 'highlight_id and project must be integers'}, status=400)

        # 프로젝트별 전체 ContractorRelease 목록 및 필터 적용
        queryset = self.filter_queryset(self.get_queryset().filter(project_id=project_id))

        # 해당 ID가 존재하는지 확인
        try:
            target_item = queryset.get(pk=highlight_id)
        except ContractorRelease.DoesNotExist:
            return Response({'error': 'Item not found'}, status=404)

        # limit 파라미터 가져오기 (기본값은 10)
        try:
            limit = max(1, int(request.query_params.get('limit', 10)))
        except (ValueError, TypeError):
            limit = 10

        # ContractorRelease 모델의 정확한 신규 ordering: ['-is_ongoing', '-request_date', '-id']
        target_is_ongoing = 1 if target_item.status in ('1', '2', '3') else 0
        if target_is_ongoing == 1:
            items_before = queryset.filter(
                status__in=['1', '2', '3']
            ).filter(
                Q(request_date__gt=target_item.request_date) |
                Q(request_date=target_item.request_date, id__gt=target_item.id)
            ).count()
        else:
            ongoing_count = queryset.filter(status__in=['1', '2', '3']).count()
            finished_before_count = queryset.exclude(
                status__in=['1', '2', '3']
            ).filter(
                Q(request_date__gt=target_item.request_date) |
                Q(request_date=target_item.request_date, id__gt=target_item.id)
            ).count()
            items_before = ongoing_count + finished_before_count

        page_number = (items_before // limit) + 1

        return Response({'page': page_number})


# Contract Price Bulk Update API Views
def _parse_bool_flag(val, default=False):
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ('true', '1', 'yes')
    return bool(val)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def bulk_update_contract_prices(request):
    """
    프로젝트 내 모든 계약 가격 일괄 업데이트
    """
    project_id = request.data.get('project')
    dry_run = _parse_bool_flag(request.data.get('dry_run'), default=False)
    uncontracted_order_group_id = request.data.get('uncontracted_order_group')

    if not project_id:
        return Response({
            'success': False,
            'message': 'project parameter is required'
        }, status=status.HTTP_400_BAD_REQUEST)

    try:
        pid_int = int(project_id)
    except (ValueError, TypeError):
        return Response({
            'success': False,
            'message': 'project parameter must be an integer'
        }, status=status.HTTP_400_BAD_REQUEST)

    # 권한 검사를 Project 존재 조회보다 먼저 수행하여 존재 여부 오라클 차단
    if not (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
        if pid_int not in get_accessible_project_ids(request.user, 'contract.update'):
            return Response({
                'success': False,
                'message': '해당 프로젝트에 대한 계약 수정 권한이 없습니다.'
            }, status=status.HTTP_403_FORBIDDEN)

    try:
        project = Project.objects.select_related('issue_project').get(pk=pid_int)
    except Project.DoesNotExist:
        return Response({
            'success': False,
            'message': f'Project with ID {project_id} not found'
        }, status=status.HTTP_404_NOT_FOUND)

    issue_project = getattr(project, 'issue_project', None)
    if is_project_locked(issue_project) or is_project_closed(issue_project):
        return Response({
            'success': False,
            'message': '닫힘 또는 잠금보관 상태의 프로젝트 가격은 일괄 변경할 수 없습니다.'
        }, status=status.HTTP_403_FORBIDDEN)

    # 미계약 세대용 차수 검증
    order_group_for_uncontracted = None
    if uncontracted_order_group_id not in (None, ''):
        try:
            og_int = int(uncontracted_order_group_id)
        except (ValueError, TypeError):
            return Response({
                'success': False,
                'message': 'uncontracted_order_group parameter must be an integer'
            }, status=status.HTTP_400_BAD_REQUEST)
        try:
            order_group_for_uncontracted = OrderGroup.objects.get(
                pk=og_int,
                project=project
            )
        except OrderGroup.DoesNotExist:
            return Response({
                'success': False,
                'message': f'OrderGroup with ID {uncontracted_order_group_id} not found for project {project.name}'
            }, status=status.HTTP_404_NOT_FOUND)

    service = ContractPriceBulkUpdateService(project, order_group_for_uncontracted)

    try:
        validation_result = service.validate_project()
        if not validation_result['is_valid'] and not service.order_group_for_uncontracted:
            return Response({
                'success': False,
                'message': '업데이트할 유효한 계약이 없습니다',
                'data': validation_result
            }, status=status.HTTP_400_BAD_REQUEST)

        if dry_run:
            contracts = service.get_contracts_to_update()[:200]
            contract_list = [
                {
                    'id': contract.pk,
                    'serial_number': contract.serial_number,
                    'contractor_name': contract.contractor.name if hasattr(contract, 'contractor') else None,
                    'unit_type': contract.unit_type.name if contract.unit_type else None
                }
                for contract in contracts
            ]

            return Response({
                'success': True,
                'message': f'{validation_result["active_contracts_count"]}개 계약이 업데이트 대상입니다 (미리보기)',
                'data': {
                    'total_contracts': validation_result['active_contracts_count'],
                    'contracts': contract_list,
                    'project_info': validation_result
                }
            })

        else:
            result = service.update_all_contract_prices()

            if result['errors']:
                sanitized_errors = [
                    {
                        'contract_id': err.get('contract_id'),
                        'serial_number': err.get('serial_number'),
                        'error': '가격 업데이트 중 오류가 발생했습니다.',
                    }
                    for err in result['errors']
                ]
                logger.warning('bulk_update_contract_prices 부분 실패: %s', result['errors'])
                safe_result = {**result, 'errors': sanitized_errors}
                return Response({
                    'success': True,
                    'message': f"부분적으로 완료됨. {result['updated_count'] + result['created_count']}개 성공, {len(result['errors'])}개 실패",
                    'data': safe_result
                }, status=status.HTTP_206_PARTIAL_CONTENT)

            message_parts = [f"{result['updated_count'] + result['created_count']}개 계약가격 정보가 성공적으로 업데이트되었습니다"]

            if result.get('uncontracted_created_count', 0) > 0:
                message_parts.append(f"{result['uncontracted_created_count']}개 미계약 세대 계약가격 정보가 생성(수정) 되었습니다")

            return Response({
                'success': True,
                'message': ', '.join(message_parts),
                'data': result
            })

    except Exception:
        logger.exception('bulk_update_contract_prices 오류 발생')
        return Response({
            'success': False,
            'message': '업데이트 중 서버에 오류가 발생했습니다. 관리자에게 문의하세요.'
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def contract_price_update_preview(request):
    """
    계약 가격 업데이트 미리보기
    """
    project_id = request.GET.get('project')
    uncontracted_order_group_id = request.GET.get('uncontracted_order_group')

    if not project_id:
        return Response({
            'success': False,
            'message': 'project parameter is required'
        }, status=status.HTTP_400_BAD_REQUEST)

    try:
        pid_int = int(project_id)
    except (ValueError, TypeError):
        return Response({
            'success': False,
            'message': 'project parameter must be an integer'
        }, status=status.HTTP_400_BAD_REQUEST)

    # 권한 검사를 Project 존재 조회보다 먼저 수행
    if not (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
        if pid_int not in get_accessible_project_ids(request.user, 'contract.read'):
            return Response({
                'success': False,
                'message': '해당 프로젝트에 대한 계약 조회 권한이 없습니다.'
            }, status=status.HTTP_403_FORBIDDEN)

    try:
        project = Project.objects.select_related('issue_project').get(pk=pid_int)

        if is_project_locked(getattr(project, 'issue_project', None)):
            return Response({
                'success': False,
                'message': '잠금보관 상태의 프로젝트에는 접근할 수 없습니다.'
            }, status=status.HTTP_403_FORBIDDEN)

        # 미계약 세대용 차수 검증
        order_group_for_uncontracted = None
        if uncontracted_order_group_id not in (None, ''):
            try:
                og_int = int(uncontracted_order_group_id)
            except (ValueError, TypeError):
                return Response({
                    'success': False,
                    'message': 'uncontracted_order_group parameter must be an integer'
                }, status=status.HTTP_400_BAD_REQUEST)
            try:
                order_group_for_uncontracted = OrderGroup.objects.get(
                    pk=og_int,
                    project=project
                )
            except OrderGroup.DoesNotExist:
                return Response({
                    'success': False,
                    'message': f'OrderGroup with ID {uncontracted_order_group_id} not found for project {project.name}'
                }, status=status.HTTP_404_NOT_FOUND)

        service = ContractPriceBulkUpdateService(project, order_group_for_uncontracted)

        validation_result = service.validate_project()
        contracts = service.get_contracts_to_update()

        contract_list = []
        for contract in contracts[:10]:  # 최대 10개만 미리보기
            current_price = getattr(contract.contractprice, 'price', None) \
                if hasattr(contract, 'contractprice') else None

            try:
                house_unit = contract.key_unit.houseunit
            except (AttributeError, ObjectDoesNotExist):
                house_unit = None

            new_price_data = get_contract_price(contract, house_unit, True)
            new_price = new_price_data[0] if new_price_data else None

            contract_list.append({
                'id': contract.pk,
                'serial_number': contract.serial_number,
                'contractor_name': contract.contractor.name if hasattr(contract, 'contractor') else None,
                'unit_type': contract.unit_type.name if contract.unit_type else None,
                'current_price': current_price,
                'new_price': new_price,
                'price_changed': current_price != new_price if current_price and new_price else True
            })

        uncontracted_info = {}
        if service.order_group_for_uncontracted:
            from items.models import HouseUnit
            uncontracted_houses = HouseUnit.objects.filter(
                unit_type__project=project,
            ).exclude(
                key_unit__contract__isnull=False,
                key_unit__contract__is_active=True
            ).count()

            uncontracted_info = {
                'order_group_name': service.order_group_for_uncontracted.name,
                'order_group_id': service.order_group_for_uncontracted.pk,
                'estimated_uncontracted_count': uncontracted_houses,
                'is_project_default': order_group_for_uncontracted is None
            }

        return Response({
            'success': True,
            'message': '미리보기 조회 완료',
            'data': {
                'project_info': validation_result,
                'sample_contracts': contract_list,
                'total_contracts': validation_result['active_contracts_count'],
                'showing_sample': len(contract_list),
                'uncontracted_info': uncontracted_info
            }
        })

    except Project.DoesNotExist:
        return Response({
            'success': False,
            'message': f'Project with ID {project_id} not found'
        }, status=status.HTTP_404_NOT_FOUND)
    except Exception:
        logger.exception('contract_price_update_preview 오류 발생')
        return Response({
            'success': False,
            'message': '내부 서버 오류가 발생했습니다.'
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
