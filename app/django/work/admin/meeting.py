from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from import_export.admin import ImportExportMixin
from rangefilter.filters import DateRangeFilter

from apiV1.views.work._common import get_accessible_issue_project_ids
from work.admin._mixins import (
    WorkInlinePermissionMixin,
    WorkScopedAdminMixin,
    has_any_perm_on_project,
    is_work_global_admin,
    make_work_export_resource,
)
from work.models.meeting import Meeting, MeetingCategory, MeetingFile, MeetingLink


@admin.register(MeetingCategory)
class MeetingCategoryAdmin(WorkScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(MeetingCategory),)
    allow_null_project_read = True
    add_perms = ('project.update',)
    change_perms = ('project.update',)
    delete_perms = ('project.update',)

    list_display = ('pk', 'project', 'name', 'description', 'color', 'order')
    list_display_links = ('project', 'name',)
    list_editable = ('description', 'color', 'order')
    list_select_related = ('project',)
    list_filter = (('project', admin.RelatedOnlyFieldListFilter),)


class _MeetingChildInlineMixin(WorkInlinePermissionMixin):
    write_perms = ('meeting.update', 'meeting.edit_confirmed')

    def _can_edit_parent(self, request, obj) -> bool:
        if not super()._can_edit_parent(request, obj):
            return False
        if isinstance(obj, Meeting) and obj.is_confirmed and not is_work_global_admin(request.user):
            return has_any_perm_on_project(request.user, obj.project, ('meeting.edit_confirmed',))
        return True


class MeetingFileInline(_MeetingChildInlineMixin, admin.TabularInline):
    model = MeetingFile
    extra = 1


class MeetingLinkInline(_MeetingChildInlineMixin, admin.TabularInline):
    model = MeetingLink
    extra = 1


@admin.register(Meeting)
class MeetingAdmin(WorkScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(Meeting),)
    add_perms = ('meeting.create',)
    change_perms = ('meeting.update', 'meeting.edit_confirmed')
    delete_perms = ('meeting.delete', 'meeting.edit_confirmed')

    list_display = (
        'pk', 'project', 'title', 'category', 'status',
        'is_confirmed', 'meeting_date', 'creator', 'created',
    )
    list_display_links = ('project', 'title',)
    list_select_related = ('project', 'category', 'creator', 'updater')
    list_filter = (
        ('project', admin.RelatedOnlyFieldListFilter),
        'category', 'status', 'is_confirmed', ('meeting_date', DateRangeFilter),
    )
    list_editable = ('category', 'status')
    search_fields = ('title', 'agenda', 'content', 'decisions', 'action_items')
    filter_horizontal = ('attendees',)
    inlines = (MeetingFileInline, MeetingLinkInline)

    def get_queryset(self, request):
        qs = super(WorkScopedAdminMixin, self).get_queryset(request)
        user = request.user
        if is_work_global_admin(user):
            return qs.exclude(project__status='9')
        accessible_ids = get_accessible_issue_project_ids(user, exclude_locked=True)
        return qs.exclude(project__status='9').filter(
            Q(project_id__in=accessible_ids) | Q(creator=user) | Q(attendees=user)
        ).distinct()

    def _can_edit_confirmed(self, request, obj) -> bool:
        if obj is None or not obj.is_confirmed or is_work_global_admin(request.user):
            return True
        return has_any_perm_on_project(request.user, obj.project, ('meeting.edit_confirmed',))

    def has_change_permission(self, request, obj=None):
        if not super().has_change_permission(request, obj):
            return False
        return self._can_edit_confirmed(request, obj)

    def has_delete_permission(self, request, obj=None):
        if not super().has_delete_permission(request, obj):
            return False
        return self._can_edit_confirmed(request, obj)

    fieldsets = (
        ('기본 정보', {
            'fields': ('project', 'title', 'category', 'status', 'is_confirmed', 'meeting_date')
        }),
        ('회의 준비 (Agenda)', {
            'fields': ('agenda',)
        }),
        ('회의 내용 (Minutes)', {
            'fields': ('content',)
        }),
        ('결과 및 후속 조치', {
            'fields': ('decisions', 'action_items')
        }),
        ('참석자 정보', {
            'fields': ('attendees', 'other_attendees')
        }),
        ('관리 정보', {
            'fields': ('creator', 'updater'),
            'classes': ('collapse',)
        }),
    )

    def save_model(self, request, obj, form, change):
        if change and obj.pk and not is_work_global_admin(request.user):
            orig = Meeting.objects.select_related('project').filter(pk=obj.pk).first()
            if orig is not None and orig.is_confirmed:
                if not has_any_perm_on_project(request.user, orig.project, ('meeting.edit_confirmed',)):
                    raise PermissionDenied('확정된 회의록은 확정 회의 수정 권한이 있는 사용자만 변경할 수 있습니다.')
            if obj.is_confirmed and (orig is None or not orig.is_confirmed):
                if not has_any_perm_on_project(request.user, obj.project, ('meeting.confirm',)):
                    raise PermissionDenied('회의 확정 권한이 없습니다.')
        elif not change and obj.is_confirmed and not is_work_global_admin(request.user):
            if not has_any_perm_on_project(request.user, obj.project, ('meeting.confirm',)):
                raise PermissionDenied('회의 확정 권한이 없습니다.')
        if not change:
            obj.creator = request.user
        obj.updater = request.user
        super().save_model(request, obj, form, change)
