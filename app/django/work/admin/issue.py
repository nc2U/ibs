from django.contrib import admin
from django.db.models import Q
from import_export.admin import ImportExportMixin
from rangefilter.filters import DateRangeFilter

from work.admin._mixins import (
    WorkGlobalConfigAdminMixin,
    WorkInlinePermissionMixin,
    WorkScopedAdminMixin,
    is_work_global_admin,
    is_work_superuser,
    make_work_export_resource,
    scope_work_role_field,
)
from work.models import (
    CodeIssuePriority,
    Issue,
    IssueCategory,
    IssueComment,
    IssueFile,
    IssueLink,
    IssueRelation,
    IssueStatus,
    Tracker,
    Workflow,
)


class _IssueChildInlineMixin(WorkInlinePermissionMixin):
    write_perms = ('issue.update', 'issue.create')


class IssueFileInline(_IssueChildInlineMixin, admin.TabularInline):
    model = IssueFile
    extra = 1


class IssueLinkInline(_IssueChildInlineMixin, admin.TabularInline):
    model = IssueLink
    extra = 1


class IssueCommentInline(WorkInlinePermissionMixin, admin.TabularInline):
    model = IssueComment
    extra = 1
    write_perms = ('issue.comment_create', 'issue.comment_update')

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if is_work_global_admin(request.user):
            return qs
        from apiV1.views.work.issue import build_issue_comment_queryset
        return qs.filter(pk__in=build_issue_comment_queryset(request.user))


class IssueRelationInline(_IssueChildInlineMixin, admin.TabularInline):
    model = IssueRelation
    fk_name = 'source'
    extra = 1

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('source', 'target')
        if is_work_global_admin(request.user):
            return qs.exclude(target__project__status='9')
        from apiV1.views.work.issue import build_issue_queryset
        accessible = build_issue_queryset(request.user)
        return qs.filter(source__in=accessible, target__in=accessible)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'target':
            base_qs = kwargs.get('queryset', Issue.objects.all()).exclude(project__status='9')
            if not is_work_global_admin(request.user):
                from apiV1.views.work.issue import build_issue_queryset
                base_qs = build_issue_queryset(request.user, base_qs)
            kwargs['queryset'] = base_qs
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(Issue)
class IssueAdmin(WorkScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(Issue),)
    add_perms = ('issue.create',)
    change_perms = ('issue.update',)
    delete_perms = ('issue.delete',)

    list_display = (
        'pk', 'tracker', 'is_private', 'subject', 'project',
        'parent', 'status', 'priority', 'start_date', 'due_date',
    )
    list_display_links = ('subject',)
    list_select_related = ('tracker', 'project', 'parent', 'status', 'priority')
    list_filter = (
        ('project', admin.RelatedOnlyFieldListFilter),
        'project__status', 'tracker', 'status', 'priority',
        ('start_date', DateRangeFilter), ('due_date', DateRangeFilter),
    )
    search_fields = ('subject',)
    inlines = (IssueFileInline, IssueLinkInline, IssueCommentInline, IssueRelationInline)

    def get_queryset(self, request):
        qs = super(WorkScopedAdminMixin, self).get_queryset(request)
        user = request.user
        if is_work_global_admin(user):
            return qs.exclude(project__status='9')
        from apiV1.views.work.issue import build_issue_queryset
        return build_issue_queryset(user, qs)

    def save_model(self, request, obj, form, change):
        if not change and not getattr(obj, 'creator_id', None):
            obj.creator = request.user
        obj.updater = request.user
        super().save_model(request, obj, form, change)


@admin.register(Tracker)
class TrackerAdmin(WorkGlobalConfigAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(Tracker),)
    list_display = ('pk', 'name', 'is_for_dev_project', 'is_in_roadmap', 'default_status', 'description', 'order')
    list_display_links = ('name',)
    list_editable = ('is_for_dev_project', 'is_in_roadmap', 'default_status', 'description', 'order')
    list_select_related = ('default_status',)
    list_filter = ('is_for_dev_project', 'default_status',)


@admin.register(IssueCategory)
class IssueCategoryAdmin(WorkScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(IssueCategory),)
    add_perms = ('issue.category_manage',)
    change_perms = ('issue.category_manage',)
    delete_perms = ('issue.category_manage',)

    list_display = ('pk', 'name', 'project', 'assigned_to')
    list_display_links = ('name',)
    list_editable = ('assigned_to',)
    list_select_related = ('project', 'assigned_to')
    list_filter = (('project', admin.RelatedOnlyFieldListFilter),)


@admin.register(IssueStatus)
class IssueStatusAdmin(WorkGlobalConfigAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(IssueStatus),)
    list_display = ('pk', 'name', 'description', 'closed', 'order', 'creator')
    list_editable = ('description', 'closed', 'order')
    list_select_related = ('creator',)
    list_display_links = ('name',)


@admin.register(Workflow)
class WorkflowAdmin(WorkGlobalConfigAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(Workflow),)
    list_display = ('pk', 'role', 'tracker', 'old_status', 'get_new_statuses')
    list_display_links = ('role', 'tracker', 'old_status')
    list_select_related = ('role', 'tracker', 'old_status')

    def get_queryset(self, request):
        qs = super().get_queryset(request).prefetch_related('new_statuses')
        if not is_work_superuser(request.user):
            qs = qs.exclude(Q(role__is_confidential=True) | Q(role__category='ibs_hq_manage'))
        return qs

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        scope_work_role_field(db_field, request, kwargs)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_new_statuses(self, obj):
        return ", ".join([status.name for status in obj.new_statuses.all()]) if obj.new_statuses.all() else '-'

    get_new_statuses.short_description = '허용 업무 상태'


@admin.register(CodeIssuePriority)
class CodeIssuePriorityAdmin(WorkGlobalConfigAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(CodeIssuePriority),)
    list_display = ('pk', 'name', 'active', 'default', 'order', 'creator')
    list_display_links = ('name',)
    list_editable = ('active', 'default', 'order')
    list_select_related = ('creator',)
    list_filter = ('active', 'default')
