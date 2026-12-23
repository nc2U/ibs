import json
import logging
from urllib.parse import urlparse

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from _utils.file_service import FileService
from accounts.models import User
from apiV1.permissions._utils import _parse_bounded_int
from apiV1.serializers.accounts import SimpleUserSerializer
from apiV1.serializers.work.project import SimpleIssueProjectSerializer, TrackerInIssueProjectSerializer
from work.models.issue import (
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
    validate_work_upload_file,
)
from work.models.meeting import Meeting
from work.models.project import IssueProject, Member, ProjectSubscription, Version


logger = logging.getLogger(__name__)


def _validate_safe_http_url(raw_url: str) -> str:
    url = str(raw_url).strip()
    if not url:
        return ''
    parsed = urlparse(url)
    if not parsed.scheme:
        if ':' in url.split('/')[0]:
            raise serializers.ValidationError({'links': '허용되지 않는 URL 스킴입니다. http:// 또는 https:// 링크만 등록할 수 있습니다.'})
        url = f'https://{url}'
        parsed = urlparse(url)
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
        raise serializers.ValidationError({'links': '유효한 http:// 또는 https:// URL만 등록할 수 있습니다.'})
    return url


class MeetingInIssueSerializer(serializers.ModelSerializer):
    class Meta:
        model = Meeting
        fields = ('pk', 'title')


class IssueStatusInIssueSerializer(serializers.ModelSerializer):
    class Meta:
        model = IssueStatus
        fields = ('pk', 'name', 'closed')


class CodePriorityInIssueSerializer(serializers.ModelSerializer):
    class Meta:
        model = CodeIssuePriority
        fields = ('pk', 'name')


class VersionInIssueSerializer(serializers.ModelSerializer):
    class Meta:
        model = Version
        fields = ('pk', 'name', 'description')


class IssueFileInIssueSerializer(serializers.ModelSerializer):
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = IssueFile
        fields = ('pk', 'file', 'file_name', 'file_type', 'file_size', 'description', 'created', 'creator')


class IssueLinkInIssueSerializer(serializers.ModelSerializer):
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = IssueLink
        fields = ('pk', 'link', 'name', 'hit', 'created', 'creator')


class SimpleIssueInIssueSerializer(serializers.ModelSerializer):
    tracker = serializers.SlugRelatedField(slug_field='name', read_only=True)

    class Meta:
        model = Issue
        fields = ('pk', 'tracker', 'subject', 'is_private')


class IssueInIssueSerializer(serializers.ModelSerializer):
    project = SimpleIssueProjectSerializer(read_only=True)
    tracker = TrackerInIssueProjectSerializer(read_only=True)
    watchers = SimpleUserSerializer(many=True, read_only=True)
    status = serializers.SlugRelatedField(slug_field='name', read_only=True)
    status_pk = serializers.IntegerField(source='status_id', read_only=True)
    assigned_to = SimpleUserSerializer(read_only=True)
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = Issue
        fields = ('pk', 'project', 'subject', 'tracker', 'status', 'status_pk', 'assigned_to', 'creator',
                  'priority', 'watchers', 'start_date', 'due_date', 'done_ratio', 'closed')


class IssueRelationInIssueSerializer(serializers.ModelSerializer):
    issue = IssueInIssueSerializer(source='target', read_only=True)

    class Meta:
        model = IssueRelation
        fields = ('pk', 'issue', 'delay')


class IssueRelationIncomingSerializer(serializers.ModelSerializer):
    issue = IssueInIssueSerializer(source='source', read_only=True)

    class Meta:
        model = IssueRelation
        fields = ('pk', 'issue', 'delay')


class IssueListSerializer(serializers.ModelSerializer):
    project = SimpleIssueProjectSerializer(read_only=True)
    tracker = TrackerInIssueProjectSerializer(read_only=True)
    status = IssueStatusInIssueSerializer(read_only=True)
    priority = CodePriorityInIssueSerializer(read_only=True)
    fixed_version = VersionInIssueSerializer(read_only=True)
    parent = SimpleIssueInIssueSerializer(read_only=True)
    assigned_to = SimpleUserSerializer(read_only=True)
    watchers = SimpleUserSerializer(many=True, read_only=True)
    meeting_desc = MeetingInIssueSerializer(source='meeting', read_only=True)
    creator = SimpleUserSerializer(read_only=True)
    updater = SimpleUserSerializer(read_only=True)
    expected_duration_display = serializers.CharField(source='get_expected_duration_display', read_only=True)

    class Meta:
        model = Issue
        fields = ('pk', 'project', 'tracker', 'status', 'priority', 'subject',
                  'category', 'fixed_version', 'assigned_to', 'parent', 'watchers', 'is_private',
                  'expected_duration', 'expected_duration_display', 'start_date', 'due_date',
                  'done_ratio', 'closed', 'creator', 'updater', 'created', 'updated',
                  'meeting', 'meeting_desc')


    def to_representation(self, instance):
        ret = super().to_representation(instance)
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            ret['watchers'] = []
            return ret
        if user.is_superuser or getattr(user, 'work_manager', False):
            return ret
        # 비공개 상위 업무 정보 마스킹
        if instance.parent_id and instance.parent and instance.parent.is_private:
            from apiV1.views.work._common import can_user_read_issue
            if not can_user_read_issue(user, instance.parent):
                ret['parent'] = None
        # issue.watcher_read / 관련자 아닌 경우 watchers 마스킹 (prefetch 메모리 활용)
        user_perms = instance.project.get_user_permissions(user)
        if hasattr(instance, '_prefetched_objects_cache') and 'watchers' in instance._prefetched_objects_cache:
            is_watcher = any(w.pk == user.pk for w in instance.watchers.all())
        else:
            is_watcher = instance.watchers.filter(pk=user.pk).exists()
        is_related = user == instance.creator or user == instance.assigned_to or is_watcher
        if not is_related and 'issue.watcher_read' not in user_perms:
            ret['watchers'] = []
        return ret


class IssueSerializer(serializers.ModelSerializer):
    project = SimpleIssueProjectSerializer(read_only=True)
    tracker = TrackerInIssueProjectSerializer(read_only=True)
    status = IssueStatusInIssueSerializer(read_only=True)
    priority = CodePriorityInIssueSerializer(read_only=True)
    fixed_version = VersionInIssueSerializer(read_only=True)
    parent = SimpleIssueInIssueSerializer(read_only=True)
    assigned_to = SimpleUserSerializer(read_only=True)
    watchers = SimpleUserSerializer(many=True, read_only=True)
    files = IssueFileInIssueSerializer(many=True, read_only=True)
    links = IssueLinkInIssueSerializer(many=True, read_only=True)
    meeting_desc = MeetingInIssueSerializer(source='meeting', read_only=True)
    sub_issues = serializers.SerializerMethodField()
    outgoing_relations = serializers.SerializerMethodField()
    incoming_relation = serializers.SerializerMethodField()
    creator = SimpleUserSerializer(read_only=True)
    updater = SimpleUserSerializer(read_only=True)
    expected_duration_display = serializers.CharField(source='get_expected_duration_display', read_only=True)

    class Meta:
        model = Issue
        fields = ('pk', 'project', 'tracker', 'status', 'priority', 'subject', 'description',
                  'category', 'fixed_version', 'assigned_to', 'parent', 'watchers', 'is_private',
                  'expected_duration', 'expected_duration_display', 'start_date', 'due_date',
                  'done_ratio', 'closed', 'files', 'links', 'sub_issues', 'outgoing_relations', 'incoming_relation',
                  'creator', 'updater', 'created', 'updated', 'meeting', 'meeting_desc')
        read_only_fields = ('closed', 'creator', 'updater', 'created', 'updated')
        extra_kwargs = {
            'start_date': {'required': False},
        }

    @staticmethod
    def _extract_initial_list(initial_data, key):
        if hasattr(initial_data, 'getlist'):
            return initial_data.getlist(key, [])
        val = initial_data.get(key, []) if isinstance(initial_data, dict) else []
        if val is None:
            return []
        return list(val) if isinstance(val, (list, tuple)) else [val]

    def _get_visible_issue_qs(self, base_qs):
        request = self.context.get('request') if hasattr(self, 'context') and self.context else None
        user = getattr(request, 'user', None)
        if user and user.is_authenticated and not (user.is_superuser or getattr(user, 'work_manager', False)):
            from apiV1.views.work.issue import build_issue_queryset
            return build_issue_queryset(user, base_qs)
        return base_qs

    def get_sub_issues(self, obj):
        qs = self._get_visible_issue_qs(obj.issue_set.all()).order_by('id')
        return IssueInIssueSerializer(qs, many=True, read_only=True).data

    def get_outgoing_relations(self, obj):
        qs = obj.outgoing_relations.all().order_by('id')
        request = self.context.get('request') if hasattr(self, 'context') and self.context else None
        user = getattr(request, 'user', None)
        if user and user.is_authenticated and not (user.is_superuser or getattr(user, 'work_manager', False)):
            from apiV1.views.work.issue import build_issue_queryset
            visible_issues = build_issue_queryset(user)
            qs = qs.filter(target__in=visible_issues)
        return IssueRelationInIssueSerializer(qs, many=True, read_only=True).data

    def get_incoming_relation(self, obj):
        if hasattr(obj, 'incoming_relation') and obj.incoming_relation is not None:
            rel = obj.incoming_relation
            request = self.context.get('request') if hasattr(self, 'context') and self.context else None
            user = getattr(request, 'user', None)
            if user and user.is_authenticated and not (user.is_superuser or getattr(user, 'work_manager', False)):
                from apiV1.views.work.issue import build_issue_queryset
                if not build_issue_queryset(user).filter(pk=rel.source_id).exists():
                    return None
            return IssueRelationIncomingSerializer(rel, read_only=True).data
        return None

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        user = self.context['request'].user

        if user.is_superuser or getattr(user, 'work_manager', False):
            return ret

        # 비공개 상위 업무 정보 마스킹
        if instance.parent_id and instance.parent and instance.parent.is_private:
            from apiV1.views.work._common import can_user_read_issue
            if not can_user_read_issue(user, instance.parent):
                ret['parent'] = None

        user_perms = instance.project.get_user_permissions(user)
        if hasattr(instance, '_prefetched_objects_cache') and 'watchers' in instance._prefetched_objects_cache:
            is_watcher = any(w.pk == user.pk for w in instance.watchers.all())
        else:
            is_watcher = instance.watchers.filter(pk=user.id).exists()
        is_related = user == instance.creator or user == instance.assigned_to or is_watcher
        if not is_related and 'issue.watcher_read' not in user_perms:
            ret['watchers'] = []

        return ret

    def validate(self, attrs):
        user = self.context['request'].user

        # 1. 담당자(assigned_to) 멤버십 및 assignable 권한 검증
        assigned_to_id = self.initial_data.get('assigned_to', None)
        if assigned_to_id:
            parsed_assigned = _parse_bounded_int(assigned_to_id)
            if parsed_assigned is None:
                raise serializers.ValidationError({'assigned_to': '유효하지 않은 사용자 ID입니다.'})
            try:
                assigned_user = User.objects.get(pk=parsed_assigned)
            except User.DoesNotExist:
                raise serializers.ValidationError({'assigned_to': '존재하지 않는 사용자입니다.'})

            project = None
            if self.instance:
                project = self.instance.project
            else:
                project_val = self.initial_data.get('project', None)
                if project_val:
                    try:
                        if isinstance(project_val, int) or (isinstance(project_val, str) and str(project_val).isdigit()):
                            project = IssueProject.objects.get(pk=int(project_val))
                        else:
                            project = IssueProject.objects.get(slug=project_val)
                    except IssueProject.DoesNotExist:
                        pass

            if project:
                # 구성원(멤버) 여부 검증 (슈퍼유저 및 work_manager 제외)
                if not (assigned_user.is_superuser or getattr(assigned_user, 'work_manager', False)):
                    project_ids = [project.pk]
                    curr = project
                    while curr.is_inherit_members and curr.parent:
                        if curr.parent.pk in project_ids:
                            break
                        project_ids.append(curr.parent.pk)
                        curr = curr.parent

                    is_member = Member.objects.filter(project_id__in=project_ids, user=assigned_user).exists()
                    if not is_member:
                        raise serializers.ValidationError(
                            {'assigned_to': '지정된 담당자는 이 프로젝트의 구성원(멤버)이 아닙니다.'})

                is_admin_or_self = (
                        assigned_user == user or
                        assigned_user.is_superuser or
                        getattr(assigned_user, 'work_manager', False)
                )
                if not is_admin_or_self:
                    role_attrs = project.get_user_role_attributes(assigned_user)
                    if not role_attrs.get('assignable', False):
                        raise serializers.ValidationError(
                            {'assigned_to': '지정된 담당자는 이 프로젝트에서 업무를 위탁받을 수 있는 역할이 없습니다.'})

        # 2. 이미 생성된 업무의 관람자 변경 시도(Update) 시 검증 가드 작동
        if self.instance:
            project = self.instance.project
            creator = self.instance.creator
            assigned_to = self.instance.assigned_to
            user_perms = project.get_user_permissions(user)

            # 1. 요청으로 들어온 watchers / add_watchers (및 [] 변형) 통합 파싱
            req_watchers = (
                self._extract_initial_list(self.initial_data, 'add_watchers')
                + self._extract_initial_list(self.initial_data, 'add_watchers[]')
                + self._extract_initial_list(self.initial_data, 'watchers')
                + self._extract_initial_list(self.initial_data, 'watchers[]')
            )

            del_watcher = self.initial_data.get('del_watcher', None)

            req_watcher_ids = [_parse_bounded_int(w) for w in req_watchers]
            req_watcher_ids = [wid for wid in req_watcher_ids if wid is not None]
            del_watcher_id = _parse_bounded_int(del_watcher) if del_watcher else None

            # 2. 정밀 대조: 이미 등록되어 있는 관람자를 제외한 '진짜 신규 추가 유저' 목록만 추출
            existing_watcher_ids = set(self.instance.watchers.values_list('id', flat=True))
            new_watcher_ids = [w_id for w_id in req_watcher_ids if w_id not in existing_watcher_ids]

            # 3. 타인을 관람자로 신규 추가하려는지 여부 판별
            adding_others = False
            for w_id in new_watcher_ids:
                if w_id != user.id:
                    adding_others = True
                    break

            # 4. 타인을 관람자 목록에서 삭제하려는지 여부 판별
            removing_others = False
            if del_watcher_id and del_watcher_id != user.id:
                removing_others = True

            # 5. 권한 통제 판단
            # 슈퍼유저, work_manager, 업무 생성자(creator), 업무 담당자(assigned_to)는 무조건 프리패스
            is_responsible_user = (
                    user.is_superuser or
                    getattr(user, 'work_manager', False) or
                    user == creator or
                    user == assigned_to
            )

            if not is_responsible_user:
                # (A) 타인을 추가하려고 시도할 때 ☞ watcher_create 권한 필요
                if adding_others:
                    if 'issue.watcher_create' not in user_perms:
                        from rest_framework.exceptions import ValidationError
                        raise ValidationError("다른 사용자를 관람자로 추가할 권한이 없습니다.")

                # (B) 타인을 삭제하려고 시도할 때 ☞ watcher_delete 권한 필요
                if removing_others:
                    if 'issue.watcher_delete' not in user_perms:
                        from rest_framework.exceptions import ValidationError
                        raise ValidationError("다른 사용자를 관람자에서 제거할 권한이 없습니다.")

        # 3. 비공개 업무(is_private) 생성/수정 권한 검증 (Method D)
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            is_private_req = self.initial_data.get('is_private', None)
            if is_private_req is not None:
                if isinstance(is_private_req, str):
                    is_private_req = is_private_req.lower() in ['true', '1']
                else:
                    is_private_req = bool(is_private_req)

            project = None
            if self.instance:
                project = self.instance.project
            else:
                project_val = self.initial_data.get('project', None)
                if project_val:
                    try:
                        if isinstance(project_val, int) or (isinstance(project_val, str) and str(project_val).isdigit()):
                            project = IssueProject.objects.get(pk=int(project_val))
                        else:
                            project = IssueProject.objects.get(slug=project_val)
                    except IssueProject.DoesNotExist:
                        pass

            if project:
                prj_perms = project.get_user_permissions(user)

                if not self.instance:
                    # 생성(Create): is_private=True 요청 시 권한 필요
                    if is_private_req:
                        if 'issue.private' not in prj_perms and 'issue.own_private' not in prj_perms:
                            raise serializers.ValidationError(
                                {'is_private': '비공개 업무를 생성할 권한이 없습니다.'})
                else:
                    # 수정(Update): is_private 값이 실제로 변경될 때만 권한 검사
                    if is_private_req is not None and is_private_req != self.instance.is_private:
                        is_own = (user == self.instance.creator) or (user == self.instance.assigned_to)
                        has_write_private = (
                                'issue.private' in prj_perms
                                or ('issue.own_private' in prj_perms and is_own)
                        )
                        if not has_write_private:
                            raise serializers.ValidationError(
                                {'is_private': '이 업무의 비공개 여부를 변경할 권한이 없습니다.'})

        return attrs

    @transaction.atomic
    def create(self, validated_data):
        from django.core.exceptions import ValidationError as DjangoValidationError

        project_val = self.initial_data.get('project', None)
        try:
            if isinstance(project_val, int) or (isinstance(project_val, str) and str(project_val).isdigit()):
                project = IssueProject.objects.get(pk=int(project_val))
            else:
                project = IssueProject.objects.get(slug=project_val)
        except (IssueProject.DoesNotExist, ValueError, TypeError):
            raise serializers.ValidationError({'project': '존재하지 않는 프로젝트입니다.'})

        tracker_pk = self.initial_data.get('tracker', None)
        if tracker_pk:
            try:
                tracker = Tracker.objects.get(pk=tracker_pk)
            except (Tracker.DoesNotExist, ValueError, TypeError):
                raise serializers.ValidationError({'tracker': '존재하지 않는 업무 유형입니다.'})
        else:
            tracker = project.trackers.first() or Tracker.objects.first()

        status_pk = self.initial_data.get('status', None)
        if status_pk:
            try:
                status = IssueStatus.objects.get(pk=status_pk)
            except (IssueStatus.DoesNotExist, ValueError, TypeError):
                raise serializers.ValidationError({'status': '존재하지 않는 업무 상태입니다.'})
        else:
            status = (
                tracker.default_status
                if (tracker and getattr(tracker, 'default_status_id', None))
                else IssueStatus.objects.first()
            )

        priority_pk = self.initial_data.get('priority', None)
        if priority_pk:
            try:
                priority = CodeIssuePriority.objects.get(pk=priority_pk)
            except (CodeIssuePriority.DoesNotExist, ValueError, TypeError):
                raise serializers.ValidationError({'priority': '존재하지 않는 우선순위입니다.'})
        else:
            priority = CodeIssuePriority.objects.filter(default=True).first() or CodeIssuePriority.objects.first()

        if 'start_date' not in validated_data or not validated_data.get('start_date'):
            validated_data['start_date'] = timezone.now().date()

        if status and status.closed and not validated_data.get('closed'):
            validated_data['closed'] = timezone.localtime()

        meeting_val = self.initial_data.get('meeting', None)
        if meeting_val and 'meeting' not in validated_data:
            try:
                validated_data['meeting'] = Meeting.objects.get(pk=meeting_val)
            except (Meeting.DoesNotExist, ValueError, TypeError):
                pass

        fixed_version_raw = self.initial_data.get('fixed_version')
        fixed_version = _parse_bounded_int(fixed_version_raw) if fixed_version_raw else None
        if fixed_version_raw and fixed_version is None:
            raise serializers.ValidationError({'fixed_version': '유효하지 않은 목표 단계 ID입니다.'})
        assigned_to_val = self.initial_data.get('assigned_to', None)
        assigned_pk = _parse_bounded_int(assigned_to_val) if assigned_to_val else None
        if assigned_to_val and assigned_pk is None:
            raise serializers.ValidationError({'assigned_to': '유효하지 않은 사용자 ID입니다.'})
        try:
            assigned_to = User.objects.get(pk=assigned_pk) if assigned_pk else None
        except User.DoesNotExist:
            raise serializers.ValidationError({'assigned_to': '존재하지 않는 사용자입니다.'})

        parent_raw = self.initial_data.get('parent', None)
        parent = None
        if parent_raw:
            parent_pk = _parse_bounded_int(parent_raw)
            if parent_pk is None:
                raise serializers.ValidationError({'parent': '유효하지 않은 상위 업무 ID입니다.'})
            parent = Issue.objects.select_related('project').filter(pk=parent_pk).first()
            if not parent:
                raise serializers.ValidationError({'parent': '존재하지 않는 상위 업무입니다.'})
            from apiV1.views.work._common import can_user_read_issue
            if not can_user_read_issue(self.context['request'].user, parent):
                raise PermissionDenied('지정된 상위 업무에 접근할 권한이 없습니다.')

        try:
            issue = Issue.objects.create(project=project,
                                         tracker=tracker,
                                         status=status,
                                         priority=priority,
                                         fixed_version_id=fixed_version,
                                         assigned_to=assigned_to,
                                         parent=parent,
                                         **validated_data)
        except DjangoValidationError as e:
            raise serializers.ValidationError(e.message_dict if hasattr(e, 'message_dict') else e.messages)

        creator = self.context['request'].user
        profile = getattr(creator, 'profile', None)
        auto_watch_created = getattr(profile, 'auto_watch_created', True) if profile else True
        if auto_watch_created:
            issue.watchers.add(creator.pk)

        # Apply Project Subscriptions (비공개 업무는 열람 권한이 있는 구독자만 추가)
        sub_users = list(
            User.objects.filter(
                pk__in=ProjectSubscription.objects.filter(project=project).values_list('user_id', flat=True),
                is_active=True,
            )
        )
        if issue.is_private:
            from apiV1.views.work._common import can_user_read_issue
            sub_user_ids = [u.pk for u in sub_users if can_user_read_issue(u, issue)]
        else:
            sub_user_ids = [u.pk for u in sub_users]
        if sub_user_ids:
            issue.watchers.add(*sub_user_ids)

        if assigned_to:
            assignee_profile = getattr(assigned_to, 'profile', None)
            auto_watch_assigned = getattr(assignee_profile, 'auto_watch_assigned', True) if assignee_profile else True
            if auto_watch_assigned:
                issue.watchers.add(assigned_to)

        raw_watchers = (
            self._extract_initial_list(self.initial_data, 'watchers')
            + self._extract_initial_list(self.initial_data, 'watchers[]')
        )
        if raw_watchers:
            watcher_ids = [_parse_bounded_int(w) for w in raw_watchers]
            watcher_ids = [wid for wid in watcher_ids if wid is not None]
            other_watcher_ids = [wid for wid in watcher_ids if wid != creator.pk]
            if other_watcher_ids and not (creator.is_superuser or getattr(creator, 'work_manager', False)):
                prj_perms = project.get_user_permissions(creator)
                if 'issue.watcher_create' not in prj_perms:
                    raise PermissionDenied('다른 사용자를 관람자로 추가할 권한이 없습니다.')
            if watcher_ids:
                valid_wids = list(User.objects.filter(pk__in=watcher_ids).values_list('pk', flat=True))
                if valid_wids:
                    issue.watchers.add(*valid_wids)
        # File 처리
        FileService.manage_files(
            instance=issue,
            initial_data=self.initial_data,
            creator=creator,
            file_model=IssueFile,
            related_name='issue'
        )

        # Link 처리
        new_links = self._extract_initial_list(self.initial_data, 'newLinks')
        new_link_names = self._extract_initial_list(self.initial_data, 'newLinkNames')
        if not new_link_names:
            new_link_names = self._extract_initial_list(self.initial_data, 'newLinkDescs')
        for i, link in enumerate(new_links):
            if link and str(link).strip():
                safe_link = _validate_safe_http_url(str(link))
                name_val = new_link_names[i] if i < len(new_link_names) else ''
                IssueLink.objects.create(issue=issue, link=safe_link, name=name_val, creator=creator)

        return issue

    @transaction.atomic
    def update(self, instance, validated_data):
        from django.core.exceptions import ValidationError as DjangoValidationError

        creator = self.context['request'].user if 'request' in self.context else None

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if self.initial_data.get('project', None):
            project_val = self.initial_data.get('project', None)
            try:
                if isinstance(project_val, int) or (isinstance(project_val, str) and str(project_val).isdigit()):
                    parsed_proj = _parse_bounded_int(project_val)
                    if parsed_proj is None:
                        raise IssueProject.DoesNotExist
                    target_project = IssueProject.objects.get(pk=parsed_proj)
                else:
                    target_project = IssueProject.objects.get(slug=project_val)
            except (IssueProject.DoesNotExist, ValueError, TypeError):
                raise serializers.ValidationError({'project': '존재하지 않는 프로젝트입니다.'})
            if target_project.pk != instance.project_id:
                if target_project.status in ('2', '9'):
                    raise PermissionDenied('닫힘 또는 잠금보관 상태의 워크스페이스로 업무를 이동할 수 없습니다.')
                if creator and not (creator.is_superuser or getattr(creator, 'work_manager', False)):
                    if 'issue.create' not in target_project.get_user_permissions(creator):
                        raise PermissionDenied('대상 워크스페이스로 업무를 이동할 권한이 없습니다.')
                instance.project = target_project
        if self.initial_data.get('tracker'):
            try:
                instance.tracker = Tracker.objects.get(pk=self.initial_data.get('tracker'))
            except (Tracker.DoesNotExist, ValueError, TypeError):
                raise serializers.ValidationError({'tracker': '존재하지 않는 업무 유형입니다.'})
        if self.initial_data.get('status'):
            try:
                instance.status = IssueStatus.objects.get(pk=self.initial_data.get('status'))
            except (IssueStatus.DoesNotExist, ValueError, TypeError):
                raise serializers.ValidationError({'status': '존재하지 않는 업무 상태입니다.'})
            if instance.status.closed:
                if not instance.closed:
                    instance.closed = timezone.localtime()
            else:
                instance.closed = None
        if self.initial_data.get('priority'):
            try:
                instance.priority = CodeIssuePriority.objects.get(pk=self.initial_data.get('priority'))
            except (CodeIssuePriority.DoesNotExist, ValueError, TypeError):
                raise serializers.ValidationError({'priority': '존재하지 않는 우선순위입니다.'})

        if 'fixed_version' in self.initial_data:
            fixed_version = self.initial_data.get('fixed_version')
            try:
                instance.fixed_version = Version.objects.get(pk=fixed_version) if fixed_version else None
            except (Version.DoesNotExist, ValueError, TypeError):
                raise serializers.ValidationError({'fixed_version': '존재하지 않는 목표 단계입니다.'})

        if 'parent' in self.initial_data:
            parent_raw = self.initial_data.get('parent', None)
            if parent_raw:
                parent_pk = _parse_bounded_int(parent_raw)
                if parent_pk is None:
                    raise serializers.ValidationError({'parent': '유효하지 않은 상위 업무 ID입니다.'})
                if parent_pk == instance.pk:
                    raise serializers.ValidationError({'parent': '자기 자신을 상위 업무로 지정할 수 없습니다.'})
                parent_obj = Issue.objects.select_related('project').filter(pk=parent_pk).first()
                if not parent_obj:
                    raise serializers.ValidationError({'parent': '존재하지 않는 상위 업무입니다.'})
                from apiV1.views.work._common import can_user_read_issue
                if creator and not can_user_read_issue(creator, parent_obj):
                    raise PermissionDenied('지정된 상위 업무에 접근할 권한이 없습니다.')
                instance.parent = parent_obj
            else:
                instance.parent = None

        # 하위 업무 연결 해제(del_child) 처리
        del_child = self.initial_data.get('del_child', None)
        if del_child and str(del_child).isdigit():
            Issue.objects.filter(pk=int(del_child), parent=instance).update(parent=None)

        if 'assigned_to' in self.initial_data:
            assigned_to_id = self.initial_data.get('assigned_to', None)
            try:
                assigned_to = User.objects.get(pk=assigned_to_id) if assigned_to_id else None
            except (User.DoesNotExist, ValueError, TypeError):
                raise serializers.ValidationError({'assigned_to': '존재하지 않는 사용자입니다.'})
            instance.assigned_to = assigned_to
            if assigned_to:
                assignee_profile = getattr(assigned_to, 'profile', None)
                auto_watch_assigned = getattr(assignee_profile, 'auto_watch_assigned',
                                              True) if assignee_profile else True
                if auto_watch_assigned:
                    instance.watchers.add(assigned_to)

        creator = self.context['request'].user if 'request' in self.context else None

        # 지켜보는 사람(watchers / add_watchers / del_watcher) 처리
        del_watcher = self.initial_data.get('del_watcher', None)
        if del_watcher and str(del_watcher).isdigit():
            instance.watchers.remove(int(del_watcher))

        has_add_watchers = 'add_watchers' in self.initial_data or 'add_watchers[]' in self.initial_data
        has_watchers = 'watchers' in self.initial_data or 'watchers[]' in self.initial_data
        if has_add_watchers or has_watchers:
            raw_watchers = (
                self._extract_initial_list(self.initial_data, 'add_watchers')
                or self._extract_initial_list(self.initial_data, 'add_watchers[]')
                or self._extract_initial_list(self.initial_data, 'watchers')
                or self._extract_initial_list(self.initial_data, 'watchers[]')
            )
            watcher_ids = [int(w) for w in raw_watchers if str(w).isdigit()]
            if has_add_watchers or self.partial:
                if watcher_ids:
                    instance.watchers.add(*watcher_ids)
            else:
                instance.watchers.set(watcher_ids)

        # File 처리
        FileService.manage_files(
            instance=instance,
            initial_data=self.initial_data,
            creator=creator,
            file_model=IssueFile,
            related_name='issue'
        )

        # Link 처리 (기존 수정/삭제 & 신규 추가)
        links_data = self._extract_initial_list(self.initial_data, 'links')
        for link_str in links_data:
            if not link_str:
                continue
            try:
                link_data = json.loads(link_str) if isinstance(link_str, str) else link_str
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(link_data, dict):
                continue
            link_pk = _parse_bounded_int(link_data.get('pk'))
            if link_pk is None:
                continue
            if link_data.get('del'):
                IssueLink.objects.filter(pk=link_pk, issue=instance).delete()
            else:
                try:
                    link_obj = IssueLink.objects.get(pk=link_pk, issue=instance)
                except IssueLink.DoesNotExist:
                    continue
                if 'link' in link_data:
                    link_obj.link = _validate_safe_http_url(link_data['link'])
                if 'name' in link_data:
                    link_obj.name = link_data['name']
                elif 'description' in link_data:
                    link_obj.name = link_data['description']
                link_obj.save()

        new_links = self._extract_initial_list(self.initial_data, 'newLinks')
        new_link_names = self._extract_initial_list(self.initial_data, 'newLinkNames')
        if not new_link_names:
            new_link_names = self._extract_initial_list(self.initial_data, 'newLinkDescs')
        for i, link in enumerate(new_links):
            if link and str(link).strip():
                safe_link = _validate_safe_http_url(str(link))
                name_val = new_link_names[i] if i < len(new_link_names) else ''
                IssueLink.objects.create(issue=instance, link=safe_link, name=name_val, creator=creator)

        try:
            instance.save()
        except DjangoValidationError as e:
            raise serializers.ValidationError(e.message_dict if hasattr(e, 'message_dict') else e.messages)

        # 수정 폼 동반 댓글(comment_content / comment_is_private) 생성 처리
        raw_comment = self.initial_data.get('comment_content', '')
        comment_content = str(raw_comment).strip() if raw_comment is not None else ''
        if comment_content and creator and creator.is_authenticated:
            is_admin = bool(creator.is_superuser or getattr(creator, 'work_manager', False))
            user_perms = [] if is_admin else instance.project.get_user_permissions(creator)
            if not is_admin and 'issue.comment_create' not in user_perms:
                raise PermissionDenied('댓글을 등록할 권한이 없습니다.')

            raw_priv = self.initial_data.get('comment_is_private', False)
            if isinstance(raw_priv, str):
                comment_is_private = raw_priv.lower() in ('true', '1')
            else:
                comment_is_private = bool(raw_priv)
            if comment_is_private and not is_admin and 'issue.private_comment_set' not in user_perms:
                raise PermissionDenied('비공개 댓글을 설정할 권한이 없습니다.')

            IssueComment.objects.create(
                issue=instance,
                content=comment_content,
                is_private=comment_is_private,
                creator=creator,
            )

        return instance


class IssueCountByMemberSerializer(serializers.Serializer):
    open_charged = serializers.IntegerField(read_only=True)
    closed_charged = serializers.IntegerField(read_only=True)
    all_charged = serializers.IntegerField(read_only=True)
    open_created = serializers.IntegerField(read_only=True)
    closed_created = serializers.IntegerField(read_only=True)
    all_created = serializers.IntegerField(read_only=True)


class IssueRelationSerializer(serializers.ModelSerializer):
    target = IssueInIssueSerializer(read_only=True)
    source = IssueInIssueSerializer(read_only=True)

    class Meta:
        model = IssueRelation
        fields = ('pk', 'source', 'target', 'delay')

    @transaction.atomic
    def create(self, validated_data):
        from django.core.exceptions import ValidationError as DjangoValidationError

        target_pk = self.initial_data.get('target', None)
        try:
            target = Issue.objects.get(pk=target_pk) if target_pk else None
        except (Issue.DoesNotExist, ValueError, TypeError):
            raise serializers.ValidationError({'target': '존재하지 않는 업무입니다.'})

        source_pk = self.initial_data.get('source', None)
        try:
            source = Issue.objects.get(pk=source_pk) if source_pk else None
        except (Issue.DoesNotExist, ValueError, TypeError):
            raise serializers.ValidationError({'source': '존재하지 않는 업무입니다.'})

        if not source:
            raise serializers.ValidationError({'source': '이 필드는 필수입니다.'})
        if not target:
            raise serializers.ValidationError({'target': '이 필드는 필수입니다.'})

        if source == target:
            raise serializers.ValidationError("자기 자신과는 연결 관계를 맺을 수 없습니다.")

        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if user and user.is_authenticated and not (user.is_superuser or getattr(user, 'work_manager', False)):
            if source.project.status in ('2', '9') or target.project.status in ('2', '9'):
                raise PermissionDenied('닫힘 또는 잠금보관 상태의 워크스페이스 업무는 연결할 수 없습니다.')
            if 'issue.rel_manage' not in source.project.get_user_permissions(user):
                raise PermissionDenied('선행 업무 워크스페이스의 관계 관리 권한이 없습니다.')
            from apiV1.views.work.issue import build_issue_queryset
            accessible_qs = build_issue_queryset(user)
            if not accessible_qs.filter(pk=source.pk).exists():
                raise serializers.ValidationError({'source': '해당 선행 업무에 접근할 권한이 없습니다.'})
            if not accessible_qs.filter(pk=target.pk).exists():
                raise serializers.ValidationError({'target': '해당 후속 업무에 접근할 권한이 없습니다.'})

        try:
            return IssueRelation.objects.create(
                source=source,
                target=target,
                delay=validated_data.get('delay'),
                creator=validated_data.get('creator') or user,
            )
        except DjangoValidationError as e:
            raise serializers.ValidationError(e.message_dict if hasattr(e, 'message_dict') else e.messages)
        except IntegrityError:
            raise serializers.ValidationError("해당 업무는 이미 등록되어 있는 연결된 업무입니다.")


class IssueInRelatedSerializer(serializers.ModelSerializer):
    project = SimpleIssueProjectSerializer(read_only=True)
    tracker = serializers.SlugRelatedField(slug_field='name', read_only=True)
    status = IssueStatusInIssueSerializer(read_only=True)

    class Meta:
        model = Issue
        fields = ('pk', 'project', 'tracker', 'status', 'subject', 'description')


class IssueFileSerializer(serializers.ModelSerializer):
    class Meta:
        model = IssueFile
        fields = ('pk', 'issue', 'file', 'description', 'created')
        read_only_fields = ('created',)

    def validate_file(self, value):
        try:
            validate_work_upload_file(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages)
        return value

    def validate(self, attrs):
        if self.instance and 'issue' in attrs and attrs['issue'].pk != self.instance.issue_id:
            raise serializers.ValidationError({'issue': '첨부파일의 소속 업무는 변경할 수 없습니다.'})
        return attrs


class IssueCommentSerializer(serializers.ModelSerializer):
    issue = IssueInRelatedSerializer(read_only=True)
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = IssueComment
        fields = ('pk', 'issue', 'content', 'is_private', 'is_blocked', 'created', 'updated', 'creator')
        read_only_fields = ('is_blocked', 'created', 'updated', 'creator')

    @transaction.atomic
    def create(self, validated_data):
        issue_pk = _parse_bounded_int(self.initial_data.get('issue'))
        if issue_pk is None:
            raise serializers.ValidationError({'issue': '유효하지 않은 업무 ID입니다.'})
        try:
            issue = Issue.objects.select_related('project').get(pk=issue_pk)
        except Issue.DoesNotExist:
            raise serializers.ValidationError({'issue': '존재하지 않는 업무입니다.'})

        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if issue.project.status in ('2', '9'):
            raise PermissionDenied('닫힘 또는 잠금보관 상태의 워크스페이스에는 댓글을 작성할 수 없습니다.')
        if user and user.is_authenticated:
            from apiV1.views.work._common import can_user_read_issue
            if not can_user_read_issue(user, issue):
                raise PermissionDenied('해당 업무에 접근할 권한이 없습니다.')

        is_private = validated_data.get('is_private', False)
        if is_private and user and not (user.is_superuser or getattr(user, 'work_manager', False)):
            user_perms = issue.project.get_user_permissions(user)
            if 'issue.private_comment_set' not in user_perms:
                raise PermissionDenied('비공개 댓글을 설정할 권한이 없습니다.')

        return IssueComment.objects.create(issue=issue, **validated_data)

    def update(self, instance, validated_data):
        user = self.context['request'].user
        is_private_req = self.initial_data.get('is_private', None)

        if is_private_req is not None:
            if isinstance(is_private_req, str):
                is_private_req = is_private_req.lower() in ['true', '1']
            else:
                is_private_req = bool(is_private_req)

            if is_private_req != instance.is_private:
                if is_private_req:
                    # 관리자가 비공개로 강제 전환한 경우
                    if instance.creator != user:
                        instance.is_blocked = True
                else:
                    # 비공개 설정을 푼 경우
                    instance.is_blocked = False

        # 모델 수정
        instance.is_private = validated_data.get('is_private', instance.is_private)
        instance.content = validated_data.get('content', instance.content)
        instance.save()
        return instance


class TrackerSerializer(serializers.ModelSerializer):
    projects = serializers.SerializerMethodField(read_only=True)
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = Tracker
        fields = ('pk', 'name', 'description', 'is_for_dev_project', 'is_in_roadmap', 'default_status',
                  'projects', 'order', 'creator', 'created', 'updated')

    def get_projects(self, obj):
        request = self.context.get('request')
        user = getattr(request, 'user', None) if request else None
        qs = obj.projects.exclude(status='9').filter(is_hidden=False)
        if user and user.is_authenticated:
            if not (user.is_superuser or getattr(user, 'work_manager', False)):
                from apiV1.views.work._common import get_accessible_issue_project_ids
                accessible_ids = get_accessible_issue_project_ids(user, exclude_locked=True)
                qs = qs.filter(pk__in=accessible_ids)
        else:
            qs = qs.filter(is_public=True)
        return SimpleIssueProjectSerializer(qs, many=True).data


class IssueCategorySerializer(serializers.ModelSerializer):
    project = SimpleIssueProjectSerializer(read_only=True)

    class Meta:
        model = IssueCategory
        fields = ('pk', 'project', 'name', 'assigned_to')

    def validate(self, attrs):
        assigned_to = attrs.get('assigned_to')
        if assigned_to:
            project = None
            if self.instance:
                project = self.instance.project
            else:
                project_slug = self.initial_data.get('project')
                if isinstance(project_slug, dict):
                    project_slug = project_slug.get('pk') or project_slug.get('slug')
                if project_slug:
                    try:
                        if isinstance(project_slug, int) or (isinstance(project_slug, str) and project_slug.isdigit()):
                            project = IssueProject.objects.get(pk=int(project_slug))
                        else:
                            project = IssueProject.objects.get(slug=project_slug)
                    except IssueProject.DoesNotExist:
                        pass

            if project:
                # 구성원(멤버) 여부 검증 (슈퍼유저 및 work_manager 제외)
                if not (assigned_to.is_superuser or getattr(assigned_to, 'work_manager', False)):
                    from work.models.project import Member
                    project_ids = [project.pk]
                    curr = project
                    while curr.is_inherit_members and curr.parent:
                        if curr.parent.pk in project_ids:
                            break
                        project_ids.append(curr.parent.pk)
                        curr = curr.parent

                    is_member = Member.objects.filter(project_id__in=project_ids, user=assigned_to).exists()
                    if not is_member:
                        raise serializers.ValidationError(
                            {'assigned_to': '지정된 담당자는 이 프로젝트의 구성원(멤버)이 아닙니다.'})

                user = self.context['request'].user
                is_admin_or_self = (
                        assigned_to == user or
                        assigned_to.is_superuser or
                        getattr(assigned_to, 'work_manager', False)
                )
                if not is_admin_or_self:
                    role_attrs = project.get_user_role_attributes(assigned_to)
                    if not role_attrs.get('assignable', False):
                        raise serializers.ValidationError(
                            {'assigned_to': '지정된 담당자는 이 프로젝트에서 업무를 위탁받을 수 있는 역할이 없습니다.'}
                        )
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        project_slug = self.initial_data.get('project')
        if isinstance(project_slug, dict):
            project_slug = project_slug.get('pk') or project_slug.get('slug')
        try:
            if isinstance(project_slug, int) or (isinstance(project_slug, str) and project_slug.isdigit()):
                pk = _parse_bounded_int(project_slug)
                if pk is None:
                    raise IssueProject.DoesNotExist
                project = IssueProject.objects.get(pk=pk)
            else:
                project = IssueProject.objects.get(slug=project_slug)
        except (IssueProject.DoesNotExist, ValueError, TypeError):
            raise serializers.ValidationError({'project': 'Project does not exist'})

        return IssueCategory.objects.create(**validated_data, project=project)

    @transaction.atomic
    def update(self, instance, validated_data):
        project_slug = self.initial_data.get('project')
        if isinstance(project_slug, dict):
            project_slug = project_slug.get('pk') or project_slug.get('slug')
        if project_slug:
            try:
                if isinstance(project_slug, int) or (isinstance(project_slug, str) and project_slug.isdigit()):
                    pk = _parse_bounded_int(project_slug)
                    if pk is None:
                        raise IssueProject.DoesNotExist
                    target_project = IssueProject.objects.get(pk=pk)
                else:
                    target_project = IssueProject.objects.get(slug=project_slug)
            except (IssueProject.DoesNotExist, ValueError, TypeError):
                raise serializers.ValidationError({'project': 'Project does not exist'})
            if target_project.pk != instance.project_id:
                raise serializers.ValidationError({'project': '범주의 소속 워크스페이스는 변경할 수 없습니다.'})
        return super().update(instance, validated_data)


class IssueCountByTrackerSerializer(serializers.ModelSerializer):
    open = serializers.SerializerMethodField()
    closed = serializers.SerializerMethodField()

    class Meta:
        model = Tracker
        fields = ['pk', 'name', 'open', 'closed']

    def get_open(self, obj):
        if hasattr(obj, 'open_issues_count'):
            return obj.open_issues_count
        issues = Issue.objects.filter(tracker=obj, closed__isnull=True)
        request = self.context.get('request')
        issues = self.filter_project(request, issues)
        return issues.count()

    def get_closed(self, obj):
        if hasattr(obj, 'closed_issues_count'):
            return obj.closed_issues_count
        issues = Issue.objects.filter(tracker=obj).exclude(closed__isnull=True)
        request = self.context.get('request')
        issues = self.filter_project(request, issues)
        return issues.count()

    def filter_project(self, request, issues):
        if not request:
            return issues
        project_id = request.query_params.get('projects')
        if not project_id:
            return issues

        if hasattr(self, '_project_slugs_cache'):
            return issues.filter(project__slug__in=self._project_slugs_cache)

        try:
            if str(project_id).isdigit():
                project = IssueProject.objects.get(pk=int(project_id))
            else:
                project = IssueProject.objects.get(slug=project_id)
            descendants_slugs = list(project.get_descendants().values_list('slug', flat=True))
            slugs = [project.slug] + descendants_slugs
        except IssueProject.DoesNotExist:
            slugs = []

        self._project_slugs_cache = slugs
        return issues.filter(project__slug__in=slugs) if slugs else issues


class IssueStatusSerializer(serializers.ModelSerializer):
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = IssueStatus
        fields = ('pk', 'name', 'description', 'closed', 'order', 'creator', 'created', 'updated')


class WorkflowSerializer(serializers.ModelSerializer):
    class Meta:
        model = Workflow
        fields = ('pk', 'role', 'tracker', 'old_status', 'new_statuses')


class CodeIssuePrioritySerializer(serializers.ModelSerializer):
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = CodeIssuePriority
        fields = ('pk', 'name', 'active', 'default', 'order', 'creator', 'created', 'updated')
