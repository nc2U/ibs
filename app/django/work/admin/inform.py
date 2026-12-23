from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from import_export.admin import ImportExportMixin

from apiV1.views.work._common import get_accessible_issue_project_ids
from work.admin._mixins import (
    WorkInlinePermissionMixin,
    WorkScopedAdminMixin,
    is_work_global_admin,
    is_work_superuser,
    make_work_export_resource,
)
from work.models import CustomQuery, News, NewsComment, NewsFile


class NewsFileInline(WorkInlinePermissionMixin, admin.TabularInline):
    model = NewsFile
    extra = 1
    write_perms = ('news.manage',)


class NewsCommentInline(WorkInlinePermissionMixin, admin.TabularInline):
    model = NewsComment
    extra = 1
    write_perms = ('news.comment',)


@admin.register(News)
class NewsAdmin(WorkScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(News),)
    add_perms = ('news.manage',)
    change_perms = ('news.manage',)
    delete_perms = ('news.manage',)

    list_display = ('pk', 'project', 'title', 'is_important', 'author', 'created')
    list_display_links = ('title',)
    list_editable = ('is_important',)
    list_select_related = ('project', 'author')
    list_filter = (('project', admin.RelatedOnlyFieldListFilter), 'is_important')
    inlines = (NewsFileInline, NewsCommentInline)


@admin.register(CustomQuery)
class CustomQueryAdmin(WorkScopedAdminMixin, ImportExportMixin, admin.ModelAdmin):
    resource_classes = (make_work_export_resource(CustomQuery),)
    allow_null_project_read = True
    add_perms = ('project.save_query',)
    change_perms = ('project.save_query',)
    delete_perms = ('project.save_query',)

    list_display = ('pk', 'name', 'target_type', 'user', 'is_public', 'created', 'updated')
    list_display_links = ('name',)
    list_select_related = ('user', 'project')
    list_filter = ('target_type', 'is_public', 'user')
    search_fields = ('name', 'description')
    readonly_fields = ('created', 'updated')

    def get_queryset(self, request):
        qs = super(WorkScopedAdminMixin, self).get_queryset(request).exclude(project__status='9')
        user = request.user
        if is_work_global_admin(user):
            return qs
        accessible_ids = get_accessible_issue_project_ids(user, exclude_locked=True)
        return qs.filter(
            Q(user=user)
            | (Q(is_public=True) & (Q(project__isnull=True) | Q(project_id__in=accessible_ids)))
        ).distinct()

    def _can_modify_query(self, request, obj) -> bool:
        if obj is None:
            return True
        if is_work_global_admin(request.user):
            return obj.project is None or obj.project.status not in ('2', '9')
        if obj.user_id != request.user.pk:
            return False
        if obj.project is not None and obj.project.status in ('2', '9'):
            return False
        return True

    def has_import_permission(self, request):
        return is_work_superuser(request.user)

    def has_add_permission(self, request):
        return admin.ModelAdmin.has_add_permission(self, request)

    def has_change_permission(self, request, obj=None):
        if not admin.ModelAdmin.has_change_permission(self, request, obj):
            return False
        return self._can_modify_query(request, obj)

    def has_delete_permission(self, request, obj=None):
        if not admin.ModelAdmin.has_delete_permission(self, request, obj):
            return False
        return self._can_modify_query(request, obj)

    def save_model(self, request, obj, form, change):
        if not is_work_global_admin(request.user):
            if change and obj.pk:
                orig = CustomQuery.objects.select_related('project').filter(pk=obj.pk).first()
                if orig is None or orig.user_id != request.user.pk:
                    raise PermissionDenied('본인의 저장 검색 조건만 수정할 수 있습니다.')
                if orig.project and orig.project.status in ('2', '9'):
                    raise PermissionDenied('닫힘/잠금 상태의 워크스페이스 검색 조건은 수정할 수 없습니다.')
            if obj.user_id != request.user.pk:
                raise PermissionDenied('본인 소유 검색 조건만 저장할 수 있습니다.')
        if obj.project and obj.project.status in ('2', '9'):
            raise PermissionDenied('닫힘/잠금 상태의 워크스페이스 검색 조건은 저장할 수 없습니다.')
        admin.ModelAdmin.save_model(self, request, obj, form, change)

    def delete_model(self, request, obj):
        if not self._can_modify_query(request, obj):
            raise PermissionDenied('삭제 권한이 없습니다.')
        admin.ModelAdmin.delete_model(self, request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            if not self._can_modify_query(request, obj):
                raise PermissionDenied('선택한 항목 중 삭제 권한이 없는 검색 조건이 포함되어 있습니다.')
        admin.ModelAdmin.delete_queryset(self, request, queryset)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'user' and not is_work_global_admin(request.user):
            kwargs['queryset'] = kwargs.get('queryset', db_field.related_model.objects.all()).filter(
                pk=request.user.pk
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)
