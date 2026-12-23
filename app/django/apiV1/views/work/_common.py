from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import DataError, IntegrityError, transaction
from django.db.models import ProtectedError
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from work.models.project import IssueProject, Member


class _WorkModelErrorMixin:
    """모델/DB 예외(ValidationError, DataError, IntegrityError, ProtectedError)를 400/409 JSON으로 변환"""

    protected_error_detail = '참조 중인 하위 데이터가 존재하여 삭제할 수 없습니다.'

    @staticmethod
    def _save_with_error_handling(serializer, **kwargs):
        try:
            with transaction.atomic():
                return serializer.save(**kwargs)
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        except (DataError, IntegrityError):
            raise ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})

    def perform_create(self, serializer):
        return self._save_with_error_handling(serializer)

    def perform_update(self, serializer):
        return self._save_with_error_handling(serializer)

    def handle_exception(self, exc):
        if isinstance(exc, ProtectedError):
            return Response(
                {'detail': self.protected_error_detail},
                status=status.HTTP_409_CONFLICT,
            )
        if isinstance(exc, DjangoValidationError):
            exc = ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        elif isinstance(exc, (DataError, IntegrityError)):
            exc = ValidationError({'detail': '요청 데이터가 유효하지 않거나 중복되었습니다.'})
        return super().handle_exception(exc)


def get_effective_member_project_ids(user, exclude_locked: bool = True) -> set[int]:
    """
    사용자가 직접 멤버이거나 is_inherit_members=True 상속 체인으로 멤버 자격을 얻은
    IssueProject PK 집합을 최소 쿼리로 계산합니다.
    """
    if not user or not user.is_authenticated:
        return set()

    direct_ids = set(Member.objects.filter(user=user).values_list('project_id', flat=True))
    if not direct_ids:
        return set()

    rows = list(
        IssueProject.objects.values_list('pk', 'parent_id', 'is_inherit_members', 'status')
    )
    children_map: dict[int, list[tuple[int, bool]]] = {}
    status_map: dict[int, str] = {}
    for pk, parent_id, is_inherit, proj_status in rows:
        status_map[pk] = proj_status
        if parent_id is not None and is_inherit:
            children_map.setdefault(parent_id, []).append((pk, True))

    result = set(direct_ids)
    stack = list(direct_ids)
    while stack:
        curr_id = stack.pop()
        for child_id, _ in children_map.get(curr_id, ()):
            if child_id not in result:
                result.add(child_id)
                stack.append(child_id)

    if exclude_locked:
        result = {pid for pid in result if status_map.get(pid) != '9'}
    return result


def get_accessible_issue_project_ids(user, exclude_locked: bool = True) -> set[int]:
    """공개 워크스페이스 + (상속 포함) 멤버 워크스페이스 PK 집합 반환"""
    if not user or not user.is_authenticated:
        return set()
    qs = IssueProject.objects.all()
    if exclude_locked:
        qs = qs.exclude(status='9')
    if user.is_superuser or getattr(user, 'work_manager', False):
        return set(qs.values_list('pk', flat=True))
    public_ids = set(qs.filter(is_public=True).values_list('pk', flat=True))
    return public_ids | get_effective_member_project_ids(user, exclude_locked=exclude_locked)


def can_user_read_issue(user, issue) -> bool:
    """개별 Issue 열람 가능 여부 (비공개 업무 및 상속 멤버 포함)"""
    if not user or not user.is_authenticated or not issue:
        return False
    if user.is_superuser or getattr(user, 'work_manager', False):
        return issue.project.status != '9'
    project = issue.project
    if not project or project.status == '9':
        return False
    is_own = issue.creator_id == user.pk or issue.assigned_to_id == user.pk
    role_attrs = project.get_user_role_attributes(user)
    issue_visible = role_attrs.get('issue_visible', 'NOP')
    user_perms = project.get_user_permissions(user)

    if issue.is_private:
        return (
            issue_visible == 'ALL'
            or 'issue.private' in user_perms
            or ('issue.own_private' in user_perms and is_own)
            or is_own
        )
    if project.is_public:
        return True
    if issue_visible in ('ALL', 'PUB'):
        return True
    return is_own
