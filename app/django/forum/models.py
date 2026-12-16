from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import (
    check_password as django_check_password,
    identify_hasher,
    make_password,
)
from django.contrib.postgres.indexes import GinIndex
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.db import models, transaction
from django.db.models import F, Q
from django.utils import timezone

from _utils.file_cleanup import file_cleanup_signals
from _utils.file_upload import get_forum_file_path, get_forum_image_path, populate_file_meta


class SoftDeleteManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(deleted__isnull=True)


class Forum(models.Model):
    project = models.ForeignKey('work.IssueProject', on_delete=models.CASCADE,
                                verbose_name='업무 프로젝트', related_name='forums')
    name = models.CharField('이름', max_length=255, db_index=True)
    description = models.CharField('설명', max_length=255, blank=True, default='')
    parent = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='children')
    search_able = models.BooleanField('검색 사용', default=True)
    manager_only = models.BooleanField('관리자 전용 게시판', default=False,
                                       help_text='체크 시 해당 포럼의 manager 또는 최고관리자만 글 작성/수정 가능')
    manager = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, verbose_name='관리자')

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.pk:
            orig_project_id = Forum.objects.filter(pk=self.pk).values_list('project_id', flat=True).first()
            if orig_project_id and self.project_id != orig_project_id:
                if self.children.exists() or Post.all_objects.filter(forum=self).exists():
                    raise ValidationError({'project': '하위 게시판 또는 게시물이 존재하는 게시판의 프로젝트는 변경할 수 없습니다.'})
        if self.parent_id:
            if self.pk and self.parent_id == self.pk:
                raise ValidationError({'parent': '자기 자신을 상위 게시판으로 지정할 수 없습니다.'})
            if self.project_id and self.parent.project_id != self.project_id:
                raise ValidationError({'parent': '상위 게시판의 프로젝트가 현재 게시판의 프로젝트와 일치하지 않습니다.'})
            visited = {self.pk} if self.pk else set()
            curr = self.parent
            while curr is not None:
                if curr.pk in visited:
                    raise ValidationError({'parent': '상위 게시판 지정에 순환 참조가 발생합니다.'})
                if curr.pk:
                    visited.add(curr.pk)
                curr = curr.parent

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['id']
        verbose_name = '01. 게시판 관리'
        verbose_name_plural = '01. 게시판 관리'
        constraints = [
            models.CheckConstraint(
                condition=Q(parent__isnull=True) | ~Q(parent=F('id')),
                name='forum_no_self_parent',
            ),
        ]


class PostCategory(models.Model):
    forum = models.ForeignKey(Forum, on_delete=models.CASCADE, verbose_name='게시판')
    color = models.CharField('색상', max_length=21, null=True, blank=True)
    name = models.CharField('이름', max_length=100, db_index=True)
    parent = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, verbose_name='상위 카테고리')
    order = models.PositiveSmallIntegerField('정렬 순서', default=0)
    is_manager_only = models.BooleanField('게시판 관리자 전용', default=False, help_text='체크 시 해당 포럼의 manager 또는 최고관리자만 작성 가능')

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.pk:
            orig_forum_id = PostCategory.objects.filter(pk=self.pk).values_list('forum_id', flat=True).first()
            if orig_forum_id and self.forum_id != orig_forum_id:
                if self.postcategory_set.exists() or Post.all_objects.filter(category=self).exists():
                    raise ValidationError({'forum': '하위 카테고리 또는 게시물이 연결된 카테고리의 게시판은 변경할 수 없습니다.'})
        if self.parent_id:
            if self.pk and self.parent_id == self.pk:
                raise ValidationError({'parent': '자기 자신을 상위 카테고리로 지정할 수 없습니다.'})
            if self.forum_id and self.parent.forum_id != self.forum_id:
                raise ValidationError({'parent': '상위 카테고리의 게시판이 현재 카테고리의 게시판과 일치하지 않습니다.'})
            visited = {self.pk} if self.pk else set()
            curr = self.parent
            while curr is not None:
                if curr.pk in visited:
                    raise ValidationError({'parent': '상위 카테고리 지정에 순환 참조가 발생합니다.'})
                if curr.pk:
                    visited.add(curr.pk)
                curr = curr.parent

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['-is_manager_only', 'order', 'id']
        verbose_name = '02. 카테고리 관리'
        verbose_name_plural = '02. 카테고리 관리'
        constraints = [
            models.CheckConstraint(
                condition=Q(parent__isnull=True) | ~Q(parent=F('id')),
                name='postcategory_no_self_parent',
            ),
        ]


class Post(models.Model):
    forum = models.ForeignKey(Forum, on_delete=models.PROTECT, verbose_name='게시판')
    category = models.ForeignKey(PostCategory, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='카테고리')
    title = models.CharField('제목', max_length=255, db_index=True)
    content = models.TextField('내용', blank=True, default='')
    hit = models.PositiveIntegerField('조회수', default=0)
    like = models.PositiveIntegerField('좋아요', default=0)
    blame = models.PositiveSmallIntegerField('신고', default=0)
    ip = models.GenericIPAddressField('아이피', null=True, blank=True)
    device = models.CharField('등록기기', max_length=255, blank=True, default='')
    is_secret = models.BooleanField('비밀글', default=False)
    password = models.CharField('패스워드', max_length=255, blank=True, default='')
    is_hide_comment = models.BooleanField('댓글숨기기', default=False)
    is_notice = models.BooleanField('공지', default=False)
    is_faq = models.BooleanField('FAQ 지정', default=False, db_index=True, help_text='체크 시 FAQ 아카이브/아코디언에 노출')
    is_blind = models.BooleanField('숨김', default=False, db_index=True)
    deleted = models.DateTimeField('휴지통', null=True, blank=True, default=None, db_index=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='등록자')
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    objects = SoftDeleteManager()
    all_objects = models.Manager()

    def __str__(self):
        return self.title

    def set_password(self, raw_password: str | None) -> None:
        self.password = make_password(raw_password) if raw_password else ''

    def check_password(self, raw_password: str) -> bool:
        if not self.password or not raw_password:
            return False
        try:
            identify_hasher(self.password)
            return django_check_password(raw_password, self.password)
        except ValueError:
            return self.password == raw_password

    def clean(self):
        super().clean()
        if self.category_id and self.forum_id:
            if self.category.forum_id != self.forum_id:
                raise ValidationError({'category': '선택한 카테고리가 해당 게시판에 속하지 않습니다.'})

    def save(self, *args, **kwargs):
        if self.password:
            try:
                identify_hasher(self.password)
            except ValueError:
                self.password = make_password(self.password)
        update_fields = kwargs.get('update_fields')
        skip_clean_fields = {'deleted', 'hit', 'like', 'blame', 'password'}
        if not (update_fields and set(update_fields).issubset(skip_clean_fields)):
            self.clean()
        super().save(*args, **kwargs)

    @property
    def is_new(self):
        if not self.created:
            return False
        return timezone.now() < self.created + timedelta(days=3)

    def _is_forum_manager(self, user) -> bool:
        if not user or not user.is_authenticated or not self.forum_id:
            return False
        if hasattr(self.forum, '_prefetched_objects_cache') and 'manager' in self.forum._prefetched_objects_cache:
            return any(m.pk == user.pk for m in self.forum.manager.all())
        return self.forum.manager.filter(pk=user.pk).exists()

    def is_visible_to(self, user, include_deleted: bool = False) -> bool:
        if not user or not user.is_authenticated:
            return False
        if not include_deleted and self.deleted is not None:
            return False
        project = self.forum.project if self.forum_id else None
        if not project or project.status == '9':
            return False
        if user.is_superuser:
            return True
        if project.is_public:
            return True
        return 'forum.read' in project.get_user_permissions(user)

    def can_view_content(self, user, include_deleted: bool = False) -> bool:
        if not self.is_visible_to(user, include_deleted=include_deleted):
            return False
        if user.is_superuser:
            return True
        is_mgr = self._is_forum_manager(user)
        if self.is_blind:
            return is_mgr
        if self.is_secret:
            return is_mgr or (self.creator_id is not None and self.creator_id == user.pk)
        return True

    class Meta:
        base_manager_name = 'all_objects'
        ordering = ['-is_notice', '-created', '-id']
        verbose_name = '03. 게시물 관리'
        verbose_name_plural = '03. 게시물 관리'
        indexes = [
            GinIndex(fields=['title'], opclasses=['gin_trgm_ops'], name='forum_post_title_trgm'),
            GinIndex(fields=['content'], opclasses=['gin_trgm_ops'], name='forum_post_content_trgm'),
            models.Index(fields=['forum', 'deleted', '-is_notice', '-created'], name='forum_post_frm_del_ntc_crt_idx'),
        ]

    def delete(self, using=None, keep_parents=False):
        return self.soft_delete()

    def soft_delete(self):
        with transaction.atomic():
            self.deleted = timezone.now()
            self.save(update_fields=['deleted'])
            # 소프트 삭제 시 활동 로그 정리
            from work.models.logging import ActivityLogEntry
            ActivityLogEntry.objects.filter(sort='6', target_id=self.pk).delete()
        return 1, {self._meta.label: 1}

    def hard_delete(self, using=None, keep_parents=False):
        return super().delete(using=using, keep_parents=keep_parents)

    def restore(self):
        self.deleted = None
        self.save(update_fields=['deleted'])


class PostFile(models.Model):
    post = models.ForeignKey(Post, on_delete=models.CASCADE, verbose_name='게시물', related_name='files')
    file = models.FileField(max_length=500, upload_to=get_forum_file_path, verbose_name='파일')
    file_name = models.CharField('파일명', max_length=255, blank=True, db_index=True)
    file_type = models.CharField('타입', max_length=80, blank=True)
    file_size = models.PositiveBigIntegerField('사이즈', blank=True, null=True)
    hit = models.PositiveIntegerField('다운로드수', default=0)
    created = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.file_name or (self.file.name.split('/')[-1] if self.file else str(self.pk))

    def save(self, *args, **kwargs):
        is_new_upload = bool(self.file) and isinstance(getattr(self.file, 'file', None), UploadedFile)
        if self.file and (is_new_upload or not self.file_name):
            populate_file_meta(self)
        super().save(*args, **kwargs)


file_cleanup_signals(PostFile)  # 파일인스턴스 직접 삭제시


class PostImage(models.Model):
    post = models.ForeignKey(Post, on_delete=models.CASCADE, verbose_name='게시물', related_name='images')
    image = models.ImageField(max_length=500, upload_to=get_forum_image_path, verbose_name='이미지')
    image_name = models.CharField('파일명', max_length=255, blank=True, db_index=True)
    image_type = models.CharField('타입', max_length=80, blank=True)
    image_size = models.PositiveBigIntegerField('사이즈', blank=True, null=True)
    created = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.image_name or (self.image.name.split('/')[-1] if self.image else str(self.pk))

    def save(self, *args, **kwargs):
        is_new_upload = bool(self.image) and isinstance(getattr(self.image, 'file', None), UploadedFile)
        if self.image and (is_new_upload or not self.image_name):
            populate_file_meta(self, file_field='image', name_field='image_name', type_field='image_type',
                               size_field='image_size')
        super().save(*args, **kwargs)


file_cleanup_signals(PostImage)  # 파일인스턴스 직접 삭제시


class Comment(models.Model):
    post = models.ForeignKey(Post, on_delete=models.CASCADE, verbose_name='게시물', related_name='comments')
    content = models.TextField('내용')
    parent = models.ForeignKey('self', on_delete=models.CASCADE, null=True, blank=True, related_name='replies')
    like = models.PositiveIntegerField('좋아요', default=0)
    blame = models.PositiveSmallIntegerField('신고', default=0)
    ip = models.GenericIPAddressField('아이피', null=True, blank=True)
    device = models.CharField('등록기기', max_length=255, blank=True)
    secret = models.BooleanField('비밀글', default=False)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='등록자')
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    def __str__(self):
        if self.secret:
            return f"#{self.post_id} -> [비밀 댓글]"
        preview = (self.content or '').replace('\n', ' ').strip()[:50]
        return f"#{self.post_id} -> {preview}"

    def clean(self):
        super().clean()
        if self.pk:
            orig_post_id = Comment.objects.filter(pk=self.pk).values_list('post_id', flat=True).first()
            if orig_post_id and self.post_id != orig_post_id and self.replies.exists():
                raise ValidationError({'post': '대댓글이 존재하는 댓글의 소속 게시물은 변경할 수 없습니다.'})
        if self.parent_id:
            if self.pk and self.parent_id == self.pk:
                raise ValidationError({'parent': '자기 자신을 상위 댓글로 지정할 수 없습니다.'})
            if self.post_id and self.parent.post_id != self.post_id:
                raise ValidationError({'parent': '상위 댓글이 속한 게시물과 현재 댓글의 게시물이 일치하지 않습니다.'})
            visited = {self.pk} if self.pk else set()
            curr = self.parent
            while curr is not None:
                if curr.pk in visited:
                    raise ValidationError({'parent': '상위 댓글 지정에 순환 참조가 발생합니다.'})
                if curr.pk:
                    visited.add(curr.pk)
                curr = curr.parent

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        if not (update_fields and set(update_fields).issubset({'like', 'blame'})):
            self.clean()
        super().save(*args, **kwargs)

    def can_view_content(self, user, include_deleted: bool = False) -> bool:
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        post = self.post
        if not post or not post.is_visible_to(user, include_deleted=include_deleted):
            return False
        is_mgr = post._is_forum_manager(user)
        if post.is_blind:
            return is_mgr
        if post.is_secret and not (is_mgr or (post.creator_id is not None and post.creator_id == user.pk)):
            return False
        if post.is_hide_comment and not (
            is_mgr
            or (post.creator_id is not None and post.creator_id == user.pk)
            or (self.creator_id is not None and self.creator_id == user.pk)
        ):
            return False
        if self.secret and not (
            is_mgr
            or (self.creator_id is not None and self.creator_id == user.pk)
            or (post.creator_id is not None and post.creator_id == user.pk)
        ):
            return False
        return True

    class Meta:
        ordering = ['-created', '-id']
        verbose_name = '05. 댓글'
        verbose_name_plural = '05. 댓글'
        indexes = [
            models.Index(fields=['post', 'parent', '-created'], name='forum_cmt_post_par_crt_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(parent__isnull=True) | ~Q(parent=F('id')),
                name='comment_no_self_parent',
            ),
        ]


class Tag(models.Model):
    forum = models.ForeignKey(Forum, on_delete=models.CASCADE, verbose_name='게시판')
    post = models.ManyToManyField(Post, blank=True, verbose_name='게시물')
    name = models.CharField('태그', max_length=100, db_index=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ['id']
        verbose_name = '04. 태그 관리'
        verbose_name_plural = '04. 태그 관리'
        constraints = [
            models.UniqueConstraint(fields=['forum', 'name'], name='unique_forum_tag_name'),
        ]
