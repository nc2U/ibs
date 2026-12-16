from django.contrib import admin
from django.db import transaction
from django.db.models import Q
from django.utils.html import format_html, format_html_join
from import_export.admin import ImportExportMixin
from rangefilter.filters import DateRangeFilter

from apiV1.permissions._utils import (
    get_company_ids_with_permission,
    get_locked_hq_company_ids,
    get_project_ids_with_permission,
)
from company.models import Company, Department
from contract.models import Contract, Contractor
from ledger.admin_async import AsyncImportExportMixin
from ledger.models import (
    CompanyAccount, ProjectAccount, Affiliate,
    CompanyBankAccount, ProjectBankAccount,
    CompanyBankTransaction, ProjectBankTransaction,
    CompanyAccountingEntry, ProjectAccountingEntry,
    CompanyLedgerCalculation, ProjectLedgerCalculation,
)
from ledger.resources import (
    CompanyBankTransactionResource, ProjectBankTransactionResource,
    CompanyAccountingEntryResource, ProjectAccountingEntryResource
)
from ledger.services.company_transaction import prefetch_company_transactions
from ledger.services.project_transaction import prefetch_project_transactions
from project.models import Project


def _filter_hq_company_fk(user, queryset):
    queryset = queryset.exclude(pk__in=get_locked_hq_company_ids())
    if not user.is_superuser:
        queryset = queryset.filter(pk__in=get_company_ids_with_permission(user, 'hq.ledger.read'))
    return queryset


def _filter_project_fk(user, queryset):
    queryset = queryset.exclude(issue_project__status='9')
    if not (user.is_superuser or getattr(user, 'work_manager', False)):
        queryset = queryset.filter(pk__in=get_project_ids_with_permission(user, 'ledger.read'))
    return queryset


def preload_bank_transactions(entries, model_cls):
    """지정된 AccountingEntry 목록에 _related_transaction을 미리 매핑하여 N+1 방지"""
    tx_ids = [e.transaction_id for e in entries if getattr(e, 'transaction_id', None)]
    if not tx_ids:
        return
    tx_map = {
        tx.transaction_id: tx
        for tx in model_cls.objects.filter(transaction_id__in=tx_ids).select_related('sort')
    }
    for e in entries:
        e._related_transaction = tx_map.get(e.transaction_id)


# ============================================
# Account Admin - 계정 과목
# ============================================

class BaseAccountAdmin(ImportExportMixin, admin.ModelAdmin):
    """Account Admin 공통 기능 (CompanyAccount, ProjectAccount에서 상속)"""
    list_select_related = ('parent',)
    list_display = (
        'code', 'indented_name', 'category_display', 'direction_display',
        'depth', 'is_category_only', 'is_transfer_fee', 'is_active', 'order'
    )
    list_display_links = ('indented_name',)
    list_editable = ('order', 'is_category_only', 'is_transfer_fee', 'is_active')
    list_filter = ('category', 'direction', 'is_category_only', 'is_active')
    search_fields = ('code', 'name', 'description')
    ordering = ('code', 'order')
    readonly_fields = ('depth', 'full_path_display', 'children_display')

    fieldsets = (
        ('기본 정보', {
            'fields': ('code', 'name', 'description', 'parent', 'full_path_display')
        }),
        ('회계 속성', {
            'fields': ('category', 'direction', 'is_transfer_fee'),
            'description': '<strong>이체수수료 여부</strong>: 체크 시 이체수수료 계정'
        }),
        ('사용 제한', {
            'fields': ('is_active', 'is_category_only'),
            'description': '<strong>분류 전용</strong>: 체크 시 하위 계정만 거래에 사용 가능'
        }),
        ('정렬 및 계층', {
            'fields': ('order', 'depth', 'children_display')
        }),
    )

    @admin.display(description='계정명', ordering='name')
    def indented_name(self, obj):
        """계층 구조를 들여쓰기로 표시"""
        indent = '\u00A0\u00A0\u00A0\u00A0' * (obj.depth - 1)  # 유니코드 공백 문자 사용
        icon = '📁' if obj.is_category_only else '📄'

        # 분류 전용인 경우 굵게 표시
        if obj.is_category_only:
            return format_html('{}{} <strong>{}</strong>', indent, icon, obj.name)
        return format_html('{}{} {}', indent, icon, obj.name)

    @admin.display(description='계정구분')
    def category_display(self, obj):
        """계정구분을 색상과 함께 표시"""
        colors = {
            'asset': '#2196F3',  # 파랑 - 자산
            'liability': '#F44336',  # 빨강 - 부채
            'equity': '#4CAF50',  # 초록 - 자본
            'revenue': '#FF9800',  # 주황 - 수익
            'expense': '#9C27B0',  # 보라 - 비용
            'transfer': '#607D8B',  # 회색 - 대체
            'cancel': '#795548',  # 갈색 - 취소
        }
        color = colors.get(obj.category, '#000000')
        return format_html(
            '<span style="color: {}; font-weight: bold;">●</span> {}',
            color, obj.get_category_display()
        )

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('parent').prefetch_related(
            'children', 'children__children'
        )

    @admin.display(description='거래방향')
    def direction_display(self, obj):
        """거래 방향을 아이콘과 함께 표시 (computed direction 포함)"""
        computed = obj.get_computed_direction()

        if computed == 'deposit':
            color = 'green'
            icon = '⬇'
            text = '입금'
        elif computed == 'withdraw':
            color = 'red'
            icon = '⬆'
            text = '출금'
        elif computed == 'both':
            color = 'purple'
            icon = '⬍'
            text = '입금/출금'
        else:
            color = 'gray'
            icon = '—'
            text = '미지정'

        # 분류 전용 계정인 경우 computed 표시임을 알 수 있도록 처리
        if obj.is_category_only and computed and obj.direction != computed:
            return format_html(
                '<span style="color: {};">{} {} <small>(자동)</small></span>',
                color, icon, text
            )
        else:
            return format_html('<span style="color: {};">{} {}</span>', color, icon, text)

    @admin.display(description='전체 경로')
    def full_path_display(self, obj):
        """전체 계층 경로 표시"""
        if obj.pk:
            full_path = obj.get_full_path()
            if full_path:
                return format_html('<code>{}</code>', full_path)
            return '-'
        return '-'

    @admin.display(description='하위 계정')
    def children_display(self, obj):
        """하위 계정 목록 표시"""
        if not obj.pk:
            return "저장 후 하위 계정을 확인할 수 있습니다."

        # 동적으로 모델명 가져오기
        model_name = obj._meta.model_name

        children = list(obj.children.all())
        if not children:
            return format_html(
                '<em>하위 계정 없음</em><br>'
                '<a href="/admin/ledger/{}/add/?parent={}" target="_blank">+ 하위 계정 추가</a>',
                model_name, obj.pk
            )

        add_link = format_html(
            '<a href="/admin/ledger/{}/add/?parent={}" target="_blank">+ 하위 계정 추가</a>',
            model_name, obj.pk
        )

        child_args = [
            (
                '📁' if child.is_category_only else '📄',
                model_name,
                child.pk,
                child.name or '이름 없음',
            )
            for child in children
        ]
        if child_args:
            joined_links = format_html_join(
                '',
                '{} <a href="/admin/ledger/{}/{}/change/" target="_blank">{}</a><br>',
                child_args,
            )
            return format_html('{}<br>{}', joined_links, add_link)
        return add_link

    def get_changeform_initial_data(self, request):
        """URL 파라미터에서 초기값 설정"""
        initial = super().get_changeform_initial_data(request)

        # parent 파라미터가 있으면 상위 계정 설정
        if 'parent' in request.GET:
            try:
                # 동적으로 현재 모델 클래스 가져오기
                ModelClass = self.model
                parent = ModelClass.objects.get(pk=request.GET['parent'])
                initial['parent'] = parent
                # 상위 계정의 속성 상속
                initial['category'] = parent.category
                initial['direction'] = parent.direction
            except ModelClass.DoesNotExist:
                pass

        return initial


@admin.register(CompanyAccount)
class CompanyAccountAdmin(BaseAccountAdmin):
    """본사 계정 과목 Admin"""
    list_display = (
        'code', 'indented_name', 'category_display', 'direction_display', 'depth',
        'is_category_only', 'is_transfer_fee', 'is_active', 'requires_affiliate', 'order'
    )
    list_editable = ('order', 'is_category_only', 'is_transfer_fee', 'is_active', 'requires_affiliate')

    fieldsets = (
        ('기본 정보', {
            'fields': ('code', 'name', 'description', 'parent', 'full_path_display')
        }),
        ('회계 속성', {
            'fields': ('category', 'direction', 'is_transfer_fee'),
            'description': '<strong>이체수수료 여부</strong>: 체크 시 이체수수료 계정'
        }),
        ('사용 제한', {
            'fields': ('is_active', 'is_category_only', 'requires_affiliate'),
            'description': '<br>'.join([
                '<strong>분류 전용</strong>: 체크 시 하위 계정만 거래에 사용 가능',
                '<strong>관계회사/프로젝트 필수</strong>: 체크 시 회계분개 시 관계회사 또는 프로젝트 선택 필수 (대여금, 투자금 등)'
            ])
        }),
        ('정렬 및 계층', {
            'fields': ('order', 'depth', 'children_display')
        }),
    )


@admin.register(ProjectAccount)
class ProjectAccountAdmin(BaseAccountAdmin):
    """프로젝트 계정 과목 Admin"""
    list_display = (
        'id', 'code', 'indented_name', 'category_display', 'direction_display',
        'depth', 'is_category_only', 'is_transfer_fee', 'is_active', 'is_payment',
        'requires_contract', 'is_related_contractor', 'order')
    list_editable = ('order', 'is_category_only', 'is_transfer_fee', 'is_active',
                     'is_payment', 'requires_contract', 'is_related_contractor')
    list_filter = ('category', 'direction', 'is_category_only',
                   'is_active', 'is_payment', 'requires_contract')

    fieldsets = (
        ('기본 정보', {
            'fields': ('code', 'name', 'description', 'parent', 'full_path_display')
        }),
        ('회계 속성', {
            'fields': ('category', 'direction', 'is_transfer_fee'),
            'description': '<strong>이체수수료 여부</strong>: 체크 시 이체수수료 계정'
        }),
        ('프로젝트 특수 속성', {
            'fields': ('is_payment', 'requires_contract', 'is_related_contractor'),
            'description': 'is_payment: 분양대금 항목 여부 / requires_contract: 계약 관련 항목 여부 / is_related_contractor: 계약자 관련 항목 여부'
        }),
        ('사용 제한', {
            'fields': ('is_active', 'is_category_only'),
            'description': '분류 전용: 체크 시 하위 계정만 거래에 사용 가능'
        }),
        ('정렬 및 계층', {
            'fields': ('order', 'depth', 'children_display')
        }),
    )


# ============================================
# Bank Account Admin
# ============================================

@admin.register(CompanyBankAccount)
class CompanyBankAccountAdmin(ImportExportMixin, admin.ModelAdmin):
    list_select_related = ('company', 'depart', 'bankcode')
    list_display = ('id', 'order', 'company', 'depart', 'bankcode', 'alias_name',
                    'number', 'holder', 'open_date', 'note', 'is_hide', 'inactive')
    list_editable = ('order', 'number', 'is_hide', 'inactive')
    list_display_links = ('alias_name',)
    list_filter = ('company', 'depart', 'bankcode', 'holder', 'is_hide', 'inactive')
    search_fields = ('alias_name', 'number', 'holder', 'note')
    ordering = ('order', 'id')

    def get_queryset(self, request):
        qs = super().get_queryset(request).exclude(company_id__in=get_locked_hq_company_ids())
        if request.user.is_superuser:
            return qs
        return qs.filter(company_id__in=get_company_ids_with_permission(request.user, 'hq.ledger.read'))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'company':
            kwargs['queryset'] = _filter_hq_company_fk(request.user, Company.objects.all())
        elif db_field.name == 'depart':
            depts = Department.objects.exclude(company_id__in=get_locked_hq_company_ids())
            if not request.user.is_superuser:
                depts = depts.filter(company_id__in=get_company_ids_with_permission(request.user, 'hq.ledger.read'))
            kwargs['queryset'] = depts
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(ProjectBankAccount)
class ProjectBankAccountAdmin(ImportExportMixin, admin.ModelAdmin):
    list_select_related = ('project', 'bankcode')
    list_display = ('id', 'order', 'project', 'alias_name', 'bankcode', 'number',
                    'holder', 'open_date', 'note', 'is_hide', 'inactive', 'directpay', 'is_imprest')
    list_editable = ('order', 'number', 'is_hide', 'inactive', 'directpay', 'is_imprest')
    list_display_links = ('alias_name',)
    list_filter = ('project', 'bankcode', 'holder', 'is_hide', 'inactive', 'directpay', 'is_imprest')
    search_fields = ('alias_name', 'number', 'holder', 'note', 'project__name')
    ordering = ('order', 'id')

    def get_queryset(self, request):
        qs = super().get_queryset(request).exclude(project__issue_project__status='9')
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_project_ids_with_permission(request.user, 'ledger.read'))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'project':
            kwargs['queryset'] = _filter_project_fk(request.user, Project.objects.all())
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


# ============================================
# Bank Transaction Admin
# ============================================


def _render_related_accounting_entries(obj, model_cls, model_slug):
    """은행 거래에 연결된 회계분개 변경/추가 Admin HTML 링크 목록을 안전하게 생성합니다."""
    if not obj.pk:
        return "저장 후 회계분개를 확인할 수 있습니다."

    entries = list(model_cls.objects.filter(transaction_id=obj.transaction_id).select_related('account'))
    if not entries:
        return format_html(
            '<a href="/admin/ledger/{}/add/?transaction_id={}" target="_blank">'
            '+ 회계분개 추가</a>',
            model_slug,
            str(obj.transaction_id),
        )

    sort_name = obj.sort.name if getattr(obj, 'sort', None) else '미분류'
    entries_args = [
        (
            model_slug,
            entry.pk,
            sort_name,
            f"{entry.amount:,}",
            f"{entry.account.code} {entry.account.name}" if entry.account else "계정 없음",
        )
        for entry in entries
    ]
    joined_links = format_html_join(
        '',
        '<a href="/admin/ledger/{}/{}/change/" target="_blank">{} - {}원 ({})</a><br>',
        entries_args,
    )
    add_link = format_html(
        '<a href="/admin/ledger/{}/add/?transaction_id={}" target="_blank">'
        '+ 추가</a>',
        model_slug,
        str(obj.transaction_id),
    )
    return format_html('{}{}', joined_links, add_link)


@admin.register(CompanyBankTransaction)
class CompanyBankTransactionAdmin(AsyncImportExportMixin, admin.ModelAdmin):
    resource_class = CompanyBankTransactionResource
    list_select_related = ('company', 'bank_account', 'sort', 'creator')
    list_display = ('id', 'transaction_id_short', 'company', 'bank_account', 'deal_date',
                    'sort', 'formatted_amount', 'content', 'is_balanced', 'creator', 'created_at')
    list_display_links = ('transaction_id_short',)
    list_filter = ('company', 'bank_account', 'sort', ('deal_date', DateRangeFilter))
    search_fields = ('transaction_id', 'content', 'note')
    date_hierarchy = 'deal_date'
    ordering = ('-deal_date', '-created_at')
    raw_id_fields = ('bank_account', 'creator', 'updator')
    readonly_fields = ('transaction_id', 'created_at', 'updated_at', 'related_accounting_entries', 'validation_detail')

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ('created_at', 'updated_at', 'related_accounting_entries', 'validation_detail')
        return self.readonly_fields

    def get_resource_kwargs(self, request, *args, **kwargs):
        return {'user': request.user}

    def delete_queryset(self, request, queryset):
        with transaction.atomic(using='default'):
            tx_ids = list(queryset.values_list('transaction_id', flat=True))
            if tx_ids:
                CompanyAccountingEntry.objects.using('default').filter(transaction_id__in=tx_ids).delete()
            queryset.delete()

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'company':
            kwargs['queryset'] = _filter_hq_company_fk(request.user, Company.objects.all())
        elif db_field.name == 'bank_account':
            bas = CompanyBankAccount.objects.exclude(company_id__in=get_locked_hq_company_ids())
            if not request.user.is_superuser:
                bas = bas.filter(company_id__in=get_company_ids_with_permission(request.user, 'hq.ledger.read'))
            kwargs['queryset'] = bas
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def related_accounting_entries(self, obj):
        """연관된 회계분개 항목들을 표시"""
        return _render_related_accounting_entries(obj, CompanyAccountingEntry, 'companyaccountingentry')

    related_accounting_entries.short_description = '연관 회계분개'

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context=extra_context)
        try:
            cl = response.context_data.get('cl')
            if cl and hasattr(cl, 'result_list'):
                prefetch_company_transactions(cl.result_list)
        except (AttributeError, KeyError):
            pass
        return response

    def get_queryset(self, request):
        qs = super().get_queryset(request).exclude(company_id__in=get_locked_hq_company_ids())
        if request.user.is_superuser:
            return qs
        return qs.filter(company_id__in=get_company_ids_with_permission(request.user, 'hq.ledger.read'))

    @admin.display(description='거래 ID')
    def transaction_id_short(self, obj):
        return str(obj.transaction_id)[:8] + '...'

    @admin.display(description='금액')
    def formatted_amount(self, obj):
        color = 'green' if obj.sort_id == 1 else 'red'  # 1=입금, 2=출금
        sign = '+' if obj.sort_id == 1 else '-'
        formatted_amount = f"{obj.amount:,}"
        return format_html('<span style="color: {};">{} {}원</span>', color, sign, formatted_amount)

    def validation_detail(self, obj):
        """회계 분개 검증 상세 정보 (상세 페이지용)"""
        if not obj.pk:
            return "저장 후 검증 가능합니다."

        result = obj.validate_accounting_entries()

        # 상태 아이콘 및 색상
        if result['is_valid']:
            status_icon = '✅'
            status_color = 'green'
            status_text = '일치'
        else:
            status_icon = '❌'
            status_color = 'red'
            status_text = '불일치'

        return format_html(
            '<div style="padding: 10px; border: 1px solid #ddd; border-radius: 5px;">'
            '<h3 style="color: {};">{} 금액 검증: {}</h3>'
            '<table style="width: 100%; border-collapse: collapse;">'
            '<tr><td style="padding: 5px; border-bottom: 1px solid #eee;"><strong>은행 거래 금액:</strong></td>'
            '<td style="padding: 5px; border-bottom: 1px solid #eee; text-align: right;">{:,}원</td></tr>'
            '<tr><td style="padding: 5px; border-bottom: 1px solid #eee;"><strong>회계 분개 총합:</strong></td>'
            '<td style="padding: 5px; border-bottom: 1px solid #eee; text-align: right;">{:,}원</td></tr>'
            '<tr><td style="padding: 5px; border-bottom: 1px solid #eee;"><strong>차액:</strong></td>'
            '<td style="padding: 5px; border-bottom: 1px solid #eee; text-align: right; color: {};">{:,}원</td></tr>'
            '<tr><td style="padding: 5px;"><strong>회계 분개 개수:</strong></td>'
            '<td style="padding: 5px; text-align: right;">{}개</td></tr>'
            '</table>'
            '</div>',
            status_color, status_icon, status_text,
            result['bank_amount'],
            result['accounting_total'],
            status_color if not result['is_valid'] else 'black',
            result['difference'],
            result['entry_count']
        )

    validation_detail.short_description = '금액 검증 상세'


@admin.register(ProjectBankTransaction)
class ProjectBankTransactionAdmin(AsyncImportExportMixin, admin.ModelAdmin):
    resource_class = ProjectBankTransactionResource
    list_select_related = ('project', 'bank_account', 'sort', 'creator')
    list_display = ('id', 'transaction_id_short', 'project', 'bank_account', 'deal_date', 'sort',
                    'formatted_amount', 'content', 'is_balanced', 'creator', 'created_at')
    list_display_links = ('transaction_id_short',)
    list_filter = ('project', 'bank_account', 'sort', ('deal_date', DateRangeFilter))
    search_fields = ('transaction_id', 'content', 'note', 'project__name')
    date_hierarchy = 'deal_date'
    ordering = ('-deal_date', '-created_at')
    raw_id_fields = ('bank_account', 'creator', 'updator')
    readonly_fields = ('transaction_id', 'created_at', 'updated_at',
                       'related_accounting_entries', 'validation_detail')

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ('created_at', 'updated_at', 'related_accounting_entries', 'validation_detail')
        return self.readonly_fields

    def get_resource_kwargs(self, request, *args, **kwargs):
        return {'user': request.user}

    def delete_queryset(self, request, queryset):
        with transaction.atomic(using='default'):
            tx_ids = list(queryset.values_list('transaction_id', flat=True))
            if tx_ids:
                ProjectAccountingEntry.objects.using('default').filter(transaction_id__in=tx_ids).delete()
            queryset.delete()

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'project':
            kwargs['queryset'] = _filter_project_fk(request.user, Project.objects.all())
        elif db_field.name == 'bank_account':
            bas = ProjectBankAccount.objects.exclude(project__issue_project__status='9')
            if not (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
                bas = bas.filter(project_id__in=get_project_ids_with_permission(request.user, 'ledger.read'))
            kwargs['queryset'] = bas
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def related_accounting_entries(self, obj):
        """연관된 회계분개 항목들을 표시"""
        return _render_related_accounting_entries(obj, ProjectAccountingEntry, 'projectaccountingentry')

    related_accounting_entries.short_description = '연관 회계분개'

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context=extra_context)
        try:
            cl = response.context_data.get('cl')
            if cl and hasattr(cl, 'result_list'):
                prefetch_project_transactions(cl.result_list)
        except (AttributeError, KeyError):
            pass
        return response

    def get_queryset(self, request):
        qs = super().get_queryset(request).exclude(project__issue_project__status='9')
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_project_ids_with_permission(request.user, 'ledger.read'))

    @admin.display(description='거래 ID')
    def transaction_id_short(self, obj):
        return str(obj.transaction_id)[:8] + '...'

    @admin.display(description='금액')
    def formatted_amount(self, obj):
        color = 'green' if obj.sort_id == 1 else 'red'  # 1=입금, 2=출금
        sign = '+' if obj.sort_id == 1 else '-'
        formatted_amount = f"{obj.amount:,}"
        return format_html('<span style="color: {};">{} {}원</span>', color, sign, formatted_amount)

    def validation_detail(self, obj):
        """회계 분개 검증 상세 정보 (상세 페이지용)"""
        if not obj.pk:
            return "저장 후 검증 가능합니다."

        result = obj.validate_accounting_entries()

        # 상태 아이콘 및 색상
        if result['is_valid']:
            status_icon = '✅'
            status_color = 'green'
            status_text = '일치'
        else:
            status_icon = '❌'
            status_color = 'red'
            status_text = '불일치'

        return format_html(
            '<div style="padding: 10px; border: 1px solid #ddd; border-radius: 5px;">'
            '<h3 style="color: {};">{} 금액 검증: {}</h3>'
            '<table style="width: 100%; border-collapse: collapse;">'
            '<tr><td style="padding: 5px; border-bottom: 1px solid #eee;"><strong>은행 거래 금액:</strong></td>'
            '<td style="padding: 5px; border-bottom: 1px solid #eee; text-align: right;">{:,}원</td></tr>'
            '<tr><td style="padding: 5px; border-bottom: 1px solid #eee;"><strong>회계 분개 총합:</strong></td>'
            '<td style="padding: 5px; border-bottom: 1px solid #eee; text-align: right;">{:,}원</td></tr>'
            '<tr><td style="padding: 5px; border-bottom: 1px solid #eee;"><strong>차액:</strong></td>'
            '<td style="padding: 5px; border-bottom: 1px solid #eee; text-align: right; color: {};">{:,}원</td></tr>'
            '<tr><td style="padding: 5px;"><strong>회계 분개 개수:</strong></td>'
            '<td style="padding: 5px; text-align: right;">{}개</td></tr>'
            '</table>'
            '</div>',
            status_color, status_icon, status_text,
            result['bank_amount'],
            result['accounting_total'],
            status_color if not result['is_valid'] else 'black',
            result['difference'],
            result['entry_count']
        )

    validation_detail.short_description = '금액 검증 상세'


# ============================================
# Accounting Entry Admin
# ============================================

@admin.register(CompanyAccountingEntry)
class CompanyAccountingEntryAdmin(AsyncImportExportMixin, admin.ModelAdmin):
    resource_class = CompanyAccountingEntryResource
    list_select_related = ('company', 'account', 'affiliate', 'affiliate__company', 'affiliate__project')
    list_display = ('id', 'transaction_id_short', 'company', 'account_display',
                    'affiliate_display', 'formatted_amount', 'trader', 'evidence_type', 'created_at')
    list_display_links = ('transaction_id_short',)
    list_editable = ('evidence_type',)
    list_filter = ('company', 'account__category', 'evidence_type', 'affiliate')
    search_fields = ('transaction_id', 'trader', 'account__name', 'account__code')
    ordering = ('-created_at',)
    readonly_fields = ('transaction_id', 'created_at', 'updated_at')
    autocomplete_fields = ['account', 'affiliate']

    fieldsets = (
        ('거래 정보', {
            'fields': ('transaction_id', 'company', 'amount', 'trader')
        }),
        ('계정 정보', {
            'fields': ('account', 'affiliate')
        }),
        ('증빙 정보', {
            'fields': ('evidence_type',)
        }),
        ('감사 정보', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ('created_at', 'updated_at')
        return self.readonly_fields

    def get_resource_kwargs(self, request, *args, **kwargs):
        return {'user': request.user}

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'company':
            kwargs['queryset'] = _filter_hq_company_fk(request.user, Company.objects.all())
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_changeform_initial_data(self, request):
        """URL 파라미터에서 초기값 설정"""
        initial = super().get_changeform_initial_data(request)

        # transaction_id 파라미터가 있으면 초기값으로 설정
        if 'transaction_id' in request.GET:
            initial['transaction_id'] = request.GET['transaction_id']

            # CompanyBankTransaction에서 company 정보 가져오기 (RLS 스코프 준수)
            try:
                tx_qs = CompanyBankTransaction.objects.exclude(company_id__in=get_locked_hq_company_ids())
                if not request.user.is_superuser:
                    tx_qs = tx_qs.filter(company_id__in=get_company_ids_with_permission(request.user, 'hq.ledger.read'))
                bank_transaction = tx_qs.get(transaction_id=request.GET['transaction_id'])
                initial['company'] = bank_transaction.company
            except (CompanyBankTransaction.DoesNotExist, ValueError):
                pass

        return initial

    @admin.display(description='거래 ID')
    def transaction_id_short(self, obj):
        return str(obj.transaction_id)[:8] + '...'

    @admin.display(description='금액')
    def formatted_amount(self, obj):
        sort_id = obj.sort.id if obj.sort else None
        color = 'green' if sort_id == 1 else 'red'  # 1=입금, 2=출금
        sign = '+' if sort_id == 1 else '-'
        formatted_amount = f"{obj.amount:,}"
        return format_html('<span style="color: {};">{} {}원</span>', color, sign, formatted_amount)

    @admin.display(description='계정 과목')
    def account_display(self, obj):
        if obj.account:
            return f"{obj.account.code} {obj.account.name}"
        return '-'

    @admin.display(description='관계회사/프로젝트')
    def affiliate_display(self, obj):
        if obj.affiliate:
            return str(obj.affiliate)
        return '-'

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context=extra_context)
        try:
            cl = response.context_data.get('cl')
            if cl and hasattr(cl, 'result_list'):
                preload_bank_transactions(cl.result_list, CompanyBankTransaction)
        except (AttributeError, KeyError):
            pass
        return response

    def get_queryset(self, request):
        qs = super().get_queryset(request).exclude(company_id__in=get_locked_hq_company_ids())
        if request.user.is_superuser:
            return qs
        return qs.filter(company_id__in=get_company_ids_with_permission(request.user, 'hq.ledger.read'))


@admin.register(ProjectAccountingEntry)
class ProjectAccountingEntryAdmin(AsyncImportExportMixin, admin.ModelAdmin):
    resource_class = ProjectAccountingEntryResource
    list_select_related = ('project', 'account', 'contract', 'contractor')
    list_display = ('id', 'transaction_id_short', 'project', 'account_display', 'contract_display',
                    'contractor_display', 'formatted_amount', 'trader', 'evidence_type', 'created_at')
    list_display_links = ('transaction_id_short',)
    list_editable = ('evidence_type',)
    list_filter = ('project', 'account__category', 'account__is_payment', 'evidence_type')
    search_fields = ('transaction_id', 'trader', 'project__name', 'account__name', 'account__code')
    ordering = ('-created_at',)
    readonly_fields = ('transaction_id', 'created_at', 'updated_at')
    autocomplete_fields = ['account', 'contract', 'contractor']

    fieldsets = (
        ('거래 정보', {
            'fields': ('transaction_id', 'project', 'amount', 'trader')
        }),
        ('계정 정보', {
            'fields': ('account', 'contract', 'contractor')
        }),
        ('증빙 정보', {
            'fields': ('evidence_type',)
        }),
        ('감사 정보', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ('created_at', 'updated_at')
        return self.readonly_fields

    def get_resource_kwargs(self, request, *args, **kwargs):
        return {'user': request.user}

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'project':
            kwargs['queryset'] = _filter_project_fk(request.user, Project.objects.all())
        elif db_field.name == 'contract':
            contracts = Contract.objects.exclude(project__issue_project__status='9')
            if not (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
                contracts = contracts.filter(project_id__in=get_project_ids_with_permission(request.user, 'ledger.read'))
            kwargs['queryset'] = contracts
        elif db_field.name == 'contractor':
            contractors = Contractor.objects.exclude(contract__project__issue_project__status='9')
            if not (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
                contractors = contractors.filter(
                    contract__project_id__in=get_project_ids_with_permission(request.user, 'ledger.read')
                )
            kwargs['queryset'] = contractors
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description='거래 ID')
    def transaction_id_short(self, obj):
        return str(obj.transaction_id)[:8] + '...'

    @admin.display(description='금액')
    def formatted_amount(self, obj):
        sort_id = obj.sort.id if obj.sort else None
        color = 'green' if sort_id == 1 else 'red'  # 1=입금, 2=출금
        sign = '+' if sort_id == 1 else '-'
        formatted_amount = f"{obj.amount:,}"
        return format_html('<span style="color: {};">{} {}원</span>', color, sign, formatted_amount)

    @admin.display(description='계정 과목')
    def account_display(self, obj):
        if obj.account:
            return f"{obj.account.code} {obj.account.name}"
        return '-'

    @admin.display(description='공급계약')
    def contract_display(self, obj):
        if obj.contract:
            return str(obj.contract)
        return '-'

    @admin.display(description='계약자')
    def contractor_display(self, obj):
        if obj.contractor:
            return str(obj.contractor)
        return '-'

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context=extra_context)
        try:
            cl = response.context_data.get('cl')
            if cl and hasattr(cl, 'result_list'):
                preload_bank_transactions(cl.result_list, ProjectBankTransaction)
        except (AttributeError, KeyError):
            pass
        return response

    def get_queryset(self, request):
        qs = super().get_queryset(request).exclude(project__issue_project__status='9')
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_project_ids_with_permission(request.user, 'ledger.read'))


# ============================================
# Affiliate Admin - 관계회사/프로젝트
# ============================================

@admin.register(Affiliate)
class AffiliateAdmin(ImportExportMixin, admin.ModelAdmin):
    list_select_related = ('company', 'project')
    list_display = ('id', 'sort_display', 'company', 'project', 'description_short', 'created_at')
    list_display_links = ('id',)
    list_filter = ('sort', 'company', 'project')
    search_fields = ('company__name', 'project__name', 'description')
    readonly_fields = ('created_at', 'updated_at')

    fieldsets = (
        ('기본 정보', {
            'fields': ('sort',)
        }),
        ('대상 선택', {
            'fields': ('company', 'project'),
            'description': '관계 회사 또는 관련 프로젝트 중 하나를 선택해주세요.'
        }),
        ('상세 정보', {
            'fields': ('description',)
        }),
        ('감사 정보', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )

    def get_queryset(self, request):
        qs = super().get_queryset(request).exclude(
            Q(sort='company', company_id__in=get_locked_hq_company_ids())
        ).exclude(
            Q(sort='project', project__issue_project__status='9')
        )
        if request.user.is_superuser:
            return qs
        c_ids = get_company_ids_with_permission(request.user, 'hq.ledger.read')
        p_ids = get_project_ids_with_permission(request.user, 'ledger.read')
        return qs.filter(Q(sort='company', company_id__in=c_ids) | Q(sort='project', project_id__in=p_ids))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'company':
            kwargs['queryset'] = _filter_hq_company_fk(request.user, Company.objects.all())
        elif db_field.name == 'project':
            kwargs['queryset'] = _filter_project_fk(request.user, Project.objects.all())
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description='구분')
    def sort_display(self, obj):
        colors = {
            'company': '#2196F3',  # 파랑
            'project': '#4CAF50',  # 초록
        }
        color = colors.get(obj.sort, '#000000')
        return format_html(
            '<span style="color: {}; font-weight: bold;">●</span> {}',
            color, obj.get_sort_display()
        )

    @admin.display(description='설명')
    def description_short(self, obj):
        if obj.description:
            return obj.description[:50] + '...' if len(obj.description) > 50 else obj.description
        return '-'


@admin.register(CompanyLedgerCalculation)
class CompanyLedgerCalculationAdmin(admin.ModelAdmin):
    """본사 원장 정산 Admin"""
    list_select_related = ('company', 'creator')
    list_display = ('company', 'calculated', 'creator', 'created_at', 'updated_at')
    list_filter = ('company', 'calculated')
    readonly_fields = ('created_at', 'updated_at')

    fieldsets = (
        ('정산 정보', {
            'fields': ('company', 'calculated')
        }),
        ('시스템 정보', {
            'fields': ('creator', 'created_at', 'updated_at')
        }),
    )

    def get_queryset(self, request):
        qs = super().get_queryset(request).exclude(company_id__in=get_locked_hq_company_ids())
        if request.user.is_superuser:
            return qs
        return qs.filter(company_id__in=get_company_ids_with_permission(request.user, 'hq.ledger.read'))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'company':
            kwargs['queryset'] = _filter_hq_company_fk(request.user, Company.objects.all())
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(ProjectLedgerCalculation)
class ProjectLedgerCalculationAdmin(admin.ModelAdmin):
    """프로젝트 원장 정산 Admin"""
    list_select_related = ('project', 'creator')
    list_display = ('project', 'calculated', 'creator', 'created_at', 'updated_at')
    list_filter = ('project', 'calculated')
    readonly_fields = ('created_at', 'updated_at')

    fieldsets = (
        ('정산 정보', {
            'fields': ('project', 'calculated')
        }),
        ('시스템 정보', {
            'fields': ('creator', 'created_at', 'updated_at')
        }),
    )

    def get_queryset(self, request):
        qs = super().get_queryset(request).exclude(project__issue_project__status='9')
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return qs
        return qs.filter(project_id__in=get_project_ids_with_permission(request.user, 'ledger.read'))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'project':
            kwargs['queryset'] = _filter_project_fk(request.user, Project.objects.all())
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

