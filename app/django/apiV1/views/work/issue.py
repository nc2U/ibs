from datetime import date

from django.db import transaction
from django.db.models import Count, F, Prefetch, Q
from django_filters.rest_framework import BooleanFilter, CharFilter, FilterSet, NumberFilter
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apiV1.pagination import PageNumberPaginationOneHundred, PageNumberPaginationTwenty
from apiV1.permissions._utils import _parse_bounded_int
from apiV1.permissions.auth_perms import IsWorkManagerReadOnly, permissions
from apiV1.permissions.work_perms import (
    IssueCommentPermission,
    IssuePermission,
    IssueRelationPermission,
    ProjectPermission,
)
from apiV1.serializers.work import (
    CodeIssuePrioritySerializer,
    IssueCategorySerializer,
    IssueCommentSerializer,
    IssueCountByMemberSerializer,
    IssueCountByTrackerSerializer,
    IssueFileSerializer,
    IssueRelationSerializer,
    IssueStatusSerializer,
    TrackerSerializer,
    WorkflowSerializer,
)
from apiV1.serializers.work.issue import IssueListSerializer, IssueSerializer
from apiV1.views.work._common import (
    _WorkModelErrorMixin,
    get_accessible_issue_project_ids,
    get_effective_member_project_ids,
)
from work.models import (
    CodeIssuePriority,
    Issue,
    IssueCategory,
    IssueComment,
    IssueFile,
    IssueProject,
    IssueRelation,
    IssueStatus,
    Tracker,
    Workflow,
)
from work.models.issue import IssueLink
from work.models.logging import IssueLogEntry
from work.models.project import Member, Role


def _safe_date_filter(queryset, lookup, value):
    if not value:
        return queryset
    try:
        parsed = date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return queryset.none()
    return queryset.filter(**{lookup: parsed})


def _safe_date_between(queryset, field, value):
    try:
        start, end = str(value).split(',', 1)
        if start.strip():
            queryset = queryset.filter(**{f'{field}__gte': date.fromisoformat(start.strip()[:10])})
        if end.strip():
            queryset = queryset.filter(**{f'{field}__lte': date.fromisoformat(end.strip()[:10])})
        return queryset
    except ValueError:
        return queryset.none()


def _user_private_comment_project_ids(user) -> set[int]:
    if not user or not user.is_authenticated:
        return set()
    pids = set()
    for m in Member.objects.filter(user=user).prefetch_related('roles__permissions'):
        if any(
            p.code == 'issue.private_comment_read'
            for r in m.roles.all()
            for p in r.permissions.all()
        ):
            pids.add(m.project_id)
    return pids


class IssueFilter(FilterSet):
    status__exclude = CharFilter(field_name='status', exclude=True, label='사용여부-제외')
    project__exclude = CharFilter(field_name='project__slug', exclude=True, label='프로젝트-제외')
    project__search = CharFilter(field_name='project__slug', label='프로젝트-검색')
    sub_project = NumberFilter(method='dummy_filter', label='하위프로젝트-일치')
    sub_project__exclude = NumberFilter(method='dummy_filter', label='하위프로젝트-제외')
    sub_project__isnull = CharFilter(method='dummy_filter', label='하위프로젝트-유무')
    tracker__exclude = CharFilter(field_name='tracker', exclude=True, label='유형-제외')
    priority__exclude = CharFilter(field_name='priority', exclude=True, label='우선순위-제외')
    category__exclude = CharFilter(field_name='category', exclude=True, label='범주-제외')
    category__isnull = BooleanFilter(field_name='category', lookup_expr='isnull', label='범주-유무')
    watcher = NumberFilter(method='filter_watcher', label='업무관람자-일치')
    watcher__exclude = NumberFilter(method='filter_watcher_exclude', label='업무관람자-제외')
    creator__exclude = CharFilter(field_name='creator', exclude=True, label='작성자-제외')
    assigned_to__exclude = CharFilter(field_name='assigned_to', exclude=True, label='담당자-제외')
    assigned_to__isnull = BooleanFilter(field_name='assigned_to', lookup_expr='isnull', label='담당자-유무')
    fixed_version__exclude = CharFilter(field_name='fixed_version', exclude=True, label='목표단계-제외')
    fixed_version__isnull = BooleanFilter(field_name='fixed_version', lookup_expr='isnull', label='목표단계-유무')
    updater = NumberFilter(method='filter_updater', label='수정자')
    updater__exclude = NumberFilter(method='filter_updater_exclude', label='수정자-제외')
    last_updater = NumberFilter(field_name='updater', lookup_expr='exact', label='최근수정자-일치')
    last_updater__exclude = NumberFilter(field_name='updater', exclude=True, label='최근수정자-제외')
    subject = CharFilter(field_name='subject', lookup_expr='icontains', label='제목')
    subject__exclude = CharFilter(field_name='subject', lookup_expr='icontains', exclude=True, label='제목-제외')
    description = CharFilter(field_name='description', lookup_expr='icontains', label='설명')
    description__exclude = CharFilter(field_name='description', lookup_expr='icontains', exclude=True, label='설명-제외')
    comment = CharFilter(method='filter_comment', label='댓글')
    comment__exclude = CharFilter(method='filter_comment_exclude', label='댓글-제외')
    any_searchable = CharFilter(method='filter_any_searchable', label='전체내용-검색')
    any_searchable__exclude = CharFilter(method='filter_any_searchable_exclude', label='전체내용-제외')
    file = CharFilter(field_name='files__file_name', lookup_expr='icontains', label='파일명')
    file__exclude = CharFilter(field_name='files__file_name', lookup_expr='icontains', exclude=True, label='파일명-제외')
    file_desc = CharFilter(field_name='files__description', lookup_expr='icontains', label='파일설명')
    file_desc__exclude = CharFilter(field_name='files__description', lookup_expr='icontains', exclude=True,
                                    label='파일설명-제외')
    creator_role = CharFilter(method='filter_creator_role', label='등록자역할')
    creator_role__exclude = CharFilter(method='filter_creator_role_exclude', label='등록자역할-제외')
    assignee_role = CharFilter(method='filter_assignee_role', label='담당자역할')
    assignee_role__exclude = CharFilter(method='filter_assignee_role_exclude', label='담당자역할-제외')

    version_date = CharFilter(method='filter_version_date', label='목표단계완료일자-일치')
    version_date__gte = CharFilter(method='filter_version_date_gte', label='목표단계완료일자-이후')
    version_date__lte = CharFilter(method='filter_version_date_lte', label='목표단계완료일자-이전')
    version_date__between = CharFilter(method='filter_version_date_between', label='목표단계완료일자-범위')
    version_date__isnull = BooleanFilter(field_name='fixed_version__effective_date', lookup_expr='isnull',
                                         label='목표단계완료일자-유무')

    version_status = CharFilter(field_name='fixed_version__status', lookup_expr='exact', label='목표단계상태-일치')
    version_status__exclude = CharFilter(field_name='fixed_version__status', exclude=True, label='목표단계상태-제외')

    project_status = CharFilter(field_name='project__status', lookup_expr='exact', label='프로젝트상태-일치')
    project_status__exclude = CharFilter(field_name='project__status', exclude=True, label='프로젝트상태-제외')

    created = CharFilter(method='filter_created_date', label='등록일-일치')
    created__gte = CharFilter(method='filter_created_gte', label='등록일-이후')
    created__lte = CharFilter(method='filter_created_lte', label='등록일-이전')
    created__between = CharFilter(method='filter_created_between', label='등록일-범위')

    updated = CharFilter(method='filter_updated_date', label='변경일-일치')
    updated__gte = CharFilter(method='filter_updated_gte', label='변경일-이후')
    updated__lte = CharFilter(method='filter_updated_lte', label='변경일-이전')
    updated__between = CharFilter(method='filter_updated_between', label='변경일-범위')

    start_date = CharFilter(method='filter_start_date', label='시작일자-일치')
    start_date__gte = CharFilter(method='filter_start_date_gte', label='시작일자-이후')
    start_date__lte = CharFilter(method='filter_start_date_lte', label='시작일자-이전')
    start_date__between = CharFilter(method='filter_start_date_between', label='시작일자-범위')

    due_date = CharFilter(method='filter_due_date', label='완료기한-일치')
    due_date__gte = CharFilter(method='filter_due_date_gte', label='완료기한-이후')
    due_date__lte = CharFilter(method='filter_due_date_lte', label='완료기한-이전')
    due_date__between = CharFilter(method='filter_due_date_between', label='완료기한-범위')
    due_date__isnull = BooleanFilter(field_name='due_date', lookup_expr='isnull', label='완료기한-유무')

    id = NumberFilter(field_name='id', lookup_expr='exact', label='ID-일치')
    id__gte = NumberFilter(field_name='id', lookup_expr='gte', label='ID-이상')
    id__lte = NumberFilter(field_name='id', lookup_expr='lte', label='ID-이하')
    id__between = CharFilter(method='filter_id_between', label='ID-범위 (예: 10,20)')
    id__any = CharFilter(method='filter_id_any', label='ID-모두보기')

    done_ratio = NumberFilter(field_name='done_ratio', lookup_expr='exact', label='진척도-일치')
    done_ratio__gte = NumberFilter(field_name='done_ratio', lookup_expr='gte', label='진척도-이상')
    done_ratio__lte = NumberFilter(field_name='done_ratio', lookup_expr='lte', label='진척도-이하')
    done_ratio__between = CharFilter(method='filter_done_ratio_between', label='진척도-범위 (예: 10,20)')
    done_ratio__isnull = BooleanFilter(field_name='done_ratio', lookup_expr='isnull', label='진척도-유무')

    parent_issue = NumberFilter(field_name='parent', lookup_expr='exact', label='상위업무-일치')
    parent_issue__exclude = NumberFilter(field_name='parent', exclude=True, label='상위업무-제외')
    parent_issue__contains = CharFilter(field_name='parent__subject', lookup_expr='icontains', label='상위업무-제목포함')
    parent_issue__isnull = BooleanFilter(field_name='parent', lookup_expr='isnull', label='상위업무-유무')

    parent = NumberFilter(method='filter_sub_issue', label='하위업무-일치')
    parent__exclude = NumberFilter(method='filter_sub_issue_exclude', label='하위업무-제외')
    parent__contains = CharFilter(field_name='issue_set__subject', lookup_expr='icontains', label='하위업무-제목포함')
    parent__isnull = BooleanFilter(field_name='issue_set', lookup_expr='isnull', label='하위업무-유무')
    follows_issue = NumberFilter(method='filter_follows', label='선행업무-검색')
    follows_issue__exclude = NumberFilter(method='filter_follows_exclude', label='선행업무-제외')
    follows_issue__isnull = BooleanFilter(field_name='incoming_relation', lookup_expr='isnull', label='선행업무-유무')
    precedes_issue = NumberFilter(method='filter_precedes', label='후속업무-검색')
    precedes_issue__exclude = NumberFilter(method='filter_precedes_exclude', label='후속업무-제외')
    precedes_issue__isnull = BooleanFilter(field_name='outgoing_relations', lookup_expr='isnull', label='후속업무-유무')

    project__my_project = BooleanFilter(method='filter_my_project', label='내 프로젝트 업무 여부')
    project__bookmark = BooleanFilter(method='filter_bookmark', label='북마크 프로젝트 업무 여부')
    my_issue = BooleanFilter(method='filter_my_issue', label='내 업무 여부')

    def filter_my_issue(self, queryset, name, value):
        if self.request and self.request.user.is_authenticated:
            user = self.request.user
            if value:
                return queryset.filter(Q(assigned_to=user) | Q(creator=user, assigned_to__isnull=True))
            else:
                return queryset.exclude(Q(assigned_to=user) | Q(creator=user, assigned_to__isnull=True))
        return queryset

    def filter_my_project(self, queryset, name, value):
        if self.request and self.request.user.is_authenticated:
            user = self.request.user
            if user.is_superuser or getattr(user, 'work_manager', False):
                return queryset
            if value:
                return queryset.filter(project__members__user=user)
            else:
                return queryset.exclude(project__members__user=user)
        return queryset

    def filter_bookmark(self, queryset, name, value):
        if self.request and self.request.user.is_authenticated:
            user = self.request.user
            if value:
                return queryset.filter(project__bookmarked_by__user=user)
            else:
                return queryset.exclude(project__bookmarked_by__user=user)
        return queryset

    class Meta:
        model = Issue
        fields = ('project__slug', 'sub_project', 'sub_project__exclude', 'sub_project__isnull', 'status__closed',
                  'status', 'tracker', 'priority', 'category', 'category__exclude', 'category__isnull',
                  'creator', 'assigned_to', 'fixed_version', 'id', 'id__gte', 'id__lte', 'id__between', 'id__any',
                  'done_ratio', 'done_ratio__gte', 'done_ratio__lte', 'done_ratio__between', 'done_ratio__isnull',
                  'parent', 'parent__exclude', 'parent__contains', 'parent__isnull',
                  'parent_issue', 'parent_issue__exclude', 'parent_issue__contains', 'parent_issue__isnull',
                  'precedes_issue', 'precedes_issue__exclude', 'precedes_issue__isnull', 'follows_issue',
                  'follows_issue__exclude', 'follows_issue__isnull', 'project__my_project', 'project__bookmark', 'my_issue', 'is_private',
                  'watcher', 'watcher__exclude', 'updater', 'updater__exclude', 'last_updater', 'last_updater__exclude',
                  'subject', 'subject__exclude', 'description', 'description__exclude', 'comment', 'comment__exclude',
                  'any_searchable', 'any_searchable__exclude',
                  'file', 'file__exclude', 'file_desc', 'file_desc__exclude',
                  'creator_role', 'creator_role__exclude', 'assignee_role', 'assignee_role__exclude',
                  'version_date', 'version_date__gte', 'version_date__lte', 'version_date__between',
                  'version_date__isnull',
                  'version_status', 'version_status__exclude',
                  'project_status', 'project_status__exclude',
                  'created', 'created__gte', 'created__lte', 'created__between',
                  'updated', 'updated__gte', 'updated__lte', 'updated__between',
                  'start_date', 'start_date__gte', 'start_date__lte', 'start_date__between',
                  'due_date', 'due_date__gte', 'due_date__lte', 'due_date__between', 'due_date__isnull')

    @staticmethod
    def filter_id_between(queryset, name, value):
        try:
            s_raw, e_raw = str(value).split(',', 1)
            start = _parse_bounded_int(s_raw)
            end = _parse_bounded_int(e_raw)
            if start is None or end is None:
                return queryset.none()
            return queryset.filter(id__range=(start, end))
        except (ValueError, AttributeError):
            return queryset.none()

    @staticmethod
    def filter_id_any(queryset, name, value):
        return queryset

    @staticmethod
    def filter_done_ratio_between(queryset, name, value):
        try:
            s_raw, e_raw = str(value).split(',', 1)
            start = _parse_bounded_int(s_raw)
            end = _parse_bounded_int(e_raw)
            if start is None or end is None:
                return queryset.none()
            return queryset.filter(done_ratio__range=(start, end))
        except (ValueError, AttributeError):
            return queryset.none()

    def _visible_comment_q(self, value):
        user = self.request.user if self.request else None
        base_q = Q(comments__content__icontains=value)
        if not user or not user.is_authenticated:
            return base_q & Q(comments__is_private=False)
        if user.is_superuser or getattr(user, 'work_manager', False):
            return base_q
        priv_pids = _user_private_comment_project_ids(user)
        vis_q = Q(comments__is_private=False) | Q(comments__creator=user)
        if priv_pids:
            vis_q |= Q(project_id__in=priv_pids)
        return base_q & vis_q

    def filter_comment(self, queryset, name, value):
        if not value:
            return queryset
        return queryset.filter(self._visible_comment_q(value)).distinct()

    def filter_comment_exclude(self, queryset, name, value):
        if not value:
            return queryset
        return queryset.exclude(pk__in=queryset.filter(self._visible_comment_q(value)).values('pk'))

    def filter_watcher(self, queryset, name, value):
        if value is None:
            return queryset
        user = self.request.user if self.request else None
        if not user or not user.is_authenticated:
            return queryset.none()
        if user.is_superuser or getattr(user, 'work_manager', False) or int(value) == user.pk:
            return queryset.filter(watchers=value)
        allowed_pids = [
            m.project_id
            for m in Member.objects.filter(user=user).prefetch_related('roles__permissions')
            if any(p.code == 'issue.watcher_read' for r in m.roles.all() for p in r.permissions.all())
        ]
        return queryset.filter(watchers=value).filter(
            Q(project_id__in=allowed_pids) | Q(creator=user) | Q(assigned_to=user)
        ).distinct()

    def filter_watcher_exclude(self, queryset, name, value):
        if value is None:
            return queryset
        matched = self.filter_watcher(queryset, name, value).values('pk')
        return queryset.exclude(pk__in=matched)

    @staticmethod
    def filter_sub_issue(queryset, name, value):
        return queryset.filter(issue_set=value).distinct()

    @staticmethod
    def filter_sub_issue_exclude(queryset, name, value):
        return queryset.exclude(issue_set=value).distinct()

    @staticmethod
    def filter_precedes(queryset, name, value):
        # 내가 선행하는 업무들 (내가 source이므로, 대상 target_id들을 찾음)
        pks = IssueRelation.objects.filter(source_id=value).values_list('target_id', flat=True)
        return queryset.filter(pk__in=pks)

    @staticmethod
    def filter_precedes_exclude(queryset, name, value):
        pks = IssueRelation.objects.filter(source_id=value).values_list('target_id', flat=True)
        return queryset.exclude(pk__in=pks)

    @staticmethod
    def filter_follows(queryset, name, value):
        # 내가 후속하는 업무들 (내가 target이므로, 대상 source_id들을 찾음)
        pks = IssueRelation.objects.filter(target_id=value).values_list('source_id', flat=True)
        return queryset.filter(pk__in=pks)

    @staticmethod
    def filter_follows_exclude(queryset, name, value):
        pks = IssueRelation.objects.filter(target_id=value).values_list('source_id', flat=True)
        return queryset.exclude(pk__in=pks)

    @staticmethod
    def filter_updater(queryset, name, value):
        if value:
            # 수정(Updated) 혹은 댓글(Comment)을 작성한 사람
            pks = IssueLogEntry.objects.filter(
                creator_id=value,
                action__in=['Updated', 'Comment']
            ).values_list('issue_id', flat=True)
            return queryset.filter(pk__in=pks)
        return queryset

    @staticmethod
    def filter_updater_exclude(queryset, name, value):
        if value:
            pks = IssueLogEntry.objects.filter(
                creator_id=value,
                action__in=['Updated', 'Comment']
            ).values_list('issue_id', flat=True)
            return queryset.exclude(pk__in=pks)
        return queryset

    def filter_any_searchable(self, queryset, name, value):
        if value:
            comment_q = self._visible_comment_q(value)
            return queryset.filter(
                Q(subject__icontains=value) |
                Q(description__icontains=value) |
                comment_q
            ).distinct()
        return queryset

    def filter_any_searchable_exclude(self, queryset, name, value):
        if value:
            comment_q = self._visible_comment_q(value)
            matched = queryset.filter(
                Q(subject__icontains=value) |
                Q(description__icontains=value) |
                comment_q
            ).values('pk')
            return queryset.exclude(pk__in=matched)
        return queryset

    @staticmethod
    def filter_created_date(queryset, name, value):
        return _safe_date_filter(queryset, 'created__date', value)

    @staticmethod
    def filter_created_gte(queryset, name, value):
        return _safe_date_filter(queryset, 'created__date__gte', value)

    @staticmethod
    def filter_created_lte(queryset, name, value):
        return _safe_date_filter(queryset, 'created__date__lte', value)

    @staticmethod
    def filter_created_between(queryset, name, value):
        return _safe_date_between(queryset, 'created__date', value)

    @staticmethod
    def filter_updated_date(queryset, name, value):
        return _safe_date_filter(queryset, 'updated__date', value)

    @staticmethod
    def filter_updated_gte(queryset, name, value):
        return _safe_date_filter(queryset, 'updated__date__gte', value)

    @staticmethod
    def filter_updated_lte(queryset, name, value):
        return _safe_date_filter(queryset, 'updated__date__lte', value)

    @staticmethod
    def filter_updated_between(queryset, name, value):
        return _safe_date_between(queryset, 'updated__date', value)

    @staticmethod
    def filter_start_date(queryset, name, value):
        return _safe_date_filter(queryset, 'start_date', value)

    @staticmethod
    def filter_start_date_gte(queryset, name, value):
        return _safe_date_filter(queryset, 'start_date__gte', value)

    @staticmethod
    def filter_start_date_lte(queryset, name, value):
        return _safe_date_filter(queryset, 'start_date__lte', value)

    @staticmethod
    def filter_start_date_between(queryset, name, value):
        return _safe_date_between(queryset, 'start_date', value)

    @staticmethod
    def filter_due_date(queryset, name, value):
        return _safe_date_filter(queryset, 'due_date', value)

    @staticmethod
    def filter_due_date_gte(queryset, name, value):
        return _safe_date_filter(queryset, 'due_date__gte', value)

    @staticmethod
    def filter_due_date_lte(queryset, name, value):
        return _safe_date_filter(queryset, 'due_date__lte', value)

    @staticmethod
    def filter_due_date_between(queryset, name, value):
        return _safe_date_between(queryset, 'due_date', value)

    @staticmethod
    def filter_creator_role(queryset, name, value):
        role_id = _parse_bounded_int(value)
        if role_id is None:
            return queryset.none()
        return queryset.filter(
            project__members__user=F('creator'),
            project__members__roles=role_id,
        ).distinct()

    @staticmethod
    def filter_creator_role_exclude(queryset, name, value):
        role_id = _parse_bounded_int(value)
        if role_id is None:
            return queryset
        matching_ids = queryset.filter(
            project__members__user=F('creator'),
            project__members__roles=role_id,
        ).values_list('id', flat=True)
        return queryset.exclude(id__in=matching_ids)

    @staticmethod
    def filter_assignee_role(queryset, name, value):
        role_id = _parse_bounded_int(value)
        if role_id is None:
            return queryset.none()
        return queryset.filter(
            project__members__user=F('assigned_to'),
            project__members__roles=role_id,
        ).distinct()

    @staticmethod
    def filter_assignee_role_exclude(queryset, name, value):
        role_id = _parse_bounded_int(value)
        if role_id is None:
            return queryset
        matching_ids = queryset.filter(
            project__members__user=F('assigned_to'),
            project__members__roles=role_id,
        ).values_list('id', flat=True)
        return queryset.exclude(id__in=matching_ids)

    @staticmethod
    def filter_version_date(queryset, name, value):
        return _safe_date_filter(queryset, 'fixed_version__effective_date', value)

    @staticmethod
    def filter_version_date_gte(queryset, name, value):
        return _safe_date_filter(queryset, 'fixed_version__effective_date__gte', value)

    @staticmethod
    def filter_version_date_lte(queryset, name, value):
        return _safe_date_filter(queryset, 'fixed_version__effective_date__lte', value)

    @staticmethod
    def filter_version_date_between(queryset, name, value):
        return _safe_date_between(queryset, 'fixed_version__effective_date', value)

    @staticmethod
    def dummy_filter(queryset, name, value):
        return queryset

    def filter_queryset(self, queryset):
        for name, value in self.form.cleaned_data.items():
            if name == 'project__slug' and value:
                try:
                    project = IssueProject.objects.get(slug=value)
                    descendants_slugs = list(project.get_descendants().values_list('slug', flat=True))

                    sub_project_val = self.form.cleaned_data.get('sub_project')
                    sub_project_exclude_val = self.form.cleaned_data.get('sub_project__exclude')
                    sub_project_isnull_val = self.form.cleaned_data.get('sub_project__isnull')

                    if sub_project_isnull_val == '1':  # 없음 (Only main project)
                        queryset = queryset.filter(project__slug=project.slug)
                    elif sub_project_val:  # 이다 (Specific sub-project)
                        queryset = queryset.filter(project_id=sub_project_val)
                    elif sub_project_exclude_val:  # 아니다 (Exclude specific sub-project)
                        queryset = queryset.filter(project__slug__in=[project.slug] + descendants_slugs).exclude(
                            project_id=sub_project_exclude_val)
                    else:  # 모두 (Default)
                        slugs = [project.slug] + descendants_slugs
                        queryset = queryset.filter(project__slug__in=slugs)
                except IssueProject.DoesNotExist:
                    return queryset.none()
            elif value is not None and name not in ['project__slug', 'sub_project', 'sub_project__exclude',
                                                    'sub_project__isnull']:
                queryset = self.filters[name].filter(queryset, value)

        return queryset


def build_issue_queryset(user, base_qs=None):
    """
    사용자 권한에 따른 Issue 쿼리셋을 반환하는 공용 빌더.
    IssueViewSet.get_queryset() 및 SearchViewSet 검색에서 공통 사용.
    """
    if base_qs is None:
        base_qs = Issue.objects.all()

    # 잠금보관(status='9') 프로젝트의 이슈는 전역 목록에서 제외
    base_qs = base_qs.exclude(project__status='9')

    if getattr(user, 'work_manager', False) or user.is_superuser:
        return base_qs

    user_members = Member.objects.filter(user=user).prefetch_related('roles__permissions')
    member_all_pids, member_pub_pids, private_pids = [], [], []
    issue_visibility_order = {'ALL': 3, 'PUB': 2, 'PRI': 1, 'NOP': 0}

    for member in user_members:
        best_visible, has_private_perm = 'NOP', False
        for role in member.roles.all():
            if issue_visibility_order.get(role.issue_visible, 0) > issue_visibility_order.get(best_visible, 0):
                best_visible = role.issue_visible
            for perm in role.permissions.all():
                if perm.code == 'issue.private':
                    has_private_perm = True
        if best_visible == 'ALL':
            member_all_pids.append(member.project_id)
        elif best_visible == 'PUB':
            member_pub_pids.append(member.project_id)
        if has_private_perm:
            private_pids.append(member.project_id)

    try:
        non_member_visible = Role.objects.filter(pk=2).values_list('issue_visible', flat=True).first() or 'NOP'
    except Exception:
        non_member_visible = 'NOP'

    q_expr = Q(creator=user) | Q(assigned_to=user)
    if member_all_pids:
        q_expr |= Q(project_id__in=member_all_pids)
    # [H-3] 공개 이슈 열람 멤버(PUB) 및 비공개 이슈 권한 멤버(private_pids) 누락 필터 보강
    if member_pub_pids:
        q_expr |= Q(project_id__in=member_pub_pids, is_private=False)
    if private_pids:
        q_expr |= Q(project_id__in=private_pids, is_private=True)
    if non_member_visible == 'ALL':
        q_expr |= Q(project__is_public=True)
    elif non_member_visible == 'PUB':
        q_expr |= Q(project__is_public=True, is_private=False)

    return base_qs.filter(q_expr).distinct()


class IssueViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = Issue.objects.all()
    serializer_class = IssueSerializer
    permission_classes = (permissions.IsAuthenticated, IssuePermission)
    pagination_class = PageNumberPaginationTwenty
    filterset_class = IssueFilter
    ordering_fields = (
        'id', 'subject', 'start_date', 'due_date', 'done_ratio',
        'status', 'priority', 'tracker', 'created', 'updated', 'closed',
    )

    def get_serializer_class(self):
        if self.action == 'list':
            return IssueListSerializer
        return IssueSerializer

    @property
    def required_permission(self):
        if self.action == 'partial_update':
            req_keys = set(self.request.data.keys()) if hasattr(self.request, 'data') and hasattr(self.request.data, 'keys') else set()
            if req_keys and req_keys <= {'watchers', 'add_watchers', 'del_watcher'}:
                return ('issue.update', 'issue.own_update', 'issue.watcher_create', 'issue.watcher_delete', 'issue.read')
        mapping = {
            'list': 'issue.read',
            'retrieve': 'issue.read',
            'create': ('issue.create', 'issue.copy'),
            'update': 'issue.update',
            'partial_update': 'issue.update',
            'destroy': 'issue.delete',
            'toggle_private': 'issue.private',
            'toggle_watch': 'issue.read',
        }
        return mapping.get(self.action, None)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def toggle_private(self, request, pk=None):
        issue = self.get_object()
        issue.is_private = not issue.is_private
        issue.save()
        return Response({'is_private': issue.is_private})

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def toggle_watch(self, request, pk=None):
        issue = self.get_object()
        user = request.user

        if issue.watchers.filter(pk=user.pk).exists():
            issue.watchers.remove(user)
        else:
            issue.watchers.add(user)

        serializer = self.get_serializer(issue)
        return Response(serializer.data)

    def get_queryset(self):
        base_qs = Issue.objects.all().select_related(
            'project', 'status', 'creator', 'updater', 'assigned_to',
            'tracker', 'fixed_version', 'parent__tracker', 'meeting'
        ).prefetch_related('watchers')
        if self.action != 'list':
            base_qs = base_qs.prefetch_related(
                Prefetch('files', queryset=IssueFile.objects.select_related('creator')),
                Prefetch('links', queryset=IssueLink.objects.select_related('creator')),
            )
        return build_issue_queryset(self.request.user, base_qs)

    def filter_queryset(self, queryset):
        if self.request and self.request.user and self.request.user.is_authenticated:
            user_pk = str(self.request.user.pk)
            q_params_mutable = self.request.query_params._mutable
            self.request.query_params._mutable = True
            for key in ['watcher', 'watcher__exclude', 'creator', 'creator__exclude', 'assigned_to',
                        'assigned_to__exclude', 'updater', 'updater__exclude', 'last_updater', 'last_updater__exclude']:
                val = self.request.query_params.get(key)
                if val == 'me':
                    self.request.query_params[key] = user_pk
            self.request.query_params._mutable = q_params_mutable
        return super().filter_queryset(queryset)

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)

    def perform_update(self, serializer):
        serializer.save(updater=self.request.user)


class IssueCountByMemberView(APIView):
    permission_classes = (permissions.IsAuthenticated,)
    serializer_class = IssueCountByMemberSerializer

    @extend_schema(
        parameters=[
            OpenApiParameter('user', OpenApiTypes.INT, description='조회할 사용자 ID (생략 시 요청자 본인)'),
        ],
        responses=IssueCountByMemberSerializer,
    )
    def get(self, request, *args, **kwargs):
        user_param = request.query_params.get('user', None)
        if user_param is not None and str(user_param).strip() != '':
            parsed_user = _parse_bounded_int(user_param)
            if parsed_user is None:
                return Response({'user': '유효한 사용자 ID가 아닙니다.'}, status=400)
            target_user = parsed_user
        else:
            target_user = request.user

        # Count issues using a single aggregate query (사용중인 프로젝트 project__status='1' 및 RLS 기준)
        base_qs = build_issue_queryset(request.user, Issue.objects.filter(project__status='1'))
        counts = base_qs.aggregate(
            open_charged=Count('id', filter=Q(assigned_to=target_user, status__closed=False)),
            closed_charged=Count('id', filter=Q(assigned_to=target_user, status__closed=True)),
            open_created=Count('id', filter=Q(creator=target_user, status__closed=False)),
            closed_created=Count('id', filter=Q(creator=target_user, status__closed=True)),
        )
        open_charged = counts['open_charged']
        closed_charged = counts['closed_charged']
        all_charged = open_charged + closed_charged

        open_created = counts['open_created']
        closed_created = counts['closed_created']
        all_created = open_created + closed_created

        summary_data = {
            'open_charged': open_charged,
            'closed_charged': closed_charged,
            'all_charged': all_charged,
            'open_created': open_created,
            'closed_created': closed_created,
            'all_created': all_created
        }

        serializer = IssueCountByMemberSerializer(summary_data)
        return Response(serializer.data)


class IssueRelationViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = IssueRelation.objects.all()
    serializer_class = IssueRelationSerializer
    permission_classes = (permissions.IsAuthenticated, IssueRelationPermission)
    pagination_class = PageNumberPaginationTwenty
    filterset_fields = ('source',)
    ordering_fields = ('id', 'source', 'target', 'delay')

    @property
    def required_permission(self):
        mapping = {
            'create': 'issue.rel_manage',
            'update': 'issue.rel_manage',
            'partial_update': 'issue.rel_manage',
            'destroy': 'issue.rel_manage'
        }
        return mapping.get(self.action, None)

    def get_queryset(self):
        user = self.request.user
        queryset = (
            super().get_queryset()
            .exclude(source__project__status='9')
            .exclude(target__project__status='9')
            .select_related('source', 'target')
            .order_by('id')
        )
        if user.is_superuser or getattr(user, 'work_manager', False):
            return queryset
        accessible_issues = build_issue_queryset(user)
        return queryset.filter(source__in=accessible_issues, target__in=accessible_issues).distinct()

    def perform_create(self, serializer):
        self._save_with_error_handling(serializer, creator=self.request.user)

    def perform_update(self, serializer):
        self._save_with_error_handling(serializer)

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        return super().destroy(request, *args, **kwargs)


class IssueFileViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = IssueFile.objects.all()
    serializer_class = IssueFileSerializer
    permission_classes = (permissions.IsAuthenticated, IssuePermission)
    pagination_class = PageNumberPaginationTwenty
    search_fields = ('id',)
    ordering_fields = ('id', 'issue', 'file_name', 'file_size', 'created')

    @property
    def required_permission(self):
        mapping = {
            'create': 'issue.update',
            'update': 'issue.update',
            'partial_update': 'issue.update',
            'destroy': 'issue.update'
        }
        return mapping.get(self.action, None)

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().exclude(issue__project__status='9').select_related('issue', 'creator').order_by('id')
        if user.is_superuser or getattr(user, 'work_manager', False):
            return queryset
        accessible_issues = build_issue_queryset(user)
        return queryset.filter(issue__in=accessible_issues).distinct()

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)


def build_issue_comment_queryset(user, base_qs=None):
    """
    사용자 권한 및 비공개 업무/비공개 댓글 가시성에 따른 IssueComment 쿼리셋 빌더.
    IssueCommentViewSet, IssueLogEntryViewSet, ActivityLogEntryViewSet, SearchViewSet에서 공통 사용.
    """
    if base_qs is None:
        base_qs = IssueComment.objects.all()

    base_qs = base_qs.exclude(issue__project__status='9')

    if getattr(user, 'work_manager', False) or user.is_superuser:
        return base_qs

    accessible_issues = build_issue_queryset(user)

    user_members = Member.objects.filter(user=user).prefetch_related('roles__permissions')
    private_comment_read_pids = [
        member.project_id
        for member in user_members
        if any(
            perm.code == 'issue.private_comment_read'
            for role in member.roles.all()
            for perm in role.permissions.all()
        )
    ]

    try:
        non_member_role = Role.objects.prefetch_related('permissions').get(pk=2)
        non_member_private_read = any(
            perm.code == 'issue.private_comment_read' for perm in non_member_role.permissions.all()
        )
    except Role.DoesNotExist:
        non_member_private_read = False

    comment_q = Q(is_private=False) | Q(creator=user)
    if private_comment_read_pids:
        comment_q |= Q(issue__project_id__in=private_comment_read_pids)
    if non_member_private_read:
        comment_q |= Q(issue__project__is_public=True)

    return base_qs.filter(issue__in=accessible_issues).filter(comment_q).distinct()


class IssueCommentViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = IssueComment.objects.all()
    serializer_class = IssueCommentSerializer
    permission_classes = (permissions.IsAuthenticated, IssueCommentPermission)
    pagination_class = PageNumberPaginationTwenty
    filterset_fields = ('issue', 'creator')
    search_fields = ('id',)
    ordering_fields = ('id', 'issue', 'created', 'updated')

    @property
    def required_permission(self):
        mapping = {
            'list': 'issue.read',
            'retrieve': 'issue.read',
            'create': 'issue.comment_create',
            'update': 'issue.comment_update',
            'partial_update': 'issue.comment_update',
            'destroy': 'issue.comment_update'
        }
        return mapping.get(self.action, None)

    def get_queryset(self):
        base_qs = IssueComment.objects.select_related('issue__project', 'creator')
        return build_issue_comment_queryset(self.request.user, base_qs)

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)


class TrackerViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = Tracker.objects.select_related('default_status', 'creator').prefetch_related('projects')
    serializer_class = TrackerSerializer
    permission_classes = (permissions.IsAuthenticated, IsWorkManagerReadOnly)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('projects',)
    ordering_fields = ('id', 'name', 'order', 'created', 'updated')

    def perform_create(self, serializer):
        self._save_with_error_handling(serializer, creator=self.request.user)


class IssueCategoryViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = IssueCategory.objects.all()
    serializer_class = IssueCategorySerializer
    permission_classes = (permissions.IsAuthenticated, ProjectPermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('project__slug',)
    ordering_fields = ('id', 'project', 'name')

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().exclude(project__status='9').select_related('project', 'assigned_to')
        if user.is_superuser or getattr(user, 'work_manager', False):
            return queryset
        accessible_ids = get_accessible_issue_project_ids(user, exclude_locked=True)
        return queryset.filter(project_id__in=accessible_ids).distinct()

    @property
    def required_permission(self):
        mapping = {
            'list': 'issue.read',
            'retrieve': 'issue.read',
            'create': 'issue.category_manage',
            'update': 'issue.category_manage',
            'partial_update': 'issue.category_manage',
            'destroy': 'issue.category_manage'
        }
        return mapping.get(self.action, None)


class IssueCountByTrackerViewSet(viewsets.ReadOnlyModelViewSet):
    """유형별 업무 집계 (읽기 전용 - 전역 Tracker 변조/삭제 방지)"""
    queryset = Tracker.objects.all()
    serializer_class = IssueCountByTrackerSerializer
    permission_classes = (permissions.IsAuthenticated,)
    pagination_class = PageNumberPaginationTwenty
    filterset_fields = ('projects',)
    ordering_fields = ('id', 'name', 'order')

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        project_param = self.request.query_params.get('projects')
        filter_kwargs = {'issue__project__status__in': ('1', '2')}
        if project_param:
            project = None
            if str(project_param).isdigit():
                pk = _parse_bounded_int(project_param)
                if pk is not None:
                    project = IssueProject.objects.exclude(status='9').filter(pk=pk).first()
            else:
                project = IssueProject.objects.exclude(status='9').filter(slug=project_param).first()
            if not project:
                return qs.none()
            slugs = [project.slug] + list(
                project.get_descendants().exclude(status='9').values_list('slug', flat=True)
            )
            filter_kwargs['issue__project__slug__in'] = slugs

        if user and user.is_authenticated and not (user.is_superuser or getattr(user, 'work_manager', False)):
            filter_kwargs['issue__in'] = build_issue_queryset(user)

        return qs.annotate(
            open_issues_count=Count('issue', filter=Q(issue__status__closed=False, **filter_kwargs), distinct=True),
            closed_issues_count=Count('issue', filter=Q(issue__status__closed=True, **filter_kwargs), distinct=True),
        ).order_by('order', 'id')

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['request'] = self.request
        return context


class IssueStatusViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = IssueStatus.objects.select_related('creator')
    serializer_class = IssueStatusSerializer
    permission_classes = (IsWorkManagerReadOnly,)
    pagination_class = PageNumberPaginationTwenty
    search_fields = ('id',)
    ordering_fields = ('id', 'name', 'order', 'closed')

    def perform_create(self, serializer):
        self._save_with_error_handling(serializer, creator=self.request.user)


class WorkflowViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = Workflow.objects.select_related('role', 'tracker', 'old_status').prefetch_related('new_statuses').order_by('id')
    serializer_class = WorkflowSerializer
    permission_classes = (IsWorkManagerReadOnly,)
    ordering_fields = ('id', 'role', 'tracker', 'old_status')


class CodeIssuePriorityViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = CodeIssuePriority.objects.select_related('creator')
    serializer_class = CodeIssuePrioritySerializer
    permission_classes = (IsWorkManagerReadOnly,)
    pagination_class = PageNumberPaginationTwenty
    search_fields = ('id',)
    ordering_fields = ('id', 'name', 'order', 'active', 'default')

    def perform_create(self, serializer):
        self._save_with_error_handling(serializer, creator=self.request.user)
