import html

from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver
from django.utils.html import strip_tags

from forum.models import Forum, Post
from work.models.logging import ActivityLogEntry


@receiver(post_save, sender=Post, dispatch_uid="post_activity_log_changes")
def post_log_changes(sender, instance, created, raw=False, **kwargs):
    if raw:
        return

    is_hidden = instance.deleted is not None or instance.is_secret or instance.is_blind
    if is_hidden:
        if not created:
            ActivityLogEntry.objects.filter(sort='6', target_id=instance.pk).delete()
        return

    forum = Forum.objects.using('default').select_related('project').filter(pk=instance.forum_id).first()
    project = forum.project if forum else None
    if not project or project.status != '1':
        if not created:
            ActivityLogEntry.objects.filter(sort='6', target_id=instance.pk).delete()
        return

    if created:
        clean_text = html.unescape(strip_tags(instance.content or ''))
        clean_text = ' '.join(clean_text.split())
        summary = clean_text[:150]

        ActivityLogEntry.objects.create(
            sort='6',
            project=project,
            target_id=instance.pk,
            parent_id=forum.pk,
            title=f"[게시물] {instance.title}"[:250],
            summary=summary,
            creator=instance.creator,
        )


@receiver(pre_delete, sender=Post, dispatch_uid="post_activity_log_delete")
def post_log_delete(sender, instance, **kwargs):
    ActivityLogEntry.objects.filter(sort='6', target_id=instance.pk).delete()
