from django.core.exceptions import PermissionDenied
from django.db.models import Q
from import_export import resources

from _excel.mixins import ExcelExportMixin
from apiV1.views.work._common import (
    get_accessible_issue_project_ids,
    get_effective_member_project_ids,
)
from work.models.project import IssueProject, Permission, Role


def is_work_global_admin(user) -> bool:
    return bool(
        user
        and user.is_authenticated
        and (user.is_superuser or getattr(user, 'work_manager', False))
    )


def is_work_superuser(user) -> bool:
    return bool(user and user.is_authenticated and user.is_superuser)


def has_any_perm_on_project(user, project, perm_codes: tuple[str, ...]) -> bool:
    if not user or not user.is_authenticated or project is None:
        return False
    if is_work_global_admin(user):
        return True
    if not perm_codes:
        return False
    user_perms = project.get_user_permissions(user)
    return any(code in user_perms for code in perm_codes)


def get_writable_project_ids(user, perm_codes: tuple[str, ...]) -> set[int]:
    if not user or not user.is_authenticated:
        return set()
    if is_work_global_admin(user):
        return set(IssueProject.objects.filter(status='1').values_list('pk', flat=True))
    if not perm_codes:
        return set()
    member_ids = get_effective_member_project_ids(user, exclude_locked=True)
    if not member_ids:
        return set()
    writable: set[int] = set()
    for proj in IssueProject.objects.filter(pk__in=member_ids, status='1'):
        if has_any_perm_on_project(user, proj, perm_codes):
            writable.add(proj.pk)
    return writable


def _extract_work_project(obj):
    if obj is None:
        return None
    if isinstance(obj, IssueProject):
        return obj
    if getattr(obj, 'project_id', None) is not None:
        return obj.project
    if getattr(obj, 'issue_id', None) is not None and obj.issue:
        return obj.issue.project
    if getattr(obj, 'meeting_id', None) is not None and obj.meeting:
        return obj.meeting.project
    if getattr(obj, 'news_id', None) is not None and obj.news:
        return obj.news.project
    if getattr(obj, 'source_id', None) is not None and obj.source:
        return obj.source.project
    return None


def _is_confidential_or_hq_role_qs(qs):
    return qs.exclude(Q(is_confidential=True) | Q(category='ibs_hq_manage'))


def _has_confidential_or_hq_role(member_obj) -> bool:
    if not member_obj or not member_obj.pk:
        return False
    return member_obj.roles.filter(
        Q(is_confidential=True) | Q(category='ibs_hq_manage')
    ).exists()


def scope_work_role_field(db_field, request, kwargs):
    if db_field.name in ('role', 'roles', 'allowed_roles') and not is_work_superuser(request.user):
        kwargs['queryset'] = _is_confidential_or_hq_role_qs(
            kwargs.get('queryset', Role.objects.all())
        )
    if db_field.name == 'permissions' and not is_work_superuser(request.user):
        kwargs['queryset'] = kwargs.get('queryset', Permission.objects.all()).exclude(
            Q(is_confidential=True) | Q(is_for_hq=True)
        )


class _WorkScopedResource(resources.ModelResource):
    """Export 시 엑셀/CSV 수식 인젝션 방어 공통 리소스"""

    def export_field(self, field, obj):
        val = super().export_field(field, obj)
        if isinstance(val, str):
            return ExcelExportMixin.sanitize_excel_cell(val)
        return val


def make_work_export_resource(model_cls):
    meta = type('Meta', (), {'model': model_cls})
    return type(f'{model_cls.__name__}Resource', (_WorkScopedResource,), {'Meta': meta})


class WorkImportExportGuardMixin:
    """Import는 슈퍼유저 전용으로 제한 (Export는 _WorkScopedResource로 수식 인젝션 방어)"""

    def has_import_permission(self, request):
        return is_work_superuser(request.user)


class WorkReadOnlyAdminMixin:
    """감사 로그 등 불변 모델용 읽기 전용 믹스인"""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class WorkGlobalConfigAdminMixin(WorkImportExportGuardMixin):
    """전역 기준정보(Tracker/IssueStatus/CodeIssuePriority/Workflow) 관리자 믹스인"""

    def has_add_permission(self, request):
        return super().has_add_permission(request) and is_work_global_admin(request.user)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and is_work_global_admin(request.user)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and is_work_global_admin(request.user)


class WorkScopedAdminMixin(WorkImportExportGuardMixin):
    """
    work 앱 Admin 공통 보안 믹스인:
    - 잠금보관(status='9') 워크스페이스는 기본 전면 제외 (IssueProjectAdmin만 관리자 잠금해제 허용)
    - 닫힘(status='2') 워크스페이스는 읽기 전용 (IssueProjectAdmin만 관리자 재오픈/삭제 허용)
    - 공개 워크스페이스라도 비멤버 쓰기 차단, 권한 코드 기반 쓰기/삭제 및 FK 스코핑 강제
    """

    project_lookup: str = 'project'
    allow_locked_for_admin: bool = False
    allow_closed_change_for_admin: bool = False
    allow_null_project_read: bool = False
    add_perms: tuple[str, ...] = ()
    change_perms: tuple[str, ...] = ()
    delete_perms: tuple[str, ...] = ()

    def _get_obj_project(self, obj):
        return _extract_work_project(obj)

    def _can_write_project(self, user, project, perm_codes: tuple[str, ...], for_delete: bool = False) -> bool:
        if not user or not user.is_authenticated:
            return False
        if project is None:
            return is_work_global_admin(user) and self.allow_null_project_read
        if project.status == '9':
            return self.allow_locked_for_admin and is_work_global_admin(user)
        if project.status == '2':
            return self.allow_closed_change_for_admin and is_work_global_admin(user)
        if is_work_global_admin(user):
            return True
        if project.pk not in get_effective_member_project_ids(user, exclude_locked=True):
            return False
        return has_any_perm_on_project(user, project, perm_codes)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        user = request.user
        if is_work_global_admin(user):
            if self.allow_locked_for_admin:
                return qs
            if self.project_lookup == '':
                return qs.exclude(status='9')
            return qs.exclude(**{f'{self.project_lookup}__status': '9'})

        accessible_ids = get_accessible_issue_project_ids(user, exclude_locked=True)
        if self.project_lookup == '':
            return qs.filter(pk__in=accessible_ids)
        cond = Q(**{f'{self.project_lookup}_id__in': accessible_ids})
        if self.allow_null_project_read:
            cond |= Q(**{f'{self.project_lookup}__isnull': True})
        return qs.filter(cond).distinct()

    def has_add_permission(self, request):
        if not super().has_add_permission(request):
            return False
        if is_work_global_admin(request.user):
            return True
        if not self.add_perms:
            return False
        return bool(get_writable_project_ids(request.user, self.add_perms))

    def has_change_permission(self, request, obj=None):
        if not super().has_change_permission(request, obj):
            return False
        if obj is None:
            return True
        proj = self._get_obj_project(obj)
        return self._can_write_project(request.user, proj, self.change_perms)

    def has_delete_permission(self, request, obj=None):
        if not super().has_delete_permission(request, obj):
            return False
        if obj is None:
            return True
        proj = self._get_obj_project(obj)
        return self._can_write_project(request.user, proj, self.delete_perms, for_delete=True)

    def _check_save_permission(self, request, obj, change):
        perms = self.change_perms if change else self.add_perms
        new_proj = self._get_obj_project(obj)
        if not self._can_write_project(request.user, new_proj, perms):
            raise PermissionDenied('닫힘/잠금 상태이거나 수정 권한이 없는 워크스페이스입니다.')
        if change and obj.pk:
            orig = self.model.objects.filter(pk=obj.pk).first()
            if orig is not None:
                orig_proj = self._get_obj_project(orig)
                if not self._can_write_project(request.user, orig_proj, perms):
                    raise PermissionDenied('원본 워크스페이스 데이터에 대한 수정 권한이 없습니다.')

    def save_model(self, request, obj, form, change):
        self._check_save_permission(request, obj, change)
        super().save_model(request, obj, form, change)

    def delete_model(self, request, obj):
        proj = self._get_obj_project(obj)
        if not self._can_write_project(request.user, proj, self.delete_perms, for_delete=True):
            raise PermissionDenied('닫힘/잠금 상태이거나 삭제 권한이 없는 워크스페이스입니다.')
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            proj = self._get_obj_project(obj)
            if not self._can_write_project(request.user, proj, self.delete_perms, for_delete=True):
                raise PermissionDenied('선택한 항목 중 닫힘/잠금 상태이거나 삭제 권한이 없는 워크스페이스가 포함되어 있습니다.')
        super().delete_queryset(request, queryset)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'project':
            base_qs = kwargs.get('queryset', IssueProject.objects.all())
            if is_work_global_admin(request.user):
                kwargs['queryset'] = base_qs.exclude(status__in=('2', '9'))
            else:
                writable_ids = get_writable_project_ids(
                    request.user, self.add_perms or self.change_perms
                )
                kwargs['queryset'] = base_qs.filter(pk__in=writable_ids, status='1')
        scope_work_role_field(db_field, request, kwargs)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        scope_work_role_field(db_field, request, kwargs)
        return super().formfield_for_manytomany(db_field, request, **kwargs)


class WorkInlinePermissionMixin:
    """부모 워크스페이스 상태('2'/'9') 및 권한에 따라 Inline 추가/변경/삭제를 통제하는 믹스인"""

    write_perms: tuple[str, ...] = ()

    def _can_edit_parent(self, request, obj) -> bool:
        if obj is None:
            return is_work_global_admin(request.user)
        proj = _extract_work_project(obj)
        if proj is None or proj.status in ('2', '9'):
            return False
        if is_work_global_admin(request.user):
            return True
        if proj.pk not in get_effective_member_project_ids(request.user, exclude_locked=True):
            return False
        return has_any_perm_on_project(request.user, proj, self.write_perms)

    def has_add_permission(self, request, obj=None):
        if not super().has_add_permission(request, obj):
            return False
        if obj is None:
            return is_work_global_admin(request.user)
        return self._can_edit_parent(request, obj)

    def has_change_permission(self, request, obj=None):
        if not super().has_change_permission(request, obj):
            return False
        if obj is None:
            return True
        return self._can_edit_parent(request, obj)

    def has_delete_permission(self, request, obj=None):
        if not super().has_delete_permission(request, obj):
            return False
        if obj is None:
            return True
        return self._can_edit_parent(request, obj)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        scope_work_role_field(db_field, request, kwargs)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        scope_work_role_field(db_field, request, kwargs)
        return super().formfield_for_manytomany(db_field, request, **kwargs)
