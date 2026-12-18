import logging

from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from _utils.slack_notifications import SlackMessageBuilder
from work.models.project import IssueProject
from .models import Project, Site, SiteContract, SiteOwner
from .tasks import send_project_slack_notification_task

logger = logging.getLogger(__name__)


def _dispatch_slack_task(
    model_name: str,
    object_id: int | None,
    action: str,
    user_id: int | None = None,
    project_id: int | None = None,
    delete_message: dict | None = None,
):
    try:
        send_project_slack_notification_task.delay(
            model_name=model_name,
            object_id=object_id,
            action=action,
            user_id=user_id,
            project_id=project_id,
            delete_message=delete_message,
        )
    except Exception:
        logger.warning(
            'Slack 알림 태스크 큐잉 실패 (model=%s, id=%s, action=%s)',
            model_name,
            object_id,
            action,
            exc_info=True,
        )


def _schedule_save_notification(model_name: str, instance, created: bool, user, project_id: int | None):
    if not getattr(settings, 'SLACK_NOTIFICATIONS_ENABLED', True):
        return
    obj_id = instance.pk
    if not obj_id:
        return

    dedup_key = (model_name, obj_id)
    conn = transaction.get_connection()
    if conn.in_atomic_block and any(
        getattr(item, '_slack_dedup_key', None) == dedup_key
        for entry in conn.run_on_commit
        for item in entry
        if callable(item)
    ):
        return

    action = '등록' if created else '편집'
    user_id = getattr(user, 'pk', None)

    def _callback():
        _dispatch_slack_task(
            model_name=model_name,
            object_id=obj_id,
            action=action,
            user_id=user_id,
            project_id=project_id,
        )

    _callback._slack_dedup_key = dedup_key
    transaction.on_commit(_callback, robust=True)


def _schedule_delete_notification(model_name: str, instance, project_id: int | None):
    if not getattr(settings, 'SLACK_NOTIFICATIONS_ENABLED', True):
        return
    obj_id = instance.pk
    user = getattr(instance, 'updator', None) or getattr(instance, 'creator', None)
    user_id = getattr(user, 'pk', None)
    delete_message = None
    try:
        if model_name == 'Site':
            delete_message = SlackMessageBuilder.build_site_message(instance, '삭제', user)
        elif model_name == 'SiteOwner':
            delete_message = SlackMessageBuilder.build_site_owner_message(instance, '삭제', user)
        elif model_name == 'SiteContract':
            delete_message = SlackMessageBuilder.build_site_contract_message(instance, '삭제', user)
    except Exception:
        logger.warning('삭제 Slack 메시지 스냅샷 생성 실패 (model=%s, id=%s)', model_name, obj_id, exc_info=True)
        return

    transaction.on_commit(
        lambda: _dispatch_slack_task(
            model_name=model_name,
            object_id=obj_id,
            action='삭제',
            user_id=user_id,
            project_id=project_id,
            delete_message=delete_message,
        ),
        robust=True,
    )


@receiver(post_save, sender=Project, dispatch_uid='project_sync_issue_project_name')
def sync_issue_project_name(sender, instance, raw=False, **kwargs):
    """Project.name 변경 시 연결된 IssueProject.name 동기화 (ORM/Admin 포함)"""
    if raw or not instance.issue_project_id:
        return
    IssueProject.objects.using('default').filter(
        pk=instance.issue_project_id
    ).exclude(name=instance.name).update(name=instance.name)


@receiver(post_save, sender=Site, dispatch_uid="site_slack_notification")
def notify_site_change(sender, instance, created, raw=False, **kwargs):
    """Site 등록/편집 시 Slack 알림"""
    if raw:
        return
    user = instance.creator if created else (instance.updator or instance.creator)
    _schedule_save_notification('Site', instance, created, user, instance.project_id)


@receiver(post_save, sender=SiteOwner, dispatch_uid="site_owner_slack_notification")
def notify_site_owner_change(sender, instance, created, raw=False, **kwargs):
    """SiteOwner 등록/편집 시 Slack 알림"""
    if raw:
        return
    user = instance.creator if created else (instance.updator or instance.creator)
    _schedule_save_notification('SiteOwner', instance, created, user, instance.project_id)


@receiver(post_save, sender=SiteContract, dispatch_uid="site_contract_slack_notification")
def notify_site_contract_change(sender, instance, created, raw=False, **kwargs):
    """SiteContract 등록/편집 시 Slack 알림"""
    if raw:
        return
    user = instance.creator if created else (instance.updator or instance.creator)
    _schedule_save_notification('SiteContract', instance, created, user, instance.project_id)


@receiver(post_delete, sender=Site, dispatch_uid="site_slack_delete_notification")
def notify_site_delete(sender, instance, **kwargs):
    """Site 삭제 시 Slack 알림"""
    _schedule_delete_notification('Site', instance, instance.project_id)


@receiver(post_delete, sender=SiteOwner, dispatch_uid="site_owner_slack_delete_notification")
def notify_site_owner_delete(sender, instance, **kwargs):
    """SiteOwner 삭제 시 Slack 알림"""
    _schedule_delete_notification('SiteOwner', instance, instance.project_id)


@receiver(post_delete, sender=SiteContract, dispatch_uid="site_contract_slack_delete_notification")
def notify_site_contract_delete(sender, instance, **kwargs):
    """SiteContract 삭제 시 Slack 알림"""
    _schedule_delete_notification('SiteContract', instance, instance.project_id)
