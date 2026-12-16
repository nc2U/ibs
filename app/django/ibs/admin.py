from django.contrib import admin
from django.contrib.auth import get_user_model
from import_export.admin import ImportExportMixin

from .models import (AccountSort, AccountSubD1, AccountSubD2, AccountSubD3,
                     ProjectAccountD2, ProjectAccountD3, UserWidgetConfig,
                     CalendarSchedule, WiseSaying, CompanyPhilosophy)

User = get_user_model()


class SuperUserImportExportMixin(ImportExportMixin):
    """마스터 데이터 및 개인/일정 데이터 일괄 import/export는 최고관리자(is_superuser)에게만 허용"""

    def has_import_permission(self, request):
        return bool(request.user and request.user.is_superuser)

    def has_export_permission(self, request):
        return bool(request.user and request.user.is_superuser)


@admin.register(AccountSort)
class AccountSortAdmin(SuperUserImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'name')
    list_display_links = ('name',)


class AccountSubD2Inline(admin.TabularInline):
    model = AccountSubD2
    extra = 2


@admin.register(AccountSubD1)
class AccountSubD1Admin(SuperUserImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'name', 'code', 'description')
    list_display_links = ('name',)
    search_fields = ('name', 'description')
    inlines = (AccountSubD2Inline,)


class AccountSubD3Inline(admin.TabularInline):
    model = AccountSubD3
    extra = 2


@admin.register(AccountSubD2)
class AccountSubD2Admin(SuperUserImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'd1', 'name', 'code', 'description')
    list_display_links = ('name',)
    list_select_related = ('d1',)
    search_fields = ('name', 'description')
    list_filter = ('d1',)
    inlines = (AccountSubD3Inline,)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('d1')


@admin.register(AccountSubD3)
class AccountSubD3Admin(SuperUserImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'sort', 'd2', 'name', 'code', 'description', 'is_hide', 'is_special')
    list_display_links = ('sort', 'd2', 'name')
    list_select_related = ('sort', 'd2')
    list_editable = ('is_hide', 'is_special')
    search_fields = ('name', 'description')
    list_filter = ('sort', 'd2__d1', 'd2', 'is_hide', 'is_special')

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('sort', 'd2')


class ProjectAccountD3Inline(admin.TabularInline):
    model = ProjectAccountD3


@admin.register(ProjectAccountD2)
class ProjectAccountD2Admin(SuperUserImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'd1', 'code', 'name', 'description')
    list_display_links = ('code', 'name')
    list_select_related = ('d1',)
    list_filter = ('d1', 'd1__sorts')
    search_fields = ('name', 'description')
    inlines = (ProjectAccountD3Inline,)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('d1').distinct()


@admin.register(ProjectAccountD3)
class ProjectAccountD3Admin(SuperUserImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'sort', 'd2', 'code', 'is_payment', 'is_related_contract', 'name', 'description')
    list_display_links = ('code', 'name')
    list_select_related = ('sort', 'd2')
    list_editable = ('is_payment', 'is_related_contract', 'description')
    list_filter = ('d2__d1', 'sort', 'd2')
    search_fields = ('name', 'description')

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('sort', 'd2')


@admin.register(UserWidgetConfig)
class UserWidgetConfigAdmin(admin.ModelAdmin):
    list_display = ('id', 'user', 'version', 'created', 'updated')
    list_display_links = ('user',)
    list_select_related = ('user',)
    raw_id_fields = ('user',)
    search_fields = ('user__username', 'user__email', 'user__profile__name')

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('user')
        if request.user and request.user.is_superuser:
            return qs
        return qs.filter(user=request.user)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'user' and request.user and not request.user.is_superuser:
            kwargs['queryset'] = User.objects.filter(pk=request.user.pk)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if request.user and not request.user.is_superuser:
            obj.user = request.user
        super().save_model(request, obj, form, change)


@admin.register(CalendarSchedule)
class CalendarScheduleAdmin(SuperUserImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'title', 'all_day', 'start_date', 'end_date', 'creator', 'created')
    list_display_links = ('title',)
    list_select_related = ('creator',)
    raw_id_fields = ('creator',)
    list_filter = ('all_day', 'start_date', 'created')
    search_fields = ('title', 'creator__username', 'creator__email', 'creator__profile__name')

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('creator')
        if request.user and (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
            return qs
        return qs.filter(creator=request.user)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'creator' and request.user and not (
            request.user.is_superuser or getattr(request.user, 'work_manager', False)
        ):
            kwargs['queryset'] = User.objects.filter(pk=request.user.pk)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if request.user and not (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
            obj.creator = request.user
        super().save_model(request, obj, form, change)


@admin.register(WiseSaying)
class WiseSayingAdmin(SuperUserImportExportMixin, admin.ModelAdmin):
    list_display = ('pk', 'saying_ko', 'spoked_by')
    list_display_links = ('saying_ko',)
    search_fields = ('saying_ko', 'saying_en', 'spoked_by')


@admin.register(CompanyPhilosophy)
class CompanyPhilosophyAdmin(SuperUserImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'purpose_headline', 'mission_label', 'highlighted_value_no', 'is_active', 'updated_at')
    list_display_links = ('purpose_headline',)
    list_editable = ('highlighted_value_no', 'is_active')
    search_fields = ('purpose_label', 'purpose_title', 'purpose_headline', 'mission_label', 'mission_headline')
