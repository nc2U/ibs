from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import DataError, IntegrityError, transaction
from django.db.models import Count, Prefetch, ProtectedError, Q
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from _utils.rrn_crypto import get_client_ip
from apiV1.pagination import PageNumberPaginationCustomBasic, PageNumberPaginationOneHundred
from apiV1.permissions._utils import (
    _parse_bounded_int,
    get_project_ids_with_permission,
    is_project_closed,
    is_project_locked,
)
from apiV1.permissions.ibs_perms import IbsModulePermission
from apiV1.serializers.sales import (
    AgencyPayoutSerializer,
    CommissionClawbackSerializer,
    CommissionPayoutSerializer,
    CommissionPolicySerializer,
    ContractSalesAgentSerializer,
    SalesAgencySerializer,
    SalesPersonDocumentSerializer,
    SalesPersonSerializer,
    SalesTeamSerializer,
    SettlementPeriodSerializer,
)
from project.models import Project
from sales.models import (
    AgencyPayout,
    AgencyPayoutContractDetail,
    CommissionClawback,
    CommissionPayout,
    CommissionPolicy,
    ContractSalesAgent,
    PayoutContractDetail,
    SalesAgency,
    SalesPerson,
    SalesPersonDocument,
    SalesPersonSensitiveAccessLog,
    SalesTeam,
    SettlementPeriod,
)
from sales.services import generate_period_payouts, recalculate_period_totals


def _get_allowed_project_ids(user, perms: tuple[str, ...]) -> set[int]:
    """[RLS] 여러 허용 권한 중 하나라도 보유한 프로젝트 ID 합집합 반환"""
    allowed: set[int] = set()
    for perm in perms:
        allowed.update(get_project_ids_with_permission(user, perm))
    return allowed


class _SalesModelErrorMixin:
    """모델/DB 예외(ValidationError, DataError, IntegrityError, ProtectedError)를 400/409 응답으로 변환"""

    protected_error_detail = '참조 중인 하위 데이터 또는 정산·계약 내역이 있어 삭제할 수 없습니다.'

    @staticmethod
    def _save_with_error_handling(serializer, **kwargs):
        try:
            with transaction.atomic():
                return serializer.save(**kwargs)
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        except (DataError, IntegrityError):
            raise ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})

    def perform_create(self, serializer):
        return self._save_with_error_handling(serializer)

    def perform_update(self, serializer):
        return self._save_with_error_handling(serializer)

    def handle_exception(self, exc):
        if isinstance(exc, ProtectedError):
            return Response(
                {'detail': self.protected_error_detail},
                status=status.HTTP_409_CONFLICT,
            )
        if isinstance(exc, DjangoValidationError):
            exc = ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        elif isinstance(exc, (DataError, IntegrityError)):
            exc = ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})
        return super().handle_exception(exc)


class ProtectedDestroyMixin(_SalesModelErrorMixin):
    """참조 보호(PROTECT) 외래키로 삭제 불가 시 500 대신 409 Conflict 반환"""

    def destroy(self, request, *args, **kwargs):
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response(
                {'detail': self.protected_error_detail},
                status=status.HTTP_409_CONFLICT,
            )


def get_accessible_project_ids(user, required_perm: str = 'sales.read'):
    """[RLS] 사용자가 특정 권한(기본: sales.read)을 보유한 프로젝트 ID 목록 반환"""
    return get_project_ids_with_permission(user, required_perm)


def _check_sales_project_access(user, project_obj_or_id, required_perm: str, check_write: bool = True):
    """생성/수정/삭제 시 대상 프로젝트의 잠금/닫힘 상태(슈퍼유저 포함) 및 권한(RLS)을 검증합니다."""
    if not project_obj_or_id:
        return
    project_id = project_obj_or_id.pk if hasattr(project_obj_or_id, 'pk') else _parse_bounded_int(project_obj_or_id)
    if project_id is None:
        raise ValidationError({'detail': '유효하지 않은 프로젝트 ID입니다.'})

    proj = (
        Project.objects.select_related('issue_project')
        .filter(pk=project_id)
        .first()
    )
    if proj is not None:
        ip = getattr(proj, 'issue_project', None)
        if is_project_locked(ip):
            raise PermissionDenied('잠금 처리된 프로젝트는 접근하거나 변경할 수 없습니다.')
        if check_write and is_project_closed(ip):
            raise PermissionDenied('종료된 프로젝트는 수정하거나 삭제할 수 없습니다.')

    if user.is_superuser or getattr(user, 'work_manager', False):
        return
    if project_id not in get_project_ids_with_permission(user, required_perm):
        raise PermissionDenied('해당 프로젝트에 대한 작업 권한이 없습니다.')


def _sync_period_status(period: SettlementPeriod) -> None:
    """
    직영(CommissionPayout) 및 외주(AgencyPayout) 전체 지급 상태를 확인하여
    정산 회차(SettlementPeriod)의 상태를 자동 동기화한다.

    - 전원 '지급 완료(3)' → 회차 상태 '3'으로 갱신
    - 일부 미완료 상태에서 '3'이었던 경우 → 회차 상태 '2(확정)'로 복귀
    [H-6] 동시 상태 전이 경쟁 상태를 방지하기 위해 transaction.atomic 및 select_for_update 적용
    """
    with transaction.atomic():
        period = SettlementPeriod.objects.select_for_update().get(pk=period.pk)
        if period.status not in ('2', '3'):
            return
        has_any = period.payouts.exists() or period.agency_payouts.exists()
        if not has_any:
            return
        has_pending = (
            period.payouts.exclude(pay_status='3').exists()
            or period.agency_payouts.exclude(pay_status='3').exists()
        )
        if not has_pending and period.status == '2':
            period.status = '3'
            period.save(update_fields=['status', 'updated_at'])
        elif has_pending and period.status == '3':
            period.status = '2'
            period.save(update_fields=['status', 'updated_at'])


class SalesAgencyViewSet(ProtectedDestroyMixin, viewsets.ModelViewSet):
    """분양 대행사 ViewSet"""
    queryset = SalesAgency.objects.exclude(project__issue_project__status='9').select_related('project__issue_project')
    serializer_class = SalesAgencySerializer
    permission_classes = (IsAuthenticated, IbsModulePermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('project', 'is_direct_managed', 'is_active')
    search_fields = ('name', 'ceo_name', 'business_number')
    ordering_fields = ('id', 'project', 'name', 'order', 'is_direct_managed', 'is_active', 'created_at')
    protected_error_detail = '해당 대행사에 연결된 계약 매핑 또는 대행사 지급 내역이 있어 삭제할 수 없습니다.'

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        allowed_ids = _get_allowed_project_ids(user, ('sales.read', 'sales.manage'))
        return qs.filter(project_id__in=allowed_ids)

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return ('sales.read', 'sales.manage')
        return 'sales.manage'

    def perform_create(self, serializer):
        _check_sales_project_access(self.request.user, serializer.validated_data.get('project'), 'sales.manage')
        self._save_with_error_handling(serializer)

    def perform_update(self, serializer):
        target_proj = serializer.validated_data.get('project', serializer.instance.project)
        _check_sales_project_access(self.request.user, target_proj, 'sales.manage')
        self._save_with_error_handling(serializer)

    def perform_destroy(self, instance):
        _check_sales_project_access(self.request.user, instance.project_id, 'sales.manage')
        instance.delete()


class SalesTeamViewSet(ProtectedDestroyMixin, viewsets.ModelViewSet):
    """영업 조직 (본부/팀) ViewSet"""
    queryset = SalesTeam.objects.exclude(agency__project__issue_project__status='9').select_related(
        'agency__project__issue_project', 'parent'
    )
    serializer_class = SalesTeamSerializer
    permission_classes = (IsAuthenticated, IbsModulePermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('agency', 'agency__project', 'parent', 'is_active')
    search_fields = ('name',)
    ordering_fields = ('id', 'agency', 'parent', 'name', 'order', 'is_active', 'created_at')
    protected_error_detail = '해당 조직에 소속된 인력 또는 계약 매핑이 있어 삭제할 수 없습니다.'

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().annotate(
            annotate_members_count=Count('members', filter=Q(members__status='1'))
        )
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            allowed_ids = _get_allowed_project_ids(user, ('sales.read', 'sales.manage'))
            qs = qs.filter(agency__project_id__in=allowed_ids)
        return qs.order_by('agency', 'order', 'id')

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return ('sales.read', 'sales.manage')
        return 'sales.manage'

    def perform_create(self, serializer):
        agency = serializer.validated_data.get('agency')
        _check_sales_project_access(self.request.user, getattr(agency, 'project_id', None), 'sales.manage')
        self._save_with_error_handling(serializer)

    def perform_update(self, serializer):
        agency = serializer.validated_data.get('agency', serializer.instance.agency)
        _check_sales_project_access(self.request.user, getattr(agency, 'project_id', None), 'sales.manage')
        self._save_with_error_handling(serializer)

    def perform_destroy(self, instance):
        _check_sales_project_access(self.request.user, instance.agency.project_id, 'sales.manage')
        instance.delete()


class SalesPersonViewSet(ProtectedDestroyMixin, viewsets.ModelViewSet):
    """영업 인력 (분양상담사/팀장/본부장) ViewSet"""
    queryset = (
        SalesPerson.objects.exclude(team__agency__project__issue_project__status='9')
        .select_related('team__agency__project__issue_project', 'user')
        .prefetch_related(
            Prefetch(
                'documents',
                queryset=SalesPersonDocument.objects.select_related('verified_by', 'uploader'),
            )
        )
    )
    serializer_class = SalesPersonSerializer
    permission_classes = (IsAuthenticated, IbsModulePermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('team', 'team__agency__project', 'duty', 'status', 'tax_type')
    search_fields = ('name', 'phone', 'account_holder')
    ordering_fields = ('id', 'team', 'name', 'duty', 'status', 'tax_type', 'join_date', 'created_at')
    protected_error_detail = '해당 인력에 연결된 계약 실적 또는 정산/지급/환수 내역이 있어 삭제할 수 없습니다.'

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().annotate(
            annotate_documents_count=Count('documents')
        )
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            allowed_ids = _get_allowed_project_ids(user, ('sales.read', 'sales.manage'))
            qs = qs.filter(team__agency__project_id__in=allowed_ids)
        return qs.order_by('team', 'duty', 'name', 'id')

    @property
    def required_permission(self):
        if self.action == 'reveal_id_number':
            return ('sales.manage', 'sales.settle', 'sales.payout')
        if self.action in ('list', 'retrieve'):
            return ('sales.read', 'sales.manage')
        return 'sales.manage'

    def perform_create(self, serializer):
        team = serializer.validated_data.get('team')
        proj_id = team.agency.project_id if (team and getattr(team, 'agency', None)) else None
        _check_sales_project_access(self.request.user, proj_id, 'sales.manage')
        had_new_id = bool(serializer.validated_data.get('id_number'))
        instance = self._save_with_error_handling(serializer)
        if had_new_id:
            SalesPersonSensitiveAccessLog.objects.create(
                sales_person=instance,
                actor=self.request.user,
                action='update',
                reason='인력 등록 시 주민등록번호 저장',
                ip_address=get_client_ip(self.request),
            )

    def perform_update(self, serializer):
        team = serializer.validated_data.get('team', serializer.instance.team)
        proj_id = team.agency.project_id if (team and getattr(team, 'agency', None)) else None
        _check_sales_project_access(self.request.user, proj_id, 'sales.manage')
        id_changed = 'id_number' in serializer.validated_data
        prev_hash = serializer.instance.id_number_hash
        prev_has = bool(serializer.instance.encrypted_id_number)
        instance = self._save_with_error_handling(serializer)
        if id_changed:
            if not instance.encrypted_id_number and prev_has:
                action_type, reason = 'clear', '주민등록번호 삭제'
            elif instance.id_number_hash != prev_hash:
                action_type, reason = 'update', '주민등록번호 등록/수정'
            else:
                return
            SalesPersonSensitiveAccessLog.objects.create(
                sales_person=instance,
                actor=self.request.user,
                action=action_type,
                reason=reason,
                ip_address=get_client_ip(self.request),
            )

    def perform_destroy(self, instance):
        _check_sales_project_access(self.request.user, instance.team.agency.project_id, 'sales.manage')
        instance.delete()

    @action(detail=True, methods=['post'], url_path='reveal-id-number')
    def reveal_id_number(self, request, pk=None):
        """원천세 신고 확인용 주민등록번호 원본 열람 (감사 로그 필수 기록)"""
        person = self.get_object()
        _check_sales_project_access(
            request.user,
            person.team.agency.project_id,
            'sales.read',
            check_write=False,
        )
        if not person.encrypted_id_number:
            return Response({'detail': '등록된 주민등록번호가 없습니다.'}, status=status.HTTP_404_NOT_FOUND)
        plain_rrn = person.get_plain_id_number(formatted=True)
        reason = str(request.data.get('reason') or '원천세 신고 확인').strip()[:255]
        SalesPersonSensitiveAccessLog.objects.create(
            sales_person=person,
            actor=request.user,
            action='reveal',
            reason=reason,
            ip_address=get_client_ip(request),
        )
        response = Response(
            {
                'id': person.pk,
                'id_number': plain_rrn,
                'id_number_masked': person.id_number,
            },
            status=status.HTTP_200_OK,
        )
        response['Cache-Control'] = 'no-store'
        return response


class CommissionPolicyViewSet(ProtectedDestroyMixin, viewsets.ModelViewSet):
    """수수료 정책 ViewSet"""
    queryset = CommissionPolicy.objects.exclude(project__issue_project__status='9').select_related(
        'project__issue_project', 'order_group', 'unit_type'
    )
    serializer_class = CommissionPolicySerializer
    permission_classes = (IsAuthenticated, IbsModulePermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('project', 'order_group', 'unit_type', 'pay_condition', 'is_active')
    search_fields = ('name',)
    ordering_fields = ('id', 'project', 'name', 'start_date', 'end_date', 'is_active', 'created_at')

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        allowed_ids = _get_allowed_project_ids(user, ('sales.read', 'sales.policy', 'sales.manage'))
        return qs.filter(project_id__in=allowed_ids)

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return ('sales.read', 'sales.policy', 'sales.manage')
        return 'sales.policy'

    def perform_create(self, serializer):
        _check_sales_project_access(self.request.user, serializer.validated_data.get('project'), 'sales.policy')
        self._save_with_error_handling(serializer)

    def perform_update(self, serializer):
        target_proj = serializer.validated_data.get('project', serializer.instance.project)
        _check_sales_project_access(self.request.user, target_proj, 'sales.policy')
        self._save_with_error_handling(serializer)

    def perform_destroy(self, instance):
        _check_sales_project_access(self.request.user, instance.project_id, 'sales.policy')
        instance.delete()


class ContractSalesAgentViewSet(_SalesModelErrorMixin, viewsets.ModelViewSet):
    """계약 영업 담당자 매핑 ViewSet"""
    queryset = ContractSalesAgent.objects.exclude(contract__project__issue_project__status='9').select_related(
        'contract__project__issue_project',
        'contract__contractor', 'contract__key_unit__houseunit__building_unit',
        'contract__order_group', 'contract__unit_type',
        'agency', 'sales_person', 'team', 'policy', 'approved_by'
    ).prefetch_related(
        'contract__sales_payout_details__payout__period',
        'contract__agency_payout_details__payout__period',
    )
    serializer_class = ContractSalesAgentSerializer
    permission_classes = (IsAuthenticated, IbsModulePermission)
    pagination_class = PageNumberPaginationCustomBasic
    filterset_fields = (
        'agency__project', 'contract__project', 'agency', 'sales_person', 'team',
        'contract', 'is_settlement_approved'
    )
    search_fields = ('contract__serial_number', 'agency__name', 'sales_person__name', 'mgm_name')
    ordering_fields = ('id', 'contract_date', 'is_settlement_approved', 'mgm_fee', 'created_at')

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            allowed_ids = _get_allowed_project_ids(user, ('sales.read', 'sales.manage', 'sales.settle'))
            qs = qs.filter(contract__project_id__in=allowed_ids)
        if self.request.query_params.get('search'):
            return qs.distinct()
        return qs

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return ('sales.read', 'sales.manage', 'sales.settle')
        if self.action == 'toggle_approval':
            return ('sales.manage', 'sales.settle')
        return 'sales.manage'

    @staticmethod
    def _is_settled_mapping(agent_mapping: ContractSalesAgent) -> bool:
        return (
            PayoutContractDetail.objects.filter(contract_id=agent_mapping.contract_id).exists()
            or AgencyPayoutContractDetail.objects.filter(contract_id=agent_mapping.contract_id).exists()
        )

    def perform_create(self, serializer):
        contract = serializer.validated_data.get('contract')
        _check_sales_project_access(self.request.user, getattr(contract, 'project_id', None), 'sales.manage')
        self._save_with_error_handling(serializer)

    def update(self, request, *args, **kwargs):
        agent_mapping = self.get_object()
        if self._is_settled_mapping(agent_mapping):
            return Response(
                {'detail': '이미 정산 회차에 반영된 계약의 담당자 매핑은 수정할 수 없습니다.'},
                status=status.HTTP_409_CONFLICT,
            )
        return super().update(request, *args, **kwargs)

    def perform_update(self, serializer):
        contract = serializer.validated_data.get('contract', serializer.instance.contract)
        _check_sales_project_access(self.request.user, getattr(contract, 'project_id', None), 'sales.manage')
        self._save_with_error_handling(serializer)

    def destroy(self, request, *args, **kwargs):
        agent_mapping = self.get_object()
        _check_sales_project_access(request.user, agent_mapping.contract.project_id, 'sales.manage')
        if self._is_settled_mapping(agent_mapping):
            return Response(
                {'detail': '이미 정산 회차에 반영된 계약의 담당자 배정은 해제할 수 없습니다.'},
                status=status.HTTP_409_CONFLICT,
            )
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=['post'], url_path='toggle-approval')
    def toggle_approval(self, request, pk=None):
        """수수료 정산 승인 / 보류 토글 또는 지정 액션"""
        agent_mapping = self.get_object()
        _check_sales_project_access(request.user, agent_mapping.contract.project_id, 'sales.manage')
        if self._is_settled_mapping(agent_mapping):
            return Response(
                {'detail': '이미 정산 회차에 반영된 계약의 정산 승인 상태는 변경할 수 없습니다.'},
                status=status.HTTP_409_CONFLICT,
            )
        explicit_state = request.data.get('is_settlement_approved')
        if explicit_state is not None:
            if isinstance(explicit_state, str):
                new_state = explicit_state.strip().lower() in ('true', '1', 'yes')
            else:
                new_state = bool(explicit_state)
        else:
            new_state = not agent_mapping.is_settlement_approved

        note = request.data.get('approval_note')
        agent_mapping.is_settlement_approved = new_state
        if new_state:
            agent_mapping.approved_by = request.user
            agent_mapping.approved_at = timezone.now()
            agent_mapping.approval_note = str(note).strip() if note is not None else ''
        else:
            agent_mapping.approved_by = None
            agent_mapping.approved_at = None
            if note is not None:
                agent_mapping.approval_note = str(note).strip()
        agent_mapping.save()

        status_text = '승인' if new_state else '보류'
        return Response({
            'detail': f'정산 {status_text} 상태로 변경되었습니다.',
            'is_settlement_approved': agent_mapping.is_settlement_approved,
            'approval_note': agent_mapping.approval_note,
        }, status=status.HTTP_200_OK)


class SettlementPeriodViewSet(_SalesModelErrorMixin, viewsets.ModelViewSet):
    """수수료 정산 회차 ViewSet"""
    queryset = SettlementPeriod.objects.exclude(project__issue_project__status='9').select_related(
        'project__issue_project', 'created_by'
    )
    serializer_class = SettlementPeriodSerializer
    permission_classes = (IsAuthenticated, IbsModulePermission)
    pagination_class = PageNumberPaginationCustomBasic
    filterset_fields = ('project', 'status')
    search_fields = ('title',)
    ordering_fields = ('id', 'project', 'title', 'start_date', 'end_date', 'payout_date', 'status', 'created_at')

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().annotate(
            annotate_payout_count=Count('payouts', distinct=True),
            annotate_agency_payout_count=Count('agency_payouts', distinct=True),
        ).order_by('-start_date', '-id')
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        allowed_ids = (
            set(get_project_ids_with_permission(user, 'sales.read'))
            | set(get_project_ids_with_permission(user, 'sales.settle'))
            | set(get_project_ids_with_permission(user, 'sales.payout'))
        )
        return qs.filter(project_id__in=allowed_ids)

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return ('sales.read', 'sales.settle', 'sales.payout')
        if self.action == 'validate_org':
            return ('sales.read', 'sales.settle')
        return 'sales.settle'

    def perform_create(self, serializer):
        _check_sales_project_access(self.request.user, serializer.validated_data.get('project'), 'sales.settle')
        self._save_with_error_handling(serializer, created_by=self.request.user)

    def update(self, request, *args, **kwargs):
        with transaction.atomic():
            obj = self.get_object()
            period = SettlementPeriod.objects.select_for_update().get(pk=obj.pk)
            _check_sales_project_access(request.user, period.project_id, 'sales.settle')
            if period.status in ('2', '3'):
                return Response(
                    {'detail': f'[{period.title}] 이미 확정되거나 지급 완료된 정산 회차는 수정할 수 없습니다.'},
                    status=status.HTTP_409_CONFLICT,
                )
            return super().update(request, *args, **kwargs)

    def perform_update(self, serializer):
        target_proj = serializer.validated_data.get('project', serializer.instance.project)
        _check_sales_project_access(self.request.user, target_proj, 'sales.settle')
        self._save_with_error_handling(serializer)

    @action(detail=True, methods=['post'], url_path='generate-payouts')
    def generate_payouts(self, request, pk=None):
        """
        정산 대상 기간 내 계약 실적을 집계하여 수수료 지급 명세를 자동 생성/갱신합니다.

        직영 대행사: CommissionPayout (개인별, 계층 수수료 + MGM 자동 배분 + bubble-up 귀속 이익 추적)
        외주 대행사: AgencyPayout    (대행사 단위, VAT 10% 자동 계산)
        """
        with transaction.atomic():
            period = SettlementPeriod.objects.select_for_update().get(pk=self.get_object().pk)
            _check_sales_project_access(request.user, period.project_id, 'sales.settle')

            if period.status in ('2', '3'):
                status_display = period.get_status_display()
                return Response(
                    {'detail': f'[{period.title}] 이미 {status_display} 상태인 회차는 정산을 재계산할 수 없습니다.'},
                    status=status.HTTP_409_CONFLICT,
                )

            result = generate_period_payouts(period)

        if result['total_contracts'] == 0:
            return Response({
                'detail': '해당 기간 내 정산 대상 계약 실적이 없습니다.',
                'total_contracts': 0,
                'org_warnings': result.get('org_warnings', []),
                'org_is_healthy': result.get('org_is_healthy', True),
            }, status=status.HTTP_200_OK)

        return Response({
            'detail': (
                f"직영 {result['direct_person_count']}명 / "
                f"외주 {result['agency_count']}개 대행사 — "
                f"총 {result['total_contracts']}건 정산 완료."
            ),
            'direct_person_count': result['direct_person_count'],
            'agency_count': result['agency_count'],
            'total_contracts': result['total_contracts'],
            'total_gross_amount': result['total_gross_amount'],
            'total_agency_amount': result['total_agency_amount'],
            'total_mgm_fee': result.get('total_mgm_fee', 0),
            'total_unallocated_fee': result.get('total_unallocated_fee', 0),
            'org_warnings': result.get('org_warnings', []),
            'org_is_healthy': result.get('org_is_healthy', True),
        }, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='validate-org')
    def validate_org(self, request):
        """
        정산 실행 전 영업 조직 무결성 사전 검증.
        GET /api/v1/sales-settlement-period/validate-org/?project=<id>
        """
        from sales.services import validate_org_health

        raw_project_id = request.query_params.get('project')
        if not raw_project_id:
            return Response({'detail': 'project 파라미터가 필요합니다.'}, status=status.HTTP_400_BAD_REQUEST)
        project_id = _parse_bounded_int(raw_project_id)
        if project_id is None:
            return Response({'detail': '유효하지 않은 project 파라미터입니다.'}, status=status.HTTP_400_BAD_REQUEST)

        project = Project.objects.select_related('issue_project').filter(pk=project_id).first()
        if project is None:
            return Response({'detail': '프로젝트를 찾을 수 없습니다.'}, status=status.HTTP_404_NOT_FOUND)

        if is_project_locked(getattr(project, 'issue_project', None)):
            return Response({'detail': '잠금 처리된 프로젝트는 접근할 수 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        user = request.user
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            allowed_ids = set(get_project_ids_with_permission(user, 'sales.read')) | set(
                get_project_ids_with_permission(user, 'sales.settle')
            )
            if project.pk not in allowed_ids:
                return Response({'detail': '해당 프로젝트에 대한 접근 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        result = validate_org_health(project)
        return Response(result, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='confirm-settlement')
    @transaction.atomic
    def confirm_settlement(self, request, pk=None):
        """정산 회차 확정 (상태: 정산 확정)."""
        obj = self.get_object()
        period = SettlementPeriod.objects.select_for_update().get(pk=obj.pk)
        _check_sales_project_access(request.user, period.project_id, 'sales.settle')
        if period.status == '3':
            return Response(
                {'detail': f'[{period.title}] 이미 지급 완료된 회차는 확정 처리할 수 없습니다.'},
                status=status.HTTP_409_CONFLICT,
            )
        if period.status == '2':
            return Response(
                {'detail': f'[{period.title}] 이미 확정된 회차입니다.'},
                status=status.HTTP_409_CONFLICT,
            )
        if not (period.payouts.exists() or period.agency_payouts.exists()):
            return Response(
                {'detail': '정산 확정할 지급 명세가 없습니다. 먼저 정산 집계를 실행해 주세요.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        period.status = '2'
        period.save(update_fields=['status', 'updated_at'])
        return Response({'detail': f'[{period.title}] 정산이 확정되었습니다.'})

    def destroy(self, request, *args, **kwargs):
        with transaction.atomic():
            obj = self.get_object()
            period = SettlementPeriod.objects.select_for_update().get(pk=obj.pk)
            _check_sales_project_access(request.user, period.project_id, 'sales.settle')
            if period.status in ('2', '3'):
                return Response(
                    {'detail': f'[{period.title}] 이미 확정되거나 지급 완료된 정산 회차는 삭제할 수 없습니다.'},
                    status=status.HTTP_409_CONFLICT,
                )
            return super().destroy(request, *args, **kwargs)


class CommissionPayoutViewSet(_SalesModelErrorMixin, viewsets.ModelViewSet):
    """개인별 수수료 지급 명세 ViewSet"""
    queryset = (
        CommissionPayout.objects.exclude(period__project__issue_project__status='9')
        .select_related('period__project__issue_project', 'sales_person__team')
        .prefetch_related('contract_details__contract__contractor')
    )
    serializer_class = CommissionPayoutSerializer
    permission_classes = (IsAuthenticated, IbsModulePermission)
    pagination_class = PageNumberPaginationCustomBasic
    filterset_fields = ('period', 'period__project', 'sales_person', 'pay_status')
    search_fields = ('sales_person__name', 'account_holder')
    ordering_fields = (
        'id', 'period', 'sales_person', 'contract_count',
        'gross_amount', 'total_tax', 'net_amount', 'pay_status', 'paid_date', 'created_at'
    )

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        allowed_ids = (
            set(get_project_ids_with_permission(user, 'sales.read'))
            | set(get_project_ids_with_permission(user, 'sales.settle'))
            | set(get_project_ids_with_permission(user, 'sales.payout'))
        )
        return qs.filter(period__project_id__in=allowed_ids)

    @property
    def required_permission(self):
        if self.action == 'update_pay_status':
            return 'sales.payout'
        if self.action in ('list', 'retrieve'):
            return ('sales.read', 'sales.settle', 'sales.payout')
        return 'sales.settle'

    def create(self, request, *args, **kwargs):
        parsed_period_id = _parse_bounded_int(request.data.get('period'))
        with transaction.atomic():
            if parsed_period_id is not None:
                period_obj = SettlementPeriod.objects.select_for_update().filter(pk=parsed_period_id).first()
                if period_obj:
                    _check_sales_project_access(request.user, period_obj.project_id, 'sales.settle')
                    if period_obj.status in ('2', '3'):
                        return Response(
                            {'detail': '확정되거나 지급 완료된 정산 회차에는 지급 명세를 추가할 수 없습니다.'},
                            status=status.HTTP_409_CONFLICT,
                        )
            return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        period = serializer.validated_data.get('period')
        _check_sales_project_access(self.request.user, getattr(period, 'project_id', None), 'sales.settle')
        instance = self._save_with_error_handling(serializer)
        recalculate_period_totals(instance.period)

    def update(self, request, *args, **kwargs):
        with transaction.atomic():
            payout = self.get_object()
            period = SettlementPeriod.objects.select_for_update().get(pk=payout.period_id)
            _check_sales_project_access(request.user, period.project_id, 'sales.settle')
            if period.status in ('2', '3'):
                return Response(
                    {'detail': '확정되거나 지급 완료된 정산 회차의 지급 명세는 수정할 수 없습니다.'},
                    status=status.HTTP_409_CONFLICT,
                )
            parsed_target_period = _parse_bounded_int(request.data.get('period'))
            if parsed_target_period is not None and parsed_target_period != period.pk:
                target_obj = SettlementPeriod.objects.filter(pk=parsed_target_period).first()
                if target_obj and target_obj.status in ('2', '3'):
                    return Response(
                        {'detail': '확정되거나 지급 완료된 정산 회차로 이동할 수 없습니다.'},
                        status=status.HTTP_409_CONFLICT,
                    )
            return super().update(request, *args, **kwargs)

    def perform_update(self, serializer):
        period = serializer.validated_data.get('period', serializer.instance.period)
        _check_sales_project_access(self.request.user, getattr(period, 'project_id', None), 'sales.settle')
        instance = self._save_with_error_handling(serializer)
        recalculate_period_totals(instance.period)

    def destroy(self, request, *args, **kwargs):
        with transaction.atomic():
            payout = self.get_object()
            period = SettlementPeriod.objects.select_for_update().get(pk=payout.period_id)
            _check_sales_project_access(request.user, period.project_id, 'sales.settle')
            if period.status in ('2', '3'):
                return Response(
                    {'detail': '확정되거나 지급 완료된 정산 회차의 지급 명세는 삭제할 수 없습니다.'},
                    status=status.HTTP_409_CONFLICT,
                )
            response = super().destroy(request, *args, **kwargs)
            recalculate_period_totals(period)
            return response

    @action(detail=True, methods=['post'], url_path='update-pay-status')
    @transaction.atomic
    def update_pay_status(self, request, pk=None):
        """지급 상태 업데이트 (승인 / 지급완료 / 보류)"""
        payout = self.get_object()
        period = SettlementPeriod.objects.select_for_update().get(pk=payout.period_id)
        _check_sales_project_access(request.user, period.project_id, 'sales.payout')
        if period.status not in ('2', '3'):
            return Response(
                {'detail': '정산 확정된 회차의 지급 명세만 지급 상태를 변경할 수 있습니다.'},
                status=status.HTTP_409_CONFLICT,
            )
        payout = CommissionPayout.objects.select_for_update().get(pk=payout.pk)

        pay_status = request.data.get('pay_status')
        if pay_status in ('1', '2', '3', '4'):
            payout.pay_status = pay_status
            if pay_status == '3':
                if not payout.paid_date:
                    payout.paid_date = timezone.localdate()
            else:
                payout.paid_date = None
            payout.save()

            _sync_period_status(period)

            return Response({'detail': '지급 상태가 업데이트되었습니다.', 'pay_status': pay_status})
        return Response({'detail': '올바르지 않은 상태값입니다.'}, status=status.HTTP_400_BAD_REQUEST)


class CommissionClawbackViewSet(_SalesModelErrorMixin, viewsets.ModelViewSet):
    """수수료 환수 관리 ViewSet"""
    queryset = CommissionClawback.objects.exclude(
        contract__project__issue_project__status='9'
    ).select_related('contract__project__issue_project', 'sales_person')
    serializer_class = CommissionClawbackSerializer
    permission_classes = (IsAuthenticated, IbsModulePermission)
    pagination_class = PageNumberPaginationCustomBasic
    filterset_fields = ('contract', 'contract__project', 'sales_person', 'is_settled')
    search_fields = ('sales_person__name', 'contract__serial_number')
    ordering_fields = ('id', 'contract', 'sales_person', 'amount', 'is_settled', 'created_at')

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        allowed_ids = _get_allowed_project_ids(user, ('sales.read', 'sales.settle', 'sales.payout'))
        return qs.filter(contract__project_id__in=allowed_ids)

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return ('sales.read', 'sales.settle', 'sales.payout')
        return 'sales.settle'

    def perform_create(self, serializer):
        contract = serializer.validated_data.get('contract')
        _check_sales_project_access(self.request.user, getattr(contract, 'project_id', None), 'sales.settle')
        self._save_with_error_handling(serializer)

    def update(self, request, *args, **kwargs):
        with transaction.atomic():
            clawback = CommissionClawback.objects.select_for_update().get(pk=self.get_object().pk)
            _check_sales_project_access(request.user, clawback.contract.project_id, 'sales.settle')
            if clawback.is_settled:
                return Response(
                    {'detail': '이미 정산에 상계된 환수 내역은 수정할 수 없습니다.'},
                    status=status.HTTP_409_CONFLICT,
                )
            return super().update(request, *args, **kwargs)

    def perform_update(self, serializer):
        contract = serializer.validated_data.get('contract', serializer.instance.contract)
        _check_sales_project_access(self.request.user, getattr(contract, 'project_id', None), 'sales.settle')
        self._save_with_error_handling(serializer)

    def destroy(self, request, *args, **kwargs):
        with transaction.atomic():
            clawback = CommissionClawback.objects.select_for_update().get(pk=self.get_object().pk)
            _check_sales_project_access(request.user, clawback.contract.project_id, 'sales.settle')
            if clawback.is_settled:
                return Response(
                    {'detail': '이미 정산에 상계된 환수 내역은 삭제할 수 없습니다.'},
                    status=status.HTTP_409_CONFLICT,
                )
            return super().destroy(request, *args, **kwargs)


class SalesPersonDocumentViewSet(_SalesModelErrorMixin, viewsets.ModelViewSet):
    """영업 인력 제출 서류 ViewSet"""
    queryset = SalesPersonDocument.objects.exclude(
        sales_person__team__agency__project__issue_project__status='9'
    ).select_related(
        'sales_person__team__agency__project__issue_project', 'verified_by', 'uploader'
    )
    serializer_class = SalesPersonDocumentSerializer
    permission_classes = (IsAuthenticated, IbsModulePermission)
    pagination_class = PageNumberPaginationCustomBasic
    filterset_fields = (
        'sales_person', 'sales_person__team__agency__project',
        'doc_type', 'is_verified'
    )
    search_fields = ('title', 'file_name', 'sales_person__name')
    ordering_fields = ('id', 'sales_person', 'doc_type', 'is_verified', 'file_size', 'created_at')

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        allowed_ids = _get_allowed_project_ids(user, ('sales.read', 'sales.manage'))
        return qs.filter(sales_person__team__agency__project_id__in=allowed_ids)

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return ('sales.read', 'sales.manage')
        return 'sales.manage'

    def perform_create(self, serializer):
        sp = serializer.validated_data.get('sales_person')
        proj_id = sp.team.agency.project_id if (sp and getattr(sp, 'team', None) and getattr(sp.team, 'agency', None)) else None
        _check_sales_project_access(self.request.user, proj_id, 'sales.manage')
        self._save_with_error_handling(serializer, uploader=self.request.user)

    def perform_update(self, serializer):
        sp = serializer.validated_data.get('sales_person', serializer.instance.sales_person)
        proj_id = sp.team.agency.project_id if (sp and getattr(sp, 'team', None) and getattr(sp.team, 'agency', None)) else None
        _check_sales_project_access(self.request.user, proj_id, 'sales.manage')
        self._save_with_error_handling(serializer)

    def perform_destroy(self, instance):
        _check_sales_project_access(self.request.user, instance.sales_person.team.agency.project_id, 'sales.manage')
        instance.delete()

    @action(detail=True, methods=['post'], url_path='verify')
    def verify_document(self, request, pk=None):
        """서류 진위 검증 처리 (토글 또는 검증 확정)"""
        doc = self.get_object()
        _check_sales_project_access(request.user, doc.sales_person.team.agency.project_id, 'sales.manage')
        is_verified = request.data.get('is_verified', True)
        if isinstance(is_verified, str):
            is_verified = is_verified.lower() in ('true', '1', 'yes')

        doc.is_verified = is_verified
        if is_verified:
            doc.verified_at = timezone.now()
            doc.verified_by = request.user
        else:
            doc.verified_at = None
            doc.verified_by = None
        doc.save(update_fields=['is_verified', 'verified_at', 'verified_by', 'updated_at'])

        status_str = '검증 완료' if is_verified else '검증 취소'
        return Response({
            'detail': f'[{doc.title}] 서류가 {status_str} 상태로 변경되었습니다.',
            'is_verified': doc.is_verified,
            'verified_at': doc.verified_at,
            'verified_by_name': request.user.username if is_verified else None
        }, status=status.HTTP_200_OK)


class AgencyPayoutViewSet(_SalesModelErrorMixin, viewsets.ModelViewSet):
    """외주/직영 대행사 수수료 지급 명세 ViewSet (시행사 → 대행사 지급)"""
    queryset = (
        AgencyPayout.objects.exclude(period__project__issue_project__status='9')
        .select_related('period__project__issue_project', 'agency')
        .prefetch_related('contract_details__contract__contractor')
    )
    serializer_class = AgencyPayoutSerializer
    permission_classes = (IsAuthenticated, IbsModulePermission)
    pagination_class = PageNumberPaginationCustomBasic
    filterset_fields = ('period', 'period__project', 'agency', 'pay_status')
    search_fields = ('agency__name', 'account_holder', 'business_number')
    ordering_fields = (
        'id', 'period', 'agency', 'contract_count',
        'agency_fee_sum', 'vat_amount', 'total_amount', 'pay_status', 'paid_date', 'created_at'
    )

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if user.is_superuser or getattr(user, 'work_manager', False):
            return qs
        allowed_ids = (
            set(get_project_ids_with_permission(user, 'sales.read'))
            | set(get_project_ids_with_permission(user, 'sales.settle'))
            | set(get_project_ids_with_permission(user, 'sales.payout'))
        )
        return qs.filter(period__project_id__in=allowed_ids)

    @property
    def required_permission(self):
        if self.action == 'update_pay_status':
            return 'sales.payout'
        if self.action in ('list', 'retrieve'):
            return ('sales.read', 'sales.settle', 'sales.payout')
        return 'sales.settle'

    def create(self, request, *args, **kwargs):
        parsed_period_id = _parse_bounded_int(request.data.get('period'))
        with transaction.atomic():
            if parsed_period_id is not None:
                period_obj = SettlementPeriod.objects.select_for_update().filter(pk=parsed_period_id).first()
                if period_obj:
                    _check_sales_project_access(request.user, period_obj.project_id, 'sales.settle')
                    if period_obj.status in ('2', '3'):
                        return Response(
                            {'detail': '확정되거나 지급 완료된 정산 회차에는 지급 명세를 추가할 수 없습니다.'},
                            status=status.HTTP_409_CONFLICT,
                        )
            return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        period = serializer.validated_data.get('period')
        _check_sales_project_access(self.request.user, getattr(period, 'project_id', None), 'sales.settle')
        instance = self._save_with_error_handling(serializer)
        recalculate_period_totals(instance.period)

    def update(self, request, *args, **kwargs):
        with transaction.atomic():
            payout = self.get_object()
            period = SettlementPeriod.objects.select_for_update().get(pk=payout.period_id)
            _check_sales_project_access(request.user, period.project_id, 'sales.settle')
            if period.status in ('2', '3'):
                return Response(
                    {'detail': '확정되거나 지급 완료된 정산 회차의 지급 명세는 수정할 수 없습니다.'},
                    status=status.HTTP_409_CONFLICT,
                )
            parsed_target_period = _parse_bounded_int(request.data.get('period'))
            if parsed_target_period is not None and parsed_target_period != period.pk:
                target_obj = SettlementPeriod.objects.filter(pk=parsed_target_period).first()
                if target_obj and target_obj.status in ('2', '3'):
                    return Response(
                        {'detail': '확정되거나 지급 완료된 정산 회차로 이동할 수 없습니다.'},
                        status=status.HTTP_409_CONFLICT,
                    )
            return super().update(request, *args, **kwargs)

    def perform_update(self, serializer):
        period = serializer.validated_data.get('period', serializer.instance.period)
        _check_sales_project_access(self.request.user, getattr(period, 'project_id', None), 'sales.settle')
        instance = self._save_with_error_handling(serializer)
        recalculate_period_totals(instance.period)

    def destroy(self, request, *args, **kwargs):
        with transaction.atomic():
            payout = self.get_object()
            period = SettlementPeriod.objects.select_for_update().get(pk=payout.period_id)
            _check_sales_project_access(request.user, period.project_id, 'sales.settle')
            if period.status in ('2', '3'):
                return Response(
                    {'detail': '확정되거나 지급 완료된 정산 회차의 지급 명세는 삭제할 수 없습니다.'},
                    status=status.HTTP_409_CONFLICT,
                )
            response = super().destroy(request, *args, **kwargs)
            recalculate_period_totals(period)
            return response

    @action(detail=True, methods=['post'], url_path='update-pay-status')
    @transaction.atomic
    def update_pay_status(self, request, pk=None):
        payout = self.get_object()
        period = SettlementPeriod.objects.select_for_update().get(pk=payout.period_id)
        _check_sales_project_access(request.user, period.project_id, 'sales.payout')
        if period.status not in ('2', '3'):
            return Response(
                {'detail': '정산 확정된 회차의 지급 명세만 지급 상태를 변경할 수 있습니다.'},
                status=status.HTTP_409_CONFLICT,
            )
        payout = AgencyPayout.objects.select_for_update().get(pk=payout.pk)

        pay_status = request.data.get('pay_status')
        if pay_status in ('1', '2', '3', '4'):
            payout.pay_status = pay_status
            if pay_status == '3':
                if not payout.paid_date:
                    payout.paid_date = timezone.localdate()
            else:
                payout.paid_date = None
            payout.save()

            _sync_period_status(period)

            return Response({'detail': '지급 상태가 업데이트되었습니다.', 'pay_status': pay_status})
        return Response({'detail': '올바르지 않은 상태값입니다.'}, status=status.HTTP_400_BAD_REQUEST)
