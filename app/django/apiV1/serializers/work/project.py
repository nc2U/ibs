import re

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from rest_framework.exceptions import PermissionDenied
from django.db.models import Q
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apiV1.serializers.accounts import SimpleUserSerializer
from work.models import Issue
from work.models.issue import IssueCategory, Tracker
from work.models.project import IssueProject, Module, Role, Permission, \
    Member, ProjectSubscription, ProjectBookmark, Version
from work.services.work_services import PermissionService

User = get_user_model()


class ProjectPermissionMixin:
    """
    Mixin to provide consistent project-level visibility and permission logic.
    """

    def _get_project_members(self, obj):
        cache_key = f'_members_cache_{obj.pk}'
        if not hasattr(self, cache_key):
            setattr(self, cache_key, obj.all_members())
        return getattr(self, cache_key)

    def get_visible(self, obj) -> bool:
        if not obj:
            return False
        request = self.context.get('request')
        if request and hasattr(request, 'user'):
            user = request.user
            if not user.is_authenticated:
                return obj.is_public
            if user.is_superuser or getattr(user, 'work_manager', False):
                return True
            if obj.is_public:
                return True
            all_members = self._get_project_members(obj)
            members = [m['user']['pk'] for m in all_members]
            return user.pk in members
        return False

    def get_my_perms(self, obj):
        if not obj:
            return []
        request = self.context.get('request')
        if request and hasattr(request, 'user'):
            user = request.user
            if not user.is_authenticated:
                return []
            if obj.status == '2':
                # 닫힌 워크스페이스는 읽기 전용 (단, 프로젝트 자체 관리 project.* 권한은 허용)
                if user.is_superuser:
                    all_perms = list(Permission.objects.values_list('code', flat=True))
                elif getattr(user, 'work_manager', False):
                    hq_perms = [p for p in obj.get_user_permissions(user) if p.startswith('hq.')]
                    non_confidential_perms = list(Permission.objects.filter(is_confidential=False).values_list('code', flat=True))
                    all_perms = list(set(non_confidential_perms) | set(hq_perms))
                else:
                    all_perms = obj.get_user_permissions(user)
                return [p for p in all_perms if
                        p.endswith('.read') or '.view' in p or '.download' in p or p.startswith('project.')]
            elif obj.status == '9':
                if user.is_superuser or getattr(user, 'work_manager', False):
                    return [p for p in Permission.objects.values_list('code', flat=True) if p.startswith('project.')]
                return []

            if user.is_superuser:
                return list(Permission.objects.values_list('code', flat=True))
            if getattr(user, 'work_manager', False):
                # work_manager는 보안 격리 권한(is_confidential=True, 즉 hq.*)을 제외한 모든 일반 워크스페이스 및 프로젝트 권한(약 76개)을 획득하며,
                # 본사 관리(hq.*) 권한은 해당 워크스페이스의 실제 멤버 역할(Role)에 부여된 권한으로만 획득
                hq_perms = [p for p in obj.get_user_permissions(user) if p.startswith('hq.')]
                non_confidential_perms = list(Permission.objects.filter(is_confidential=False).values_list('code', flat=True))
                return list(set(non_confidential_perms) | set(hq_perms))
            return obj.get_user_permissions(user)
        return []

    def get_my_role(self, obj):
        if not obj:
            return {
                'assignable': False,
                'issue_visible': 'NOP',
                'user_visible': 'NOP'
            }
        request = self.context.get('request')
        if request and hasattr(request, 'user'):
            return obj.get_user_role_attributes(request.user)
        return {
            'assignable': False,
            'issue_visible': 'NOP',
            'user_visible': 'NOP'
        }

    def get_is_bookmarked(self, obj):
        request = self.context.get('request')
        if not request or not request.user.is_authenticated:
            return False
        if hasattr(obj, '_prefetched_objects_cache') and 'bookmarked_by' in obj._prefetched_objects_cache:
            return any(bm.user_id == request.user.pk for bm in obj.bookmarked_by.all())
        return obj.bookmarked_by.filter(user=request.user).exists()


# Work --------------------------------------------------------------------------
class SimpleIssueProjectSerializer(ProjectPermissionMixin, serializers.ModelSerializer):
    visible = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = IssueProject
        fields = ('pk', 'type', 'name', 'slug', 'visible', 'status', 'is_hidden')


class RoleInMemberSerializer(serializers.ModelSerializer):
    inherited = serializers.BooleanField(read_only=True)

    class Meta:
        model = Role
        fields = ('pk', 'name', 'assignable', 'inherited')


class MemberInIssueProjectSerializer(serializers.ModelSerializer):
    user = SimpleUserSerializer(read_only=True)
    roles = RoleInMemberSerializer(many=True, read_only=True)

    class Meta:
        model = Member
        fields = ('pk', 'user', 'roles', 'created')


class ModuleInIssueProjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = Module
        fields = ('pk', 'project', 'meeting', 'issue', 'news', 'document',
                  'forum', 'calendar')


class RoleInIssueProjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = Role
        fields = ('pk', 'name')


class TrackerInIssueProjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tracker
        fields = ('pk', 'name', 'description')


class VersionInIssueProjectSerializer(serializers.ModelSerializer):
    status_desc = serializers.CharField(source='get_status_display', read_only=True)
    sharing_desc = serializers.CharField(source='get_sharing_display', read_only=True)
    is_default = serializers.SerializerMethodField(read_only=True)
    proj_name = serializers.CharField(source='project.name', read_only=True)

    class Meta:
        model = Version
        fields = ('pk', 'name', 'status', 'status_desc', 'sharing', 'sharing_desc',
                  'is_default', 'effective_date', 'description', 'proj_name')

    @staticmethod
    def get_is_default(obj):
        default_ver = obj.project.default_version
        return True if default_ver and default_ver.pk == obj.pk else False


class IssueCategoryInIssueProjectSerializer(serializers.ModelSerializer):
    assigned_to = SimpleUserSerializer(read_only=True)

    class Meta:
        model = IssueCategory
        fields = ('pk', 'name', 'assigned_to')


class IssueProjectListSerializer(ProjectPermissionMixin, serializers.ModelSerializer):
    company = serializers.SlugRelatedField('name', read_only=True)
    project = serializers.PrimaryKeyRelatedField(read_only=True)
    parent_name = serializers.SerializerMethodField(read_only=True)
    allowed_roles = RoleInIssueProjectSerializer(many=True, read_only=True)
    status_display = serializers.SerializerMethodField(read_only=True)
    sub_projects = serializers.SerializerMethodField()
    module = ModuleInIssueProjectSerializer(read_only=True)
    my_role = serializers.SerializerMethodField(read_only=True)
    my_perms = serializers.SerializerMethodField(read_only=True)
    creator = serializers.SlugRelatedField('username', read_only=True)
    all_members = MemberInIssueProjectSerializer(many=True, read_only=True)
    visible = serializers.SerializerMethodField(read_only=True)
    parent_visible = serializers.SerializerMethodField(read_only=True)
    is_bookmarked = serializers.SerializerMethodField(read_only=True)
    has_versions = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = IssueProject
        fields = ('pk', 'company', 'project', 'type', 'name', 'slug', 'description', 'homepage', 'is_public', 'is_hidden',
                  'parent', 'parent_name', 'allowed_roles', 'status', 'status_display', 'sub_projects',
                  'chat_channel_enabled', 'slack_notifications_enabled', 'created', 'updated', 'creator',
                  'depth', 'module', 'my_role', 'my_perms', 'all_members', 'visible', 'parent_visible',
                  'is_bookmarked', 'has_versions')

    @staticmethod
    def get_has_versions(obj) -> bool:
        return bool(list(obj.versions.all()))

    @staticmethod
    def get_parent_name(obj):
        return obj.parent.name if obj.parent else None

    @staticmethod
    def get_status_display(obj):
        return obj.get_status_display()

    def get_sub_projects(self, obj):
        sub_projects = obj.issueproject_set.exclude(status='9')
        request = self.context.get('request')
        include_hidden = request and (
            request.query_params.get('include_hidden') == 'true' or
            request.query_params.get('is_hidden') == 'true'
        )
        if not include_hidden:
            sub_projects = sub_projects.filter(is_hidden=False)

        user = getattr(request, 'user', None) if request else None
        if user and user.is_authenticated:
            if not (user.is_superuser or getattr(user, 'work_manager', False)):
                sub_projects = sub_projects.filter(Q(is_public=True) | Q(members__user=user)).distinct()
        else:
            sub_projects = sub_projects.filter(is_public=True)
        return IssueProjectListSerializer(sub_projects, many=True, read_only=True, context=self.context).data

    def get_parent_visible(self, obj):
        return self.get_visible(obj.parent) if obj.parent else False


class IssueProjectSerializer(ProjectPermissionMixin, serializers.ModelSerializer):
    project = serializers.PrimaryKeyRelatedField(read_only=True)
    parent_name = serializers.SerializerMethodField(read_only=True)
    status_display = serializers.SerializerMethodField(read_only=True)
    ancestors = serializers.SerializerMethodField(read_only=True)
    module = ModuleInIssueProjectSerializer(read_only=True)
    all_members = MemberInIssueProjectSerializer(many=True, read_only=True)
    members = MemberInIssueProjectSerializer(many=True, read_only=True)
    allowed_roles = RoleInIssueProjectSerializer(many=True, read_only=True)
    trackers = TrackerInIssueProjectSerializer(many=True, read_only=True)
    versions = serializers.SerializerMethodField(read_only=True)
    categories = IssueCategoryInIssueProjectSerializer(many=True, read_only=True)
    visible = serializers.SerializerMethodField(read_only=True)
    parent_visible = serializers.SerializerMethodField(read_only=True)
    is_bookmarked = serializers.SerializerMethodField(read_only=True)
    has_versions = serializers.SerializerMethodField(read_only=True)
    sub_projects = serializers.SerializerMethodField(read_only=True)
    creator = serializers.SlugRelatedField('username', read_only=True)
    my_perms = serializers.SerializerMethodField(read_only=True)
    my_role = serializers.SerializerMethodField(read_only=True)

    # 모듈 설정을 위한 필드 추가 (write_only)
    meeting = serializers.BooleanField(write_only=True, required=False)
    issue = serializers.BooleanField(write_only=True, required=False)
    news = serializers.BooleanField(write_only=True, required=False)
    document = serializers.BooleanField(write_only=True, required=False)
    forum = serializers.BooleanField(write_only=True, required=False)
    calendar = serializers.BooleanField(write_only=True, required=False)

    class Meta:
        model = IssueProject
        fields = IssueProjectListSerializer.Meta.fields + ('is_inherit_members', 'default_version',
                                                           'trackers',
                                                           'ancestors', 'members', 'versions', 'categories', 'forums',
                                                           'meeting', 'issue', 'news', 'document', 'forum', 'calendar')

        read_only_fields = ('project', 'status', 'is_public', 'forums')

    @staticmethod
    def get_has_versions(obj) -> bool:
        return bool(list(obj.versions.all()))

    @staticmethod
    def validate_slug(value):
        if not re.match(r'^[a-z0-9_-]+$', str(value)):
            raise serializers.ValidationError('식별자는 영문 소문자(a-z), 숫자, 대쉬(-), 밑줄(_)만 사용할 수 있습니다.')
        return value

    def validate_parent(self, value):
        if value and self.instance:
            if value.pk == self.instance.pk:
                raise serializers.ValidationError('상위 워크스페이스로 자기 자신을 지정할 수 없습니다.')
            curr = value
            visited = {self.instance.pk}
            while curr:
                if curr.pk in visited:
                    raise serializers.ValidationError('상위 워크스페이스 계층 구조에 순환 참조가 존재합니다.')
                visited.add(curr.pk)
                curr = curr.parent
        return value

    # 메서드 복구
    @staticmethod
    def get_parent_name(obj):
        return obj.parent.name if obj.parent else None

    @staticmethod
    def get_status_display(obj):
        return obj.get_status_display()

    def get_ancestors(self, obj):
        request = self.context.get('request')
        user = getattr(request, 'user', None) if request else None
        qs = obj.get_ancestors()
        if not (user and user.is_authenticated and (user.is_superuser or getattr(user, 'work_manager', False))):
            qs = qs.exclude(status='9')
            if user and user.is_authenticated:
                qs = qs.filter(Q(is_public=True) | Q(members__user=user)).distinct()
            else:
                qs = qs.filter(is_public=True)
        return SimpleIssueProjectSerializer(qs, many=True).data

    def get_versions(self, obj):
        request = self.context.get('request')
        user = getattr(request, 'user', None) if request else None
        versions = Version.objects.accessible_from(obj).exclude(project__status='9')
        if not (user and user.is_authenticated and (user.is_superuser or getattr(user, 'work_manager', False))):
            if user and user.is_authenticated:
                versions = versions.filter(
                    Q(project__is_public=True) | Q(project__members__user=user)
                ).distinct()
            else:
                versions = versions.filter(project__is_public=True)
        return VersionInIssueProjectSerializer(versions, many=True).data

    def get_sub_projects(self, obj):
        sub_projects = obj.issueproject_set.exclude(status='9').filter(is_hidden=False)
        request = self.context.get('request')
        user = getattr(request, 'user', None) if request else None
        if user and user.is_authenticated:
            if not (user.is_superuser or getattr(user, 'work_manager', False)):
                sub_projects = sub_projects.filter(Q(is_public=True) | Q(members__user=user)).distinct()
        else:
            sub_projects = sub_projects.filter(is_public=True)
        return IssueProjectListSerializer(sub_projects, many=True, read_only=True, context=self.context).data

    def get_parent_visible(self, obj):
        return self.get_visible(obj.parent) if obj.parent else False

    @transaction.atomic
    def create(self, validated_data):
        request = self.context.get('request')
        user = getattr(request, 'user', None) if request else None
        is_superuser = bool(user and user.is_authenticated and user.is_superuser)
        if not is_superuser and validated_data.get('type') == '1':
            raise PermissionDenied('본사관리(type=1) 워크스페이스는 슈퍼유저만 생성할 수 있습니다.')

        module_values = {
            'meeting': validated_data.pop('meeting', True),
            'issue': validated_data.pop('issue', True),
            'news': validated_data.pop('news', True),
            'document': validated_data.pop('document', True),
            'forum': validated_data.pop('forum', True),
            'calendar': validated_data.pop('calendar', True),
        }

        try:
            project = IssueProject.objects.create(**validated_data)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)

        module_fields = ['meeting', 'issue', 'news', 'document', 'forum', 'calendar']
        has_custom_module = any(
            field in self.initial_data and module_values[field] is not True
            for field in module_fields
        )
        if any(field in self.initial_data for field in module_fields):
            if request and has_custom_module:
                if not (user.is_superuser or getattr(user, 'work_manager', False)):
                    if project.parent:
                        PermissionService.check_module_permission(user, project.parent)
                    elif not Member.objects.filter(
                        user=user, roles__permissions__code='project.module'
                    ).exclude(project__status__in=('2', '9')).exists():
                        raise PermissionDenied("모듈을 수정할 권한이 없습니다.")
            Module.objects.create(project=project, **module_values)
        else:
            Module.objects.create(project=project)

        if hasattr(self.initial_data, 'getlist'):
            allowed_roles = self.initial_data.getlist('allowed_roles')
            trackers = self.initial_data.getlist('trackers')
        else:
            allowed_roles = self.initial_data.get('allowed_roles')
            trackers = self.initial_data.get('trackers')

        if allowed_roles:
            parsed_role_ids = [int(r) for r in allowed_roles if str(r).isdigit()]
            role_qs = Role.objects.filter(pk__in=parsed_role_ids)
            if not is_superuser and role_qs.filter(Q(is_confidential=True) | Q(category='ibs_hq_manage')).exists():
                raise PermissionDenied('보안 격리 또는 본사 관리 역할은 슈퍼유저만 지정할 수 있습니다.')
            project.allowed_roles.set(role_qs)
        if trackers:
            parsed_tracker_ids = [int(t) for t in trackers if str(t).isdigit()]
            project.trackers.set(parsed_tracker_ids)

        return project

    @transaction.atomic
    def update(self, instance, validated_data):
        request = self.context.get('request')
        user = getattr(request, 'user', None) if request else None
        is_superuser = bool(user and user.is_authenticated and user.is_superuser)

        if 'slug' in validated_data and validated_data['slug'] != instance.slug:
            raise serializers.ValidationError({'slug': '워크스페이스 식별자는 저장 후 변경할 수 없습니다.'})
        if 'status' in self.initial_data and str(self.initial_data.get('status')) != str(instance.status):
            if not (user and user.is_authenticated and (user.is_superuser or getattr(user, 'work_manager', False))):
                raise serializers.ValidationError({'status': '워크스페이스 상태는 전용 액션(닫기/잠금)을 통해서만 변경할 수 있습니다.'})
        if not is_superuser:
            if 'type' in validated_data and validated_data['type'] != instance.type:
                raise PermissionDenied('워크스페이스 유형은 슈퍼유저만 변경할 수 있습니다.')
            if 'company' in validated_data and validated_data['company'].pk != instance.company_id:
                raise PermissionDenied('워크스페이스 소속 회사는 슈퍼유저만 변경할 수 있습니다.')

        module_updates = {
            'meeting': validated_data.pop('meeting', None),
            'issue': validated_data.pop('issue', None),
            'news': validated_data.pop('news', None),
            'document': validated_data.pop('document', None),
            'forum': validated_data.pop('forum', None),
            'calendar': validated_data.pop('calendar', None),
        }

        module_fields = ['meeting', 'issue', 'news', 'document', 'forum', 'calendar']
        if any(field in self.initial_data for field in module_fields):
            try:
                module = instance.module
            except Module.DoesNotExist:
                module = Module.objects.create(project=instance)

            module_changed = any(
                module_updates[field] is not None and getattr(module, field) != module_updates[field]
                for field in module_fields
            )
            if module_changed:
                if request:
                    PermissionService.check_module_permission(request.user, instance)
                for field, val in module_updates.items():
                    if val is not None:
                        setattr(module, field, val)
                module.save()

        if hasattr(self.initial_data, 'getlist'):
            allowed_roles = self.initial_data.getlist('allowed_roles') if 'allowed_roles' in self.initial_data else None
            trackers = self.initial_data.getlist('trackers') if 'trackers' in self.initial_data else None
        else:
            allowed_roles = self.initial_data.get('allowed_roles')
            trackers = self.initial_data.get('trackers')

        if allowed_roles is not None:
            parsed_role_ids = [int(r) for r in allowed_roles if str(r).isdigit()]
            role_qs = Role.objects.filter(pk__in=parsed_role_ids)
            if not is_superuser and role_qs.filter(Q(is_confidential=True) | Q(category='ibs_hq_manage')).exists():
                raise PermissionDenied('보안 격리 또는 본사 관리 역할은 슈퍼유저만 지정할 수 있습니다.')
            instance.allowed_roles.set(role_qs)
        if trackers is not None:
            parsed_tracker_ids = [int(t) for t in trackers if str(t).isdigit()]
            instance.trackers.set(parsed_tracker_ids)

        try:
            return super().update(instance, validated_data)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)


class ModuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Module
        fields = ('pk', 'project', 'meeting', 'issue', 'news', 'document',
                  'forum', 'calendar')

    def validate(self, attrs):
        if self.instance and 'project' in attrs and attrs['project'].pk != self.instance.project_id:
            raise serializers.ValidationError({'project': '모듈의 소속 워크스페이스는 변경할 수 없습니다.'})
        return attrs


class RoleSerializer(serializers.ModelSerializer):
    issue_visible_desc = serializers.CharField(source='get_issue_visible_display', read_only=True)
    user_visible_desc = serializers.CharField(source='get_user_visible_display', read_only=True)
    permissions = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=Permission.objects.all(),
        required=False
    )

    def validate(self, attrs):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        is_superuser = bool(user and user.is_authenticated and user.is_superuser)

        category = attrs.get('category')
        if category is None and self.instance:
            category = self.instance.category
        if category is None:
            category = 'work_space'

        if user and user.is_authenticated and not is_superuser:
            if attrs.get('is_confidential') is True or (self.instance and self.instance.is_confidential):
                raise serializers.ValidationError({'is_confidential': '보안 격리 역할은 슈퍼유저만 생성/수정할 수 있습니다.'})
            if category == 'ibs_hq_manage' or (self.instance and self.instance.category == 'ibs_hq_manage'):
                raise serializers.ValidationError({'category': '본사 관리 역할은 슈퍼유저만 생성/수정할 수 있습니다.'})

        permissions = attrs.get('permissions')
        if permissions is not None:
            if user and user.is_authenticated and not is_superuser:
                if any(perm.is_confidential for perm in permissions):
                    raise serializers.ValidationError({'permissions': '보안 격리 권한은 슈퍼유저만 부여할 수 있습니다.'})
            valid_permissions = []
            for perm in permissions:
                is_valid = False
                if category == 'work_space' and perm.is_for_workspace:
                    is_valid = True
                elif category == 'ibs_hq_manage' and perm.is_for_hq:
                    is_valid = True
                elif category == 'ibs_pr_manage' and perm.is_for_project:
                    is_valid = True

                if is_valid:
                    valid_permissions.append(perm)

            attrs['permissions'] = valid_permissions
        return attrs

    class Meta:
        model = Role
        fields = ('pk', 'name', 'assignable', 'issue_visible', 'issue_visible_desc', 'user_visible',
                  'user_visible_desc', 'permissions', 'category', 'is_for_dev_project', 'is_confidential', 'order', 'creator', 'created', 'updated')
        read_only_fields = ('creator',)


class PermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Permission
        fields = ('pk', 'module', 'is_for_workspace', 'is_for_hq', 'is_for_project', 'is_confidential', 'code', 'name', 'description')


class MemberSerializer(serializers.ModelSerializer):
    user = SimpleUserSerializer(read_only=True)
    project = SimpleIssueProjectSerializer(read_only=True)
    roles = RoleInMemberSerializer(many=True, read_only=True)

    # 업데이트용 쓰기 전용 필드
    user_id = serializers.PrimaryKeyRelatedField(source='user', queryset=User.objects.all(),
                                                 write_only=True, required=False)
    slug = serializers.SlugField(write_only=True, required=False)
    role_ids = serializers.PrimaryKeyRelatedField(source='roles', queryset=Role.objects.all(),
                                                  many=True, write_only=True, required=False)

    class Meta:
        model = Member
        fields = ('pk', 'user', 'project', 'roles', 'created', 'user_id', 'slug', 'role_ids')

    def _validate_roles_for_project(self, project, roles):
        if not roles:
            return
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if user and user.is_authenticated and user.is_superuser:
            return
        if any(r.is_confidential or r.category == 'ibs_hq_manage' for r in roles):
            raise serializers.ValidationError({'role_ids': '보안 격리 또는 본사 관리 역할은 슈퍼유저만 부여할 수 있습니다.'})
        allowed_ids = set(project.allowed_roles.values_list('pk', flat=True))
        if allowed_ids and any(r.pk not in allowed_ids for r in roles):
            raise serializers.ValidationError({'role_ids': '이 워크스페이스에서 허용되지 않은 역할이 포함되어 있습니다.'})

    @transaction.atomic
    def create(self, validated_data):
        slug = validated_data.pop('slug', None)
        roles = validated_data.pop('roles', [])
        if not slug:
            raise serializers.ValidationError({'slug': '워크스페이스 슬러그가 필요합니다.'})

        try:
            project = IssueProject.objects.get(slug=slug)
        except IssueProject.DoesNotExist:
            raise serializers.ValidationError({'slug': '존재하지 않는 워크스페이스입니다.'})

        if project.status in ('2', '9'):
            raise PermissionDenied('닫힘 또는 잠금보관 상태의 워크스페이스에는 구성원을 추가할 수 없습니다.')

        target_user = validated_data.get('user')
        if not target_user:
            raise serializers.ValidationError({'user_id': '사용자를 선택해야 합니다.'})
        if Member.objects.filter(project=project, user=target_user).exists():
            raise serializers.ValidationError({'user_id': '이미 이 워크스페이스에 등록된 구성원입니다.'})

        self._validate_roles_for_project(project, roles)

        try:
            member = Member.objects.create(project=project, **validated_data)
        except IntegrityError:
            raise serializers.ValidationError({'user_id': '이미 이 워크스페이스에 등록된 구성원입니다.'})

        if roles:
            member.roles.set(roles)
        return member

    @transaction.atomic
    def update(self, instance, validated_data):
        request = self.context.get('request')
        actor = getattr(request, 'user', None)
        is_superuser = bool(actor and actor.is_authenticated and actor.is_superuser)

        if 'user' in validated_data and validated_data['user'].pk != instance.user_id:
            raise serializers.ValidationError({'user_id': '구성원의 사용자는 변경할 수 없습니다.'})

        if not is_superuser and instance.roles.filter(is_confidential=True).exists():
            raise PermissionDenied('보안 격리 역할을 보유한 구성원은 슈퍼유저만 수정할 수 있습니다.')

        roles = validated_data.pop('roles', None)
        if roles is not None:
            self._validate_roles_for_project(instance.project, roles)
            instance.roles.set(roles)

        instance.save()
        return instance


class ProjectMemberUserSerializer(serializers.Serializer):
    """워크스페이스 멤버 유저 정보 반환 (담당자 선택 드롭다운용)"""
    pk = serializers.IntegerField()  # Member pk
    user_id = serializers.SerializerMethodField()
    username = serializers.SerializerMethodField()
    roles = serializers.SerializerMethodField()
    is_assignable = serializers.SerializerMethodField()

    @staticmethod
    def get_user_id(obj):
        return obj['user']['pk']

    @staticmethod
    def get_username(obj):
        return obj['user']['username']

    @staticmethod
    def get_roles(obj):
        return obj['roles']

    @staticmethod
    def get_is_assignable(obj):
        return any(role.get('assignable', False) for role in obj.get('roles', []))


class ProjectSubscriptionSerializer(serializers.ModelSerializer):
    user = serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), required=False)

    class Meta:
        model = ProjectSubscription
        fields = ('pk', 'user', 'project', 'created_at')

    def create(self, validated_data):
        request = self.context.get('request')
        if request and request.user:
            target_user = validated_data.get('user')
            if not target_user or not (request.user.is_superuser or request.user.work_manager):
                validated_data['user'] = request.user
        return super().create(validated_data)


class SimpleIssueStatusSerializer(serializers.ModelSerializer):
    class Meta:
        from work.models.issue import IssueStatus
        model = IssueStatus
        fields = ('pk', 'name', 'closed')


class SimplePrioritySerializer(serializers.ModelSerializer):
    class Meta:
        from work.models.issue import CodeIssuePriority
        model = CodeIssuePriority
        fields = ('pk', 'name')


class SimpleCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = IssueCategory
        fields = ('pk', 'name')


class SimpleIssueSerializer(serializers.ModelSerializer):
    project = SimpleIssueProjectSerializer(read_only=True)
    tracker = TrackerInIssueProjectSerializer(read_only=True)
    status = SimpleIssueStatusSerializer(read_only=True)
    priority = SimplePrioritySerializer(read_only=True)
    category = SimpleCategorySerializer(read_only=True)
    assigned_to = SimpleUserSerializer(read_only=True)
    creator = SimpleUserSerializer(read_only=True)
    watchers = SimpleUserSerializer(many=True, read_only=True)
    expected_duration_display = serializers.CharField(source='get_expected_duration_display', read_only=True)

    class Meta:
        model = Issue
        fields = ('pk', 'project', 'subject', 'status', 'tracker', 'priority',
                  'fixed_version', 'category', 'assigned_to', 'creator', 'watchers',
                  'start_date', 'due_date',
                  'expected_duration', 'expected_duration_display', 'done_ratio', 'closed')


class VersionListSerializer(serializers.ModelSerializer):
    project = SimpleIssueProjectSerializer(read_only=True)
    status_desc = serializers.CharField(source='get_status_display', read_only=True)
    sharing_desc = serializers.CharField(source='get_sharing_display', read_only=True)
    is_default = serializers.SerializerMethodField(read_only=True)

    open_num = serializers.SerializerMethodField(read_only=True)
    closed_num = serializers.SerializerMethodField(read_only=True)
    total_num = serializers.SerializerMethodField(read_only=True)
    done_ratio = serializers.SerializerMethodField(read_only=True)
    recent_issues = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = Version
        fields = ('pk', 'project', 'name', 'status', 'status_desc', 'sharing',
                  'sharing_desc', 'effective_date', 'description', 'is_default',
                  'open_num', 'closed_num', 'total_num', 'done_ratio', 'recent_issues')

    @staticmethod
    def get_is_default(obj) -> bool:
        default_ver = obj.project.default_version
        return True if default_ver and default_ver.pk == obj.pk else False

    @staticmethod
    def get_closed_num(obj) -> int:
        if hasattr(obj, 'annotated_closed_num'):
            return obj.annotated_closed_num
        return obj.issues.filter(status__closed=True).count()

    @staticmethod
    def get_open_num(obj) -> int:
        if hasattr(obj, 'annotated_open_num'):
            return obj.annotated_open_num
        return obj.issues.filter(status__closed=False).count()

    @staticmethod
    def get_total_num(obj) -> int:
        if hasattr(obj, 'annotated_total_num'):
            return obj.annotated_total_num
        return obj.issues.count()

    def get_done_ratio(self, obj) -> float:
        # 1. 이슈가 아예 없는 경우
        total_num = self.get_total_num(obj)
        if total_num == 0:
            return 0
        # 2. 종료된 업무가 없는 경우
        closed_num = self.get_closed_num(obj)
        if closed_num == 0:
            return 0
        else:
            return round(closed_num / total_num * 100, 2)

    @extend_schema_field(SimpleIssueSerializer(many=True))
    def get_recent_issues(self, obj):
        if 'issues' in getattr(obj, '_prefetched_objects_cache', {}):
            return SimpleIssueSerializer(list(obj.issues.all())[:5], many=True, read_only=True).data
        request = self.context.get('request') if hasattr(self, 'context') and self.context else None
        user = getattr(request, 'user', None)
        qs = obj.issues.all()
        if user and user.is_authenticated and not (user.is_superuser or getattr(user, 'work_manager', False)):
            from apiV1.views.work.issue import build_issue_queryset
            qs = build_issue_queryset(user, qs)
        return SimpleIssueSerializer(qs.order_by('-id')[:5], many=True, read_only=True).data


class VersionSerializer(VersionListSerializer):
    issues = SimpleIssueSerializer(many=True, read_only=True)

    class Meta(VersionListSerializer.Meta):
        fields = VersionListSerializer.Meta.fields + ('issues',)

    @transaction.atomic
    def create(self, validated_data):
        project = validated_data.get('project')
        if not project:
            project_slug = self.initial_data.get('project')
            if project_slug:
                try:
                    project = IssueProject.objects.get(slug=project_slug)
                    validated_data['project'] = project
                except IssueProject.DoesNotExist:
                    raise serializers.ValidationError({'project': 'Invalid project slug'})

        if not project:
            raise serializers.ValidationError({'project': 'Project is required'})

        is_default = self.initial_data.get('is_default', False)
        if isinstance(is_default, str):
            is_default = is_default.lower() in ['true', '1']

        version = Version.objects.create(**validated_data)
        if is_default:
            project.default_version = version
            project.save()
        return version

    @transaction.atomic
    def update(self, instance, validated_data):
        raw_is_default = self.initial_data.get('is_default', None)
        project = validated_data.get('project', instance.project)

        if raw_is_default is not None:
            if isinstance(raw_is_default, str):
                is_default = raw_is_default.lower() in ['true', '1']
            else:
                is_default = bool(raw_is_default)

            if is_default:
                project.default_version = instance
                project.save(update_fields=['default_version'])
            elif project.default_version_id == instance.pk:
                project.default_version = None
                project.save(update_fields=['default_version'])

        return super().update(instance, validated_data)


class ProjectBookmarkSerializer(serializers.ModelSerializer):
    user = serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), required=False)
    project_name = serializers.CharField(source='project.name', read_only=True)
    project_slug = serializers.CharField(source='project.slug', read_only=True)

    class Meta:
        model = ProjectBookmark
        fields = ('pk', 'user', 'project', 'project_name', 'project_slug', 'order', 'created')

    def create(self, validated_data):
        request = self.context.get('request')
        if request and request.user:
            if not validated_data.get('user') or not (
                    request.user.is_superuser or request.user.work_manager
            ):
                validated_data['user'] = request.user
        return super().create(validated_data)
