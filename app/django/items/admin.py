from django.contrib import admin, messages
from django.contrib.admin import SimpleListFilter
from django.utils.html import format_html
from import_export.admin import ImportExportMixin

from apiV1.permissions._utils import get_project_ids_with_permission
from .models import (
    UnitType, UnitFloorType, KeyUnit, BuildingUnit, HouseUnit, OptionItem,
    is_safe_css_color,
)


def _filter_items_admin_queryset(qs, request, project_lookup: str = 'project_id'):
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return qs.none()
    if user.is_superuser or getattr(user, 'work_manager', False):
        return qs
    accessible_ids = get_project_ids_with_permission(user, 'contract.read')
    return qs.filter(**{f'{project_lookup}__in': accessible_ids})


class SuperUserImportExportMixin(ImportExportMixin):
    """세대·타입 마스터 일괄 import/export는 최고관리자(is_superuser)에게만 허용"""

    def has_import_permission(self, request):
        return bool(request.user and request.user.is_superuser)

    def has_export_permission(self, request):
        return bool(request.user and request.user.is_superuser)


class ItemsProjectScopeAdminMixin:
    """비관리자 Admin 스태프의 FK/M2M 폼 선택 범위를 권한 보유 프로젝트로 제한"""

    def _restrict_project_field_queryset(self, db_field, request, kwargs):
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            if db_field.related_model is not None:
                kwargs['queryset'] = db_field.related_model.objects.none()
            return
        if user.is_superuser or getattr(user, 'work_manager', False):
            return
        accessible_ids = get_project_ids_with_permission(user, 'contract.read')
        if db_field.name == 'project':
            kwargs['queryset'] = db_field.related_model.objects.filter(pk__in=accessible_ids)
        elif db_field.name in ('unit_type', 'floor_type', 'building_unit', 'key_unit', 'types'):
            kwargs['queryset'] = db_field.related_model.objects.filter(project_id__in=accessible_ids)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        self._restrict_project_field_queryset(db_field, request, kwargs)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        self._restrict_project_field_queryset(db_field, request, kwargs)
        return super().formfield_for_manytomany(db_field, request, **kwargs)


class UnitTypeAdmin(SuperUserImportExportMixin, ItemsProjectScopeAdminMixin, admin.ModelAdmin):
    # form = UnitTypeForm
    list_display = (
        'id', 'project', 'main_or_sub', 'name', 'sort', 'styled_color',
        'actual_area', 'supply_area', 'contract_area', 'average_price', 'num_unit')
    list_display_links = ('project', 'name',)
    list_editable = ('main_or_sub', 'sort', 'actual_area', 'supply_area',
                     'contract_area', 'average_price', 'num_unit')
    list_filter = ('project',)
    search_fields = ('name',)
    list_select_related = ('project',)

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('project')
        return _filter_items_admin_queryset(qs, request)

    def styled_color(self, obj):
        safe_color = obj.color.strip() if is_safe_css_color(obj.color) else '#cccccc'
        return format_html('<div style="width:15px; background:{};">&nbsp;</div>', safe_color)

    styled_color.short_description = '타입색상'


class UnitFloorTypeAdmin(SuperUserImportExportMixin, ItemsProjectScopeAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'sort', 'start_floor', 'end_floor', 'extra_cond', 'alias_name')
    list_display_links = ('project',)
    list_editable = ('sort', 'start_floor', 'end_floor', 'extra_cond', 'alias_name')
    list_filter = ('project', 'sort')
    search_fields = ('alias_name',)
    list_select_related = ('project',)

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('project')
        return _filter_items_admin_queryset(qs, request)


class HasContractFilter(SimpleListFilter):
    title = 'contract 연결 여부'
    parameter_name = 'contract_isnull'

    def lookups(self, request, model_admin):
        return (
            ('ok', 'contract 있음'),
            ('no', 'contract 없음'),
        )

    def queryset(self, request, queryset):
        value = self.value()
        if value == 'ok':
            return queryset.filter(contract__isnull=False)
        elif value == 'no':
            return queryset.filter(contract__isnull=True)
        return queryset


class KeyUnitAdmin(SuperUserImportExportMixin, ItemsProjectScopeAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'unit_code', 'unit_type', 'contract')
    search_fields = ('unit_code',)
    list_display_links = ('project', 'unit_code',)
    list_filter = ('project', 'unit_type', HasContractFilter)
    list_select_related = ('project', 'unit_type', 'contract')

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('project', 'unit_type', 'contract')
        return _filter_items_admin_queryset(qs, request)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and hasattr(obj, 'contract') and obj.contract is not None:
            return False
        return super().has_delete_permission(request, obj)

    def delete_queryset(self, request, queryset):
        if queryset.filter(contract__isnull=False).exists():
            self.message_user(request, '계약이 체결된 계약 유닛이 포함되어 삭제할 수 없습니다.', level=messages.ERROR)
            return
        super().delete_queryset(request, queryset)


class BuildingUnitAdmin(SuperUserImportExportMixin, ItemsProjectScopeAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'name')
    list_display_links = ('project',)
    list_editable = ('name',)
    list_filter = ('project',)
    search_fields = ('name',)
    list_select_related = ('project',)

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('project')
        return _filter_items_admin_queryset(qs, request)


class HouseUnitAdmin(SuperUserImportExportMixin, ItemsProjectScopeAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'key_unit', 'unit_type', 'building_unit', 'name',
                    'floor_type', 'bldg_line', 'floor_no', 'is_hold', 'hold_reason')
    search_fields = ('name', 'building_unit__name', 'key_unit__unit_code', 'hold_reason')
    list_display_links = ('building_unit', 'name')
    list_filter = ('building_unit__project', 'unit_type', 'building_unit',
                   'bldg_line', 'floor_type', 'is_hold')
    raw_id_fields = ('key_unit',)
    list_select_related = ('building_unit__project', 'unit_type', 'building_unit', 'floor_type', 'key_unit')

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related(
            'building_unit__project', 'unit_type', 'building_unit', 'floor_type', 'key_unit'
        )
        return _filter_items_admin_queryset(qs, request, project_lookup='building_unit__project_id')

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.key_unit_id and hasattr(obj.key_unit, 'contract') and obj.key_unit.contract is not None:
            return False
        return super().has_delete_permission(request, obj)

    def delete_queryset(self, request, queryset):
        if queryset.filter(key_unit__contract__isnull=False).exists():
            self.message_user(request, '계약이 체결된 세대(호수)가 포함되어 삭제할 수 없습니다.', level=messages.ERROR)
            return
        super().delete_queryset(request, queryset)


class OptionItemAdmin(SuperUserImportExportMixin, ItemsProjectScopeAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'opt_code', 'opt_name', 'opt_desc',
                    'opt_maker', 'opt_price', 'opt_deposit', 'opt_balance')
    search_fields = ('opt_code', 'opt_name', 'opt_desc', 'opt_maker')
    list_display_links = ('opt_code', 'opt_name')
    list_editable = ('opt_desc', 'opt_maker', 'opt_price', 'opt_deposit', 'opt_balance')
    list_filter = ('project', 'types')
    filter_horizontal = ('types',)
    list_select_related = ('project',)

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('project').prefetch_related('types')
        return _filter_items_admin_queryset(qs, request).distinct()


admin.site.register(UnitType, UnitTypeAdmin)
admin.site.register(UnitFloorType, UnitFloorTypeAdmin)
admin.site.register(KeyUnit, KeyUnitAdmin)
admin.site.register(BuildingUnit, BuildingUnitAdmin)
admin.site.register(HouseUnit, HouseUnitAdmin)
admin.site.register(OptionItem, OptionItemAdmin)
