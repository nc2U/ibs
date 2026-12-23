from datetime import date

from django.db.models import Q
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiTypes
from rest_framework import permissions, serializers, viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apiV1.permissions._utils import _parse_bounded_int
from apiV1.permissions.work_perms import ProjectPermission
from apiV1.views.work._common import get_accessible_issue_project_ids
from apiV1.views.work.issue import IssueFilter, build_issue_queryset
from work.models.issue import Issue
from work.models.meeting import Meeting


def _parse_iso_date(raw_val, param_name):
    if not raw_val:
        return None
    try:
        return date.fromisoformat(str(raw_val).strip()[:10])
    except ValueError:
        raise ValidationError({param_name: f'유효한 날짜 형식(YYYY-MM-DD)이 아닙니다: {raw_val}'})


def _parse_int_param(raw_val, param_name):
    if raw_val in (None, ''):
        return None
    parsed = _parse_bounded_int(raw_val)
    if parsed is None:
        raise ValidationError({param_name: f'유효한 정수 값이 아닙니다: {raw_val}'})
    return parsed


class CalendarEventStatusSerializer(serializers.Serializer):
    pk = serializers.IntegerField(allow_null=True)
    closed = serializers.BooleanField(allow_null=True)


class CalendarEventSerializer(serializers.Serializer):
    """캘린더 통합 이벤트(업무/회의) 응답 스키마"""
    id = serializers.CharField()
    type = serializers.ChoiceField(choices=('issue', 'meeting'))
    title = serializers.CharField()
    start = serializers.CharField(allow_null=True)
    end = serializers.CharField(required=False, allow_null=True)
    project = serializers.CharField(allow_null=True)
    status = CalendarEventStatusSerializer(required=False)
    expected_duration = serializers.CharField(required=False, allow_null=True)


class CalendarViewSet(viewsets.ViewSet):
    """캘린더 화면 전용 통합 이벤트 API ViewSet"""
    permission_classes = (permissions.IsAuthenticated, ProjectPermission)
    serializer_class = CalendarEventSerializer

    @property
    def required_permission(self):
        return 'calendar.read'

    @extend_schema(
        parameters=[
            OpenApiParameter('project', OpenApiTypes.STR, description='프로젝트 슬러그'),
            OpenApiParameter('start', OpenApiTypes.DATE, description='조회 시작일 (YYYY-MM-DD)'),
            OpenApiParameter('end', OpenApiTypes.DATE, description='조회 종료일 (YYYY-MM-DD)'),
            OpenApiParameter('event_type', OpenApiTypes.STR, enum=['all', 'issue', 'meeting'], default='all'),
        ],
        responses=CalendarEventSerializer(many=True),
    )
    def list(self, request):
        user = self.request.user
        project_slug = request.query_params.get('project') or request.query_params.get('project__slug')

        start_date = _parse_iso_date(request.query_params.get('start'), 'start')
        end_date = _parse_iso_date(request.query_params.get('end'), 'end')
        event_type = request.query_params.get('event_type', 'all')
        is_admin = user.is_superuser or getattr(user, 'work_manager', False)

        has_proj_status_filter = bool(
            request.query_params.get('project_status')
            or request.query_params.get('project_status__exclude')
        )
        events = []

        # ── 1. Issue 쿼리셋 ──
        if event_type in ('all', 'issue'):
            if has_proj_status_filter:
                issue_qs = Issue.objects.exclude(project__status='9')
            else:
                issue_qs = Issue.objects.filter(project__status='1')
            if project_slug:
                issue_qs = issue_qs.filter(project__slug=project_slug)

            issue_qs = build_issue_queryset(user, issue_qs)
            issue_qs = IssueFilter(request.GET, queryset=issue_qs, request=request).qs

            if start_date and end_date:
                issue_qs = issue_qs.filter(
                    (Q(due_date__gte=start_date) & Q(start_date__lt=end_date)) |
                    Q(due_date__isnull=True, start_date__gte=start_date, start_date__lt=end_date)
                )

            issue_data = issue_qs.select_related(
                'project', 'status', 'assigned_to', 'tracker'
            ).values(
                'pk', 'subject', 'start_date', 'due_date', 'is_private',
                'project__slug', 'tracker__name', 'assigned_to__username',
                'status__pk', 'status__closed', 'expected_duration',
            )

            for issue in issue_data:
                assignee_name = issue['assigned_to__username']
                assignee = f" ({assignee_name})" if assignee_name else ""
                events.append({
                    'id': str(issue['pk']),
                    'type': 'issue',
                    'title': f"[{issue['tracker__name']}] {issue['subject']}{assignee}",
                    'start': issue['start_date'],
                    'end': issue['due_date'],
                    'project': issue['project__slug'],
                    'status': {
                        'pk': issue['status__pk'],
                        'closed': issue['status__closed'],
                    },
                    'expected_duration': issue['expected_duration'],
                })

        # ── 2. Meeting 쿼리셋 ──
        if event_type in ('all', 'meeting'):
            if has_proj_status_filter:
                meeting_qs = Meeting.objects.exclude(project__status='9')
            else:
                meeting_qs = Meeting.objects.filter(project__status='1')
            if project_slug:
                meeting_qs = meeting_qs.filter(project__slug=project_slug)

            project__exclude = request.query_params.get('project__exclude')
            project__my_project = request.query_params.get('project__my_project')
            project__bookmark = request.query_params.get('project__bookmark')
            project_status = request.query_params.get('project_status')
            project_status__exclude = request.query_params.get('project_status__exclude')

            if project__exclude:
                meeting_qs = meeting_qs.exclude(project__slug=project__exclude)
            if project__my_project is not None and not is_admin:
                if str(project__my_project).lower() in ('true', '1'):
                    meeting_qs = meeting_qs.filter(project__members__user=user)
                elif str(project__my_project).lower() in ('false', '0'):
                    meeting_qs = meeting_qs.exclude(project__members__user=user)
            if project__bookmark is not None:
                if str(project__bookmark).lower() in ('true', '1'):
                    meeting_qs = meeting_qs.filter(project__bookmarked_by__user=user)
                elif str(project__bookmark).lower() in ('false', '0'):
                    meeting_qs = meeting_qs.exclude(project__bookmarked_by__user=user)
            if project_status:
                meeting_qs = meeting_qs.filter(project__status=project_status)
            if project_status__exclude:
                meeting_qs = meeting_qs.exclude(project__status=project_status__exclude)

            if not is_admin:
                accessible_ids = get_accessible_issue_project_ids(user, exclude_locked=True)
                meeting_qs = meeting_qs.filter(
                    Q(project_id__in=accessible_ids)
                    | Q(creator=user)
                    | Q(attendees=user)
                )

            meeting_status = request.query_params.get('meeting_status')
            meeting_status__exclude = request.query_params.get('meeting_status__exclude')
            meeting_category = _parse_int_param(request.query_params.get('meeting_category'), 'meeting_category')
            meeting_category__exclude = _parse_int_param(request.query_params.get('meeting_category__exclude'), 'meeting_category__exclude')
            meeting_attendees = _parse_int_param(request.query_params.get('meeting_attendees'), 'meeting_attendees')
            meeting_attendees__exclude = _parse_int_param(request.query_params.get('meeting_attendees__exclude'), 'meeting_attendees__exclude')
            meeting_creator = _parse_int_param(request.query_params.get('meeting_creator'), 'meeting_creator')
            meeting_creator__exclude = _parse_int_param(request.query_params.get('meeting_creator__exclude'), 'meeting_creator__exclude')
            meeting_search = request.query_params.get('meeting_search')
            meeting_search__exclude = request.query_params.get('meeting_search__exclude')
            meeting_date__gte = _parse_iso_date(request.query_params.get('meeting_date__gte'), 'meeting_date__gte')
            meeting_date__lte = _parse_iso_date(request.query_params.get('meeting_date__lte'), 'meeting_date__lte')
            meeting_date_exact = _parse_iso_date(request.query_params.get('meeting_date'), 'meeting_date')

            if meeting_status:
                meeting_qs = meeting_qs.filter(status=meeting_status)
            if meeting_status__exclude:
                meeting_qs = meeting_qs.exclude(status=meeting_status__exclude)
            if meeting_category is not None:
                meeting_qs = meeting_qs.filter(category=meeting_category)
            if meeting_category__exclude is not None:
                meeting_qs = meeting_qs.exclude(category=meeting_category__exclude)
            if meeting_attendees is not None:
                meeting_qs = meeting_qs.filter(attendees=meeting_attendees)
            if meeting_attendees__exclude is not None:
                meeting_qs = meeting_qs.exclude(attendees=meeting_attendees__exclude)
            if meeting_creator is not None:
                meeting_qs = meeting_qs.filter(creator=meeting_creator)
            if meeting_creator__exclude is not None:
                meeting_qs = meeting_qs.exclude(creator=meeting_creator__exclude)
            if meeting_search:
                meeting_qs = meeting_qs.filter(
                    Q(title__icontains=meeting_search) |
                    Q(agenda__icontains=meeting_search) |
                    Q(decisions__icontains=meeting_search)
                )
            if meeting_search__exclude:
                meeting_qs = meeting_qs.exclude(
                    Q(title__icontains=meeting_search__exclude) |
                    Q(agenda__icontains=meeting_search__exclude) |
                    Q(decisions__icontains=meeting_search__exclude)
                )
            if meeting_date_exact:
                meeting_qs = meeting_qs.filter(meeting_date__date=meeting_date_exact)
            if meeting_date__gte:
                meeting_qs = meeting_qs.filter(meeting_date__date__gte=meeting_date__gte)
            if meeting_date__lte:
                meeting_qs = meeting_qs.filter(meeting_date__date__lte=meeting_date__lte)

            if start_date and end_date:
                meeting_qs = meeting_qs.filter(
                    meeting_date__date__gte=start_date,
                    meeting_date__date__lt=end_date,
                )

            meeting_data = meeting_qs.distinct().select_related('project').values(
                'pk', 'title', 'meeting_date', 'project__slug'
            )

            for meeting in meeting_data:
                events.append({
                    'id': f"m-{meeting['pk']}",
                    'type': 'meeting',
                    'title': f"[회의] {meeting['title']}",
                    'start': meeting['meeting_date'].isoformat() if meeting['meeting_date'] else None,
                    'project': meeting['project__slug'],
                })

        return Response(events)
