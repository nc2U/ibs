from django.db import transaction
from django.db.models import Q, Prefetch
from django.http import Http404
from django_filters.rest_framework import FilterSet, BooleanFilter, CharFilter, DateFilter
from rest_framework import viewsets, serializers, permissions, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apiV1.pagination import PageNumberPaginationTwenty, PageNumberPaginationOneHundred
from apiV1.permissions._utils import _parse_bounded_int
from apiV1.permissions.auth_perms import IsWorkManagerReadOnly
from apiV1.permissions.work_perms import ProjectPermission
from apiV1.serializers.work import IssueProjectSerializer, IssueProjectListSerializer, \
    ModuleSerializer, RoleSerializer, PermissionSerializer, MemberSerializer, \
    ProjectMemberUserSerializer, VersionSerializer, VersionListSerializer
from apiV1.serializers.work import ProjectSubscriptionSerializer, ProjectBookmarkSerializer
from apiV1.views.work._common import (
    _WorkModelErrorMixin,
    get_accessible_issue_project_ids,
    get_effective_member_project_ids,
)
from work.models import IssueProject, Module, Role, Permission, Member, ProjectSubscription, \
    ProjectBookmark, Version


# Work --------------------------------------------------------------------------
class IssueProjectFilter(FilterSet):
    status__exclude = CharFilter(field_name='status', exclude=True, label='사용여부-제외')
    parent__isnull = BooleanFilter(field_name='parent', lookup_expr='isnull', label='최상위 워크스페이스')
    parent__exclude = CharFilter(field_name='parent__slug', exclude=True, label='상위 워크스페이스-제외')
    project = CharFilter(field_name='slug', lookup_expr='exact', label='워크스페이스')
    project__exclude = CharFilter(field_name='slug', exclude=True, label='워크스페이스-제외')
    is_public__exclude = BooleanFilter(field_name='is_public', exclude=True, label='공개여부-제외')

    name = CharFilter(field_name='name', lookup_expr='icontains', label='이름-포함')
    name__exclude = CharFilter(field_name='name', lookup_expr='icontains', exclude=True, label='이름-제외')
    name__startswith = CharFilter(field_name='name', lookup_expr='istartswith', label='이름-시작')
    name__endswith = CharFilter(field_name='name', lookup_expr='iendswith', label='이름-끝')
    name__isnull = BooleanFilter(field_name='name', lookup_expr='isnull', label='이름-없음')

    description = CharFilter(field_name='description', lookup_expr='icontains', label='설명-포함')
    description__exclude = CharFilter(field_name='description', lookup_expr='icontains', exclude=True, label='설명-제외')
    description__startswith = CharFilter(field_name='description', lookup_expr='istartswith', label='설명-시작')
    description__endswith = CharFilter(field_name='description', lookup_expr='iendswith', label='설명-끝')
    description__isnull = BooleanFilter(field_name='description', lookup_expr='isnull', label='설명-없음')

    from_created = DateFilter(field_name='created__date', lookup_expr='gte', label='등록일자-시작')
    to_created = DateFilter(field_name='created__date', lookup_expr='lte', label='등록일자-기한')
    from_updated = DateFilter(field_name='updated__date', lookup_expr='gte', label='수정일자-시작')
    to_updated = DateFilter(field_name='updated__date', lookup_expr='lte', label='수정일자-기한')

    bookmark = BooleanFilter(method='filter_bookmark', label='북마크 여부')
    my_project = BooleanFilter(method='filter_my_project', label='내 워크스페이스 여부')
    is_hidden = BooleanFilter(field_name='is_hidden', label='숨김 여부')
    include_hidden = BooleanFilter(method='filter_include_hidden', label='숨김 워크스페이스 포함 여부')

    def filter_include_hidden(self, queryset, name, value):
        return queryset

    def filter_bookmark(self, queryset, name, value):
        if self.request and self.request.user.is_authenticated:
            if value is True:
                return queryset.filter(bookmarked_by__user=self.request.user)
            elif value is False:
                return queryset.exclude(bookmarked_by__user=self.request.user)
        return queryset

    def filter_my_project(self, queryset, name, value):
        if self.request and self.request.user.is_authenticated:
            user = self.request.user
            if user.is_superuser or getattr(user, 'work_manager', False):
                return queryset
            if value:
                return queryset.filter(members__user=user)
            else:
                return queryset.exclude(members__user=user)
        return queryset

    class Meta:
        model = IssueProject
        fields = ('company', 'type', 'status', 'parent__slug', 'project', 'is_public', 'is_hidden',
                  'name', 'members__user', 'description', 'bookmark', 'my_project')


class IssueProjectViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = IssueProject.objects.all()
    serializer_class = IssueProjectSerializer
    lookup_field = 'slug'
    permission_classes = (permissions.IsAuthenticated, ProjectPermission)
    pagination_class = PageNumberPaginationTwenty
    filterset_class = IssueProjectFilter
    ordering_fields = ('id', 'name', 'slug', 'type', 'status', 'order', 'created', 'updated')

    def filter_queryset(self, queryset):
        qs = super().filter_queryset(queryset)
        # detail 액션(retrieve, toggle_* 등) 및 my_projects에서는 숨김 워크스페이스 권한 조회를 위해 is_hidden 기본 필터링 생략
        if not getattr(self, 'detail', False) and self.action != 'my_projects':
            params = self.request.query_params
            if 'is_hidden' not in params and str(params.get('include_hidden', '')).lower() != 'true':
                qs = qs.filter(is_hidden=False)
        return qs

    @property
    def required_permission(self):
        if self.action == 'create':
            data = getattr(self.request, 'data', {}) if hasattr(self, 'request') and self.request else {}
            if data.get('parent') or data.get('parent_slug'):
                return 'project.create_sub'
            return 'project.create'
        mapping = {  # 매핑 로직 정의
            'create': 'project.create',
            'update': 'project.update',
            'partial_update': 'project.update',
            'toggle_public': 'project.public',
            'toggle_hidden': 'project.update',
            'toggle_close': 'project.close',
            'toggle_lock': 'project.delete',
            'update_members': 'project.member',
            'destroy': 'project.delete'
        }
        # 정의되지 않은 액션에 대해 기본 권한 반환
        return mapping.get(self.action, None)

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset()

        # 1. 슈퍼유저나 work_manager는 전체 워크스페이스 조회 가능
        if user.is_superuser or getattr(user, 'work_manager', False):
            base_qs = queryset
        else:  # 2. 비공개 워크스페이스는 (상속 포함) 멤버인 경우만, 잠금보관('9') 전면 제외
            accessible_ids = get_accessible_issue_project_ids(user, exclude_locked=True)
            base_qs = queryset.filter(pk__in=accessible_ids).exclude(status='9').distinct()

        # 3. Prefetch 최적화 추가 (N+1 문제 해결)
        bookmark_prefetch = Prefetch(
            'bookmarked_by',
            queryset=ProjectBookmark.objects.filter(user=user) if user.is_authenticated else ProjectBookmark.objects.none()
        )
        base_qs = base_qs.prefetch_related(
            'members__user', 'members__roles',
            'trackers', 'versions', 'categories__assigned_to',
            'allowed_roles', bookmark_prefetch
        )

        # 4. 액션에 따른 추가 필드 로드 최적화
        if self.action == 'list':
            return base_qs.select_related('company', 'module', 'creator')
        # For detail view, we can add non-recursive annotations as a hint
        return base_qs.select_related('company', 'module', 'creator', 'parent', 'default_version')

    def get_serializer_class(self):
        if self.action in ('list', 'all_projects', 'visible_projects', 'my_projects'):
            return IssueProjectListSerializer
        elif self.action == 'members':
            return ProjectMemberUserSerializer
        return IssueProjectSerializer

    def get_object(self):
        queryset = self.filter_queryset(self.get_queryset())
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        lookup_value = self.kwargs[lookup_url_kwarg]

        filter_kwargs = {self.lookup_field: lookup_value}
        try:
            obj = queryset.get(**filter_kwargs)
        except IssueProject.DoesNotExist:
            parsed_pk = _parse_bounded_int(lookup_value) if str(lookup_value).isdigit() else None
            if parsed_pk is not None:
                try:
                    obj = queryset.get(pk=parsed_pk)
                except IssueProject.DoesNotExist:
                    raise Http404
            else:
                raise Http404

        self.check_object_permissions(self.request, obj)
        return obj

    @action(detail=False, methods=['get'], pagination_class=None)
    def my_projects(self, request):
        user = request.user
        queryset = IssueProject.objects.filter(status='1')
        include_hidden = request.query_params.get('include_hidden') == 'true'
        is_hidden_param = request.query_params.get('is_hidden')
        if not include_hidden and is_hidden_param != 'true':
            queryset = queryset.filter(is_hidden=False)
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            member_ids = get_effective_member_project_ids(user, exclude_locked=True)
            queryset = queryset.filter(pk__in=member_ids).distinct()
        bookmark_prefetch = Prefetch(
            'bookmarked_by',
            queryset=ProjectBookmark.objects.filter(user=user) if user.is_authenticated else ProjectBookmark.objects.none()
        )
        queryset = queryset.prefetch_related(
            'members__user', 'members__roles', 'trackers',
            'versions', 'categories__assigned_to', 'allowed_roles', bookmark_prefetch,
        ).select_related('company', 'module', 'creator')
        queryset = self.filter_queryset(queryset)
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'])
    def members(self, request, slug=None):
        project = self.get_object()
        user = request.user
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            role_attrs = project.get_user_role_attributes(user)
            if role_attrs.get('user_visible') == 'NOP':
                members_data = [m for m in project.all_members() if m['user']['pk'] == user.pk]
                serializer = ProjectMemberUserSerializer(members_data, many=True)
                return Response(serializer.data)
        members_data = project.all_members()
        serializer = ProjectMemberUserSerializer(members_data, many=True)
        return Response(serializer.data)

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()

        # 1. PROTECT 핵심 데이터 존재 여부 선검사 (하위 워크스페이스 해제 전에 판별)
        from docs.models import Document, LawsuitCase
        from forum.models import Post
        has_project = hasattr(instance, 'project')
        has_meetings = instance.meetings.exists() if hasattr(instance, 'meetings') else False
        has_issues = instance.issue_set.exists() if hasattr(instance, 'issue_set') else False
        has_docs = Document.all_objects.filter(issue_project=instance).exists()
        has_lawsuits = LawsuitCase.objects.filter(issue_project=instance).exists()
        has_posts = Post.all_objects.filter(forum__project=instance).exists()

        has_protected_data = has_project or has_meetings or has_issues or has_docs or has_lawsuits or has_posts

        # 2-A. PROTECT 데이터가 존재하는 경우: '잠금보관(status=9)' 처리 (하위 워크스페이스 관계 보존)
        if has_protected_data:
            instance.status = '9'
            instance.save()
            return Response({
                'action': 'archived',
                'message': "워크스페이스 내에 업무/회의/문서/게시판 이력 등이 보존되어 있어 삭제되지 않고 '잠금보관' 처리되었습니다."
            }, status=status.HTTP_200_OK)

        # 2-B. PROTECT 데이터가 없는 경우에만 하위 워크스페이스 parent 해제 및 캐시 무효화 후 Hard Delete
        from work.signals import _invalidate_project_tree_cache
        children = list(instance.issueproject_set.all())
        if children:
            instance.issueproject_set.update(parent=None)
            for child in children:
                _invalidate_project_tree_cache(child)
        _invalidate_project_tree_cache(instance)

        self.perform_destroy(instance)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'])
    def toggle_close(self, request, slug=None):
        """워크스페이스 닫기 권한자용: 사용중(1) <-> 닫힘(2) 토글"""
        project = self.get_object()
        if project.status == '9':
            return Response({'detail': '잠금보관된 워크스페이스는 상태를 토글할 수 없습니다.'}, status=status.HTTP_400_BAD_REQUEST)

        project.status = '2' if project.status == '1' else '1'
        project.save()
        return Response({'status': project.status})

    @action(detail=True, methods=['post'])
    def toggle_lock(self, request, slug=None):
        """워크스페이스 삭제/잠금 권한자용: 잠금보관(9) <-> 사용중(1) 토글"""
        project = self.get_object()
        project.status = '1' if project.status == '9' else '9'
        project.save()
        return Response({'status': project.status})

    @action(detail=True, methods=['post'])
    def toggle_public(self, request, slug=None):
        project = self.get_object()
        project.is_public = not project.is_public
        project.save()
        return Response({'is_public': project.is_public})

    @action(detail=True, methods=['post'])
    def toggle_hidden(self, request, slug=None):
        project = self.get_object()
        project.is_hidden = not project.is_hidden
        project.save()
        return Response({'is_hidden': project.is_hidden})

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def update_members(self, request, slug=None):
        project = self.get_object()
        if project.status in ('2', '9'):
            return Response({'detail': '닫힘 또는 잠금보관 상태의 워크스페이스 멤버는 변경할 수 없습니다.'}, status=403)
        users = request.data.get('users', [])
        roles = request.data.get('roles', [])
        del_mem = request.data.get('del_mem')

        if users:
            if not isinstance(users, list):
                return Response({'detail': 'users는 배열 형태여야 합니다.'}, status=400)
            parsed_user_ids = []
            for raw_uid in users:
                uid = _parse_bounded_int(raw_uid)
                if uid is None:
                    return Response({'detail': '유효하지 않은 사용자 ID가 포함되어 있습니다.'}, status=400)
                parsed_user_ids.append(uid)

            role_objs = []
            if roles:
                if not isinstance(roles, list):
                    return Response({'detail': 'roles는 배열 형태여야 합니다.'}, status=400)
                parsed_role_ids = []
                for raw_rid in roles:
                    rid = _parse_bounded_int(raw_rid)
                    if rid is None:
                        return Response({'detail': '유효하지 않은 역할 ID가 포함되어 있습니다.'}, status=400)
                    parsed_role_ids.append(rid)
                role_objs = list(Role.objects.filter(pk__in=parsed_role_ids))
                if not request.user.is_superuser:
                    if any(r.is_confidential or r.category == 'ibs_hq_manage' for r in role_objs):
                        raise serializers.ValidationError({'roles': '보안 격리 또는 본사 관리 역할은 슈퍼유저만 부여할 수 있습니다.'})
                    allowed_ids = set(project.allowed_roles.values_list('pk', flat=True))
                    if allowed_ids and any(r.pk not in allowed_ids for r in role_objs):
                        raise serializers.ValidationError({'roles': '이 워크스페이스에서 허용되지 않은 역할이 포함되어 있습니다.'})

            for user_id in parsed_user_ids:
                existing = Member.objects.filter(user_id=user_id, project=project).prefetch_related('roles').first()
                if existing and roles and not request.user.is_superuser:
                    if any(r.is_confidential for r in existing.roles.all()):
                        raise PermissionDenied('보안 격리 역할을 보유한 멤버의 역할은 슈퍼유저만 변경할 수 있습니다.')
                member, _ = Member.objects.get_or_create(user_id=user_id, project=project)
                if roles:
                    member.roles.set(role_objs)
                member.save()
            return Response({'status': 'members updated'})
        elif del_mem is not None:
            del_mem_id = _parse_bounded_int(del_mem)
            if del_mem_id is None:
                return Response({'detail': '유효하지 않은 멤버 ID입니다.'}, status=400)
            target = Member.objects.filter(pk=del_mem_id, project=project).prefetch_related('roles').first()
            if target:
                if not request.user.is_superuser and any(r.is_confidential for r in target.roles.all()):
                    raise PermissionDenied('보안 격리 역할을 보유한 멤버는 슈퍼유저만 삭제할 수 있습니다.')
                target.delete()
            return Response({'status': 'member deleted'})

        return Response({'status': 'no action taken'}, status=400)

    def perform_create(self, serializer):
        parent_slug = self.request.data.get('parent_slug')
        parent_pk = self.request.data.get('parent')
        parent_project = None

        if parent_slug:
            try:
                parent_project = IssueProject.objects.get(slug=parent_slug)
            except IssueProject.DoesNotExist:
                raise serializers.ValidationError({"parent_slug": "부모 워크스페이스를 찾을 수 없습니다."})
        elif parent_pk not in (None, '', 'null'):
            parsed_parent_pk = _parse_bounded_int(parent_pk)
            if parsed_parent_pk is None:
                raise serializers.ValidationError({"parent": "부모 워크스페이스를 찾을 수 없습니다."})
            parent_project = IssueProject.objects.filter(pk=parsed_parent_pk).first()
            if not parent_project:
                raise serializers.ValidationError({"parent": "부모 워크스페이스를 찾을 수 없습니다."})

        if parent_project is not None:
            if not (self.request.user.is_superuser or getattr(self.request.user, 'work_manager', False)):
                user_perms = parent_project.get_user_permissions(self.request.user)
                if 'project.create_sub' not in user_perms:
                    raise PermissionDenied("하위 워크스페이스를 생성할 권한이 없습니다.")
            serializer.save(creator=self.request.user, parent=parent_project)
        else:
            serializer.save(creator=self.request.user)


class ModuleViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = Module.objects.exclude(project__status='9')
    serializer_class = ModuleSerializer
    permission_classes = (permissions.IsAuthenticated, ProjectPermission)
    ordering_fields = ('pk', 'project')

    @property
    def required_permission(self):
        mapping = {
            'create': 'project.module',
            'update': 'project.module',
            'partial_update': 'project.module',
            'destroy': 'project.module'
        }
        return mapping.get(self.action, None)

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().select_related('project')
        if user.is_superuser or getattr(user, 'work_manager', False):
            return queryset
        accessible_ids = get_accessible_issue_project_ids(user, exclude_locked=True)
        return queryset.filter(project_id__in=accessible_ids).distinct()


class RoleViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = Role.objects.all().select_related('creator')
    serializer_class = RoleSerializer
    permission_classes = (permissions.IsAuthenticated, IsWorkManagerReadOnly)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('category', 'is_confidential')
    search_fields = ('id',)
    ordering_fields = ('id', 'name', 'category', 'order', 'created', 'updated')

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset()
        # 슈퍼유저가 아닌 경우 보안 격리 역할(is_confidential=True)은 은닉
        if not user.is_superuser:
            queryset = queryset.filter(is_confidential=False)
        return queryset

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.pk in (1, 2):
            return Response(
                {'detail': '시스템 기본 역할(익명/일반사용자)은 삭제할 수 없습니다.'},
                status=status.HTTP_400_BAD_REQUEST
            )
        if not request.user.is_superuser and (instance.is_confidential or instance.category == 'ibs_hq_manage'):
            return Response(
                {'detail': '보안 격리 또는 본사 관리 역할은 슈퍼유저만 삭제할 수 있습니다.'},
                status=status.HTTP_403_FORBIDDEN
            )
        return super().destroy(request, *args, **kwargs)


class PermissionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Permission.objects.all()
    serializer_class = PermissionSerializer
    permission_classes = (permissions.IsAuthenticated,)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('is_for_workspace', 'is_for_hq', 'is_for_project', 'is_confidential', 'module')

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset()
        # 슈퍼유저가 아닌 경우 보안 격리 권한(is_confidential=True)은 은닉
        if not user.is_superuser:
            queryset = queryset.filter(is_confidential=False)
        category = self.request.query_params.get('category')
        if category == 'work_space':
            queryset = queryset.filter(is_for_workspace=True)
        elif category == 'ibs_hq_manage':
            queryset = queryset.filter(is_for_hq=True)
        elif category == 'ibs_pr_manage':
            queryset = queryset.filter(is_for_project=True)
        return queryset

    @action(detail=False, methods=['get'])
    def grouped(self, request, *args, **kwargs):
        """
        도메인(워크스페이스 / 본사 / 프로젝트)과 모듈별로 그룹화된 권한 목록 반환
        """
        queryset = self.get_queryset()
        data = {'work_space': {}, 'ibs_hq_manage': {}, 'ibs_pr_manage': {}}

        for perm in queryset:
            serialized = PermissionSerializer(perm).data
            if perm.is_for_workspace:
                if perm.module not in data['work_space']:
                    data['work_space'][perm.module] = []
                data['work_space'][perm.module].append(serialized)
            if perm.is_for_hq:
                if perm.module not in data['ibs_hq_manage']:
                    data['ibs_hq_manage'][perm.module] = []
                data['ibs_hq_manage'][perm.module].append(serialized)
            if perm.is_for_project:
                if perm.module not in data['ibs_pr_manage']:
                    data['ibs_pr_manage'][perm.module] = []
                data['ibs_pr_manage'][perm.module].append(serialized)
        return Response(data)


class MemberViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = Member.objects.exclude(project__status='9')
    serializer_class = MemberSerializer
    permission_classes = (permissions.IsAuthenticated, ProjectPermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('user',)
    ordering_fields = ('id', 'user', 'project', 'created')

    @property
    def required_permission(self):
        mapping = {
            'create': 'project.member',
            'update': 'project.member',
            'partial_update': 'project.member',
            'destroy': 'project.member'
        }
        return mapping.get(self.action, None)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if not request.user.is_superuser and instance.roles.filter(is_confidential=True).exists():
            raise PermissionDenied('보안 격리 역할을 보유한 멤버는 슈퍼유저만 삭제할 수 있습니다.')
        return super().destroy(request, *args, **kwargs)

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().select_related('project', 'user')
        if user.is_superuser or getattr(user, 'work_manager', False):
            return queryset.prefetch_related('roles')

        from work.models.project import Member as ProjectMember
        user_members = ProjectMember.objects.filter(user=user).prefetch_related('roles')
        user_visibility_order = {'ALL': 2, 'PRJ': 1, 'NOP': 0}
        best_user_visible = 'NOP'
        for member in user_members:
            for role in member.roles.all():
                if user_visibility_order.get(role.user_visible, 0) > user_visibility_order.get(best_user_visible, 0):
                    best_user_visible = role.user_visible

        from work.models.project import Role
        try:
            non_member_role = Role.objects.get(pk=2)
            non_member_user_visible = non_member_role.user_visible
        except Role.DoesNotExist:
            non_member_user_visible = 'NOP'
        if not user_members.exists():
            best_user_visible = non_member_user_visible

        member_project_ids = get_effective_member_project_ids(user, exclude_locked=True)
        if best_user_visible == 'ALL':
            return queryset.filter(
                Q(project__is_public=True) | Q(project_id__in=member_project_ids)
            ).distinct().prefetch_related('roles')
        elif best_user_visible == 'PRJ':
            return queryset.filter(project_id__in=member_project_ids).distinct().prefetch_related('roles')
        elif best_user_visible == 'NOP':
            return queryset.filter(user=user).prefetch_related('roles')
        return queryset.none()


class ProjectSubscriptionViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = ProjectSubscription.objects.exclude(project__status='9').select_related('user', 'project')
    serializer_class = ProjectSubscriptionSerializer
    permission_classes = (permissions.IsAuthenticated,)
    pagination_class = None
    filterset_fields = ('project',)
    ordering_fields = ('id', 'project', 'created_at')

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        target_user = self.request.query_params.get('user')
        if target_user and target_user.isdigit() and (user.is_superuser or getattr(user, 'work_manager', False)):
            parsed = _parse_bounded_int(target_user)
            if parsed is not None:
                return qs.filter(user_id=parsed)
        return qs.filter(user=user)

    def perform_create(self, serializer):
        project = serializer.validated_data.get('project')
        user = self.request.user
        if not project or project.status == '9':
            raise PermissionDenied('잠금보관되었거나 존재하지 않는 워크스페이스는 구독할 수 없습니다.')
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            if project.pk not in get_accessible_issue_project_ids(user, exclude_locked=True):
                raise PermissionDenied('해당 워크스페이스를 구독할 권한이 없습니다.')
        self._save_with_error_handling(serializer, user=user)

    def perform_update(self, serializer):
        project = serializer.validated_data.get('project', serializer.instance.project)
        user = self.request.user
        if not project or project.status == '9':
            raise PermissionDenied('잠금보관되었거나 존재하지 않는 워크스페이스는 구독할 수 없습니다.')
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            if project.pk not in get_accessible_issue_project_ids(user, exclude_locked=True):
                raise PermissionDenied('해당 워크스페이스를 구독할 권한이 없습니다.')
        self._save_with_error_handling(serializer, user=serializer.instance.user)

    @action(detail=False, methods=['post'], url_path='bulk-update')
    def bulk_update(self, request):
        user = self.request.user
        target_user_id = request.data.get('user')

        # 권한 제어: 관리자가 아닌 유저가 타인 아이디를 요청 시 본인 계정으로 고정
        if target_user_id and (user.is_superuser or user.work_manager):
            from django.contrib.auth import get_user_model
            User = get_user_model()
            try:
                target_user = User.objects.get(pk=target_user_id)
            except User.DoesNotExist:
                return Response({'detail': '사용자를 찾을 수 없습니다.'}, status=400)
        else:
            target_user = user

        project_ids = request.data.get('project_ids', [])
        if not isinstance(project_ids, list):
            return Response({'detail': 'project_ids는 배열 형태여야 합니다.'}, status=400)

        from django.db import transaction
        with transaction.atomic():
            # 기존 구독 조회
            existing_subs = ProjectSubscription.objects.filter(user=target_user)
            existing_project_ids = set(existing_subs.values_list('project_id', flat=True))

            raw_project_ids = set(int(pid) for pid in project_ids if str(pid).isdigit())
            accessible_qs = IssueProject.objects.exclude(status='9').filter(pk__in=raw_project_ids)
            if not (target_user.is_superuser or getattr(target_user, 'work_manager', False)):
                accessible_qs = accessible_qs.filter(
                    Q(is_public=True) | Q(members__user=target_user)
                ).distinct()
            target_project_ids = set(accessible_qs.values_list('pk', flat=True))

            # 삭제 처리
            to_delete = existing_project_ids - target_project_ids
            ProjectSubscription.objects.filter(user=target_user, project_id__in=to_delete).delete()

            # 생성 처리
            to_add = target_project_ids - existing_project_ids
            new_subs = [
                ProjectSubscription(user=target_user, project_id=pid)
                for pid in to_add
            ]
            ProjectSubscription.objects.bulk_create(new_subs)

        # 변경 이후의 전체 구독 목록 조회 및 반환
        updated_subs = ProjectSubscription.objects.filter(user=target_user)
        serializer = self.get_serializer(updated_subs, many=True)
        return Response(serializer.data)


class VersionFilter(FilterSet):
    status__exclude = CharFilter(field_name='status', exclude=True, label='상태-제외')

    class Meta:
        model = Version
        fields = ('status',)


class VersionViewSet(viewsets.ModelViewSet):
    queryset = Version.objects.all()
    serializer_class = VersionSerializer
    permission_classes = (permissions.IsAuthenticated, ProjectPermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_class = VersionFilter
    search_fields = ('name', 'description')

    def get_serializer_class(self):
        if self.action == 'list':
            return VersionListSerializer
        return VersionSerializer

    def get_queryset(self):
        user = self.request.user
        project_slug = self.request.query_params.get('project__slug')

        # 기본 쿼리셋
        queryset = Version.objects.exclude(project__status='9')

        # 1. 특정 워크스페이스 기준 조회가 요청된 경우
        if project_slug:
            try:
                project = IssueProject.objects.get(slug=project_slug)
                # 구현한 VersionManager 사용
                base_qs = Version.objects.accessible_from(project).exclude(project__status='9')

                # [보안 복원] 관리자가 아닌 경우, 접근 가능한 워크스페이스의 버전만 필터링
                if not (user.is_superuser or getattr(user, 'work_manager', False)):
                    accessible_projects = IssueProject.objects.filter(
                        Q(is_public=True) | Q(members__user=user)
                    ).values_list('pk', flat=True)
                    base_qs = base_qs.filter(project_id__in=accessible_projects)
            except IssueProject.DoesNotExist:
                return Version.objects.none()
        else:
            # 2. 전체 조회 (기존 로직 유지)
            if user.is_superuser or getattr(user, 'work_manager', False):
                base_qs = queryset
            else:
                base_qs = queryset.filter(
                    Q(project__is_public=True) | Q(project__members__user=user)
                ).distinct()

        # 3. 성능 최적화 (Count annotation으로 버전별 N+1 쿼리 제거 및 비공개 이슈 가시성 격리)
        from django.db.models import Count
        from apiV1.views.work.issue import build_issue_queryset
        from work.models.issue import Issue

        visible_issues_qs = build_issue_queryset(
            user, Issue.objects.select_related('tracker', 'project', 'status')
        ).order_by('-id')
        issue_filter = (
            Q()
            if (user.is_superuser or getattr(user, 'work_manager', False))
            else Q(issues__in=build_issue_queryset(user))
        )
        return base_qs.select_related('project__default_version').annotate(
            annotated_total_num=Count('issues', filter=issue_filter, distinct=True),
            annotated_open_num=Count('issues', filter=issue_filter & Q(issues__status__closed=False), distinct=True),
            annotated_closed_num=Count('issues', filter=issue_filter & Q(issues__status__closed=True), distinct=True),
        ).prefetch_related(Prefetch('issues', queryset=visible_issues_qs)).order_by('-effective_date', '-id')

    @property
    def required_permission(self):
        mapping = {
            'create': 'project.version',
            'update': 'project.version',
            'partial_update': 'project.version',
            'destroy': 'project.version'
        }
        return mapping.get(self.action, None)


class ProjectBookmarkViewSet(_WorkModelErrorMixin, viewsets.ModelViewSet):
    queryset = ProjectBookmark.objects.exclude(project__status='9')
    serializer_class = ProjectBookmarkSerializer
    permission_classes = (permissions.IsAuthenticated,)
    pagination_class = PageNumberPaginationOneHundred
    ordering_fields = ('id', 'order', 'created')

    def get_queryset(self):
        return self.queryset.filter(user=self.request.user).select_related('project')

    def perform_create(self, serializer):
        project = serializer.validated_data.get('project')
        user = self.request.user
        if not project or project.status == '9':
            raise PermissionDenied('잠금보관되었거나 존재하지 않는 워크스페이스는 북마크할 수 없습니다.')
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            if project.pk not in get_accessible_issue_project_ids(user, exclude_locked=True):
                raise PermissionDenied('해당 워크스페이스를 북마크할 권한이 없습니다.')
        self._save_with_error_handling(serializer, user=user)

    def perform_update(self, serializer):
        project = serializer.validated_data.get('project', serializer.instance.project)
        user = self.request.user
        if not project or project.status == '9':
            raise PermissionDenied('잠금보관되었거나 존재하지 않는 워크스페이스는 북마크할 수 없습니다.')
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            if project.pk not in get_accessible_issue_project_ids(user, exclude_locked=True):
                raise PermissionDenied('해당 워크스페이스를 북마크할 권한이 없습니다.')
        self._save_with_error_handling(serializer, user=serializer.instance.user)

    @action(detail=False, methods=['post'], url_path='toggle')
    @transaction.atomic
    def toggle(self, request):
        """단일 워크스페이스 북마크 토글 (추가/제거)"""
        project_id = _parse_bounded_int(request.data.get('project'))
        if project_id is None:
            return Response({'detail': 'project 필드가 필요합니다.'}, status=400)
        bm = ProjectBookmark.objects.filter(user=request.user, project_id=project_id).first()
        if bm:
            bm.delete()
            return Response({'bookmarked': False})
        accessible_ids = get_accessible_issue_project_ids(request.user, exclude_locked=True)
        if project_id not in accessible_ids:
            return Response({'detail': '존재하지 않거나 접근 권한이 없는 워크스페이스입니다.'}, status=404)

        count = ProjectBookmark.objects.filter(user=request.user).count()
        bm, created = ProjectBookmark.objects.get_or_create(
            user=request.user, project_id=project_id, defaults={'order': count}
        )
        serializer = self.get_serializer(bm)
        return Response({'bookmarked': True, **serializer.data})

    @action(detail=False, methods=['post'], url_path='reorder')
    def reorder(self, request):
        """북마크 순서 일괄 업데이트 (ordered_ids: [pk1, pk2, ...])"""
        ordered_ids = request.data.get('ordered_ids', [])
        if not isinstance(ordered_ids, list):
            return Response({'detail': 'ordered_ids는 배열 형태여야 합니다.'}, status=400)
        with transaction.atomic():
            for idx, raw_pk in enumerate(ordered_ids):
                pk = _parse_bounded_int(raw_pk)
                if pk is not None:
                    ProjectBookmark.objects.filter(pk=pk, user=request.user).update(order=idx)
        updated = self.get_queryset()
        serializer = self.get_serializer(updated, many=True)
        return Response(serializer.data)
