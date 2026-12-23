from django.contrib import admin
from django.core.exceptions import PermissionDenied

from apiV1.permissions._utils import (
    get_project_ids_with_permission,
    is_project_closed,
    is_project_locked,
)
from project.models import Project
from .models import (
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


def _get_allowed_projects_for_perms(user, perm_codes, request=None) -> set[int]:
    if not user or not user.is_authenticated:
        return set()
    cache_key = (user.pk, tuple(sorted(perm_codes)))
    cache = None
    if request is not None:
        cache = getattr(request, '_sales_admin_perm_cache', None)
        if cache is None:
            cache = {}
            request._sales_admin_perm_cache = cache
        if cache_key in cache:
            return cache[cache_key]
    allowed: set[int] = set()
    for code in perm_codes:
        allowed.update(get_project_ids_with_permission(user, code))
    if cache is not None:
        cache[cache_key] = allowed
    return allowed


def _is_project_id_writable(project_id) -> bool:
    if not project_id:
        return False
    proj = Project.objects.select_related('issue_project').filter(pk=project_id).first()
    if proj is None:
        return False
    ip = getattr(proj, 'issue_project', None)
    return not (is_project_locked(ip) or is_project_closed(ip))


def _is_period_immutable(obj) -> bool:
    """확정('2')/지급완료('3') 정산 회차 또는 상계완료 환수 건 여부"""
    if isinstance(obj, SettlementPeriod):
        return obj.status in ('2', '3')
    if isinstance(obj, (CommissionPayout, AgencyPayout)):
        return obj.period.status in ('2', '3')
    if isinstance(obj, (PayoutContractDetail, AgencyPayoutContractDetail)):
        return obj.payout.period.status in ('2', '3')
    if isinstance(obj, CommissionClawback):
        return bool(obj.is_settled)
    return False


class SalesScopedAdminMixin:
    """
    분양 대행(sales) Admin 공통 보안 믹스인:
    - 잠금보관(status='9') 워크스페이스는 슈퍼유저/work_manager 포함 전면 제외
    - 닫힘(status='2') 워크스페이스는 쓰기/삭제 차단
    - 확정/지급완료 정산 회차 및 소속 Payout/Detail/상계완료 Clawback 변경·삭제 차단
    - 일반 스태프는 read_perms/write_perms 기반 프로젝트 스코핑 및 FK 드롭다운 제한
    """

    project_lookup: str = 'project'
    read_perms: tuple[str, ...] = ('sales.read',)
    write_perms: tuple[str, ...] = ('sales.manage',)

    @classmethod
    def _extract_project_id(cls, obj):
        if obj is None:
            return None
        if isinstance(obj, (SalesAgency, CommissionPolicy, SettlementPeriod)):
            return obj.project_id
        if isinstance(obj, SalesTeam):
            return obj.agency.project_id
        if isinstance(obj, SalesPerson):
            return obj.team.agency.project_id
        if isinstance(obj, SalesPersonDocument):
            return obj.sales_person.team.agency.project_id
        if isinstance(obj, (ContractSalesAgent, CommissionClawback)):
            return obj.contract.project_id
        if isinstance(obj, (CommissionPayout, AgencyPayout)):
            return obj.period.project_id
        if isinstance(obj, (PayoutContractDetail, AgencyPayoutContractDetail)):
            return obj.payout.period.project_id
        if isinstance(obj, SalesPersonSensitiveAccessLog):
            return obj.sales_person.team.agency.project_id
        return None

    def _get_writable_project_ids(self, request) -> set[int] | None:
        """슈퍼유저/work_manager는 활성 전체(None 반환), 일반 스태프는 쓰기 권한 보유 활성 프로젝트 ID 집합 반환"""
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return None
        allowed = _get_allowed_projects_for_perms(request.user, self.write_perms, request=request)
        if not allowed:
            return set()
        return set(
            Project.objects.filter(pk__in=allowed)
            .exclude(issue_project__status__in=('2', '9'))
            .values_list('pk', flat=True)
        )

    def _can_write_project_id(self, request, project_id) -> bool:
        if not _is_project_id_writable(project_id):
            return False
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return True
        return project_id in _get_allowed_projects_for_perms(request.user, self.write_perms, request=request)

    def get_queryset(self, request):
        qs = super().get_queryset(request).exclude(**{f'{self.project_lookup}__issue_project__status': '9'})
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return qs
        accessible_projects = _get_allowed_projects_for_perms(request.user, self.read_perms, request=request)
        return qs.filter(**{f'{self.project_lookup}_id__in': accessible_projects})

    def has_view_permission(self, request, obj=None):
        if not super().has_view_permission(request, obj):
            return False
        if obj is not None:
            proj_id = self._extract_project_id(obj)
            proj = Project.objects.select_related('issue_project').filter(pk=proj_id).first()
            if proj and is_project_locked(getattr(proj, 'issue_project', None)):
                return False
            if not (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
                return proj_id in _get_allowed_projects_for_perms(request.user, self.read_perms, request=request)
        return True

    def has_add_permission(self, request):
        if not super().has_add_permission(request):
            return False
        writable_ids = self._get_writable_project_ids(request)
        if writable_ids is None:
            return True
        return bool(writable_ids)

    def has_change_permission(self, request, obj=None):
        if not super().has_change_permission(request, obj):
            return False
        if obj is not None:
            if _is_period_immutable(obj):
                return False
            proj_id = self._extract_project_id(obj)
            return self._can_write_project_id(request, proj_id)
        writable_ids = self._get_writable_project_ids(request)
        if writable_ids is None:
            return True
        return bool(writable_ids)

    def has_delete_permission(self, request, obj=None):
        if not super().has_delete_permission(request, obj):
            return False
        if obj is not None:
            if _is_period_immutable(obj):
                return False
            proj_id = self._extract_project_id(obj)
            return self._can_write_project_id(request, proj_id)
        writable_ids = self._get_writable_project_ids(request)
        if writable_ids is None:
            return True
        return bool(writable_ids)

    def save_model(self, request, obj, form, change):
        proj_id = self._extract_project_id(obj)
        if not self._can_write_project_id(request, proj_id):
            raise PermissionDenied('잠금/종료되었거나 쓰기 권한이 없는 프로젝트 데이터입니다.')
        if change:
            orig = type(obj).objects.filter(pk=obj.pk).first()
            if orig is not None:
                if _is_period_immutable(orig):
                    raise PermissionDenied('확정/지급완료된 정산 데이터 또는 상계완료 환수 건은 수정할 수 없습니다.')
                orig_proj_id = self._extract_project_id(orig)
                if orig_proj_id is not None and orig_proj_id != proj_id:
                    raise PermissionDenied('다른 프로젝트로 데이터를 이동할 수 없습니다.')
        super().save_model(request, obj, form, change)

    def delete_model(self, request, obj):
        if _is_period_immutable(obj):
            raise PermissionDenied('확정/지급완료된 정산 데이터 또는 상계완료 환수 건은 삭제할 수 없습니다.')
        proj_id = self._extract_project_id(obj)
        if not self._can_write_project_id(request, proj_id):
            raise PermissionDenied('잠금/종료되었거나 삭제 권한이 없는 프로젝트 데이터입니다.')
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            if _is_period_immutable(obj):
                raise PermissionDenied('확정/지급완료된 정산 데이터 또는 상계완료 환수 건이 포함되어 삭제할 수 없습니다.')
            proj_id = self._extract_project_id(obj)
            if not self._can_write_project_id(request, proj_id):
                raise PermissionDenied('잠금/종료되었거나 삭제 권한이 없는 프로젝트 데이터가 포함되어 있습니다.')
        super().delete_queryset(request, queryset)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        writable_ids = self._get_writable_project_ids(request)
        name = db_field.name
        qs = kwargs.get('queryset')
        if qs is None:
            qs = db_field.related_model._default_manager.all()

        scope_map = {
            'project': ('issue_project__status__in', None),
            'agency': ('project__issue_project__status__in', 'project_id__in'),
            'team': ('agency__project__issue_project__status__in', 'agency__project_id__in'),
            'parent': ('agency__project__issue_project__status__in', 'agency__project_id__in'),
            'sales_person': ('team__agency__project__issue_project__status__in', 'team__agency__project_id__in'),
            'policy': ('project__issue_project__status__in', 'project_id__in'),
            'contract': ('project__issue_project__status__in', 'project_id__in'),
            'order_group': ('project__issue_project__status__in', 'project_id__in'),
            'unit_type': ('project__issue_project__status__in', 'project_id__in'),
            'period': ('project__issue_project__status__in', 'project_id__in'),
            'payout': ('period__project__issue_project__status__in', 'period__project_id__in'),
        }
        if name in scope_map:
            status_lookup, id_lookup = scope_map[name]
            qs = qs.exclude(**{status_lookup: ('2', '9')})
            if writable_ids is not None:
                if name == 'project':
                    qs = qs.filter(pk__in=writable_ids)
                else:
                    qs = qs.filter(**{id_lookup: writable_ids})
            kwargs['queryset'] = qs
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class _SalesScopedInlineMixin:
    def has_add_permission(self, request, obj=None):
        if not super().has_add_permission(request, obj):
            return False
        if obj is not None:
            if _is_period_immutable(obj):
                return False
            proj_id = SalesScopedAdminMixin._extract_project_id(obj)
            return _is_project_id_writable(proj_id)
        return True

    def has_change_permission(self, request, obj=None):
        if not super().has_change_permission(request, obj):
            return False
        if obj is not None:
            if _is_period_immutable(obj):
                return False
            proj_id = SalesScopedAdminMixin._extract_project_id(obj)
            return _is_project_id_writable(proj_id)
        return True

    def has_delete_permission(self, request, obj=None):
        if not super().has_delete_permission(request, obj):
            return False
        if obj is not None:
            if _is_period_immutable(obj):
                return False
            proj_id = SalesScopedAdminMixin._extract_project_id(obj)
            return _is_project_id_writable(proj_id)
        return True


@admin.register(SalesAgency)
class SalesAgencyAdmin(SalesScopedAdminMixin, admin.ModelAdmin):
    project_lookup = 'project'
    read_perms = ('sales.read', 'sales.manage')
    write_perms = ('sales.manage',)
    list_display = ('id', 'name', 'project', 'is_direct_managed', 'ceo_name', 'phone', 'is_active')
    list_filter = ('project', 'is_direct_managed', 'is_active')
    search_fields = ('name', 'ceo_name', 'business_number')
    list_select_related = ('project',)


@admin.register(SalesTeam)
class SalesTeamAdmin(SalesScopedAdminMixin, admin.ModelAdmin):
    project_lookup = 'agency__project'
    read_perms = ('sales.read', 'sales.manage')
    write_perms = ('sales.manage',)
    list_display = ('id', 'name', 'agency', 'parent', 'order', 'is_active')
    list_filter = ('agency__project', 'agency', 'is_active')
    search_fields = ('name',)
    list_select_related = ('agency', 'parent')


class SalesPersonDocumentInline(_SalesScopedInlineMixin, admin.TabularInline):
    model = SalesPersonDocument
    extra = 0
    fields = ('doc_type', 'title', 'file', 'file_name', 'is_verified', 'verified_at', 'verified_by')
    readonly_fields = ('file_name', 'verified_at', 'verified_by')


@admin.register(SalesPerson)
class SalesPersonAdmin(SalesScopedAdminMixin, admin.ModelAdmin):
    project_lookup = 'team__agency__project'
    read_perms = ('sales.read', 'sales.manage')
    write_perms = ('sales.manage',)
    list_display = ('id', 'name', 'duty', 'team', 'status', 'phone', 'tax_type', 'bank_name', 'account_holder')
    list_filter = ('duty', 'status', 'tax_type', 'team__agency__project', 'team')
    search_fields = ('name', 'phone', 'account_holder')
    exclude = ('encrypted_id_number', 'id_number_hash')
    readonly_fields = ('id_number', 'created_at', 'updated_at')
    list_select_related = ('team', 'team__agency')
    inlines = [SalesPersonDocumentInline]


@admin.register(SalesPersonSensitiveAccessLog)
class SalesPersonSensitiveAccessLogAdmin(SalesScopedAdminMixin, admin.ModelAdmin):
    project_lookup = 'sales_person__team__agency__project'
    read_perms = ('sales.manage', 'sales.settle', 'sales.payout')
    write_perms = ()
    list_display = ('id', 'sales_person', 'action', 'actor', 'reason', 'ip_address', 'created_at')
    list_filter = ('action', 'sales_person__team__agency__project')
    search_fields = ('sales_person__name', 'actor__username', 'reason')
    readonly_fields = ('sales_person', 'actor', 'action', 'reason', 'ip_address', 'created_at')
    list_select_related = ('sales_person', 'actor')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SalesPersonDocument)
class SalesPersonDocumentAdmin(SalesScopedAdminMixin, admin.ModelAdmin):
    project_lookup = 'sales_person__team__agency__project'
    read_perms = ('sales.read', 'sales.manage')
    write_perms = ('sales.manage',)
    list_display = ('id', 'sales_person', 'doc_type', 'title', 'file_name', 'file_size', 'is_verified', 'verified_by', 'created_at')
    list_filter = ('doc_type', 'is_verified', 'sales_person__team__agency__project')
    search_fields = ('sales_person__name', 'title', 'file_name')
    readonly_fields = ('file_name', 'file_type', 'file_size', 'verified_at', 'verified_by', 'uploader', 'created_at', 'updated_at')
    list_select_related = ('sales_person', 'verified_by', 'uploader')


@admin.register(CommissionPolicy)
class CommissionPolicyAdmin(SalesScopedAdminMixin, admin.ModelAdmin):
    project_lookup = 'project'
    read_perms = ('sales.read', 'sales.policy', 'sales.manage')
    write_perms = ('sales.policy',)
    list_display = (
        'id', 'name', 'project', 'order_group', 'unit_type',
        'agent_fee', 'leader_fee', 'director_fee', 'agency_fee',
        'pay_condition', 'start_date', 'end_date', 'is_active',
    )
    list_filter = ('project', 'pay_condition', 'is_active')
    search_fields = ('name',)
    list_select_related = ('project', 'order_group', 'unit_type')


@admin.register(ContractSalesAgent)
class ContractSalesAgentAdmin(SalesScopedAdminMixin, admin.ModelAdmin):
    project_lookup = 'contract__project'
    read_perms = ('sales.read', 'sales.manage', 'sales.settle')
    write_perms = ('sales.manage', 'sales.settle')
    list_display = (
        'id', 'contract', 'agency', 'sales_person', 'team',
        'contract_date', 'is_settlement_approved', 'mgm_name', 'mgm_fee',
    )
    list_filter = ('agency__project', 'agency', 'team', 'is_settlement_approved')
    search_fields = ('contract__serial_number', 'agency__name', 'sales_person__name', 'mgm_name')
    list_select_related = ('contract', 'agency', 'sales_person', 'team', 'policy', 'approved_by')


class CommissionPayoutInline(_SalesScopedInlineMixin, admin.TabularInline):
    model = CommissionPayout
    extra = 0
    fields = ('sales_person', 'contract_count', 'base_pay', 'commission_amount', 'gross_amount', 'total_tax', 'net_amount', 'pay_status')
    readonly_fields = ('gross_amount', 'total_tax', 'net_amount', 'pay_status')


class AgencyPayoutInline(_SalesScopedInlineMixin, admin.TabularInline):
    model = AgencyPayout
    extra = 0
    fields = ('agency', 'contract_count', 'agency_fee_sum', 'unallocated_fee', 'vat_amount', 'total_amount', 'pay_status')
    readonly_fields = ('vat_amount', 'total_amount', 'pay_status')


@admin.register(SettlementPeriod)
class SettlementPeriodAdmin(SalesScopedAdminMixin, admin.ModelAdmin):
    project_lookup = 'project'
    read_perms = ('sales.read', 'sales.settle', 'sales.payout')
    write_perms = ('sales.settle',)
    list_display = (
        'id', 'title', 'project', 'start_date', 'end_date', 'status',
        'total_contracts', 'mgm_fee_total', 'total_gross_amount', 'total_net_amount',
    )
    list_filter = ('project', 'status')
    search_fields = ('title',)
    readonly_fields = (
        'status', 'total_contracts', 'total_gross_amount', 'total_tax_amount', 'total_net_amount',
        'agency_fee_total', 'mgm_fee_total', 'billing_supply_price', 'billing_vat', 'billing_total_amount',
        'created_by', 'created_at', 'updated_at',
    )
    list_select_related = ('project',)
    inlines = [CommissionPayoutInline, AgencyPayoutInline]


@admin.register(CommissionPayout)
class CommissionPayoutAdmin(SalesScopedAdminMixin, admin.ModelAdmin):
    project_lookup = 'period__project'
    read_perms = ('sales.read', 'sales.settle', 'sales.payout')
    write_perms = ('sales.settle',)
    list_display = ('id', 'period', 'sales_person', 'contract_count', 'gross_amount', 'total_tax', 'net_amount', 'pay_status', 'paid_date')
    list_filter = ('period__project', 'pay_status', 'period')
    search_fields = ('sales_person__name', 'account_holder')
    readonly_fields = ('gross_amount', 'income_tax', 'local_income_tax', 'total_tax', 'net_amount', 'pay_status', 'paid_date', 'created_at', 'updated_at')
    list_select_related = ('period', 'sales_person')


@admin.register(PayoutContractDetail)
class PayoutContractDetailAdmin(SalesScopedAdminMixin, admin.ModelAdmin):
    project_lookup = 'payout__period__project'
    read_perms = ('sales.read', 'sales.settle', 'sales.payout')
    write_perms = ('sales.settle',)
    list_display = ('id', 'payout', 'contract', 'role_type', 'unit_fee')
    list_filter = ('payout__period__project', 'role_type')
    list_select_related = ('payout__period', 'contract')


@admin.register(CommissionClawback)
class CommissionClawbackAdmin(SalesScopedAdminMixin, admin.ModelAdmin):
    project_lookup = 'contract__project'
    read_perms = ('sales.read', 'sales.settle', 'sales.payout')
    write_perms = ('sales.settle',)
    list_display = ('id', 'sales_person', 'contract', 'amount', 'settled_amount', 'is_settled', 'settled_payout', 'created_at')
    list_filter = ('contract__project', 'is_settled')
    search_fields = ('sales_person__name', 'contract__serial_number')
    readonly_fields = ('is_settled', 'settled_amount', 'settled_payout', 'parent_clawback', 'origin_payout', 'created_at')
    list_select_related = ('sales_person', 'contract', 'settled_payout')


@admin.register(AgencyPayout)
class AgencyPayoutAdmin(SalesScopedAdminMixin, admin.ModelAdmin):
    project_lookup = 'period__project'
    read_perms = ('sales.read', 'sales.settle', 'sales.payout')
    write_perms = ('sales.settle',)
    list_display = ('id', 'period', 'agency', 'contract_count', 'agency_fee_sum', 'unallocated_fee', 'vat_amount', 'total_amount', 'pay_status', 'paid_date')
    list_filter = ('period__project', 'pay_status', 'period')
    search_fields = ('agency__name', 'business_number', 'account_holder')
    readonly_fields = ('vat_amount', 'total_amount', 'pay_status', 'paid_date', 'created_at', 'updated_at')
    list_select_related = ('period', 'agency')


@admin.register(AgencyPayoutContractDetail)
class AgencyPayoutContractDetailAdmin(SalesScopedAdminMixin, admin.ModelAdmin):
    project_lookup = 'payout__period__project'
    read_perms = ('sales.read', 'sales.settle', 'sales.payout')
    write_perms = ('sales.settle',)
    list_display = ('id', 'payout', 'contract', 'unit_fee')
    list_filter = ('payout__period__project',)
    list_select_related = ('payout__period', 'contract')
