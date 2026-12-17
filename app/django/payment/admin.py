from django.contrib import admin, messages
from django.contrib.humanize.templatetags.humanize import intcomma
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.db import transaction
from django.urls import reverse
from django.utils.html import format_html
from import_export.admin import ImportExportMixin

from apiV1.permissions._utils import (
    get_project_ids_with_permission,
    is_project_closed,
    is_project_locked,
)
from contract.models import OrderGroup
from items.models import BuildingUnit, UnitFloorType, UnitType
from ledger.models import ProjectAccountingEntry, ProjectBankTransaction, ProjectLedgerCalculation, get_bank_sort_direction
from ledger.services.sync_payment_contract import _sync_contract_payment_for_entry
from project.models import Project
from .models import (
    ContractPayment,
    DownPayment,
    InstallmentPaymentOrder,
    OverDueRule,
    PaymentPerInstallment,
    SalesPriceByGT,
    SpecialDownPay,
    SpecialOverDueRule,
    SpecialPaymentOrder,
)
from .signals import invalidate_payment_pricing_cache


def _get_allowed_payment_projects(user, perm_codes):
    """복수 허용 권한 코드에 대해 사용자가 접근 가능한 프로젝트 ID 집합 반환"""
    allowed = set()
    for code in perm_codes:
        allowed.update(get_project_ids_with_permission(user, code))
    return allowed


class ProjectScopedPaymentAdminMixin:
    """프로젝트별 권한 및 잠금('9')/닫힘('2') 워크스페이스 검증을 강제하는 수납 Admin 공통 믹스인"""

    project_lookup = 'project'
    allow_project_update_perm = True

    @staticmethod
    def _is_global_admin(user):
        return bool(user and (user.is_superuser or getattr(user, 'work_manager', False)))

    @staticmethod
    def _get_obj_project(obj):
        if obj is None:
            return None
        if getattr(obj, 'project_id', None) is not None:
            return obj.project
        if getattr(obj, 'sales_price_id', None) is not None and obj.sales_price:
            return obj.sales_price.project
        if getattr(obj, 'pay_order_id', None) is not None and obj.pay_order:
            return obj.pay_order.project
        return None

    def _get_obj_project_id(self, obj):
        if obj is None:
            return None
        if getattr(obj, 'project_id', None) is not None:
            return obj.project_id
        proj = self._get_obj_project(obj)
        return proj.pk if proj else None

    def _is_obj_locked_or_closed(self, obj):
        proj = self._get_obj_project(obj)
        if proj is None:
            return False
        issue_project = getattr(proj, 'issue_project', None)
        return bool(is_project_locked(issue_project) or is_project_closed(issue_project))

    def _is_project_id_writable(self, project_id):
        if project_id is None:
            return False
        proj = Project.objects.select_related('issue_project').filter(pk=project_id).first()
        if proj is None:
            return False
        issue_project = getattr(proj, 'issue_project', None)
        return not (is_project_locked(issue_project) or is_project_closed(issue_project))

    def _get_read_perm_codes(self):
        if self.allow_project_update_perm:
            return ('payment.read', 'project.read', 'contract.read')
        return ('payment.read',)

    def _get_write_perm_codes(self, kind):
        if kind == 'create':
            return ('payment.create', 'project.update') if self.allow_project_update_perm else ('payment.create',)
        if kind == 'update':
            return ('payment.update', 'project.update') if self.allow_project_update_perm else ('payment.update',)
        return ('payment.delete', 'project.update') if self.allow_project_update_perm else ('payment.delete',)

    def _get_writable_project_ids(self, user, kind='update'):
        qs = Project.objects.exclude(issue_project__status__in=('2', '9'))
        if self._is_global_admin(user):
            return list(qs.values_list('pk', flat=True))
        allowed = _get_allowed_payment_projects(user, self._get_write_perm_codes(kind))
        return list(qs.filter(pk__in=allowed).values_list('pk', flat=True))

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        locked_filter = {f'{self.project_lookup}__issue_project__status': '9'}
        qs = qs.exclude(**locked_filter)
        if self._is_global_admin(request.user):
            return qs
        allowed = _get_allowed_payment_projects(request.user, self._get_read_perm_codes())
        return qs.filter(**{f'{self.project_lookup}_id__in': allowed})

    def has_import_permission(self, request):
        return self._is_global_admin(request.user) and super().has_import_permission(request)

    def has_export_permission(self, request):
        return self._is_global_admin(request.user) and super().has_export_permission(request)

    def after_import(self, dataset, result, **kwargs):
        if not kwargs.get('dry_run', False):
            for proj_id in Project.objects.exclude(issue_project__status='9').values_list('pk', flat=True):
                invalidate_payment_pricing_cache(proj_id)
        return super().after_import(dataset, result, **kwargs)

    def has_add_permission(self, request):
        if not super().has_add_permission(request):
            return False
        if self._is_global_admin(request.user):
            return Project.objects.exclude(issue_project__status__in=('2', '9')).exists()
        return bool(self._get_writable_project_ids(request.user, 'create'))

    def has_change_permission(self, request, obj=None):
        if not super().has_change_permission(request, obj=obj):
            return False
        if obj is not None:
            if self._is_obj_locked_or_closed(obj):
                return False
            if self._is_global_admin(request.user):
                return True
            proj_id = self._get_obj_project_id(obj)
            return bool(proj_id and proj_id in _get_allowed_payment_projects(
                request.user, self._get_write_perm_codes('update')
            ))
        if self._is_global_admin(request.user):
            return True
        return bool(self._get_writable_project_ids(request.user, 'update'))

    def has_delete_permission(self, request, obj=None):
        if not super().has_delete_permission(request, obj=obj):
            return False
        if obj is not None:
            if self._is_obj_locked_or_closed(obj):
                return False
            if self._is_global_admin(request.user):
                return True
            proj_id = self._get_obj_project_id(obj)
            return bool(proj_id and proj_id in _get_allowed_payment_projects(
                request.user, self._get_write_perm_codes('delete')
            ))
        if self._is_global_admin(request.user):
            return True
        return bool(self._get_writable_project_ids(request.user, 'delete'))

    def save_model(self, request, obj, form, change):
        proj_id = self._get_obj_project_id(obj)
        if not self._is_project_id_writable(proj_id):
            raise PermissionDenied('잠금 또는 닫힘 상태의 프로젝트 데이터는 변경할 수 없습니다.')
        if not self._is_global_admin(request.user):
            kind = 'update' if change else 'create'
            allowed = _get_allowed_payment_projects(request.user, self._get_write_perm_codes(kind))
            if proj_id not in allowed:
                raise PermissionDenied('해당 프로젝트에 대한 쓰기 권한이 없습니다.')
        super().save_model(request, obj, form, change)

    def delete_model(self, request, obj):
        if not self.has_delete_permission(request, obj):
            raise PermissionDenied('삭제 권한이 없거나 잠금/닫힘 상태의 프로젝트입니다.')
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            if not self.has_delete_permission(request, obj):
                raise PermissionDenied('선택된 항목 중 삭제할 수 없는 프로젝트 데이터가 포함되어 있습니다.')
        super().delete_queryset(request, queryset)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        writable_ids = self._get_writable_project_ids(request.user, 'update')
        if not self._is_global_admin(request.user):
            writable_ids = list(
                set(writable_ids) | set(self._get_writable_project_ids(request.user, 'create'))
            )

        if db_field.name == 'project':
            kwargs['queryset'] = Project.objects.filter(pk__in=writable_ids)
        elif db_field.name == 'order_group':
            kwargs['queryset'] = OrderGroup.objects.filter(project_id__in=writable_ids)
        elif db_field.name == 'unit_type':
            kwargs['queryset'] = UnitType.objects.filter(project_id__in=writable_ids)
        elif db_field.name == 'unit_floor_type':
            kwargs['queryset'] = UnitFloorType.objects.filter(project_id__in=writable_ids)
        elif db_field.name == 'sales_price':
            kwargs['queryset'] = SalesPriceByGT.objects.select_related(
                'project', 'order_group', 'unit_type', 'unit_floor_type'
            ).filter(project_id__in=writable_ids)
        elif db_field.name in ('pay_order', 'installment_order'):
            qs = db_field.related_model.objects.filter(project_id__in=writable_ids)
            if db_field.name == 'pay_order':
                qs = qs.filter(pay_sort__in=['1', '4', '5', '6', '7', '8', '9'])
            kwargs['queryset'] = qs
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(InstallmentPaymentOrder)
class InstallmentPaymentOrderAdmin(ProjectScopedPaymentAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'pay_sort', 'pay_code', 'pay_name', 'alias_name',
                    'pay_amt', 'pay_ratio', 'pay_due_date', 'days_since_prev',
                    'is_prep_discount', 'prep_discount_ratio', 'prep_ref_date',
                    'is_late_penalty', 'late_penalty_ratio', 'extra_due_date')
    search_fields = ('pay_name', 'alias_name',)
    list_editable = ('pay_name', 'pay_ratio', 'pay_amt', 'alias_name', 'is_prep_discount',
                     'prep_discount_ratio', 'is_late_penalty', 'late_penalty_ratio', 'days_since_prev',
                     'pay_due_date', 'prep_ref_date', 'extra_due_date')
    list_display_links = ('project', 'pay_sort')
    list_filter = (('project', admin.RelatedOnlyFieldListFilter), 'pay_sort')
    filter_horizontal = ('excluded_order_groups',)
    list_select_related = ('project__issue_project',)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == 'excluded_order_groups':
            writable_ids = set(self._get_writable_project_ids(request.user, 'update'))
            if not self._is_global_admin(request.user):
                writable_ids |= set(self._get_writable_project_ids(request.user, 'create'))
            object_id = request.resolver_match.kwargs.get('object_id') if request.resolver_match else None
            if object_id:
                obj = self.get_object(request, object_id)
                if obj and obj.project_id in writable_ids:
                    kwargs['queryset'] = db_field.related_model.objects.filter(project_id=obj.project_id)
                else:
                    kwargs['queryset'] = db_field.related_model.objects.none()
            else:
                project_id = request.GET.get('project')
                try:
                    proj_int = int(project_id) if project_id else None
                except (TypeError, ValueError):
                    proj_int = None
                if proj_int and proj_int in writable_ids:
                    kwargs['queryset'] = db_field.related_model.objects.filter(project_id=proj_int)
                else:
                    kwargs['queryset'] = db_field.related_model.objects.filter(project_id__in=writable_ids)
        return super().formfield_for_manytomany(db_field, request, **kwargs)


class PaymentPerInstallmentInline(admin.TabularInline):
    model = PaymentPerInstallment
    extra = 0
    fields = ('pay_order', 'amount')

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'pay_order':
            # 중도금(2)과 잔금(3)을 제외한 항목만 선택 가능
            # 계약금(1), 계약금 정산(4), 미납 연체료(5), 기타 부담금(6), 제세 공과금(7), 후불 이자(8), 업무 대행비(9) 허용
            queryset = db_field.related_model.objects.filter(
                pay_sort__in=['1', '4', '5', '6', '7', '8', '9']
            ).exclude(project__issue_project__status__in=('2', '9'))

            if not ProjectScopedPaymentAdminMixin._is_global_admin(request.user):
                writable = _get_allowed_payment_projects(
                    request.user, ('payment.create', 'payment.update', 'project.update')
                )
                queryset = queryset.filter(project_id__in=writable)

            parent_id = (
                request.resolver_match.kwargs.get('object_id')
                if getattr(request, 'resolver_match', None)
                else None
            )
            if parent_id:
                try:
                    parent_proj_id = SalesPriceByGT.objects.filter(
                        pk=int(parent_id)
                    ).values_list('project_id', flat=True).first()
                    if parent_proj_id is not None:
                        queryset = queryset.filter(project_id=parent_proj_id)
                    else:
                        queryset = queryset.none()
                except (TypeError, ValueError):
                    queryset = queryset.none()

            kwargs['queryset'] = queryset
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(SalesPriceByGT)
class SalesPriceByGTAdmin(ProjectScopedPaymentAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'order_group', 'unit_type', 'unit_floor_type',
                    'price_build', 'price_land', 'price_tax', 'price')
    list_display_links = ('project', 'unit_type', 'unit_floor_type')
    list_editable = ('price_build', 'price_land', 'price_tax', 'price')
    list_filter = (
        ('project', admin.RelatedOnlyFieldListFilter),
        ('order_group', admin.RelatedOnlyFieldListFilter),
        ('unit_type', admin.RelatedOnlyFieldListFilter),
    )
    list_select_related = ('project__issue_project', 'order_group', 'unit_type', 'unit_floor_type')
    inlines = (PaymentPerInstallmentInline,)


@admin.register(PaymentPerInstallment)
class PaymentPerInstallmentAdmin(ProjectScopedPaymentAdminMixin, ImportExportMixin, admin.ModelAdmin):
    project_lookup = 'sales_price__project'
    list_display = ('id', 'get_sales_price_info', 'pay_order', 'amount')
    list_display_links = ('get_sales_price_info',)
    list_editable = ('amount',)
    list_filter = (
        ('sales_price__project', admin.RelatedOnlyFieldListFilter),
        ('sales_price__order_group', admin.RelatedOnlyFieldListFilter),
        ('sales_price__unit_type', admin.RelatedOnlyFieldListFilter),
    )
    search_fields = ('pay_order__pay_name',)
    list_select_related = (
        'sales_price__project__issue_project',
        'sales_price__order_group',
        'sales_price__unit_type',
        'sales_price__unit_floor_type',
        'pay_order',
    )

    def get_sales_price_info(self, obj):
        if obj.sales_price:
            return f"{obj.sales_price.project}-{obj.sales_price.order_group}-{obj.sales_price.unit_type}-[{obj.sales_price.unit_floor_type}]"
        return "No Sales Price"

    get_sales_price_info.short_description = '기준 공급가격 정보'


@admin.register(DownPayment)
class DownPaymentAdmin(ProjectScopedPaymentAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'order_group', 'unit_type', 'payment_amount')
    list_display_links = ('project', 'order_group', 'unit_type')
    list_editable = ('payment_amount',)
    list_filter = (
        ('project', admin.RelatedOnlyFieldListFilter),
        ('order_group', admin.RelatedOnlyFieldListFilter),
        ('unit_type', admin.RelatedOnlyFieldListFilter),
    )
    list_select_related = ('project__issue_project', 'order_group', 'unit_type')


@admin.register(OverDueRule)
class OverDueRuleAdmin(ProjectScopedPaymentAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'project', '__str__', 'term_start', 'term_end', 'rate_year')
    list_display_links = ('__str__',)
    list_editable = ('term_start', 'term_end', 'rate_year')
    list_filter = (('project', admin.RelatedOnlyFieldListFilter),)
    list_select_related = ('project__issue_project',)


@admin.register(SpecialPaymentOrder)
class SpecialPaymentOrderAdmin(ProjectScopedPaymentAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'pay_name', 'pay_sort', 'pay_code', 'alias_name',
                    'days_since_prev', 'pay_due_date', 'extra_due_date')
    search_fields = ('pay_name', 'alias_name',)
    list_editable = ('alias_name', 'days_since_prev', 'pay_due_date', 'extra_due_date')
    list_display_links = ('project', 'pay_name',)
    list_filter = (('project', admin.RelatedOnlyFieldListFilter), 'pay_sort')
    list_select_related = ('project__issue_project',)


@admin.register(SpecialDownPay)
class SpecialDownPayAdmin(ProjectScopedPaymentAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'order_group', 'unit_type', 'payment_amount', 'payment_remain')
    list_display_links = ('project',)
    list_editable = ('payment_amount', 'payment_remain')
    list_filter = (
        ('project', admin.RelatedOnlyFieldListFilter),
        ('order_group', admin.RelatedOnlyFieldListFilter),
        ('unit_type', admin.RelatedOnlyFieldListFilter),
    )
    list_select_related = ('project__issue_project', 'order_group', 'unit_type')


@admin.register(SpecialOverDueRule)
class SpecialOverDueRuleAdmin(ProjectScopedPaymentAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'project', '__str__', 'term_start', 'term_end', 'rate_year')
    list_display_links = ('__str__',)
    list_editable = ('term_start', 'term_end', 'rate_year')
    list_filter = (('project', admin.RelatedOnlyFieldListFilter),)
    list_select_related = ('project__issue_project',)


# ============================================
# Contract Payment Admin
# ============================================

class InstallmentOrderNullFilter(admin.SimpleListFilter):
    """납부 회차 할당 여부 필터"""
    title = '납부 회차 할당 여부'
    parameter_name = 'installment_order__isnull'

    def lookups(self, request, model_admin):
        return (
            ('true', '할당 없음'),
            ('false', '할당 있음'),
        )

    def queryset(self, request, queryset):
        if self.value() == 'true':
            return queryset.filter(installment_order__isnull=True)
        if self.value() == 'false':
            return queryset.filter(installment_order__isnull=False)
        return queryset


@admin.register(ContractPayment)
class ContractPaymentAdmin(ProjectScopedPaymentAdminMixin, admin.ModelAdmin):
    allow_project_update_perm = False
    list_display = ('id', 'accounting_entry_short', 'project', 'contract', 'deal_date',
                    'formatted_amount', 'payment_status_display', 'installment_order',
                    'creator', 'created_at')
    list_display_links = ('accounting_entry_short',)
    list_filter = (
        ('project', admin.RelatedOnlyFieldListFilter),
        'is_payment_mismatch',
        InstallmentOrderNullFilter,
    )
    search_fields = ('contract__serial_number', 'accounting_entry__transaction_id')
    ordering = ('-created_at',)
    readonly_fields = (
        'accounting_entry', 'project', 'contract', 'deal_date',
        'is_payment_mismatch', 'payment_mismatch_info',
        'creator', 'created_at', 'updated_at',
    )
    raw_id_fields = ('installment_order',)

    fieldsets = (
        ('기본 정보', {
            'fields': ('accounting_entry', 'project')
        }),
        ('계약 정보', {
            'fields': ('contract', 'installment_order')
        }),
        ('상태 정보', {
            'fields': ('is_payment_mismatch', 'payment_mismatch_info')
        }),
        ('거래 일자', {
            'fields': ('deal_date',)
        }),
        ('메타데이터', {
            'fields': ('creator', 'created_at', 'updated_at'),
            'classes': ('collapse',)
        })
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def delete_model(self, request, obj):
        raise PermissionDenied('ContractPayment는 원장(ProjectAccountingEntry)을 통해서만 삭제할 수 있습니다.')

    def delete_queryset(self, request, queryset):
        raise PermissionDenied('ContractPayment는 원장(ProjectAccountingEntry)을 통해서만 삭제할 수 있습니다.')

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'installment_order':
            writable_ids = self._get_writable_project_ids(request.user, 'update')
            qs = db_field.related_model.objects.filter(project_id__in=writable_ids)
            object_id = request.resolver_match.kwargs.get('object_id') if request.resolver_match else None
            if object_id:
                obj = self.get_object(request, object_id)
                if obj and obj.project_id in writable_ids:
                    qs = qs.filter(project_id=obj.project_id)
                else:
                    qs = qs.none()
            kwargs['queryset'] = qs
            return admin.ModelAdmin.formfield_for_foreignkey(self, db_field, request, **kwargs)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description='회계 분개')
    def accounting_entry_short(self, obj):
        if obj.accounting_entry_id:
            try:
                url = reverse('admin:ledger_projectaccountingentry_change', args=[obj.accounting_entry_id])
            except Exception:
                url = f'/admin/ledger/projectaccountingentry/{obj.accounting_entry_id}/change/'
            return format_html(
                '<a href="{}" target="_blank" rel="noopener noreferrer">Entry #{}</a>',
                url,
                obj.accounting_entry_id,
            )
        return '-'

    @admin.display(description='금액')
    def formatted_amount(self, obj):
        amt = obj.amount
        if amt is None:
            return '-'
        return f'{intcomma(amt)}원'

    @admin.display(description='결제 상태')
    def payment_status_display(self, obj):
        """결제계정 일치 여부 및 완성도 표시"""
        if obj.is_payment_mismatch:
            style, label = 'color: red; font-weight: bold;', '❌ 계정 불일치'
        elif not (getattr(obj, 'contract_id', None) or getattr(obj, 'contract', None)):
            style, label = 'color: orange;', '⚠️ 세부 정보 미입력'
        else:
            style, label = 'color: green;', '✅ 정상'
        return format_html('<span style="{}">{}</span>', style, label)

    def payment_mismatch_info(self, obj):
        """계정 및 입출금 거래 일치성 상세 정보"""
        try:
            ae = obj.accounting_entry
        except (ObjectDoesNotExist, AttributeError):
            return '회계분개 정보 없음'

        if not ae:
            return '회계분개 정보 없음'

        account = getattr(ae, 'account', None)
        if not account:
            return '계정 분류 정보 없음'

        is_payment_account = account.is_payment
        sort_dir = None
        tx_id = getattr(ae, 'transaction_id', None)
        if tx_id:
            bank_tx = (
                ProjectBankTransaction.objects
                .select_related('sort')
                .filter(transaction_id=tx_id)
                .first()
            )
            if bank_tx and bank_tx.sort_id:
                sort_dir = get_bank_sort_direction(bank_tx.sort)

        if obj.is_payment_mismatch:
            if not is_payment_account:
                return format_html(
                    '<div style="color: red;">'
                    '<strong>⚠️ 불일치 감지</strong><br>'
                    '연결된 회계 계정이 비결제 계정으로 변경되었습니다.<br>'
                    '계정: {} (is_payment=False)'
                    '</div>',
                    ae.account.name,
                )
            if sort_dir == 'withdraw':
                return format_html(
                    '<div style="color: red;">'
                    '<strong>⚠️ 불일치 감지</strong><br>'
                    '출금 거래로 분류되어 수납 합산에서 제외되었습니다.<br>'
                    '계정: {} (거래유형: 출금)'
                    '</div>',
                    ae.account.name,
                )
            return format_html(
                '<div style="color: red;">'
                '<strong>⚠️ 불일치 감지</strong><br>'
                '원장 기준 재동기화가 필요합니다.<br>'
                '계정: {}'
                '</div>',
                ae.account.name,
            )

        if is_payment_account and sort_dir != 'withdraw':
            return format_html(
                '<div style="color: green;">'
                '<strong>✅ 정상</strong><br>'
                '계정: {} (is_payment=True)'
                '</div>',
                ae.account.name,
            )
        return format_html(
            '<div style="color: orange;">'
            '<strong>⚠️ 주의</strong><br>'
            '원장(계정/출금 여부)과 mismatch 플래그가 불일치합니다. 원장 기준 재동기화를 실행하세요.<br>'
            '계정: {}'
            '</div>',
            ae.account.name,
        )

    payment_mismatch_info.short_description = '계정 일치성 상세 정보'

    def get_queryset(self, request):
        """관련 정보를 함께 로드 및 RLS/잠금 필터링"""
        return super().get_queryset(request).select_related(
            'accounting_entry__account',
            'contract',
            'project__issue_project',
            'creator',
            'installment_order',
        )

    actions = ['resync_from_ledger']

    @admin.action(description='선택된 항목을 원장(회계분개) 기준으로 재동기화')
    def resync_from_ledger(self, request, queryset):
        """원장(is_payment + 입금/출금 여부)을 기준으로 ContractPayment 상태 안전 재동기화"""
        is_global = self._is_global_admin(request.user)
        manage_projects = set() if is_global else set(
            get_project_ids_with_permission(request.user, 'ledger.manage')
        )
        calcs_by_project = {
            c.project_id: c.calculated
            for c in ProjectLedgerCalculation.objects.filter(
                project_id__in=queryset.values_list('project_id', flat=True).distinct()
            )
        }

        updated_count = 0
        skipped_count = 0
        with transaction.atomic(using='default'):
            for payment in queryset.select_related('project__issue_project', 'accounting_entry'):
                if self._is_obj_locked_or_closed(payment):
                    skipped_count += 1
                    continue
                if not is_global and payment.project_id not in manage_projects:
                    skipped_count += 1
                    continue
                calc_date = calcs_by_project.get(payment.project_id)
                if not is_global and calc_date and payment.deal_date and payment.deal_date <= calc_date:
                    skipped_count += 1
                    continue
                if not payment.accounting_entry_id:
                    skipped_count += 1
                    continue
                before = (
                    payment.project_id,
                    payment.contract_id,
                    payment.deal_date,
                    payment.is_payment_mismatch,
                )
                _sync_contract_payment_for_entry(payment.accounting_entry)
                refreshed = ContractPayment.objects.using('default').get(pk=payment.pk)
                after = (
                    refreshed.project_id,
                    refreshed.contract_id,
                    refreshed.deal_date,
                    refreshed.is_payment_mismatch,
                )
                if before != after:
                    updated_count += 1

        msg = f'{updated_count}개 항목을 원장 기준으로 재동기화했습니다.'
        if skipped_count:
            msg += f' (권한 없음/잠금/정산마감/분개누락 {skipped_count}건 건너뜀)'
        self.message_user(request, msg, level=messages.WARNING if skipped_count else messages.INFO)
