from django.db.models import Count, F, Q
from django.utils import timezone
from django.utils.html import escape
from django_filters import BooleanFilter
from django_filters.rest_framework import FilterSet
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apiV1.pagination import PageNumberPaginationTwenty, PageNumberPaginationOneHundred
from apiV1.permissions._utils import (
    get_issue_project_ids_with_permission,
    build_accessible_post_queryset,
)
from apiV1.permissions.auth_perms import permissions
from apiV1.permissions.work_perms import ForumPermission
from forum.models import Forum, PostCategory, Post, PostFile, PostImage, Comment, Tag
from ..serializers.forum import ForumSerializer, CategorySerializer, PostSerializer, PostLikeSerializer, \
    PostBlameSerializer, ImageSerializer, FileSerializer, CommentSerializer, \
    CommentLikeSerializer, CommentBlameSerializer, TagSerializer, PostInTrashSerializer


def _accessible_forum_project_q(user, prefix=''):
    readable_ip_ids = get_issue_project_ids_with_permission(user, 'forum.read')
    return Q(**{f'{prefix}project__is_public': True}) | Q(**{f'{prefix}project_id__in': readable_ip_ids})


# Forum --------------------------------------------------------------------------

class ForumViewSet(viewsets.ModelViewSet):
    queryset = Forum.objects.all()
    serializer_class = ForumSerializer
    permission_classes = (permissions.IsAuthenticated, ForumPermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('project__slug', 'search_able', 'manager_only', 'manager')

    @property
    def required_permission(self):
        mapping = {
            'list': 'forum.read',
            'retrieve': 'forum.read',
            'create': 'forum.manage',
            'update': 'forum.manage',
            'partial_update': 'forum.manage',
            'destroy': 'forum.manage'
        }
        return mapping.get(self.action, None)

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().exclude(project__status='9').annotate(
            annotated_post_count=Count(
                'post',
                filter=Q(post__deleted=None, post__is_faq=False),
                distinct=True
            ),
            annotated_all_post_count=Count(
                'post',
                filter=Q(post__deleted=None, post__is_faq=False),
                distinct=True
            ) + Count(
                'post__comments',
                filter=Q(post__deleted=None, post__is_faq=False),
                distinct=True
            )
        )
        if user.is_superuser:
            return queryset.select_related('project').prefetch_related('manager').order_by('id')
        return queryset.filter(
            _accessible_forum_project_q(user)
        ).distinct().select_related('project').prefetch_related('manager').order_by('id')


class CategoryViewSet(viewsets.ModelViewSet):
    queryset = PostCategory.objects.all()
    serializer_class = CategorySerializer
    permission_classes = (permissions.IsAuthenticated, ForumPermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('forum', 'parent', 'is_manager_only')

    @property
    def required_permission(self):
        # 카테고리 관리는 게시판 설정 관리 권한(forum.manage)으로 일원화
        mapping = {
            'list': 'forum.read',
            'retrieve': 'forum.read',
            'create': 'forum.manage',
            'update': 'forum.manage',
            'partial_update': 'forum.manage',
            'destroy': 'forum.manage'
        }
        return mapping.get(self.action, None)

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().exclude(forum__project__status='9')
        if user.is_superuser:
            return queryset.select_related('forum__project')
        return queryset.filter(
            _accessible_forum_project_q(user, 'forum__')
        ).distinct().select_related('forum__project')


class PostFilterSet(FilterSet):
    class Meta:
        model = Post
        fields = ('forum', 'forum__project', 'forum__project__slug', 'category', 'is_notice', 'is_faq', 'is_blind', 'creator')


class PostViewSet(viewsets.ModelViewSet):
    queryset = Post.objects.filter(deleted=None).select_related(
        'forum__project', 'category', 'creator__profile'
    ).prefetch_related('files', 'comments', 'forum__manager')
    serializer_class = PostSerializer
    permission_classes = (permissions.IsAuthenticated, ForumPermission)
    pagination_class = PageNumberPaginationTwenty
    filterset_class = PostFilterSet
    search_fields = ('title', 'content', 'files__file', 'creator__username')

    @property
    def required_permission(self):
        mapping = {
            'list': 'forum.read',
            'retrieve': 'forum.read',
            'hit': 'forum.read',
            'copy_and_create': 'forum.read',
            'create': 'forum.create',
            'update': 'forum.update',
            'partial_update': 'forum.update',
            'destroy': 'forum.delete'
        }
        return mapping.get(self.action, None)

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().annotate(
            scrape_count=Count('postscrape', distinct=True)
        )
        has_search = bool(self.request.query_params.get('search'))
        return build_accessible_post_queryset(
            user,
            base_qs=queryset,
            include_secret_blind_placeholders=not has_search,
        ).order_by('-is_notice', '-created', '-id')

    @action(detail=True, methods=['post'], url_path='hit')
    def hit(self, request, *args, **kwargs):
        instance = self.get_object()
        Post.objects.filter(pk=instance.pk).update(hit=F('hit') + 1)
        instance.refresh_from_db(fields=['hit'])
        return Response({'hit': instance.hit}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='copy')
    def copy_and_create(self, request, *args, **kwargs):
        # 복사할 원본 행을 self.get_object()로 조회 (RLS 및 권한 필터를 거쳐 IDOR 차단)
        org_instance = self.get_object()
        user = request.user
        is_admin = user.is_superuser
        is_origin_manager = org_instance._is_forum_manager(user)

        # 비밀글/블라인드 글 원문 탈취 방지: 열람 권한자만 복사 허용
        if org_instance.is_blind and not (is_admin or is_origin_manager):
            return Response(
                {'detail': '블라인드 처리된 게시물은 복사할 수 없습니다.'},
                status=status.HTTP_403_FORBIDDEN
            )
        if org_instance.is_secret and not (is_admin or is_origin_manager or org_instance.creator_id == user.pk):
            return Response(
                {'detail': '비밀글은 작성자 본인 또는 관리자만 복사할 수 있습니다.'},
                status=status.HTTP_403_FORBIDDEN
            )

        if not isinstance(request.data, dict):
            return Response({'detail': '올바른 요청 본문이 필요합니다.'}, status=status.HTTP_400_BAD_REQUEST)

        raw_forum_id = request.data.get('forum')
        try:
            target_forum_id = int(raw_forum_id)
        except (TypeError, ValueError):
            return Response({'detail': '유효한 대상 게시판 ID가 필요합니다.'}, status=status.HTTP_400_BAD_REQUEST)

        target_forum = Forum.objects.select_related('project').prefetch_related('manager').filter(pk=target_forum_id).first()
        if not target_forum:
            return Response({'detail': '대상 게시판을 찾을 수 없습니다.'}, status=status.HTTP_404_NOT_FOUND)

        if target_forum.project and target_forum.project.status in ('2', '9'):
            return Response(
                {'detail': '닫힘 또는 잠금 상태의 워크스페이스에는 게시물을 복사할 수 없습니다.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        is_target_mgr = any(m.pk == user.pk for m in target_forum.manager.all())
        if not is_admin:
            if target_forum.project_id not in get_issue_project_ids_with_permission(user, 'forum.create'):
                return Response({'detail': '대상 워크스페이스에 게시글을 작성할 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)
            if target_forum.manager_only and not is_target_mgr:
                return Response({'detail': '대상 게시판은 관리자 전용 게시판입니다.'}, status=status.HTTP_403_FORBIDDEN)

        now_str = timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M:%S')
        safe_username = escape(user.username)
        safe_forum_name = escape(org_instance.forum.name)
        add_text = f'<br /><br /><p>[이 게시물은 {safe_username} 님에 의해 {now_str} {safe_forum_name} 에서 복사됨]</p>'

        # 동일 포럼 복사 시 카테고리 유지 (관리자 전용 카테고리 권한 확인), 타 포럼 복사 시 초기화
        category_pk = None
        if org_instance.category and org_instance.category.forum_id == target_forum.pk:
            if not org_instance.category.is_manager_only or is_admin or is_target_mgr:
                category_pk = org_instance.category.pk

        new_instance_data = {
            'forum': target_forum.pk,
            'category': category_pk,
            'title': org_instance.title,
            'content': org_instance.content + add_text,
            'is_secret': org_instance.is_secret,
        }

        serializer = PostSerializer(data=new_instance_data, context={'request': request, 'view': self})
        serializer.is_valid(raise_exception=True)
        serializer.save(creator=user)

        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)


class PostLikeViewSet(viewsets.ModelViewSet):
    queryset = Post.objects.filter(deleted=None).select_related('forum__project').prefetch_related('forum__manager')
    serializer_class = PostLikeSerializer
    permission_classes = (permissions.IsAuthenticated, ForumPermission)
    http_method_names = ['put', 'patch', 'head', 'options']

    @property
    def required_permission(self):
        return 'forum.read'

    def get_queryset(self):
        return build_accessible_post_queryset(
            self.request.user,
            base_qs=self.queryset,
            include_secret_blind_placeholders=False,
        )


class PostBlameViewSet(viewsets.ModelViewSet):
    queryset = Post.objects.filter(deleted=None).select_related('forum__project').prefetch_related('forum__manager')
    serializer_class = PostBlameSerializer
    permission_classes = (permissions.IsAuthenticated, ForumPermission)
    http_method_names = ['put', 'patch', 'head', 'options']

    @property
    def required_permission(self):
        return 'forum.read'

    def get_queryset(self):
        return build_accessible_post_queryset(
            self.request.user,
            base_qs=self.queryset,
            include_secret_blind_placeholders=False,
        )


class PostFileViewSet(viewsets.ModelViewSet):
    queryset = PostFile.objects.filter(post__deleted__isnull=True)
    serializer_class = FileSerializer
    permission_classes = (permissions.IsAuthenticated, ForumPermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('post',)

    @property
    def required_permission(self):
        mapping = {
            'list': 'forum.read',
            'retrieve': 'forum.read',
            'hit': 'forum.read',
            'create': 'forum.create',
            'update': 'forum.update',
            'partial_update': 'forum.update',
            'destroy': 'forum.delete'
        }
        return mapping.get(self.action, None)

    def get_queryset(self):
        user = self.request.user
        qs = self.queryset.exclude(post__forum__project__status='9').select_related('post__forum__project', 'post__creator')
        if user.is_superuser:
            return qs.order_by('id')
        accessible_workspace = _accessible_forum_project_q(user, 'post__forum__')
        accessible_blind = Q(post__is_blind=False) | Q(post__forum__manager=user)
        accessible_secret = Q(post__is_secret=False) | Q(post__creator=user) | Q(post__forum__manager=user)
        return qs.filter(accessible_workspace & accessible_blind & accessible_secret).distinct().order_by('id')

    def perform_create(self, serializer):
        user = self.request.user
        post = serializer.validated_data.get('post')
        if post and not user.is_superuser:
            project = post.forum.project
            user_perms = project.get_user_permissions(user)
            is_mgr = post._is_forum_manager(user)
            if 'forum.update' not in user_perms and not is_mgr and post.creator_id != user.pk:
                raise PermissionDenied('본인이 작성한 게시물에만 파일을 첨부할 수 있습니다.')
        serializer.save()

    @action(detail=True, methods=['post'], url_path='hit')
    def hit(self, request, *args, **kwargs):
        instance = self.get_object()
        PostFile.objects.filter(pk=instance.pk).update(hit=F('hit') + 1)
        instance.refresh_from_db(fields=['hit'])
        return Response({'hit': instance.hit}, status=status.HTTP_200_OK)


class PostImageViewSet(viewsets.ModelViewSet):
    queryset = PostImage.objects.filter(post__deleted__isnull=True)
    serializer_class = ImageSerializer
    permission_classes = (permissions.IsAuthenticated, ForumPermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('post',)

    @property
    def required_permission(self):
        mapping = {
            'list': 'forum.read',
            'retrieve': 'forum.read',
            'create': 'forum.create',
            'update': 'forum.update',
            'partial_update': 'forum.update',
            'destroy': 'forum.delete'
        }
        return mapping.get(self.action, None)

    def get_queryset(self):
        user = self.request.user
        qs = self.queryset.exclude(post__forum__project__status='9').select_related('post__forum__project', 'post__creator')
        if user.is_superuser:
            return qs.order_by('id')
        accessible_workspace = _accessible_forum_project_q(user, 'post__forum__')
        accessible_blind = Q(post__is_blind=False) | Q(post__forum__manager=user)
        accessible_secret = Q(post__is_secret=False) | Q(post__creator=user) | Q(post__forum__manager=user)
        return qs.filter(accessible_workspace & accessible_blind & accessible_secret).distinct().order_by('id')

    def perform_create(self, serializer):
        user = self.request.user
        post = serializer.validated_data.get('post')
        if post and not user.is_superuser:
            project = post.forum.project
            user_perms = project.get_user_permissions(user)
            is_mgr = post._is_forum_manager(user)
            if 'forum.update' not in user_perms and not is_mgr and post.creator_id != user.pk:
                raise PermissionDenied('본인이 작성한 게시물에만 이미지를 첨부할 수 있습니다.')
        serializer.save()


class CommentFilterSet(FilterSet):
    is_comment = BooleanFilter(field_name='parent', lookup_expr='isnull', label='댓글')

    class Meta:
        model = Comment
        fields = ('creator', 'post', 'is_comment')


class CommentViewSet(viewsets.ModelViewSet):
    queryset = Comment.objects.filter(post__deleted=None).select_related(
        'creator__profile', 'post__forum__project', 'post__creator'
    ).prefetch_related(
        'replies__creator__profile',
        'replies__post__forum__manager',
        'replies__replies__creator__profile',
        'post__forum__manager',
    )
    serializer_class = CommentSerializer
    permission_classes = (permissions.IsAuthenticated, ForumPermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_class = CommentFilterSet

    @property
    def required_permission(self):
        mapping = {
            'list': 'forum.read',
            'retrieve': 'forum.read',
            'create': 'forum.create',
            'update': 'forum.update',
            'partial_update': 'forum.update',
            'destroy': 'forum.delete'
        }
        return mapping.get(self.action, None)

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().exclude(post__forum__project__status='9')
        if user.is_superuser:
            return queryset
        accessible_workspace = _accessible_forum_project_q(user, 'post__forum__')
        authorized_user = Q(post__creator=user) | Q(post__forum__manager=user)
        blind_guard = Q(post__is_blind=False) | Q(post__forum__manager=user)
        secret_guard = Q(post__is_secret=False) | authorized_user
        hide_guard = Q(post__is_hide_comment=False) | authorized_user

        return queryset.filter(accessible_workspace & blind_guard & secret_guard & hide_guard).distinct()

    def perform_create(self, serializer):
        serializer.save(creator=self.request.user)


class CommentLikeViewSet(viewsets.ModelViewSet):
    queryset = Comment.objects.filter(post__deleted=None).select_related(
        'post__forum__project', 'creator'
    ).prefetch_related('post__forum__manager')
    serializer_class = CommentLikeSerializer
    permission_classes = (permissions.IsAuthenticated, ForumPermission)
    http_method_names = ['put', 'patch', 'head', 'options']

    @property
    def required_permission(self):
        return 'forum.read'

    def get_queryset(self):
        user = self.request.user
        qs = self.queryset.exclude(post__forum__project__status='9')
        if user.is_superuser:
            return qs
        accessible_workspace = _accessible_forum_project_q(user, 'post__forum__')
        authorized_user = Q(post__creator=user) | Q(post__forum__manager=user)
        blind_guard = Q(post__is_blind=False) | Q(post__forum__manager=user)
        secret_guard = Q(post__is_secret=False) | authorized_user
        hide_guard = Q(post__is_hide_comment=False) | authorized_user | Q(creator=user)
        cmt_secret_guard = Q(secret=False) | authorized_user | Q(creator=user)
        return qs.filter(
            accessible_workspace & blind_guard & secret_guard & hide_guard & cmt_secret_guard
        ).distinct()


class CommentBlameViewSet(viewsets.ModelViewSet):
    queryset = Comment.objects.filter(post__deleted=None).select_related(
        'post__forum__project', 'creator'
    ).prefetch_related('post__forum__manager')
    serializer_class = CommentBlameSerializer
    permission_classes = (permissions.IsAuthenticated, ForumPermission)
    http_method_names = ['put', 'patch', 'head', 'options']

    @property
    def required_permission(self):
        return 'forum.read'

    def get_queryset(self):
        user = self.request.user
        qs = self.queryset.exclude(post__forum__project__status='9')
        if user.is_superuser:
            return qs
        accessible_workspace = _accessible_forum_project_q(user, 'post__forum__')
        authorized_user = Q(post__creator=user) | Q(post__forum__manager=user)
        blind_guard = Q(post__is_blind=False) | Q(post__forum__manager=user)
        secret_guard = Q(post__is_secret=False) | authorized_user
        hide_guard = Q(post__is_hide_comment=False) | authorized_user | Q(creator=user)
        cmt_secret_guard = Q(secret=False) | authorized_user | Q(creator=user)
        return qs.filter(
            accessible_workspace & blind_guard & secret_guard & hide_guard & cmt_secret_guard
        ).distinct()


class TagViewSet(viewsets.ModelViewSet):
    queryset = Tag.objects.all()
    serializer_class = TagSerializer
    permission_classes = (permissions.IsAuthenticated, ForumPermission)
    pagination_class = PageNumberPaginationOneHundred
    filterset_fields = ('forum', 'post')

    @property
    def required_permission(self):
        mapping = {
            'list': 'forum.read',
            'retrieve': 'forum.read',
            'create': 'forum.manage',
            'update': 'forum.manage',
            'partial_update': 'forum.manage',
            'destroy': 'forum.manage'
        }
        return mapping.get(self.action, None)

    def get_queryset(self):
        user = self.request.user
        qs = self.queryset.exclude(forum__project__status='9').select_related('forum__project').prefetch_related(
            'post__forum__manager'
        )
        if user.is_superuser:
            return qs.order_by('id')
        return qs.filter(
            _accessible_forum_project_q(user, 'forum__')
        ).distinct().order_by('id')


class PostInTrashViewSet(PostViewSet):
    queryset = Post.all_objects.filter(deleted__isnull=False)
    serializer_class = PostInTrashSerializer

    def create(self, request, *args, **kwargs):
        return Response(
            {'detail': '휴지통에서는 게시물을 직접 생성할 수 없습니다.'},
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    @action(detail=True, methods=['post'], url_path='hit')
    def hit(self, request, *args, **kwargs):
        return Response(
            {'detail': '휴지통 내 게시물은 조회수를 갱신할 수 없습니다.'},
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    @action(detail=True, methods=['post'], url_path='copy')
    def copy_and_create(self, request, *args, **kwargs):
        return Response(
            {'detail': '휴지통 내 게시물은 복사할 수 없습니다.'},
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    def get_queryset(self):
        user = self.request.user
        queryset = Post.all_objects.filter(
            deleted__isnull=False
        ).exclude(
            forum__project__status='9'
        ).select_related('forum__project', 'category', 'creator').prefetch_related('forum__manager')
        if user.is_superuser:
            return queryset
        readable_ip_ids = get_issue_project_ids_with_permission(user, 'forum.read')
        return queryset.filter(
            forum__project_id__in=readable_ip_ids
        ).filter(
            Q(creator=user) | Q(forum__manager=user)
        ).distinct().order_by('-deleted', '-id')

    def _can_manage_trash_post(self, request, instance):
        user = request.user
        if user.is_superuser:
            return True
        if instance.creator_id and instance.creator_id == user.pk:
            return True
        if instance._is_forum_manager(user):
            return True
        return False

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        if not self._can_manage_trash_post(request, instance):
            return Response(
                {'detail': '휴지통의 게시물을 복원할 권한이 없습니다. 관리자 또는 작성자 본인만 가능합니다.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        return super().update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if not self._can_manage_trash_post(request, instance):
            return Response(
                {'detail': '휴지통의 게시물을 영구 삭제할 권한이 없습니다. 관리자 또는 작성자 본인만 가능합니다.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        # [H-2] 휴지통에서 삭제 시 모델 기본 delete()의 소프트 삭제 대신 실제 DB 레코드 영구 삭제 수행
        instance.hard_delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
