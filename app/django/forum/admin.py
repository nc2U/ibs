from django.contrib import admin
from django.db.models import Q
from import_export import resources
from import_export.admin import ImportExportMixin

from apiV1.permissions._utils import (
    build_accessible_post_queryset,
    get_issue_project_ids_with_permission,
)
from work.models.project import IssueProject
from .models import Forum, PostCategory, Post, PostFile, PostImage, Comment, Tag


def _is_admin_user(user):
    return bool(user and user.is_superuser)


class SuperuserImportExportMixin(ImportExportMixin):
    def has_import_permission(self, request):
        return bool(request.user and request.user.is_superuser and super().has_import_permission(request))

    def has_export_permission(self, request):
        return bool(request.user and request.user.is_superuser and super().has_export_permission(request))


class PostResource(resources.ModelResource):
    class Meta:
        model = Post
        exclude = ('password', 'ip', 'device')


class CommentResource(resources.ModelResource):
    class Meta:
        model = Comment
        exclude = ('ip', 'device')


class CategoryInline(admin.TabularInline):
    model = PostCategory
    extra = 1
    raw_id_fields = ('parent',)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'parent':
            object_id = request.resolver_match.kwargs.get('object_id') if getattr(request, 'resolver_match', None) else None
            if object_id:
                kwargs['queryset'] = PostCategory.objects.filter(forum_id=object_id)
            else:
                kwargs['queryset'] = PostCategory.objects.none()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(Forum)
class ForumAdmin(SuperuserImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'parent', 'name', 'description', 'manager_only', 'search_able')
    list_display_links = ('project', 'name',)
    list_select_related = ('project', 'parent')
    list_editable = ('description', 'search_able')
    search_fields = ('name',)
    list_filter = ('project', 'manager_only', 'search_able')
    raw_id_fields = ('parent',)
    filter_horizontal = ('manager',)
    inlines = (CategoryInline,)

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('project', 'parent')
        if _is_admin_user(request.user):
            return qs
        project_ids = get_issue_project_ids_with_permission(request.user, 'forum.read')
        return qs.exclude(project__status='9').filter(project_id__in=project_ids)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if not _is_admin_user(request.user):
            if db_field.name == 'project':
                kwargs['queryset'] = IssueProject.objects.exclude(status='9').filter(
                    pk__in=get_issue_project_ids_with_permission(request.user, 'forum.manage')
                )
            elif db_field.name == 'parent':
                kwargs['queryset'] = Forum.objects.exclude(project__status='9').filter(
                    project_id__in=get_issue_project_ids_with_permission(request.user, 'forum.read')
                )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(PostCategory)
class CategoryAdmin(SuperuserImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'forum', 'color', 'name', 'parent', 'order', 'is_manager_only')
    list_display_links = ('name',)
    list_select_related = ('forum', 'parent')
    list_editable = ('forum', 'color', 'parent', 'order')
    search_fields = ('name',)
    list_filter = ('forum', 'is_manager_only')
    raw_id_fields = ('parent',)

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('forum', 'parent')
        if _is_admin_user(request.user):
            return qs
        project_ids = get_issue_project_ids_with_permission(request.user, 'forum.read')
        return qs.exclude(forum__project__status='9').filter(forum__project_id__in=project_ids)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if not _is_admin_user(request.user):
            read_ids = get_issue_project_ids_with_permission(request.user, 'forum.read')
            if db_field.name == 'forum':
                kwargs['queryset'] = Forum.objects.exclude(project__status='9').filter(project_id__in=read_ids)
            elif db_field.name == 'parent':
                kwargs['queryset'] = PostCategory.objects.exclude(forum__project__status='9').filter(
                    forum__project_id__in=read_ids
                )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class FileInline(admin.TabularInline):
    model = PostFile
    extra = 1


class ImageInline(admin.TabularInline):
    model = PostImage
    extra = 1


class CommentInline(admin.TabularInline):
    model = Comment
    extra = 0
    raw_id_fields = ('parent', 'creator')

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'parent':
            object_id = request.resolver_match.kwargs.get('object_id') if getattr(request, 'resolver_match', None) else None
            if object_id:
                kwargs['queryset'] = Comment.objects.filter(post_id=object_id)
            else:
                kwargs['queryset'] = Comment.objects.none()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(Post)
class PostAdmin(SuperuserImportExportMixin, admin.ModelAdmin):
    resource_classes = [PostResource]
    list_display = ('id', 'forum', 'category', 'title', 'is_notice', 'is_secret', 'is_blind', 'is_faq', 'deleted', 'creator', 'created')
    list_display_links = ('title',)
    list_select_related = ('forum', 'category', 'creator')
    list_editable = ('forum', 'category', 'is_notice')
    search_fields = ('title', 'content')
    list_filter = ('forum', 'is_notice', 'is_secret', 'is_blind', 'is_faq', 'category')
    date_hierarchy = 'created'
    exclude = ('password',)
    raw_id_fields = ('creator',)
    inlines = (FileInline, ImageInline, CommentInline)

    def get_queryset(self, request):
        base_qs = Post.all_objects.get_queryset().select_related('forum', 'category', 'creator')
        if _is_admin_user(request.user):
            return base_qs
        return build_accessible_post_queryset(
            request.user,
            base_qs=base_qs,
            include_secret_blind_placeholders=False,
        )

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            if obj.deleted is None:
                obj.soft_delete()
            elif _is_admin_user(request.user):
                obj.hard_delete()

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if not _is_admin_user(request.user):
            read_ids = get_issue_project_ids_with_permission(request.user, 'forum.read')
            if db_field.name == 'forum':
                kwargs['queryset'] = Forum.objects.exclude(project__status='9').filter(project_id__in=read_ids)
            elif db_field.name == 'category':
                kwargs['queryset'] = PostCategory.objects.exclude(forum__project__status='9').filter(
                    forum__project_id__in=read_ids
                )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(Comment)
class CommentAdmin(SuperuserImportExportMixin, admin.ModelAdmin):
    resource_classes = [CommentResource]
    list_display = ('id', 'post', 'creator', 'content', 'like', 'secret', 'created')
    list_display_links = ('id', 'content')
    list_select_related = ('post', 'creator')
    search_fields = ('content', 'creator__username')
    list_filter = ('created', 'secret')
    raw_id_fields = ('post', 'parent', 'creator')

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('post', 'creator')
        if _is_admin_user(request.user):
            return qs
        user = request.user
        read_ids = get_issue_project_ids_with_permission(user, 'forum.read')
        authorized_user = Q(post__creator=user) | Q(post__forum__manager=user)
        return qs.exclude(post__forum__project__status='9').filter(
            post__deleted__isnull=True,
            post__forum__project_id__in=read_ids,
        ).filter(
            (Q(post__is_blind=False) | Q(post__forum__manager=user))
            & (Q(post__is_secret=False) | authorized_user)
            & (Q(post__is_hide_comment=False) | authorized_user | Q(creator=user))
            & (Q(secret=False) | authorized_user | Q(creator=user))
        ).distinct()

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if not _is_admin_user(request.user):
            accessible_posts = build_accessible_post_queryset(
                request.user,
                include_secret_blind_placeholders=False,
            )
            if db_field.name == 'post':
                kwargs['queryset'] = accessible_posts
            elif db_field.name == 'parent':
                kwargs['queryset'] = Comment.objects.filter(post__in=accessible_posts)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(Tag)
class TagAdmin(SuperuserImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'forum', 'name')
    list_display_links = ('id',)
    list_select_related = ('forum',)
    list_editable = ('name',)
    search_fields = ('name',)
    list_filter = ('forum',)
    raw_id_fields = ('post',)

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('forum')
        if _is_admin_user(request.user):
            return qs
        read_ids = get_issue_project_ids_with_permission(request.user, 'forum.read')
        return qs.exclude(forum__project__status='9').filter(forum__project_id__in=read_ids)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if not _is_admin_user(request.user) and db_field.name == 'forum':
            read_ids = get_issue_project_ids_with_permission(request.user, 'forum.read')
            kwargs['queryset'] = Forum.objects.exclude(project__status='9').filter(project_id__in=read_ids)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if not _is_admin_user(request.user) and db_field.name == 'post':
            kwargs['queryset'] = build_accessible_post_queryset(
                request.user,
                include_secret_blind_placeholders=False,
            )
        return super().formfield_for_manytomany(db_field, request, **kwargs)
