from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from import_export.admin import ImportExportMixin

from apiV1.views.work._common import get_accessible_issue_project_ids
from work.admin._mixins import (
    WorkInlinePermissionMixin,
    WorkScopedAdminMixin,
    _has_confidential_or_hq_role,
    _is_confidential_or_hq_role_qs,
    is_work_global_admin,
    is_work_superuser,
    make_work_export_resource,
    scope_work_role_field,
)
from work.models import (
    IssueProject,
    Member,
    Module,
    Permission,
    ProjectBookmark,
    ProjectSubscription,
    Role,
    Version,
)
from work.models.issue import IssueCategory


class ModuleInline(WorkInlinePermissionMixin, admin.TabularInline):
    model = Module
    extra = 1
    write_perms = ('project.module',)


class MemberInline(WorkInlinePermissionMixin, admin.TabularInline):
    model = Member
    extra = 0
    write_perms = ('project.member',)

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('user').prefetch_related('roles')
        if not is_work_superuser(request.user):
            qs = qs.exclude(
                Q(roles__is_confidential=True) | Q(roles__category='ibs_hq_manage')
            ).distinct()
        return qs


class VersionInline(WorkInlinePermissionMixin, admin.TabularInline):
    model = Version
    extra = 0
    write_perms = ('project.version',)


class IssueCategoryInline(WorkInlinePermissionMixin, admin.TabularInline):
    model = IssueCategory
    extra = 0
    write_perms = ('issue.category_manage',)


@admin.register(IssueProject)
class IssueProjectAdmin(WorkScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(IssueProject),)
    project_lookup = ''
    allow_locked_for_admin = True
    allow_closed_change_for_admin = True
    add_perms = ('project.create', 'project.create_sub')
    change_perms = ('project.update',)
    delete_perms = ('project.delete',)

    list_display = (
        'pk', 'company', 'type', 'name', 'homepage', 'is_public', 'is_hidden',
        'parent', 'slug', 'status', 'chat_channel_enabled',
        'slack_notifications_enabled', 'order',
    )
    list_display_links = ('name',)
    list_editable = ('is_hidden', 'chat_channel_enabled', 'slack_notifications_enabled', 'order')
    list_select_related = ('company', 'parent', 'creator')
    inlines = (ModuleInline, MemberInline, VersionInline, IssueCategoryInline)
    list_filter = (
        'company', 'type', 'is_public', 'is_hidden', 'status',
        'chat_channel_enabled', 'slack_notifications_enabled',
    )

    fieldsets = (
        ('기본 정보', {
            'fields': (
                'company', 'type', 'name', 'slug', 'description', 'homepage',
                'is_public', 'is_hidden', 'parent', 'is_inherit_members',
            )
        }),
        ('프로젝트 설정', {
            'fields': ('default_version', 'allowed_roles', 'trackers', 'status', 'order')
        }),
        ('메신저 및 알림 설정', {
            'fields': ('chat_channel_enabled', 'slack_notifications_enabled', 'slack_webhook_url'),
            'description': '''
            - 메신저 공용 채널: 활성화 시 이 워크스페이스 전용 실시간 공용 대화방(#채널)이 생성됩니다.
            - Slack 알림: 데이터 변동을 실시간으로 Slack 채널에 알림 전송합니다.
            '''
        }),
        ('생성 정보', {
            'fields': ('creator', 'created', 'updated'),
            'classes': ('collapse',)
        })
    )

    readonly_fields = ('created', 'updated')

    def get_readonly_fields(self, request, obj=None):
        readonly = list(self.readonly_fields)
        if obj:
            readonly.append('slug')
        if not is_work_global_admin(request.user):
            readonly.extend(['company', 'type', 'status', 'slack_webhook_url'])
            if obj:
                readonly.append('allowed_roles')
        return readonly

    def save_model(self, request, obj, form, change):
        if change and obj.pk and not is_work_global_admin(request.user):
            orig = IssueProject.objects.filter(pk=obj.pk).first()
            if orig is not None:
                if orig.company_id != obj.company_id or orig.type != obj.type or orig.status != obj.status:
                    raise PermissionDenied('회사, 유형, 상태는 워크스페이스 관리자만 변경할 수 있습니다.')
                if orig.slack_webhook_url != obj.slack_webhook_url:
                    raise PermissionDenied('Slack Webhook URL은 워크스페이스 관리자만 변경할 수 있습니다.')
        if not change and not getattr(obj, 'creator_id', None):
            obj.creator = request.user
        super().save_model(request, obj, form, change)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'parent':
            base_qs = kwargs.get('queryset', IssueProject.objects.all())
            if is_work_global_admin(request.user):
                kwargs['queryset'] = base_qs.exclude(status='9')
            else:
                kwargs['queryset'] = base_qs.filter(
                    pk__in=get_accessible_issue_project_ids(request.user, exclude_locked=True)
                ).exclude(status__in=('2', '9'))
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(Module)
class ModuleAdmin(WorkScopedAdminMixin, admin.ModelAdmin):
    add_perms = ('project.module',)
    change_perms = ('project.module',)
    delete_perms = ('project.module',)

    list_display = ('pk', 'project', 'meeting', 'issue', 'news', 'document', 'forum', 'calendar')
    list_display_links = ('project',)
    list_editable = ('meeting', 'issue', 'news', 'document', 'forum', 'calendar')
    list_select_related = ('project',)
    list_filter = (('project', admin.RelatedOnlyFieldListFilter),)


@admin.register(Role)
class RoleAdmin(ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(Role),)
    list_display = (
        'pk', 'name', 'category', 'is_for_dev_project', 'is_confidential',
        'issue_visible', 'user_visible', 'order',
    )
    list_display_links = ('name',)
    list_editable = ('category', 'is_for_dev_project', 'order')
    list_select_related = ('creator',)
    list_filter = ('category', 'is_for_dev_project', 'is_confidential', 'issue_visible', 'user_visible')
    filter_horizontal = ('permissions',)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if not is_work_superuser(request.user):
            qs = _is_confidential_or_hq_role_qs(qs)
        return qs

    def has_import_permission(self, request):
        return is_work_superuser(request.user)

    def has_add_permission(self, request):
        return super().has_add_permission(request) and is_work_superuser(request.user)

    def has_change_permission(self, request, obj=None):
        if not (super().has_change_permission(request, obj) and is_work_superuser(request.user)):
            return False
        return True

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and is_work_superuser(request.user)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        scope_work_role_field(db_field, request, kwargs)
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        if obj is None and 'permissions' in form.base_fields:
            default_perms = Permission.objects.filter(is_default=True)
            if not is_work_superuser(request.user):
                default_perms = default_perms.exclude(Q(is_confidential=True) | Q(is_for_hq=True))
            form.base_fields['permissions'].initial = default_perms
        return form


@admin.register(Permission)
class PermissionAdmin(ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(Permission),)
    list_display = (
        'pk', 'module', 'is_for_workspace', 'is_for_hq', 'is_for_project',
        'is_confidential', 'code', 'name', 'is_default',
    )
    list_display_links = ('pk', 'module')
    list_editable = (
        'is_for_workspace', 'is_for_hq', 'is_for_project', 'code', 'name', 'is_default',
    )
    list_filter = ('module', 'is_for_workspace', 'is_for_hq', 'is_for_project', 'is_default')
    search_fields = ('code', 'name')

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if not is_work_superuser(request.user):
            qs = qs.exclude(Q(is_confidential=True) | Q(is_for_hq=True))
        return qs

    def has_import_permission(self, request):
        return is_work_superuser(request.user)

    def has_add_permission(self, request):
        return super().has_add_permission(request) and is_work_superuser(request.user)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and is_work_superuser(request.user)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and is_work_superuser(request.user)


@admin.register(Member)
class MemberAdmin(WorkScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(Member),)
    add_perms = ('project.member',)
    change_perms = ('project.member',)
    delete_perms = ('project.member',)

    list_display = ('pk', 'user', 'project', 'get_roles', 'created')
    list_display_links = ('user',)
    list_select_related = ('user', 'project')
    list_filter = (('project', admin.RelatedOnlyFieldListFilter), 'roles')

    def get_queryset(self, request):
        qs = super().get_queryset(request).prefetch_related('roles')
        if not is_work_superuser(request.user):
            qs = qs.exclude(
                Q(roles__is_confidential=True) | Q(roles__category='ibs_hq_manage')
            ).distinct()
        return qs

    def has_change_permission(self, request, obj=None):
        if not super().has_change_permission(request, obj):
            return False
        if obj is not None and not is_work_superuser(request.user) and _has_confidential_or_hq_role(obj):
            return False
        return True

    def has_delete_permission(self, request, obj=None):
        if not super().has_delete_permission(request, obj):
            return False
        if obj is not None and not is_work_superuser(request.user) and _has_confidential_or_hq_role(obj):
            return False
        return True

    def save_model(self, request, obj, form, change):
        if not is_work_superuser(request.user):
            if change and obj.pk:
                orig = Member.objects.filter(pk=obj.pk).first()
                if orig is not None and _has_confidential_or_hq_role(orig):
                    raise PermissionDenied('보안 격리/본사 관리 역할을 보유한 구성원은 최고관리자만 수정할 수 있습니다.')
            selected_roles = form.cleaned_data.get('roles')
            if selected_roles is not None and selected_roles.filter(
                Q(is_confidential=True) | Q(category='ibs_hq_manage')
            ).exists():
                raise PermissionDenied('보안 격리 또는 본사 관리 역할은 최고관리자만 부여할 수 있습니다.')
        super().save_model(request, obj, form, change)

    def get_roles(self, obj):
        return ", ".join([role.name for role in obj.roles.all()]) if obj.roles.all() else '-'

    get_roles.short_description = '역할'


@admin.register(Version)
class VersionAdmin(WorkScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(Version),)
    add_perms = ('project.version',)
    change_perms = ('project.version',)
    delete_perms = ('project.version',)

    list_display = ('pk', 'name', 'project', 'status', 'get_sharing_display', 'effective_date')
    list_display_links = ('name',)
    list_select_related = ('project',)
    list_filter = (('project', admin.RelatedOnlyFieldListFilter), 'status', 'sharing')


class _UserOwnedProjectPrefAdminMixin:
    """ProjectSubscription / ProjectBookmark 공통 소유권 및 잠금/접근 통제"""

    def get_queryset(self, request):
        qs = super().get_queryset(request).exclude(project__status='9')
        if is_work_global_admin(request.user):
            return qs
        return qs.filter(user=request.user)

    def has_import_permission(self, request):
        return is_work_superuser(request.user)

    def has_add_permission(self, request):
        return super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        if not super().has_change_permission(request, obj):
            return False
        if obj is None or is_work_global_admin(request.user):
            return True
        return obj.user_id == request.user.pk and obj.project.status != '9'

    def has_delete_permission(self, request, obj=None):
        if not super().has_delete_permission(request, obj):
            return False
        if obj is None or is_work_global_admin(request.user):
            return True
        return obj.user_id == request.user.pk and obj.project.status != '9'

    def save_model(self, request, obj, form, change):
        if not is_work_global_admin(request.user):
            if obj.user_id != request.user.pk:
                raise PermissionDenied('본인의 설정만 저장할 수 있습니다.')
            accessible_ids = get_accessible_issue_project_ids(request.user, exclude_locked=True)
            if obj.project_id not in accessible_ids:
                raise PermissionDenied('접근 권한이 없거나 잠금 상태의 워크스페이스입니다.')
        elif obj.project and obj.project.status == '9':
            raise PermissionDenied('잠금보관 상태의 워크스페이스는 수정할 수 없습니다.')
        super().save_model(request, obj, form, change)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'project':
            base_qs = kwargs.get('queryset', IssueProject.objects.all()).exclude(status='9')
            if not is_work_global_admin(request.user):
                base_qs = base_qs.filter(
                    pk__in=get_accessible_issue_project_ids(request.user, exclude_locked=True)
                )
            kwargs['queryset'] = base_qs
        elif db_field.name == 'user' and not is_work_global_admin(request.user):
            kwargs['queryset'] = kwargs.get('queryset', db_field.related_model.objects.all()).filter(
                pk=request.user.pk
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(ProjectSubscription)
class ProjectSubscriptionAdmin(_UserOwnedProjectPrefAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(ProjectSubscription),)
    list_display = ('pk', 'user', 'project', 'created_at')
    list_display_links = ('pk', 'user')
    list_select_related = ('user', 'project')
    list_filter = (('project', admin.RelatedOnlyFieldListFilter),)


@admin.register(ProjectBookmark)
class ProjectBookmarkAdmin(_UserOwnedProjectPrefAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(ProjectBookmark),)
    list_display = ('pk', 'user', 'project', 'order', 'created')
    list_display_links = ('pk', 'user')
    list_editable = ('order',)
    list_select_related = ('user', 'project')
    list_filter = (('project', admin.RelatedOnlyFieldListFilter),)
