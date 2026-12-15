import logging

from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from _utils.slack_notifications import SlackMessageBuilder
from .models import Contract, ContractorRelease, Succession
from .tasks import send_contract_slack_notification_task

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
        send_contract_slack_notification_task.delay(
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
    # Collector.delete()가 post_delete 직후 instance.pk = None 으로 초기화하므로 즉시 스냅샷 생성
    obj_id = instance.pk
    user = getattr(instance, 'updator', None) or getattr(instance, 'creator', None)
    user_id = getattr(user, 'pk', None)
    delete_message = None
    try:
        if model_name == 'Contract':
            delete_message = SlackMessageBuilder.build_contract_message(instance, '삭제', user)
        elif model_name == 'Succession':
            delete_message = SlackMessageBuilder.build_succession_message(instance, '삭제', user)
        elif model_name == 'ContractorRelease':
            delete_message = SlackMessageBuilder.build_contractor_release_message(instance, '삭제', user)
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


@receiver(post_save, sender=Contract, dispatch_uid="contract_slack_notification")
def notify_contract_change(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    user = instance.creator if created else (instance.updator or instance.creator)
    _schedule_save_notification('Contract', instance, created, user, instance.project_id)


@receiver(post_delete, sender=Contract, dispatch_uid="contract_delete_slack_notification")
def notify_contract_delete(sender, instance, **kwargs):
    _schedule_delete_notification('Contract', instance, instance.project_id)


@receiver(post_save, sender=Succession, dispatch_uid="succession_slack_notification")
def notify_succession_change(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    user = instance.creator if created else (instance.updator or instance.creator)
    project_id = instance.contract.project_id if instance.contract_id else None
    _schedule_save_notification('Succession', instance, created, user, project_id)


@receiver(post_delete, sender=Succession, dispatch_uid="succession_delete_slack_notification")
def notify_succession_delete(sender, instance, **kwargs):
    project_id = instance.contract.project_id if instance.contract_id else None
    _schedule_delete_notification('Succession', instance, project_id)


@receiver(post_save, sender=ContractorRelease, dispatch_uid="contractor_release_slack_notification")
def notify_contractor_release_change(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    user = instance.creator if created else (instance.updator or instance.creator)
    _schedule_save_notification('ContractorRelease', instance, created, user, instance.project_id)


@receiver(post_delete, sender=ContractorRelease, dispatch_uid="contractor_release_delete_slack_notification")
def notify_contractor_release_delete(sender, instance, **kwargs):
    _schedule_delete_notification('ContractorRelease', instance, instance.project_id)
