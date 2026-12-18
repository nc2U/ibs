from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.humanize.templatetags.humanize import intcomma
from django.core.exceptions import PermissionDenied
from import_export.admin import ImportExportMixin

from apiV1.permissions._utils import (
    get_project_ids_with_permission,
    is_project_closed,
    is_project_locked,
)
from contract.models import OrderGroup
from items.models import UnitType
from ledger.models import ProjectAccount
from payment.signals import invalidate_payment_pricing_cache
from work.models.project import IssueProject, Member
from .models import (
    Project,
    ProjectIncBudget,
    ProjectOutBudget,
    Site,
    SiteContract,
    SiteContractFile,
    SiteInfoFile,
    SiteOwner,
    SiteOwnerConsultationLogs,
    SiteOwnshipRelationship,
)

User = get_user_model()


def _get_allowed_projects_for_perms(user, perm_codes):
    """복수 허용 권한 코드에 대해 사용자가 접근 가능한 프로젝트 ID 집합을 반환합니다."""
    if not user or not user.is_authenticated:
        return set()
    allowed = set()
    for code in perm_codes:
        allowed.update(get_project_ids_with_permission(user, code))
    return allowed


class ProjectScopedAdminMixin:
    """프로젝트별 권한, 잠금('9')/닫힘('2') 차단, Import/Export 제한 및 FK 스코핑을 강제하는 공통 믹스인"""

    project_lookup = 'project'
    read_perms = ('project.public',)
    create_perms = ('project.create',)
    update_perms = ('project.update',)
    delete_perms = ('project.delete',)
    allow_member_read = False

    @staticmethod
    def _is_global_admin(user):
        return bool(user and (user.is_superuser or getattr(user, 'work_manager', False)))

    @classmethod
    def _get_obj_project(cls, obj):
        if obj is None:
            return None
        if isinstance(obj, Project):
            return obj
        if getattr(obj, 'project_id', None) is not None:
            return obj.project
        if getattr(obj, 'site_id', None) is not None and obj.site:
            return obj.site.project
        if getattr(obj, 'site_owner_id', None) is not None and obj.site_owner:
            return obj.site_owner.project
        if getattr(obj, 'owner_id', None) is not None and obj.owner:
            return obj.owner.project
        return None

    @classmethod
    def _get_obj_project_id(cls, obj):
        if obj is None:
            return None
        if isinstance(obj, Project):
            return obj.pk
        if getattr(obj, 'project_id', None) is not None:
            return obj.project_id
        proj = cls._get_obj_project(obj)
        return proj.pk if proj else None

    @classmethod
    def _is_obj_locked_or_closed(cls, obj):
        proj = cls._get_obj_project(obj)
        if proj is None:
            return False
        try:
            issue_project = proj.issue_project
        except Project.issue_project.RelatedObjectDoesNotExist:
            issue_project = None
        return bool(is_project_locked(issue_project) or is_project_closed(issue_project))

    @staticmethod
    def _is_project_id_writable(project_id):
        if project_id is None:
            return False
        proj = Project.objects.select_related('issue_project').filter(pk=project_id).first()
        if proj is None:
            return False
        try:
            issue_project = proj.issue_project
        except Project.issue_project.RelatedObjectDoesNotExist:
            issue_project = None
        return not (is_project_locked(issue_project) or is_project_closed(issue_project))

    def _get_writable_project_ids(self, user, kind='update'):
        qs = Project.objects.exclude(issue_project__status__in=('2', '9'))
        if self._is_global_admin(user):
            return list(qs.values_list('pk', flat=True))
        perm_codes = {
            'create': self.create_perms,
            'update': self.update_perms,
            'delete': self.delete_perms,
        }[kind]
        allowed = _get_allowed_projects_for_perms(user, perm_codes)
        return list(qs.filter(pk__in=allowed).values_list('pk', flat=True))

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if self.project_lookup:
            qs = qs.exclude(**{f'{self.project_lookup}__issue_project__status': '9'})
        else:
            qs = qs.exclude(issue_project__status='9')

        if self._is_global_admin(request.user):
            return qs

        allowed = _get_allowed_projects_for_perms(request.user, self.read_perms)
        if self.allow_member_read:
            from apiV1.permissions._utils import get_member_project_ids
            allowed |= set(get_member_project_ids(request.user))

        if self.project_lookup:
            return qs.filter(**{f'{self.project_lookup}_id__in': allowed})
        return qs.filter(pk__in=allowed)

    def has_import_permission(self, request):
        return self._is_global_admin(request.user) and super().has_import_permission(request)

    def has_export_permission(self, request):
        return self._is_global_admin(request.user) and super().has_export_permission(request)

    def has_add_permission(self, request):
        if not super().has_add_permission(request):
            return False
        if isinstance(self, ProjectAdmin):
            if self._is_global_admin(request.user):
                return IssueProject.objects.filter(type='2', project__isnull=True).exclude(
                    status__in=('2', '9')
                ).exists()
            return Member.objects.filter(
                user=request.user,
                roles__permissions__code__in=self.create_perms,
            ).exclude(project__status__in=('2', '9')).exists()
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
            return bool(proj_id and proj_id in _get_allowed_projects_for_perms(request.user, self.update_perms))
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
            return bool(proj_id and proj_id in _get_allowed_projects_for_perms(request.user, self.delete_perms))
        if self._is_global_admin(request.user):
            return True
        return bool(self._get_writable_project_ids(request.user, 'delete'))

    def save_model(self, request, obj, form, change):
        if isinstance(obj, Project):
            try:
                ip = obj.issue_project
            except Project.issue_project.RelatedObjectDoesNotExist:
                ip = None
            if ip is None or is_project_locked(ip) or is_project_closed(ip):
                raise PermissionDenied('잠금 또는 닫힘 상태의 워크스페이스 프로젝트는 변경할 수 없습니다.')
            if not self._is_global_admin(request.user):
                perm_codes = self.update_perms if change else self.create_perms
                ip_perms = set(ip.get_user_permissions(request.user))
                if not any(code in ip_perms for code in perm_codes):
                    raise PermissionDenied('해당 프로젝트에 대한 쓰기 권한이 없습니다.')
        else:
            proj_id = self._get_obj_project_id(obj)
            if not self._is_project_id_writable(proj_id):
                raise PermissionDenied('잠금 또는 닫힘 상태의 프로젝트 데이터는 변경할 수 없습니다.')
            if not self._is_global_admin(request.user):
                perm_codes = self.update_perms if change else self.create_perms
                if proj_id not in _get_allowed_projects_for_perms(request.user, perm_codes):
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

        if db_field.name == 'issue_project':
            ip_qs = IssueProject.objects.filter(type='2', project__isnull=True).exclude(
                status__in=('2', '9')
            )
            if not self._is_global_admin(request.user):
                ip_qs = ip_qs.filter(
                    members__user=request.user,
                    members__roles__permissions__code__in=self.create_perms,
                ).distinct()
            kwargs['queryset'] = ip_qs
        elif db_field.name == 'project':
            kwargs['queryset'] = Project.objects.filter(pk__in=writable_ids)
        elif db_field.name == 'order_group':
            kwargs['queryset'] = OrderGroup.objects.filter(project_id__in=writable_ids)
        elif db_field.name == 'unit_type':
            kwargs['queryset'] = UnitType.objects.filter(project_id__in=writable_ids)
        elif db_field.name == 'site':
            kwargs['queryset'] = Site.objects.select_related('project').filter(project_id__in=writable_ids)
        elif db_field.name in ('site_owner', 'owner'):
            kwargs['queryset'] = SiteOwner.objects.select_related('project').filter(project_id__in=writable_ids)
        elif db_field.name == 'account':
            acct_qs = ProjectAccount.objects.filter(is_active=True, is_category_only=False)
            if isinstance(self, ProjectOutBudgetAdmin):
                acct_qs = acct_qs.filter(category='expense')
            kwargs['queryset'] = acct_qs
        elif db_field.name == 'consultant':
            if self._is_global_admin(request.user):
                kwargs['queryset'] = User.objects.filter(is_active=True)
            else:
                writable_ip_ids = Project.objects.filter(pk__in=writable_ids).values_list('issue_project_id', flat=True)
                kwargs['queryset'] = User.objects.filter(
                    is_active=True,
                    member__project_id__in=writable_ip_ids,
                ).distinct()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class _ScopedSiteFileInlineMixin:
    """Site/SiteContract 인라인 첨부파일 권한 및 잠금/닫힘 보호 믹스인"""

    readonly_fields = ('file_name', 'file_type', 'file_size', 'created', 'creator')

    @staticmethod
    def _is_parent_writable(parent_obj):
        if parent_obj is None:
            return True
        return ProjectScopedAdminMixin._is_project_id_writable(getattr(parent_obj, 'project_id', None))

    @staticmethod
    def _has_site_perm(request, parent_obj, perm_codes):
        if ProjectScopedAdminMixin._is_global_admin(request.user):
            return True
        if parent_obj is None:
            return bool(_get_allowed_projects_for_perms(request.user, perm_codes))
        proj_id = getattr(parent_obj, 'project_id', None)
        return bool(proj_id and proj_id in _get_allowed_projects_for_perms(request.user, perm_codes))

    def has_view_permission(self, request, obj=None):
        if not super().has_view_permission(request, obj=obj):
            return False
        if ProjectScopedAdminMixin._is_global_admin(request.user):
            return True
        return self._has_site_perm(request, obj, ('site.read',))

    def has_add_permission(self, request, obj=None):
        if not super().has_add_permission(request, obj=obj):
            return False
        return self._is_parent_writable(obj) and self._has_site_perm(request, obj, ('site.create', 'site.update'))

    def has_change_permission(self, request, obj=None):
        if not super().has_change_permission(request, obj=obj):
            return False
        return self._is_parent_writable(obj) and self._has_site_perm(request, obj, ('site.update',))

    def has_delete_permission(self, request, obj=None):
        if not super().has_delete_permission(request, obj=obj):
            return False
        return self._is_parent_writable(obj) and self._has_site_perm(request, obj, ('site.delete', 'site.update'))


@admin.register(Project)
class ProjectAdmin(ProjectScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    project_lookup = ''
    read_perms = ('project.public',)
    create_perms = ('project.create',)
    update_perms = ('project.update',)
    delete_perms = ('project.delete',)
    allow_member_read = True

    list_display = ('id', 'issue_project', 'name', 'order', 'kind', 'num_unit',
                    'build_size', 'area_usage', 'monthly_aggr_start_date',
                    'construction_start_date', 'construction_period_months')
    list_display_links = ('name',)
    list_editable = ('order', 'kind', 'num_unit', 'build_size', 'area_usage')
    list_select_related = ('issue_project',)

    fieldsets = (
        ('기본 정보', {
            'fields': ('issue_project', 'name', 'order', 'kind', 'start_year',
                       'is_direct_manage', 'is_returned_area', 'is_unit_set')
        }),
        ('사업 일정 (필수)', {
            'fields': ('monthly_aggr_start_date', 'construction_start_date',
                       'construction_period_months'),
            'description': '캐시 플로우 생성에 필요한 필수 입력 항목. 예정일 입력 후 실제 일자로 업데이트하세요.'
        }),
        ('사업 개요', {
            'fields': ('location', 'area_usage', 'build_size', 'num_unit',
                       'buy_land_extent', 'scheme_land_extent', 'donation_land_extent',
                       'on_floor_area', 'under_floor_area', 'total_floor_area', 'build_area',
                       'floor_area_ratio', 'build_to_land_ratio',
                       'num_legal_parking', 'num_planed_parking'),
            'classes': ('collapse',)
        }),
    )

    def get_readonly_fields(self, request, obj=None):
        ro = list(super().get_readonly_fields(request, obj=obj))
        if obj is not None and 'issue_project' not in ro:
            ro.append('issue_project')
        return tuple(ro)


@admin.register(ProjectIncBudget)
class ProjectIncBudgetAdmin(ProjectScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    read_perms = ('project.public', 'ledger.read')
    create_perms = ('project.update', 'ledger.update', 'ledger.manage')
    update_perms = ('project.update', 'ledger.update', 'ledger.manage')
    delete_perms = ('project.delete', 'project.update', 'ledger.manage')

    list_display = ('id', 'project', 'account', 'account_d2', 'account_d3', 'order_group',
                    'unit_type', 'item_name', 'average_price', 'quantity', 'budget', 'revised_budget')
    list_display_links = ('project',)
    list_editable = ('item_name', 'average_price', 'quantity', 'budget', 'revised_budget')
    list_filter = (
        ('project', admin.RelatedOnlyFieldListFilter),
        ('order_group', admin.RelatedOnlyFieldListFilter),
        ('unit_type', admin.RelatedOnlyFieldListFilter),
    )
    list_select_related = ('project__issue_project', 'account', 'account_d2', 'account_d3', 'order_group', 'unit_type')

    def after_import(self, dataset, result, **kwargs):
        if not kwargs.get('dry_run', False):
            for proj_id in Project.objects.exclude(issue_project__status='9').values_list('pk', flat=True):
                invalidate_payment_pricing_cache(proj_id)
        return super().after_import(dataset, result, **kwargs)


@admin.register(ProjectOutBudget)
class ProjectOutBudgetAdmin(ProjectScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    read_perms = ('project.public', 'ledger.read')
    create_perms = ('project.update', 'ledger.update', 'ledger.manage')
    update_perms = ('project.update', 'ledger.update', 'ledger.manage')
    delete_perms = ('project.delete', 'project.update', 'ledger.manage')

    list_display = ('id', 'project', 'order', 'account', 'account_d2', 'account_d3',
                    'account_opt', 'budget', 'revised_budget', 'basis_calc')
    list_display_links = ('project',)
    list_editable = ('order', 'account_opt', 'budget', 'revised_budget', 'basis_calc')
    list_filter = (
        ('project', admin.RelatedOnlyFieldListFilter),
        ('account_d2', admin.RelatedOnlyFieldListFilter),
        ('account_d3', admin.RelatedOnlyFieldListFilter),
    )
    list_select_related = ('project__issue_project', 'account', 'account_d2', 'account_d3')


class InfoFileAdmin(_ScopedSiteFileInlineMixin, admin.TabularInline):
    model = SiteInfoFile
    extra = 0


@admin.register(Site)
class SiteAdmin(ProjectScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    read_perms = ('site.read',)
    create_perms = ('site.create',)
    update_perms = ('site.update',)
    delete_perms = ('site.delete',)

    list_display = (
        'order', 'project', '__str__', 'site_purpose', 'official_area',
        'returned_area', 'incorporated_area', 'notice_price', 'dup_issue_date')
    list_display_links = ('project', '__str__',)
    list_editable = ('order', 'official_area', 'returned_area', 'incorporated_area', 'notice_price', 'dup_issue_date')
    search_fields = ('district', 'lot_number',)
    list_filter = (('project', admin.RelatedOnlyFieldListFilter), 'site_purpose')
    list_select_related = ('project__issue_project',)
    readonly_fields = ('created', 'updated', 'creator', 'updator')
    inlines = (InfoFileAdmin,)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.creator = request.user
        obj.updator = request.user
        super().save_model(request, obj, form, change)

    def save_formset(self, request, form, formset, change):
        instances = formset.save(commit=False)
        for inst in instances:
            if isinstance(inst, SiteInfoFile) and not inst.pk and not inst.creator_id:
                inst.creator = request.user
            inst.save()
        for deleted in formset.deleted_objects:
            deleted.delete()
        formset.save_m2m()


@admin.register(SiteOwner)
class SiteOwnerAdmin(ProjectScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    read_perms = ('site.read',)
    create_perms = ('site.create',)
    update_perms = ('site.update',)
    delete_perms = ('site.delete',)

    list_display = (
        'id', 'project', 'owner', 'date_of_birth', 'phone1', 'phone2', 'zipcode', 'address1', 'address2', 'address3', 'own_sort')
    list_display_links = ('owner',)
    search_fields = ('owner', 'own_sort', 'phone1', 'phone2', 'address1')
    list_filter = (('project', admin.RelatedOnlyFieldListFilter), 'own_sort',)
    list_select_related = ('project__issue_project',)
    readonly_fields = ('created', 'updated', 'creator', 'updator')

    def save_model(self, request, obj, form, change):
        if not change:
            obj.creator = request.user
        obj.updator = request.user
        super().save_model(request, obj, form, change)


@admin.register(SiteOwnshipRelationship)
class SiteOwnshipRelationshipAdmin(ProjectScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    project_lookup = 'site__project'
    read_perms = ('site.read',)
    create_perms = ('site.create',)
    update_perms = ('site.update',)
    delete_perms = ('site.delete',)

    list_display = ('id', 'site', 'site_owner', 'ownership_ratio', 'owned_area', 'acquisition_date')
    list_display_links = ('site', 'site_owner')
    list_editable = ('ownership_ratio', 'owned_area', 'acquisition_date')
    list_filter = (('site__project', admin.RelatedOnlyFieldListFilter),)
    list_select_related = ('site', 'site_owner', 'site__project__issue_project')


@admin.register(SiteOwnerConsultationLogs)
class SiteOwnerConsultationLogsAdmin(ProjectScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    project_lookup = 'site_owner__project'
    read_perms = ('site.read',)
    create_perms = ('site.create',)
    update_perms = ('site.update',)
    delete_perms = ('site.delete',)

    list_display = ('id', 'site_owner', 'consultation_date', 'channel',
                    'title', 'consultant', 'follow_up_required', 'created')
    list_display_links = ('site_owner',)
    list_filter = ('channel', 'follow_up_required', 'consultation_date', ('site_owner__project', admin.RelatedOnlyFieldListFilter))
    list_select_related = ('site_owner', 'consultant', 'site_owner__project__issue_project')
    search_fields = ('site_owner__owner', 'title', 'content', 'consultant__username')
    date_hierarchy = 'consultation_date'
    readonly_fields = ('created', 'updated', 'creator', 'updator')

    fieldsets = (
        ('기본 정보', {
            'fields': ('site_owner', 'consultation_date', 'channel')
        }),
        ('상담 내용', {
            'fields': ('title', 'content', 'consultant')
        }),
        ('후속 조치', {
            'fields': ('follow_up_required', 'follow_up_note', 'completion_date')
        }),
        ('시스템 정보', {
            'fields': ('created', 'updated', 'creator', 'updator'),
            'classes': ('collapse',)
        }),
    )

    def save_model(self, request, obj, form, change):
        if not change:
            obj.creator = request.user
        obj.updator = request.user
        super().save_model(request, obj, form, change)


class ContFileAdmin(_ScopedSiteFileInlineMixin, admin.TabularInline):
    model = SiteContractFile
    extra = 0


@admin.register(SiteContract)
class SiteContractAdmin(ProjectScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    read_perms = ('site.read',)
    create_perms = ('site.create',)
    update_perms = ('site.update',)
    delete_perms = ('site.delete',)

    list_display = ('id', 'owner', 'formatted_price', 'contract_date', 'acc_bank',
                    'acc_number', 'acc_owner', 'remain_pay_is_paid',
                    'ownership_completion')
    list_display_links = ('owner',)
    list_filter = (('owner__project', admin.RelatedOnlyFieldListFilter),)
    list_select_related = ('owner', 'project__issue_project')
    readonly_fields = ('created', 'updated', 'creator', 'updator')
    inlines = (ContFileAdmin,)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.creator = request.user
        obj.updator = request.user
        super().save_model(request, obj, form, change)

    def save_formset(self, request, form, formset, change):
        instances = formset.save(commit=False)
        for inst in instances:
            if isinstance(inst, SiteContractFile) and not inst.pk and not inst.creator_id:
                inst.creator = request.user
            inst.save()
        for deleted in formset.deleted_objects:
            deleted.delete()
        formset.save_m2m()

    @admin.display(description='총매매대금', ordering='total_price')
    def formatted_price(self, obj):
        price = intcomma(obj.total_price)
        return f'{price} 원'
