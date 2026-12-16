from django.db import transaction
from django.db.models import F, Q
from rest_framework import serializers

from _utils.file_service import FileService
from accounts.models import Profile
from apiV1.permissions._utils import get_issue_project_ids_with_permission
from apiV1.serializers.accounts import SimpleUserSerializer
from docs.utils import validate_docs_uploaded_file, IMAGE_ALLOWED_EXTENSIONS
from forum.models import Forum, PostCategory, Post, PostFile, PostImage, Comment, Tag


def _is_forum_manager(forum, user):
    if not forum or not user or not user.is_authenticated:
        return False
    if hasattr(forum, '_prefetched_objects_cache') and 'manager' in forum._prefetched_objects_cache:
        return any(m.pk == user.pk for m in forum.manager.all())
    return forum.manager.filter(pk=user.pk).exists()


# Forum --------------------------------------------------------------------------
class ForumSerializer(serializers.ModelSerializer):
    post_count = serializers.SerializerMethodField(read_only=True)
    all_post_count = serializers.SerializerMethodField(read_only=True)
    last_post = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = Forum
        fields = ('pk', 'project', 'name', 'description', 'parent',
                  'search_able', 'manager_only', 'manager', 'post_count', 'all_post_count', 'last_post')

    def validate(self, attrs):
        if self.instance and 'project' in attrs and attrs['project'] != self.instance.project:
            raise serializers.ValidationError({'project': '게시판의 소속 워크스페이스는 변경할 수 없습니다.'})
        parent = attrs['parent'] if 'parent' in attrs else (self.instance.parent if self.instance else None)
        project = attrs['project'] if 'project' in attrs else (self.instance.project if self.instance else None)
        managers = attrs.get('manager')
        if managers is not None:
            inactive = [m.username for m in managers if not m.is_active]
            if inactive:
                raise serializers.ValidationError({'manager': '비활성 사용자는 게시판 관리자로 지정할 수 없습니다.'})
        if parent:
            if self.instance and parent.pk == self.instance.pk:
                raise serializers.ValidationError({'parent': '자기 자신을 상위 게시판으로 지정할 수 없습니다.'})
            if project and parent.project_id != project.pk:
                raise serializers.ValidationError({'parent': '상위 게시판의 워크스페이스가 현재 게시판과 일치하지 않습니다.'})
            visited = {self.instance.pk} if self.instance else set()
            curr = parent
            while curr is not None:
                if curr.pk in visited:
                    raise serializers.ValidationError({'parent': '상위 게시판 지정에 순환 참조가 발생합니다.'})
                visited.add(curr.pk)
                curr = curr.parent
        return attrs

    @staticmethod
    def get_post_count(obj):
        if hasattr(obj, 'annotated_post_count'):
            return obj.annotated_post_count
        if not hasattr(obj, '_cached_post_count'):
            obj._cached_post_count = obj.post_set.filter(deleted=None, is_faq=False).count()
        return obj._cached_post_count

    def get_all_post_count(self, obj):
        if hasattr(obj, 'annotated_all_post_count'):
            return obj.annotated_all_post_count
        post_count = self.get_post_count(obj)
        comment_count = Comment.objects.filter(post__forum=obj, post__deleted=None, post__is_faq=False).count()
        return post_count + comment_count

    def get_last_post(self, obj):
        last_post = getattr(obj, 'prefetched_last_posts', None)
        if isinstance(last_post, list):
            last_post = last_post[0] if last_post else None
        else:
            last_post = obj.post_set.filter(deleted=None, is_faq=False).select_related('creator').order_by('-created', '-id').first()
        if not last_post:
            return None

        request = self.context.get('request')
        user = request.user if request else None
        is_super = bool(user and user.is_authenticated and user.is_superuser)
        is_mgr = _is_forum_manager(obj, user)
        title = last_post.title
        creator_name = last_post.creator.username if last_post.creator else None

        if last_post.is_blind:
            if not (is_super or is_mgr):
                title = '블라인드 처리된 게시물입니다.'
                creator_name = None
        elif last_post.is_secret:
            is_author = bool(user and user.is_authenticated and last_post.creator_id == user.pk)
            if not (is_super or is_mgr or is_author):
                title = '비밀글입니다.'

        return {
            'pk': last_post.pk,
            'is_notice': last_post.is_notice,
            'title': title,
            'creator': creator_name,
            'created': last_post.created,
        }


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = PostCategory
        fields = ('pk', 'forum', 'color', 'name', 'parent', 'order', 'is_manager_only')

    def validate(self, attrs):
        if self.instance and 'forum' in attrs and attrs['forum'] != self.instance.forum:
            raise serializers.ValidationError({'forum': '카테고리의 소속 게시판은 변경할 수 없습니다.'})
        forum = attrs['forum'] if 'forum' in attrs else (self.instance.forum if self.instance else None)
        parent = attrs['parent'] if 'parent' in attrs else (self.instance.parent if self.instance else None)
        if parent:
            if self.instance and parent.pk == self.instance.pk:
                raise serializers.ValidationError({'parent': '자기 자신을 상위 카테고리로 지정할 수 없습니다.'})
            if forum and parent.forum_id != forum.pk:
                raise serializers.ValidationError({'parent': '상위 카테고리의 게시판이 현재 카테고리의 게시판과 일치하지 않습니다.'})
            visited = {self.instance.pk} if self.instance else set()
            curr = parent
            while curr is not None:
                if curr.pk in visited:
                    raise serializers.ValidationError({'parent': '상위 카테고리 지정에 순환 참조가 발생합니다.'})
                visited.add(curr.pk)
                curr = curr.parent
        return attrs


class FilesInPostSerializer(serializers.ModelSerializer):
    class Meta:
        model = PostFile
        fields = ('pk', 'post', 'file', 'file_name', 'file_size', 'file_type', 'hit')


class PostSerializer(serializers.ModelSerializer):
    forum_name = serializers.SlugField(source='forum', read_only=True)
    project_slug = serializers.CharField(source='forum.project.slug', read_only=True)
    project_name = serializers.CharField(source='forum.project.name', read_only=True)
    cate_name = serializers.SlugField(source='category', read_only=True)
    files = FilesInPostSerializer(many=True, read_only=True)
    creator = SimpleUserSerializer(read_only=True)
    my_like = serializers.SerializerMethodField(read_only=True)
    scrape = serializers.SerializerMethodField(read_only=True)
    my_scrape = serializers.SerializerMethodField(read_only=True)
    my_blame = serializers.SerializerMethodField(read_only=True)
    prev_pk = serializers.SerializerMethodField(read_only=True)
    next_pk = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = Post
        fields = ('pk', 'forum', 'forum_name', 'project_slug', 'project_name', 'category', 'cate_name', 'title',
                  'content', 'hit', 'like', 'my_like', 'scrape', 'my_scrape', 'blame',
                  'my_blame', 'ip', 'device', 'is_secret', 'password', 'is_hide_comment',
                  'is_notice', 'is_faq', 'is_blind', 'deleted', 'files', 'comments', 'creator',
                  'created', 'updated', 'is_new', 'prev_pk', 'next_pk')
        read_only_fields = ('ip', 'device', 'hit', 'like', 'blame', 'deleted', 'comments', 'created', 'updated')
        extra_kwargs = {
            'password': {'write_only': True}
        }

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        user = request.user if request else None
        is_super = bool(user and user.is_authenticated and user.is_superuser)
        is_mgr = _is_forum_manager(instance.forum, user)
        is_author = bool(user and user.is_authenticated and instance.creator_id and instance.creator_id == user.pk)

        # 비밀글(is_secret) 본문/파일/댓글 마스킹
        if instance.is_secret and not (is_super or is_mgr or is_author):
            data['content'] = '비밀글입니다.'
            data['files'] = []
            data['comments'] = []

        # 블라인드(is_blind) 마스킹 (관리자/포럼 매니저 외 제목/본문/파일/댓글 모두 은닉)
        if instance.is_blind and not (is_super or is_mgr):
            data['title'] = '블라인드 처리된 게시물입니다.'
            data['content'] = '블라인드 처리된 게시물입니다.'
            data['files'] = []
            data['comments'] = []

        # 댓글숨김(is_hide_comment) 설정 시 비인가자에게 댓글 ID 목록 은닉
        if instance.is_hide_comment and not (is_super or is_mgr or is_author):
            data['comments'] = []

        # IP 및 기기(device) 정보 일반 사용자 비노출 (관리자/포럼 매니저/작성자 본인만 노출)
        if not (is_super or is_mgr or is_author):
            data.pop('ip', None)
            data.pop('device', None)

        return data

    def _get_user_cache(self, user):
        """context를 활용하여 동일 요청 내 Profile/Like/Blame/Scrape 재조회 방지 캐시"""
        if not user or not user.is_authenticated:
            return None
        if '_post_user_cache' not in self.context:
            profile, _ = Profile.objects.get_or_create(user=user)
            self.context['_post_user_cache'] = {
                'profile': profile,
                'liked_ids': set(profile.like_posts.values_list('pk', flat=True)),
                'blamed_ids': set(profile.blame_posts.values_list('pk', flat=True)),
                'scraped_ids': set(user.postscrape_set.values_list('post_id', flat=True)),
            }
        return self.context['_post_user_cache']

    def _get_filtered_queryset(self, obj=None):
        """prev_pk / next_pk 계산용 필터된 쿼리셋 (뷰셋 RLS 강제 및 동일 포럼 제한)"""
        request = self.context.get('request')
        view = self.context.get('view')
        if view is not None:
            queryset = view.filter_queryset(view.get_queryset())
        else:
            from apiV1.permissions._utils import build_accessible_post_queryset
            user = request.user if request else None
            queryset = build_accessible_post_queryset(user, include_secret_blind_placeholders=True)

        if obj and obj.forum_id:
            queryset = queryset.filter(forum_id=obj.forum_id)

        query = getattr(request, 'query_params', {}) if request else {}
        is_notice_param = query.get('is_notice')
        is_faq_param = query.get('is_faq')
        category = query.get('category')
        search = query.get('search')

        if is_notice_param == 'true':
            queryset = queryset.filter(is_notice=True)
        elif is_notice_param == 'false':
            queryset = queryset.filter(is_notice=False)
        if is_faq_param == 'true':
            queryset = queryset.filter(is_faq=True)
        elif is_faq_param == 'false':
            queryset = queryset.filter(is_faq=False)
        if category:
            try:
                queryset = queryset.filter(category_id=int(category))
            except (TypeError, ValueError):
                return queryset.none()
        if search:
            user = request.user if request else None
            if not (user and user.is_authenticated and user.is_superuser):
                queryset = queryset.filter(
                    (Q(is_blind=False) | Q(forum__manager=user))
                    & (Q(is_secret=False) | Q(creator=user) | Q(forum__manager=user))
                )
            queryset = queryset.filter(
                Q(title__icontains=search) |
                Q(content__icontains=search) |
                Q(files__file__icontains=search) |
                Q(creator__username__icontains=search)
            ).distinct()
        return queryset

    @staticmethod
    def get_scrape(obj):
        if hasattr(obj, 'scrape_count'):
            return obj.scrape_count
        return obj.postscrape_set.count()

    def get_my_scrape(self, obj):
        request = self.context.get('request')
        user = request.user if request else None
        cache = self._get_user_cache(user)
        if not cache:
            return False
        return obj.pk in cache['scraped_ids']

    def get_my_like(self, obj):
        request = self.context.get('request')
        user = request.user if request else None
        cache = self._get_user_cache(user)
        if not cache:
            return False
        return obj.pk in cache['liked_ids']

    def get_my_blame(self, obj):
        request = self.context.get('request')
        user = request.user if request else None
        cache = self._get_user_cache(user)
        if not cache:
            return False
        return obj.pk in cache['blamed_ids']

    def get_prev_pk(self, obj):
        view = self.context.get('view')
        if not view or getattr(view, 'action', None) != 'retrieve':
            return None
        prev_obj = self._get_filtered_queryset(obj).filter(created__lt=obj.created).order_by('-created', '-id').first()
        return prev_obj.pk if prev_obj else None

    def get_next_pk(self, obj):
        view = self.context.get('view')
        if not view or getattr(view, 'action', None) != 'retrieve':
            return None
        next_obj = self._get_filtered_queryset(obj).filter(created__gt=obj.created).order_by('created', 'id').first()
        return next_obj.pk if next_obj else None

    def validate(self, attrs):
        request = self.context.get('request')
        user = request.user if request else None
        category = attrs['category'] if 'category' in attrs else (self.instance.category if self.instance else None)
        forum = attrs['forum'] if 'forum' in attrs else (self.instance.forum if self.instance else None)

        # 0. 카테고리가 해당 포럼에 속하는지 검증
        if category and forum and category.forum_id != forum.pk:
            raise serializers.ValidationError({
                'category': '선택한 카테고리가 해당 게시판에 속하지 않습니다.'
            })

        is_super = bool(user and user.is_authenticated and user.is_superuser)
        is_mgr = bool(forum and user and user.is_authenticated and _is_forum_manager(forum, user))
        is_forum_admin = is_super or is_mgr

        # 수정 시 게시판(forum) 변경 검증
        if self.instance and 'forum' in attrs and forum and forum.pk != self.instance.forum_id:
            target_proj = forum.project
            if not target_proj or target_proj.status != '1':
                raise serializers.ValidationError({'forum': '닫힘 또는 잠금 상태의 워크스페이스 게시판으로 이동할 수 없습니다.'})
            if not is_super:
                allowed_update_ids = get_issue_project_ids_with_permission(user, 'forum.update')
                allowed_create_ids = get_issue_project_ids_with_permission(user, 'forum.create')
                allowed_own_ids = get_issue_project_ids_with_permission(user, 'forum.own_update')
                can_own_move = (
                    self.instance.creator_id == getattr(user, 'pk', None)
                    and target_proj.pk in allowed_create_ids
                    and target_proj.pk in allowed_own_ids
                )
                if target_proj.pk not in allowed_update_ids and not can_own_move and not is_mgr:
                    raise serializers.ValidationError({'forum': '대상 게시판으로 게시물을 이동할 권한이 없습니다.'})

        # 1. 포럼 단위 관리자 전용 검사
        if forum and getattr(forum, 'manager_only', False):
            if user and not is_forum_admin:
                raise serializers.ValidationError({
                    'forum': '해당 게시판은 게시판 담당 관리자만 작성할 수 있습니다.'
                })

        # 2. 카테고리 단위 관리자 전용 검사
        if category and getattr(category, 'is_manager_only', False):
            if user and not is_forum_admin:
                raise serializers.ValidationError({
                    'category': '해당 카테고리는 게시판 담당 관리자만 작성할 수 있습니다.'
                })

        # 3. FAQ / 공지 / 블라인드 지정·해제 권한 검사
        for field_name, err_msg in (
            ('is_faq', 'FAQ 지정/해제는 게시판 담당 관리자만 설정할 수 있습니다.'),
            ('is_notice', '공지 지정/해제는 게시판 담당 관리자만 설정할 수 있습니다.'),
            ('is_blind', '블라인드 지정/해제는 게시판 담당 관리자만 설정할 수 있습니다.'),
        ):
            if field_name in attrs and not is_forum_admin:
                val = attrs[field_name]
                if (self.instance and val != getattr(self.instance, field_name)) or (not self.instance and val):
                    raise serializers.ValidationError({field_name: err_msg})
                if not self.instance:
                    attrs.pop(field_name, None)

        return attrs

    @transaction.atomic
    def create(self, validated_data):
        request = self.context.get('request')
        validated_data['ip'] = request.META.get('REMOTE_ADDR') if request else None
        validated_data['device'] = ((request.META.get('HTTP_USER_AGENT') if request else None) or '')[:255]
        post = Post.objects.create(**validated_data)

        # Files 처리
        FileService.manage_files(
            instance=post,
            initial_data=self.initial_data,
            file_model=PostFile,
            related_name='post',
            new_files_key='newFiles',
        )

        return post

    @transaction.atomic
    def update(self, instance, validated_data):
        request = self.context.get('request')
        if request:
            if request.META.get('REMOTE_ADDR'):
                validated_data['ip'] = request.META.get('REMOTE_ADDR')
            validated_data['device'] = (request.META.get('HTTP_USER_AGENT') or '')[:255]
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        # Files 처리
        FileService.manage_files(
            instance=instance,
            initial_data=self.initial_data,
            file_model=PostFile,
            related_name='post',
            new_files_key='newFiles',
        )

        return instance


class PostLikeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Post
        fields = ('pk', 'like')
        read_only_fields = ('like',)

    @transaction.atomic
    def update(self, instance, validated_data):
        user = self.context['request'].user
        Profile.objects.get_or_create(user=user)
        profile = Profile.objects.select_for_update().get(user=user)

        if profile.like_posts.filter(pk=instance.pk).exists():
            Post.objects.filter(pk=instance.pk, like__gt=0).update(like=F('like') - 1)
            profile.like_posts.remove(instance)
        else:
            Post.objects.filter(pk=instance.pk).update(like=F('like') + 1)
            profile.like_posts.add(instance)

        instance.refresh_from_db()
        return instance


class PostBlameSerializer(serializers.ModelSerializer):
    class Meta:
        model = Post
        fields = ('pk', 'blame')
        read_only_fields = ('blame',)

    @transaction.atomic
    def update(self, instance, validated_data):
        user = self.context['request'].user
        Profile.objects.get_or_create(user=user)
        profile = Profile.objects.select_for_update().get(user=user)

        if profile.blame_posts.filter(pk=instance.pk).exists():
            Post.objects.filter(pk=instance.pk, blame__gt=0).update(blame=F('blame') - 1)
            profile.blame_posts.remove(instance)
        else:
            Post.objects.filter(pk=instance.pk, blame__lt=32767).update(blame=F('blame') + 1)
            profile.blame_posts.add(instance)

        instance.refresh_from_db()
        return instance


class FileSerializer(serializers.ModelSerializer):
    class Meta:
        model = PostFile
        fields = ('pk', 'post', 'file', 'file_name', 'file_size', 'file_type', 'hit', 'created')
        read_only_fields = ('file_name', 'file_size', 'file_type', 'hit', 'created')

    def validate_file(self, value):
        if value:
            validate_docs_uploaded_file(value)
        return value

    def validate(self, attrs):
        if self.instance and 'post' in attrs and attrs['post'] != self.instance.post:
            raise serializers.ValidationError({'post': '첨부파일의 소속 게시물은 변경할 수 없습니다.'})
        post = attrs.get('post') or (self.instance.post if self.instance else None)
        if post:
            if post.deleted is not None:
                raise serializers.ValidationError({'post': '삭제된 게시물에는 파일을 첨부할 수 없습니다.'})
            if not post.forum or not post.forum.project or post.forum.project.status != '1':
                raise serializers.ValidationError({'post': '닫힘 또는 잠금 상태의 워크스페이스 게시물에는 파일을 첨부할 수 없습니다.'})
        return attrs


class ImageSerializer(serializers.ModelSerializer):
    class Meta:
        model = PostImage
        fields = ('pk', 'post', 'image', 'image_name', 'image_type', 'image_size', 'created')
        read_only_fields = ('image_name', 'image_type', 'image_size', 'created')

    def validate_image(self, value):
        if value:
            validate_docs_uploaded_file(value, allowed_extensions=IMAGE_ALLOWED_EXTENSIONS)
        return value

    def validate(self, attrs):
        if self.instance and 'post' in attrs and attrs['post'] != self.instance.post:
            raise serializers.ValidationError({'post': '이미지의 소속 게시물은 변경할 수 없습니다.'})
        post = attrs.get('post') or (self.instance.post if self.instance else None)
        if post:
            if post.deleted is not None:
                raise serializers.ValidationError({'post': '삭제된 게시물에는 이미지를 첨부할 수 없습니다.'})
            if not post.forum or not post.forum.project or post.forum.project.status != '1':
                raise serializers.ValidationError({'post': '닫힘 또는 잠금 상태의 워크스페이스 게시물에는 이미지를 첨부할 수 없습니다.'})
        return attrs


class SimplePostInCommentSerializer(serializers.ModelSerializer):
    forum_name = serializers.SlugField(source='forum', read_only=True)
    project_slug = serializers.CharField(source='forum.project.slug', read_only=True)
    project_name = serializers.CharField(source='forum.project.name', read_only=True)

    class Meta:
        model = Post
        fields = ('pk', 'forum', 'forum_name', 'project_slug', 'project_name', 'is_secret', 'creator')


class CommentSerializer(serializers.ModelSerializer):
    post = SimplePostInCommentSerializer(read_only=True)
    replies = serializers.SerializerMethodField(read_only=True)
    my_like = serializers.SerializerMethodField(read_only=True)
    my_blame = serializers.SerializerMethodField(read_only=True)
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = Comment
        fields = ('pk', 'post', 'content', 'parent', 'replies', 'like', 'my_like',
                  'blame', 'my_blame', 'ip', 'device', 'secret', 'creator', 'created')
        read_only_fields = ('ip', 'device', 'like', 'blame', 'created')

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        user = request.user if request else None
        forum_obj = instance.post.forum if instance.post else None
        is_super = bool(user and user.is_authenticated and user.is_superuser)
        is_mgr = _is_forum_manager(forum_obj, user)
        is_cmt_author = bool(user and user.is_authenticated and instance.creator_id and instance.creator_id == user.pk)
        is_post_author = bool(
            user and user.is_authenticated and instance.post and instance.post.creator_id and instance.post.creator_id == user.pk
        )

        is_post_blind = bool(instance.post and getattr(instance.post, 'is_blind', False))
        is_post_secret = bool(instance.post and getattr(instance.post, 'is_secret', False))
        is_post_hide = bool(instance.post and getattr(instance.post, 'is_hide_comment', False))
        force_mask_secret = bool(self.context.get('_force_mask_secret'))

        if is_post_blind and not (is_super or is_mgr):
            data['content'] = '블라인드 처리된 게시물입니다.'
        elif is_post_hide and not (is_super or is_mgr or is_post_author or is_cmt_author):
            data['content'] = '비공개 댓글입니다.'
        elif (instance.secret or is_post_secret or force_mask_secret) and not (
            is_super or is_mgr or is_post_author or is_cmt_author
        ):
            data['content'] = '비밀 댓글입니다.'

        # IP 및 기기(device) 정보 일반 사용자 비노출 (관리자/포럼 매니저/작성자 본인만 노출)
        if not (is_super or is_mgr or is_cmt_author):
            data.pop('ip', None)
            data.pop('device', None)

        return data

    def get_replies(self, instance):
        depth = self.context.get('_reply_depth', 0)
        if depth >= 5:
            return []
        child_ctx = dict(self.context)
        child_ctx['_reply_depth'] = depth + 1
        child_ctx['_force_mask_secret'] = bool(self.context.get('_force_mask_secret') or instance.secret)
        serializer = self.__class__(instance.replies.all(), many=True, context=child_ctx)
        return serializer.data

    def _get_comment_cache(self, user):
        """context를 활용하여 동일 요청 내 Profile/Like/Blame 재조회 방지 캐시"""
        if not user or not user.is_authenticated:
            return None
        if '_comment_user_cache' not in self.context:
            profile, _ = Profile.objects.get_or_create(user=user)
            self.context['_comment_user_cache'] = {
                'profile': profile,
                'liked_ids': set(profile.like_comments.values_list('pk', flat=True)),
                'blamed_ids': set(profile.blame_comments.values_list('pk', flat=True)),
            }
        return self.context['_comment_user_cache']

    def get_my_like(self, obj):
        request = self.context.get('request')
        user = request.user if request else None
        cache = self._get_comment_cache(user)
        if not cache:
            return False
        return obj.pk in cache['liked_ids']

    def get_my_blame(self, obj):
        request = self.context.get('request')
        user = request.user if request else None
        cache = self._get_comment_cache(user)
        if not cache:
            return False
        return obj.pk in cache['blamed_ids']

    @transaction.atomic
    def create(self, validated_data):
        request = self.context.get('request')
        user = request.user if request else None
        post_id = self.initial_data.get('post')
        # 개선: post_id 데이터 부재 시 500 에러 방지를 위한 밸리데이션 추가
        if not post_id:
            raise serializers.ValidationError({'post': '게시글 정보가 누락되었습니다.'})
        try:
            post_obj = Post.objects.select_related('forum__project').prefetch_related('forum__manager').get(
                pk=int(post_id), deleted=None
            )
        except (Post.DoesNotExist, ValueError, TypeError):
            raise serializers.ValidationError({'post': '유효하지 않거나 삭제된 게시물입니다.'})

        is_super = bool(user and user.is_authenticated and user.is_superuser)
        is_mgr = _is_forum_manager(post_obj.forum, user)
        is_author = bool(user and user.is_authenticated and post_obj.creator_id == user.pk)

        if post_obj.is_blind and not (is_super or is_mgr):
            raise serializers.ValidationError({'post': '블라인드 처리된 게시물에는 댓글을 작성할 수 없습니다.'})

        if post_obj.is_secret and not (is_super or is_mgr or is_author):
            raise serializers.ValidationError({'post': '비밀글에는 작성자 또는 관리자만 댓글을 작성할 수 있습니다.'})

        if post_obj.is_hide_comment and not (is_super or is_mgr or is_author):
            raise serializers.ValidationError({'post': '댓글이 숨김 처리된 게시물에는 댓글을 작성할 수 없습니다.'})

        parent = validated_data.get('parent')
        if parent and parent.post_id != post_obj.pk:
            raise serializers.ValidationError({'parent': '상위 댓글이 속한 게시물과 일치하지 않습니다.'})

        validated_data['post'] = post_obj
        validated_data['ip'] = request.META.get('REMOTE_ADDR') if request else None
        validated_data['device'] = ((request.META.get('HTTP_USER_AGENT') if request else None) or '')[:255]
        comment = Comment.objects.create(**validated_data)
        return comment

    @transaction.atomic
    def update(self, instance, validated_data):
        request = self.context.get('request')
        if 'post' in validated_data and validated_data['post'] != instance.post:
            raise serializers.ValidationError({'post': '댓글의 소속 게시물은 변경할 수 없습니다.'})
        parent = validated_data.get('parent')
        if parent:
            if parent.pk == instance.pk:
                raise serializers.ValidationError({'parent': '자기 자신을 상위 댓글로 지정할 수 없습니다.'})
            if parent.post_id != instance.post_id:
                raise serializers.ValidationError({'parent': '상위 댓글이 속한 게시물과 일치하지 않습니다.'})
            visited = {instance.pk}
            curr = parent
            while curr is not None:
                if curr.pk in visited:
                    raise serializers.ValidationError({'parent': '상위 댓글 지정에 순환 참조가 발생합니다.'})
                visited.add(curr.pk)
                curr = curr.parent
        validated_data['ip'] = request.META.get('REMOTE_ADDR') if request else None
        validated_data['device'] = ((request.META.get('HTTP_USER_AGENT') if request else None) or '')[:255]
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        return instance


class CommentLikeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Comment
        fields = ('pk', 'like')
        read_only_fields = ('like',)

    @transaction.atomic
    def update(self, instance, validated_data):
        user = self.context['request'].user
        Profile.objects.get_or_create(user=user)
        profile = Profile.objects.select_for_update().get(user=user)

        if profile.like_comments.filter(pk=instance.pk).exists():
            Comment.objects.filter(pk=instance.pk, like__gt=0).update(like=F('like') - 1)
            profile.like_comments.remove(instance)
        else:
            Comment.objects.filter(pk=instance.pk).update(like=F('like') + 1)
            profile.like_comments.add(instance)

        instance.refresh_from_db()
        return instance


class CommentBlameSerializer(serializers.ModelSerializer):
    class Meta:
        model = Comment
        fields = ('pk', 'blame')
        read_only_fields = ('blame',)

    @transaction.atomic
    def update(self, instance, validated_data):
        user = self.context['request'].user
        Profile.objects.get_or_create(user=user)
        profile = Profile.objects.select_for_update().get(user=user)

        if profile.blame_comments.filter(pk=instance.pk).exists():
            Comment.objects.filter(pk=instance.pk, blame__gt=0).update(blame=F('blame') - 1)
            profile.blame_comments.remove(instance)
        else:
            Comment.objects.filter(pk=instance.pk, blame__lt=32767).update(blame=F('blame') + 1)
            profile.blame_comments.add(instance)

        instance.refresh_from_db()
        return instance


class TagSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tag
        fields = ('pk', 'forum', 'name', 'post')

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        user = request.user if request else None
        is_super = bool(user and user.is_authenticated and user.is_superuser)
        if not is_super:
            accessible_pks = []
            for p in instance.post.all():
                if p.deleted is not None:
                    continue
                is_mgr = _is_forum_manager(p.forum if p.forum_id else instance.forum, user)
                if p.is_blind and not is_mgr:
                    continue
                if p.is_secret and not (is_mgr or (user and user.is_authenticated and p.creator_id == user.pk)):
                    continue
                accessible_pks.append(p.pk)
            data['post'] = accessible_pks
        return data

    def validate(self, attrs):
        if self.instance and 'forum' in attrs and attrs['forum'] != self.instance.forum:
            raise serializers.ValidationError({'forum': '태그의 소속 게시판은 변경할 수 없습니다.'})
        forum = attrs['forum'] if 'forum' in attrs else (self.instance.forum if self.instance else None)
        posts = attrs.get('post')
        if forum and posts:
            for post_obj in posts:
                if post_obj.deleted is not None:
                    raise serializers.ValidationError({'post': '삭제된 게시물은 태그에 연결할 수 없습니다.'})
                if post_obj.forum_id != forum.pk:
                    raise serializers.ValidationError({
                        'post': '태그의 게시판과 일치하지 않는 게시물이 포함되어 있습니다.'
                    })
        return attrs


class PostInTrashSerializer(serializers.ModelSerializer):
    forum_name = serializers.SlugField(source='forum', read_only=True)
    cate_name = serializers.SlugField(source='category', read_only=True)
    creator = serializers.SlugField(read_only=True)

    class Meta:
        model = Post
        fields = ('pk', 'forum_name', 'cate_name', 'title', 'content', 'creator', 'created', 'deleted')
        read_only_fields = ('pk', 'forum_name', 'cate_name', 'title', 'content', 'creator', 'created', 'deleted')

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        user = request.user if request else None
        is_super = bool(user and user.is_authenticated and user.is_superuser)
        is_mgr = _is_forum_manager(instance.forum, user)
        is_author = bool(user and user.is_authenticated and instance.creator_id and instance.creator_id == user.pk)

        if instance.is_blind and not (is_super or is_mgr):
            data['title'] = '블라인드 처리된 게시물입니다.'
            data['content'] = '블라인드 처리된 게시물입니다.'
        elif instance.is_secret and not (is_super or is_mgr or is_author):
            data['title'] = '비밀글입니다.'
            data['content'] = '비밀글입니다.'

        return data

    def update(self, instance, validated_data):
        instance.restore()
        return instance
