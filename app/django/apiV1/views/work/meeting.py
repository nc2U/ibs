import logging

from django.db.models import Prefetch, Q
from django_filters.rest_framework import (
    FilterSet, CharFilter, BooleanFilter, NumberFilter, DateFromToRangeFilter
)
from rest_framework import status, viewsets, permissions
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response

from apiV1.pagination import PageNumberPaginationTwenty
from apiV1.permissions._utils import _parse_bounded_int
from apiV1.permissions.work_perms import ProjectPermission, MeetingPermission
from apiV1.serializers.work.meeting import (
    MeetingCategorySerializer, MeetingSerializer, MeetingListSerializer, MeetingFileSerializer
)
from apiV1.views.work._common import _WorkModelErrorMixin, get_accessible_issue_project_ids
from work.models.meeting import MeetingCategory, Meeting, MeetingFile, MeetingLink


logger = logging.getLogger(__name__)


class MeetingCategoryFilter(FilterSet):
    project = CharFilter(method='filter_project', label='프로젝트 PK 또는 슬러그')
    project__slug = CharFilter(method='filter_project', label='프로젝트 슬러그')

    class Meta:
        model = MeetingCategory
        fields = ('project', 'project__slug')

    def filter_project(self, queryset, name, value):
        if not value:
            return queryset
        if str(value).isdigit():
            pk = _parse_bounded_int(value)
            if pk is None:
                return queryset.filter(project__isnull=True)
            return queryset.filter(Q(project__isnull=True) | Q(project_id=pk))
        return queryset.filter(Q(project__isnull=True) | Q(project__slug=value))


class MeetingCategoryViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = MeetingCategory.objects.exclude(project__status='9')
    serializer_class = MeetingCategorySerializer
    permission_classes = (permissions.IsAuthenticated, ProjectPermission)
    filterset_class = MeetingCategoryFilter
    ordering_fields = ('id', 'project', 'name', 'order')

    @property
    def required_permission(self):
        mapping = {
            'create': 'project.update',
            'update': 'project.update',
            'partial_update': 'project.update',
            'destroy': 'project.update'
        }
        return mapping.get(self.action, None)

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset()
        if user.is_superuser or getattr(user, 'work_manager', False):
            base_qs = queryset
        else:
            accessible_ids = get_accessible_issue_project_ids(user, exclude_locked=True)
            base_qs = queryset.filter(
                Q(project__isnull=True) | Q(project_id__in=accessible_ids)
            ).distinct()
        return base_qs.select_related('project').order_by('order', 'id')


class MeetingFilter(FilterSet):
    project__slug = CharFilter(field_name='project__slug', label='프로젝트')
    project__search = CharFilter(field_name='project__slug', label='프로젝트-검색')
    project__exclude = CharFilter(field_name='project__slug', exclude=True, label='프로젝트-제외')
    status__exclude = CharFilter(field_name='status', exclude=True, label='상태-제외')
    category__exclude = NumberFilter(field_name='category', exclude=True, label='카테고리-제외')
    creator__exclude = NumberFilter(field_name='creator__pk', exclude=True, label='작성자-제외')
    attendees__exclude = NumberFilter(field_name='attendees__pk', exclude=True, label='참석자-제외')
    meeting_date = DateFromToRangeFilter(field_name='meeting_date__date', label='회의 일시 범위')
    created = DateFromToRangeFilter(field_name='created__date', label='등록일 범위')
    creator = NumberFilter(field_name='creator__pk', label='작성자')
    attendees = NumberFilter(field_name='attendees__pk', label='참석자')
    is_confirmed = BooleanFilter(field_name='is_confirmed', label='확정 여부')
    search = CharFilter(method='search_filter', label='검색어(제목/의제/내용/결정사항)')
    title = CharFilter(field_name='title', lookup_expr='icontains', label='제목-포함')
    title__exclude = CharFilter(field_name='title', lookup_expr='icontains', exclude=True, label='제목-제외')
    agenda = CharFilter(field_name='agenda', lookup_expr='icontains', label='의제-포함')
    agenda__exclude = CharFilter(field_name='agenda', lookup_expr='icontains', exclude=True, label='의제-제외')
    content = CharFilter(field_name='content', lookup_expr='icontains', label='내용-포함')
    content__exclude = CharFilter(field_name='content', lookup_expr='icontains', exclude=True, label='내용-제외')
    decisions = CharFilter(field_name='decisions', lookup_expr='icontains', label='결정사항-포함')
    decisions__exclude = CharFilter(field_name='decisions', lookup_expr='icontains', exclude=True, label='결정사항-제외')

    project__my_project = BooleanFilter(method='filter_my_project', label='내 프로젝트 회의 여부')
    project__bookmark = BooleanFilter(method='filter_bookmark', label='북마크 프로젝트 회의 여부')
    project_status = CharFilter(field_name='project__status', lookup_expr='exact', label='프로젝트상태-일치')
    project_status__exclude = CharFilter(field_name='project__status', exclude=True, label='프로젝트상태-제외')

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
        model = Meeting
        fields = (
            'project', 'project__slug', 'project__exclude', 'category', 'category__exclude',
            'status', 'status__exclude', 'is_confirmed',
            'creator', 'creator__exclude', 'attendees', 'attendees__exclude',
            'meeting_date', 'created', 'search',
            'title', 'title__exclude', 'agenda', 'agenda__exclude',
            'content', 'content__exclude', 'decisions', 'decisions__exclude',
            'project__my_project', 'project__bookmark',
            'project_status', 'project_status__exclude',
        )

    @staticmethod
    def search_filter(queryset, name, value):
        return queryset.filter(
            Q(title__icontains=value)
            | Q(agenda__icontains=value)
            | Q(content__icontains=value)
            | Q(decisions__icontains=value)
        ).distinct()


class MeetingViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = Meeting.objects.all()
    serializer_class = MeetingSerializer
    permission_classes = (permissions.IsAuthenticated, MeetingPermission)
    pagination_class = PageNumberPaginationTwenty
    filterset_class = MeetingFilter
    ordering_fields = ('id', 'meeting_date', 'status', 'is_confirmed', 'title', 'created', 'updated')

    def get_serializer_class(self):
        if self.action == 'list':
            return MeetingListSerializer
        return MeetingSerializer

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().exclude(project__status='9')

        if user.is_superuser or getattr(user, 'work_manager', False):
            base_qs = queryset
        else:
            accessible_ids = get_accessible_issue_project_ids(user, exclude_locked=True)
            base_qs = queryset.filter(
                Q(project_id__in=accessible_ids)
                | Q(creator=user)
                | Q(attendees=user)
            ).distinct()

        from apiV1.views.work.issue import build_issue_queryset
        from work.models.issue import Issue

        visible_issues_qs = build_issue_queryset(
            user, Issue.objects.select_related('assigned_to', 'project', 'status')
        )
        issues_prefetch = Prefetch('issues', queryset=visible_issues_qs)
        files_prefetch = Prefetch('files', queryset=MeetingFile.objects.select_related('creator'))
        links_prefetch = Prefetch('links', queryset=MeetingLink.objects.select_related('creator'))

        base_qs = base_qs.select_related('project', 'category__project', 'creator', 'updater')
        if self.action == 'list':
            return base_qs.prefetch_related('attendees', issues_prefetch)
        return base_qs.prefetch_related('attendees', files_prefetch, links_prefetch, issues_prefetch)

    @property
    def required_permission(self):
        mapping = {  # 매핑 로직 정의
            'list': 'meeting.read',
            'retrieve': 'meeting.read',
            'create': 'meeting.create',
            'update': ('meeting.update', 'meeting.edit_confirmed'),
            'partial_update': ('meeting.update', 'meeting.edit_confirmed'),
            'destroy': ('meeting.delete', 'meeting.edit_confirmed'),
            'confirm': 'meeting.confirm',
            'ai_summarize': 'meeting.create',
        }
        # 정의되지 않은 액션에 대해 기본 권한 반환
        return mapping.get(self.action, None)

    @action(detail=False, methods=['post'], url_path='ai-summarize')
    def ai_summarize(self, request):
        """회의 음성 녹음 파일 기반 AI 회의록 구조화 추출 (50MB/오디오 MIME 검증)"""
        from work.services.meeting_ai_service import (
            ALLOWED_AUDIO_MIME_TYPES,
            MAX_AUDIO_FILE_SIZE,
            summarize_meeting_audio,
        )

        audio_file = request.FILES.get('audio')
        if not audio_file:
            raise ValidationError({'audio': '음성 녹음 파일(audio)이 전송되지 않았습니다.'})

        file_size = getattr(audio_file, 'size', 0) or 0
        if file_size > MAX_AUDIO_FILE_SIZE:
            raise ValidationError({'audio': '음성 파일 크기는 50MB를 초과할 수 없습니다.'})

        mime_type = (audio_file.content_type or 'audio/webm').split(';', 1)[0].strip().lower()
        if 'octet-stream' in mime_type:
            name_lower = (audio_file.name or '').lower()
            if name_lower.endswith('.m4a'):
                mime_type = 'audio/mp4'
            elif name_lower.endswith('.mp3'):
                mime_type = 'audio/mp3'
            elif name_lower.endswith('.wav'):
                mime_type = 'audio/wav'
            elif name_lower.endswith('.ogg'):
                mime_type = 'audio/ogg'
            else:
                mime_type = 'audio/webm'

        if mime_type not in ALLOWED_AUDIO_MIME_TYPES:
            raise ValidationError({'audio': f'허용되지 않는 음성 파일 형식({mime_type})입니다.'})

        try:
            audio_bytes = audio_file.read(MAX_AUDIO_FILE_SIZE + 1)
            if len(audio_bytes) > MAX_AUDIO_FILE_SIZE:
                raise ValidationError({'audio': '음성 파일 크기는 50MB를 초과할 수 없습니다.'})
            summary_result = summarize_meeting_audio(audio_bytes, mime_type=mime_type)
            return Response(summary_result)
        except ValidationError:
            raise
        except ValueError as exc:
            logger.warning('AI 회의록 생성 입력 검증 오류: %s', exc)
            raise ValidationError({'audio': '음성 파일 처리 중 오류가 발생했습니다. 파일 형식과 내용을 확인해주세요.'})
        except RuntimeError:
            logger.exception('AI 회의록 생성 중 외부 API 오류가 발생했습니다.')
            return Response(
                {'detail': 'AI 회의록 생성 중 외부 서비스 오류가 발생했습니다.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except Exception:
            logger.exception('AI 회의록 생성 중 내부 오류가 발생했습니다.')
            raise APIException('AI 회의록 생성 중 오류가 발생했습니다.')
        finally:
            if hasattr(audio_file, 'close'):
                audio_file.close()

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        instance = self.get_object()

        if instance.status != '2':
            from rest_framework.exceptions import ValidationError
            raise ValidationError('회의 상태가 종료 상태인 경우에만 확정할 수 있습니다.')

        # 토글: 확정 여부 반전
        instance.is_confirmed = not instance.is_confirmed
        instance.updater = request.user
        instance.save()

        return Response({'is_confirmed': instance.is_confirmed})

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)

    def perform_update(self, serializer):
        serializer.save(updater=self.request.user)


class MeetingFileViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = MeetingFile.objects.all()
    serializer_class = MeetingFileSerializer
    permission_classes = (permissions.IsAuthenticated, MeetingPermission)
    ordering_fields = ('id', 'meeting', 'file_name', 'file_size', 'created')

    @property
    def required_permission(self):
        mapping = {
            'create': 'meeting.update',
            'update': 'meeting.update',
            'partial_update': 'meeting.update',
            'destroy': 'meeting.update'
        }
        return mapping.get(self.action, None)

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().exclude(meeting__project__status='9')

        # 1. 슈퍼유저나 work_manager는 전체 조회 가능
        if user.is_superuser or getattr(user, 'work_manager', False):
            base_qs = queryset
        else:
            # 2. 공개 프로젝트 OR 사용자가 멤버인 프로젝트 OR 회의 작성자/참석자의 회의 파일만 조회
            base_qs = queryset.filter(
                Q(meeting__project__is_public=True)
                | Q(meeting__project__members__user=user)
                | Q(meeting__creator=user)
                | Q(meeting__attendees=user)
            ).distinct()

        # 3. 성능 최적화
        return base_qs.select_related('meeting__project', 'creator')

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)
