from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.utils.html import format_html, format_html_join
from django.utils.translation import gettext_lazy as _
from import_export.admin import ImportExportMixin

from apiV1.permissions._utils import (
    get_project_ids_with_permission,
    is_project_closed,
    is_project_locked,
)
from .models import (OrderGroup, DocumentType, RequiredDocument, Contract, ContractDocument,
                     ContractDocumentFile, ContractPrice, ContractFile, Contractor, ContractorAddress,
                     ContractorContact, ContractorConsultationLogs, Succession, ContractorRelease,
                     ContractorSensitiveInfo, ContractorSensitiveAccessLog)


class ProjectScopedContractAdminMixin:
    """프로젝트별 권한 및 잠금/종료 상태 검증을 강제하는 계약 Admin 공통 믹스인"""

    @staticmethod
    def _is_global_admin(user):
        return bool(user and (user.is_superuser or getattr(user, 'work_manager', False)))

    @staticmethod
    def _get_obj_project(obj):
        if obj is None:
            return None
        if getattr(obj, 'project_id', None) is not None:
            return obj.project
        if getattr(obj, 'contract_id', None) is not None and obj.contract:
            return obj.contract.project
        if getattr(obj, 'prev_contract_id', None) is not None and obj.prev_contract:
            return obj.prev_contract.project
        if getattr(obj, 'house_unit_id', None) is not None and obj.house_unit:
            unit_type = getattr(obj.house_unit, 'unit_type', None)
            if unit_type is not None:
                return unit_type.project
        if getattr(obj, 'contractor_id', None) is not None and obj.contractor:
            c = obj.contractor
            if getattr(c, 'contract_id', None) is not None and c.contract:
                return c.contract.project
            if getattr(c, 'prev_contract_id', None) is not None and c.prev_contract:
                return c.prev_contract.project
        return None

    def _is_obj_locked_or_closed(self, obj):
        proj = self._get_obj_project(obj)
        issue_project = getattr(proj, 'issue_project', None) if proj else None
        return bool(is_project_locked(issue_project) or is_project_closed(issue_project))

    def has_import_permission(self, request):
        return self._is_global_admin(request.user) and super().has_import_permission(request)

    def has_export_permission(self, request):
        return self._is_global_admin(request.user) and super().has_export_permission(request)

    def has_add_permission(self, request):
        if not super().has_add_permission(request):
            return False
        if self._is_global_admin(request.user):
            return True
        return bool(get_project_ids_with_permission(request.user, 'contract.create'))

    def has_change_permission(self, request, obj=None):
        if not super().has_change_permission(request, obj=obj):
            return False
        if obj is not None:
            if self._is_obj_locked_or_closed(obj):
                return False
            if self._is_global_admin(request.user):
                return True
            proj = self._get_obj_project(obj)
            return bool(proj and proj.pk in get_project_ids_with_permission(request.user, 'contract.update'))
        if self._is_global_admin(request.user):
            return True
        return bool(get_project_ids_with_permission(request.user, 'contract.update'))

    def has_delete_permission(self, request, obj=None):
        if not super().has_delete_permission(request, obj=obj):
            return False
        if obj is not None:
            if self._is_obj_locked_or_closed(obj):
                return False
            if self._is_global_admin(request.user):
                return True
            proj = self._get_obj_project(obj)
            return bool(proj and proj.pk in get_project_ids_with_permission(request.user, 'contract.delete'))
        if self._is_global_admin(request.user):
            return True
        return bool(get_project_ids_with_permission(request.user, 'contract.delete'))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if not self._is_global_admin(request.user):
            accessible_projects = get_project_ids_with_permission(request.user, 'contract.read')
            qs = kwargs.get('queryset') or db_field.related_model.objects.all()
            if db_field.name == 'project':
                kwargs['queryset'] = qs.filter(pk__in=accessible_projects)
            elif db_field.name in ('order_group', 'unit_type', 'contract', 'prev_contract', 'required_document'):
                kwargs['queryset'] = qs.filter(project_id__in=accessible_projects)
            elif db_field.name in ('contractor', 'seller', 'buyer'):
                kwargs['queryset'] = qs.filter(
                    Q(contract__project_id__in=accessible_projects) |
                    Q(prev_contract__project_id__in=accessible_projects)
                )
            elif db_field.name == 'house_unit':
                kwargs['queryset'] = qs.filter(unit_type__project_id__in=accessible_projects)
            elif db_field.name == 'key_unit':
                kwargs['queryset'] = qs.filter(project_id__in=accessible_projects)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if self._is_obj_locked_or_closed(obj):
            raise PermissionDenied('잠금 보관되거나 닫힌 프로젝트의 계약 데이터는 수정할 수 없습니다.')
        if not self._is_global_admin(request.user):
            perm = 'contract.update' if change else 'contract.create'
            proj = self._get_obj_project(obj)
            if not proj or proj.pk not in get_project_ids_with_permission(request.user, perm):
                raise PermissionDenied('해당 프로젝트의 계약 데이터를 저장할 권한이 없습니다.')
        super().save_model(request, obj, form, change)


@admin.register(OrderGroup)
class OrderGroupAdmin(ProjectScopedContractAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'name', 'order_number', 'sort', 'is_default_for_uncontracted')
    list_display_links = ('project', 'name',)
    list_select_related = ('project',)
    list_filter = ('project', 'sort')
    list_editable = ('order_number', 'is_default_for_uncontracted',)
    search_fields = ('name',)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if self._is_global_admin(request.user):
            return qs
        accessible_projects = get_project_ids_with_permission(request.user, 'contract.read')
        return qs.filter(project_id__in=accessible_projects)


@admin.register(DocumentType)
class DocumentTypeAdmin(ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'sort', 'name', 'default_quantity', 'require_type',
                    'is_default_item', 'is_active', 'description')
    list_display_links = ('name',)
    list_filter = ('is_default_item', 'is_active')
    search_fields = ('name',)

    def has_import_permission(self, request):
        return bool(request.user and (request.user.is_superuser or getattr(request.user, 'work_manager', False))) and super().has_import_permission(request)

    def has_export_permission(self, request):
        return bool(request.user and (request.user.is_superuser or getattr(request.user, 'work_manager', False))) and super().has_export_permission(request)


@admin.register(RequiredDocument)
class RequiredDocumentAdmin(ProjectScopedContractAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'sort', 'document_type', 'quantity',
                    'require_type', 'description', 'display_order')
    list_display_links = ('project', 'document_type')
    list_select_related = ('project', 'document_type')
    list_filter = ('project', 'document_type', 'require_type')
    list_editable = ('sort', 'quantity', 'require_type', 'description', 'display_order')
    search_fields = ('document_type__name',)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if self._is_global_admin(request.user):
            return qs
        accessible_projects = get_project_ids_with_permission(request.user, 'contract.read')
        return qs.filter(project_id__in=accessible_projects)


class ContractPriceInline(admin.StackedInline):
    model = ContractPrice
    extra = 0


class ContractorInline(admin.StackedInline):
    model = Contractor
    fk_name = 'contract'
    extra = 0


@admin.register(Contract)
class ContractAdmin(ProjectScopedContractAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'serial_number', 'key_unit', 'order_group', 'unit_type',
                    'is_active', 'contractor', 'contractprice', 'is_sup_cont',
                    'sup_cont_date', 'created', 'creator')
    list_display_links = ('project', 'serial_number',)
    list_select_related = ('project', 'key_unit__houseunit', 'order_group', 'unit_type',
                           'contractor', 'contractprice', 'creator')
    list_filter = ('project', 'order_group', 'unit_type', 'is_active', 'contractor__status')
    search_fields = ('serial_number', 'contractor__name')
    inlines = [ContractPriceInline, ContractorInline]

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related(
            'project', 'key_unit__houseunit', 'order_group', 'unit_type',
            'contractor', 'contractprice', 'creator'
        )
        if self._is_global_admin(request.user):
            return qs
        accessible_projects = get_project_ids_with_permission(request.user, 'contract.read')
        return qs.filter(project_id__in=accessible_projects)


class ContractStatusFilter(admin.SimpleListFilter):
    """계약 상태에 따른 필터 (계약 있음/미계약)"""
    title = _('계약 상태')
    parameter_name = 'contract_status'

    def lookups(self, request, model_admin):
        return (
            ('contracted', _('계약 - 체결')),
            ('uncontracted', _('미계약')),
        )

    def queryset(self, request, queryset):
        if self.value() == 'contracted':
            return queryset.filter(contract__isnull=False)
        if self.value() == 'uncontracted':
            return queryset.filter(contract__isnull=True)
        return queryset


@admin.register(ContractPrice)
class ContractPriceAdmin(ProjectScopedContractAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'order_group', 'contract_status', 'contract', 'house_unit', 'unit_type_display', 'price',
                    'is_cache_valid')
    list_display_links = ('contract', 'house_unit')
    list_select_related = (
        'order_group', 'contract__project', 'contract__unit_type',
        'house_unit__unit_type__project',
    )
    list_editable = ('order_group', 'price')
    list_filter = (
        'contract__project',
        'order_group',  # order_group 직접 필터
        'house_unit__unit_type',  # 미계약 세대의 unit_type 필터
        ContractStatusFilter,  # 계약 상태 필터 추가
        'is_cache_valid',  # 캐시 유효성 필터
    )
    search_fields = (
        'contract__serial_number',
        'contract__contractor__name',
        'house_unit__name',
        'house_unit__unit_type__name'
    )
    readonly_fields = ('calculated',)

    def contract_status(self, obj):
        """계약 상태 표시"""
        if obj.contract:
            return "✅ 계약"
        else:
            return "⚪ 미계약"

    contract_status.short_description = "계약 상태"

    def unit_type_display(self, obj):
        """유닛 타입 표시 (계약 또는 house_unit에서)"""
        if obj.contract and obj.contract.unit_type:
            return obj.contract.unit_type.name
        elif obj.house_unit and obj.house_unit.unit_type:
            return obj.house_unit.unit_type.name
        return "-"

    unit_type_display.short_description = "유닛 타입"

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related(
            'order_group', 'contract__project', 'contract__unit_type',
            'house_unit__unit_type__project',
        )
        if self._is_global_admin(request.user):
            return qs
        accessible_projects = get_project_ids_with_permission(request.user, 'contract.read')
        return qs.filter(
            Q(contract__project_id__in=accessible_projects) |
            Q(house_unit__unit_type__project_id__in=accessible_projects)
        )


class CAdressInline(admin.StackedInline):
    model = ContractorAddress
    extra = 0


class CContactInline(admin.TabularInline):
    model = ContractorContact
    extra = 0


class ContractFileAdmin(admin.TabularInline):
    model = ContractFile
    extra = 0


class ContractDocumentInline(admin.TabularInline):
    """계약 서류 Inline (1줄로 간단히 관리)"""
    model = ContractDocument
    extra = 0
    fields = ['required_document', 'submitted_qty', 'created', 'is_complete_display', 'files_info']
    readonly_fields = ['submitted_qty', 'created', 'is_complete_display', 'files_info']

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            'required_document__document_type'
        ).prefetch_related('files')

    def submitted_qty(self, obj):
        """제출 수량"""
        if not obj.pk:
            return '-'
        return format_html(
            '<input type="number" name="submitted_quantity_{}" value="{}" min="0" style="width: 50px;">',
            obj.pk, obj.submitted_quantity
        )

    submitted_qty.short_description = '제출 수량'

    def is_complete_display(self, obj):
        """제출 완료 여부"""
        if not obj.pk:
            return '-'
        if obj.is_complete:
            return format_html('<span style="color: green; font-weight: bold;">✓ 완료</span>')
        else:
            return format_html('<span style="color: gray;">미완료</span>')

    is_complete_display.short_description = '완료'

    def files_info(self, obj):
        """파일 정보 (업로드/삭제) — format_html_join으로 파일명/URL 안전 이스케이프"""
        if not obj.pk:
            return '-'

        files = list(obj.files.all())
        if files:
            existing_html = format_html_join(
                '',
                '<div style="margin: 2px 0;">'
                '<input type="checkbox" name="delete_file_{}" value="1" style="margin-right: 3px;"> '
                '<a href="{}" target="_blank" rel="noopener noreferrer" title="{}KB">📎 {}</a>'
                '</div>',
                (
                    (
                        f.pk,
                        f.file.url if f.file else '#',
                        f.file_size // 1024 if f.file_size else 0,
                        f.file_name[:20] + '...' if len(f.file_name or '') > 20 else (f.file_name or ''),
                    )
                    for f in files
                ),
            )
        else:
            existing_html = format_html('<span style="color: gray;">파일 없음</span>')

        return format_html(
            '<div style="min-width: 200px;">{}'
            '<div style="margin-top: 5px;">'
            '<input type="file" name="upload_file_{}" multiple style="font-size: 11px;">'
            '</div></div>',
            existing_html,
            obj.pk,
        )

    files_info.short_description = '파일 (☐삭제/업로드)'


@admin.register(Contractor)
class ContactorAdmin(ProjectScopedContractAdminMixin, ImportExportMixin, admin.ModelAdmin):
    MAX_UPLOAD_SIZE = 50 * 1024 * 1024
    list_display = ('id', 'name', 'contract', 'birth_date', 'gender', 'qualification',
                    'status', 'change_type', 'is_active', 'reservation_date', 'contract_date', 'created')
    search_fields = ('name',)
    list_display_links = ('name',)
    list_select_related = ('contract__project', 'prev_contract__project')
    list_filter = ('contract__project', 'contract__order_group', 'contract__unit_type',
                   'contract_date', 'gender', 'qualification', 'status', 'change_type')
    list_editable = ('gender', 'qualification', 'status', 'change_type', 'is_active')
    inlines = (CContactInline, CAdressInline, ContractFileAdmin, ContractDocumentInline)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if self._is_global_admin(request.user):
            return qs
        accessible_projects = get_project_ids_with_permission(request.user, 'contract.read')
        return qs.filter(
            Q(contract__project_id__in=accessible_projects) |
            Q(prev_contract__project_id__in=accessible_projects)
        )

    def save_model(self, request, obj, form, change):
        """계약자 저장"""
        super().save_model(request, obj, form, change)

        is_global = self._is_global_admin(request.user)
        can_change_doc = is_global or request.user.has_perm('contract.change_contractdocument')
        can_delete_file = is_global or request.user.has_perm('contract.delete_contractdocumentfile')
        can_add_file = is_global or request.user.has_perm('contract.add_contractdocumentfile')

        # ContractDocument 수량 업데이트
        if can_change_doc:
            for key, value in request.POST.items():
                if key.startswith('submitted_quantity_'):
                    doc_id = key.split('_')[-1]
                    try:
                        qty = int(value)
                        if qty < 0:
                            continue
                        doc = ContractDocument.objects.get(pk=doc_id, contractor=obj)
                        doc.submitted_quantity = qty
                        doc.updator = request.user
                        doc.save()
                    except (ContractDocument.DoesNotExist, ValueError):
                        pass

        # 파일 삭제 처리
        if can_delete_file:
            for key, value in request.POST.items():
                if key.startswith('delete_file_') and value == '1':
                    file_id = key.split('_')[-1]
                    try:
                        file_obj = ContractDocumentFile.objects.get(
                            pk=file_id,
                            contract_document__contractor=obj
                        )
                        file_obj.delete()
                    except (ContractDocumentFile.DoesNotExist, ValueError):
                        pass

        # 파일 업로드 처리
        if can_add_file:
            for key, file_list in request.FILES.lists():
                if key.startswith('upload_file_'):
                    doc_id = key.split('_')[-1]
                    try:
                        doc = ContractDocument.objects.get(pk=doc_id, contractor=obj)
                        for uploaded_file in file_list:
                            if getattr(uploaded_file, 'size', 0) > self.MAX_UPLOAD_SIZE:
                                self.message_user(
                                    request,
                                    f"파일 '{uploaded_file.name}'의 크기가 50MB를 초과하여 업로드할 수 없습니다.",
                                    level=messages.ERROR,
                                )
                                continue
                            ContractDocumentFile.objects.create(
                                contract_document=doc,
                                file=uploaded_file,
                                uploader=request.user
                            )
                    except (ContractDocument.DoesNotExist, ValueError):
                        pass


@admin.register(ContractorAddress)
class CAdressAdmin(ProjectScopedContractAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('__str__', 'id_zipcode', 'id_address1', 'id_address2', 'id_address3', 'is_current')
    list_select_related = ('contractor__contract__project', 'contractor__prev_contract__project')

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if self._is_global_admin(request.user):
            return qs
        accessible_projects = get_project_ids_with_permission(request.user, 'contract.read')
        return qs.filter(
            Q(contractor__contract__project_id__in=accessible_projects) |
            Q(contractor__prev_contract__project_id__in=accessible_projects)
        )


@admin.register(ContractorConsultationLogs)
class ContractorConsultationLogsAdmin(ProjectScopedContractAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'contractor', 'consultation_date', 'category', 'channel',
                    'status_badge', 'priority_badge', 'consultant', 'is_important', 'created')
    list_display_links = ('contractor',)
    list_select_related = (
        'contractor__contract__project', 'contractor__prev_contract__project', 'consultant',
    )
    list_filter = ('status', 'priority', 'category', 'channel', 'is_important', 'consultation_date')
    list_editable = ('is_important',)
    search_fields = ('contractor__name', 'title', 'content', 'consultant__username')
    date_hierarchy = 'consultation_date'
    readonly_fields = ('created', 'updated', 'creator', 'updator')

    fieldsets = (
        ('기본 정보', {
            'fields': ('contractor', 'consultation_date', 'category', 'channel')
        }),
        ('상담 내용', {
            'fields': ('title', 'content')
        }),
        ('처리 상태', {
            'fields': ('status', 'priority', 'consultant', 'is_important')
        }),
        ('후속 조치', {
            'fields': ('follow_up_required', 'follow_up_note', 'completion_date')
        }),
        ('시스템 정보', {
            'fields': ('created', 'updated', 'creator', 'updator'),
            'classes': ('collapse',)
        }),
    )

    def status_badge(self, obj):
        colors = {
            '1': 'gray',
            '2': 'blue',
            '3': 'green',
            '4': 'orange',
        }
        return format_html(
            '<span style="background-color: {}; color: white; padding: 3px 10px; border-radius: 3px;">{}</span>',
            colors.get(obj.status, 'gray'),
            obj.get_status_display()
        )

    status_badge.short_description = '처리상태'

    def priority_badge(self, obj):
        colors = {
            'low': '#6c757d',
            'normal': '#0d6efd',
            'high': '#fd7e14',
            'urgent': '#dc3545',
        }
        return format_html(
            '<span style="background-color: {}; color: white; padding: 3px 10px; border-radius: 3px;">{}</span>',
            colors.get(obj.priority, '#6c757d'),
            obj.get_priority_display()
        )

    priority_badge.short_description = '중요도'

    def save_model(self, request, obj, form, change):
        if not change:
            obj.creator = request.user
        obj.updator = request.user
        super().save_model(request, obj, form, change)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if self._is_global_admin(request.user):
            return qs
        accessible_projects = get_project_ids_with_permission(request.user, 'contract.read')
        return qs.filter(
            Q(contractor__contract__project_id__in=accessible_projects) |
            Q(contractor__prev_contract__project_id__in=accessible_projects)
        )


@admin.register(Succession)
class SuccessionAdmin(ProjectScopedContractAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('pk', 'contract', 'seller', 'buyer', 'apply_date', 'trading_date',
                    'status', 'approval_date', 'creator')
    search_fields = ('seller__name', 'buyer__name', 'contract__serial_number')
    list_display_links = ('contract', 'seller', 'buyer')
    list_select_related = (
        'contract__project', 'contract__order_group', 'contract__unit_type',
        'seller__contract', 'buyer__contract', 'creator',
    )
    list_editable = ('approval_date',)

    def get_readonly_fields(self, request, obj=None):
        readonly = list(super().get_readonly_fields(request, obj))
        if obj is not None and 'status' not in readonly:
            readonly.append('status')
        return readonly

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if self._is_global_admin(request.user):
            return qs
        accessible_projects = get_project_ids_with_permission(request.user, 'contract.read')
        return qs.filter(contract__project_id__in=accessible_projects)


@admin.register(ContractorRelease)
class ContractorReleaseAdmin(ProjectScopedContractAdminMixin, ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'contractor', 'status', 'release_type', 'refund_amount',
                    'refund_account_bank', 'refund_account_number',
                    'refund_account_depositor', 'request_date', 'completion_date')
    search_fields = ('contractor__name', 'refund_account_number', 'refund_account_depositor')
    list_select_related = ('project', 'contractor__contract')
    list_editable = ('release_type', 'request_date', 'completion_date')

    def get_readonly_fields(self, request, obj=None):
        readonly = list(super().get_readonly_fields(request, obj))
        if obj is not None and 'status' not in readonly:
            readonly.append('status')
        return readonly

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if self._is_global_admin(request.user):
            return qs
        accessible_projects = get_project_ids_with_permission(request.user, 'contract.read')
        return qs.filter(project_id__in=accessible_projects)


@admin.register(ContractorSensitiveInfo)
class ContractorSensitiveInfoAdmin(admin.ModelAdmin):
    list_display = ('id', 'contractor', 'rrn_masked', 'legal_basis', 'retention_until', 'updated')
    list_filter = ('legal_basis',)
    search_fields = ('contractor__name', 'rrn_masked')
    list_select_related = ('contractor', 'creator', 'updator')
    exclude = ('encrypted_rrn', 'rrn_hash')
    readonly_fields = ('contractor', 'rrn_masked', 'creator', 'updator', 'created', 'updated')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return qs
        return qs.none()


@admin.register(ContractorSensitiveAccessLog)
class ContractorSensitiveAccessLogAdmin(admin.ModelAdmin):
    list_display = ('id', 'accessed_at', 'action', 'contractor_name_snapshot', 'contract_serial_snapshot', 'actor', 'purpose', 'ip_address')
    list_filter = ('action', 'accessed_at')
    search_fields = ('contractor_name_snapshot', 'contract_serial_snapshot', 'purpose', 'actor__username')
    list_select_related = ('contractor', 'actor')
    readonly_fields = (
        'contractor', 'project_id_snapshot', 'contractor_name_snapshot',
        'contract_serial_snapshot', 'actor', 'action', 'purpose', 'ip_address', 'accessed_at'
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return qs
        return qs.none()
