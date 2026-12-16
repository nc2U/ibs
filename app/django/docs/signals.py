import html
import logging

from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_save, pre_delete, pre_save
from django.dispatch import receiver
from django.utils.html import strip_tags

from _utils.slack_notifications import SlackMessageBuilder
from work.models.logging import ActivityLogEntry
from .models import Document, LawsuitCase
from .tasks import send_docs_slack_notification_task

logger = logging.getLogger(__name__)


def _is_confidential_document(doc: Document) -> bool:
    return bool(
        doc.is_blind
        or doc.deleted is not None
        or doc.security_level in (Document.SECURITY_PRIVATE, Document.SECURITY_TEAM)
    )


def _dispatch_docs_slack_task(
    model_name: str,
    object_id: int | None,
    action: str,
    user_id: int | None = None,
    issue_project_id: int | None = None,
    delete_message: dict | None = None,
):
    try:
        send_docs_slack_notification_task.delay(
            model_name=model_name,
            object_id=object_id,
            action=action,
            user_id=user_id,
            issue_project_id=issue_project_id,
            delete_message=delete_message,
        )
    except Exception:
        logger.warning(
            '문서 Slack 알림 태스크 큐잉 실패 (model=%s, id=%s, action=%s)',
            model_name,
            object_id,
            action,
            exc_info=True,
        )


def _schedule_docs_save_notification(model_name: str, instance, created: bool, user):
    if not getattr(settings, 'SLACK_NOTIFICATIONS_ENABLED', True) or not instance.pk:
        return

    dedup_key = ('docs', model_name, instance.pk)
    conn = transaction.get_connection()
    if conn.in_atomic_block and any(
        getattr(item, '_slack_dedup_key', None) == dedup_key
        for entry in conn.run_on_commit
        for item in entry
        if callable(item)
    ):
        return

    action = '등록' if created else '편집'
    obj_id = instance.pk
    user_id = getattr(user, 'pk', None)

    def _callback():
        _dispatch_docs_slack_task(
            model_name=model_name,
            object_id=obj_id,
            action=action,
            user_id=user_id,
        )

    _callback._slack_dedup_key = dedup_key
    transaction.on_commit(_callback)


@receiver(post_save, sender=LawsuitCase, dispatch_uid="lawsuitcase_slack_notification")
def notify_lawsuitcase_change(sender, instance, created, raw=False, **kwargs):
    """LawsuitCase 등록/편집 시 Slack 알림 (커밋 후 비동기 발송)"""
    if raw:
        return

    user = instance.creator if created else (instance.updator or instance.creator)
    _schedule_docs_save_notification('LawsuitCase', instance, created, user)


@receiver(pre_save, sender=Document, dispatch_uid="document_pre_save_state")
def store_document_pre_save_state(sender, instance, raw=False, update_fields=None, **kwargs):
    """Document 저장 전 상태 저장 (인스턴스 속성 바인딩으로 동시성 보장)"""
    if raw or not instance.pk:
        return

    meaningful_fields = {
        'title', 'description', 'doc_type', 'category', 'category_id',
        'lawsuit', 'lawsuit_id', 'execution_date', 'security_level', 'is_blind',
    }
    if update_fields is not None and not (set(update_fields) & meaningful_fields):
        instance._pre_save_state = None
        return

    try:
        old_instance = (
            Document.all_objects.using('default')
            .only(
                'title', 'description', 'doc_type', 'category_id', 'lawsuit_id',
                'execution_date', 'security_level', 'is_blind', 'deleted', 'hit',
            )
            .get(pk=instance.pk)
        )
        instance._pre_save_state = {
            'title': old_instance.title,
            'description': old_instance.description,
            'doc_type': old_instance.doc_type,
            'category_id': old_instance.category_id,
            'lawsuit_id': old_instance.lawsuit_id,
            'execution_date': old_instance.execution_date,
            'security_level': old_instance.security_level,
            'is_blind': old_instance.is_blind,
            'deleted': old_instance.deleted,
            'hit': old_instance.hit,
        }
    except Document.DoesNotExist:
        instance._pre_save_state = None


@receiver(post_save, sender=Document, dispatch_uid="document_slack_notification")
def notify_document_change(sender, instance, created, raw=False, update_fields=None, **kwargs):
    """Document 등록/편집 시 Slack 알림 (비공개/팀공개/블라인드 문서 제외, 커밋 후 비동기 발송)"""
    if raw:
        return

    try:
        if _is_confidential_document(instance):
            return

        old_state = getattr(instance, '_pre_save_state', None)
        if not created:
            if old_state is None:
                return
            meaningful_fields = [
                'title', 'description', 'doc_type', 'category_id',
                'lawsuit_id', 'execution_date', 'security_level', 'is_blind',
            ]
            has_meaningful_change = any(
                old_state.get(field) != getattr(instance, field)
                for field in meaningful_fields
            )
            if not has_meaningful_change:
                return

        user = instance.creator if created else (instance.updator or instance.creator)
        _schedule_docs_save_notification('Document', instance, created, user)
    finally:
        if hasattr(instance, '_pre_save_state'):
            delattr(instance, '_pre_save_state')


@receiver(pre_delete, sender=LawsuitCase, dispatch_uid="lawsuitcase_slack_delete_notification")
def notify_lawsuitcase_delete(sender, instance, **kwargs):
    """LawsuitCase 삭제 전 스냅샷 캡처 후 커밋 시 비동기 Slack 알림"""
    if not getattr(settings, 'SLACK_NOTIFICATIONS_ENABLED', True) or not instance.issue_project_id:
        return
    user = getattr(instance, 'creator', None)
    delete_message = SlackMessageBuilder.build_lawsuitcase_message(instance, '삭제', user)
    issue_project_id = instance.issue_project_id
    transaction.on_commit(
        lambda: _dispatch_docs_slack_task(
            model_name='LawsuitCase',
            object_id=None,
            action='삭제',
            issue_project_id=issue_project_id,
            delete_message=delete_message,
        )
    )


@receiver(pre_delete, sender=Document, dispatch_uid="document_slack_delete_notification")
def notify_document_delete(sender, instance, **kwargs):
    """Document 삭제 전 스냅샷 캡처 후 커밋 시 비동기 Slack 알림 (비공개/팀공개/블라인드 문서 제외)"""
    if (
        not getattr(settings, 'SLACK_NOTIFICATIONS_ENABLED', True)
        or not instance.issue_project_id
        or _is_confidential_document(instance)
    ):
        return
    user = getattr(instance, 'creator', None)
    delete_message = SlackMessageBuilder.build_document_message(instance, '삭제', user)
    issue_project_id = instance.issue_project_id
    transaction.on_commit(
        lambda: _dispatch_docs_slack_task(
            model_name='Document',
            object_id=None,
            action='삭제',
            issue_project_id=issue_project_id,
            delete_message=delete_message,
        )
    )


@receiver(post_save, sender=Document, dispatch_uid="document_activity_log_changes")
def document_log_changes(sender, instance, created, raw=False, **kwargs):
    """Document 생성/수정 시 ActivityLogEntry 동기화 (비공개/팀공개/블라인드/삭제 문서는 제외·정리)"""
    if raw:
        return

    if _is_confidential_document(instance):
        if not created:
            ActivityLogEntry.objects.filter(sort='5', target_id=instance.pk).delete()
        return

    if created and instance.issue_project and instance.issue_project.status == '1':
        raw_content = instance.description or ''
        clean_summary = ' '.join(html.unescape(strip_tags(raw_content)).split())
        ActivityLogEntry.objects.create(
            sort='5', project=instance.issue_project, target_id=instance.pk,
            title=f"[문서] {instance.title}"[:250], summary=clean_summary[:150], creator=instance.creator
        )


@receiver(pre_delete, sender=Document, dispatch_uid="document_activity_log_delete")
def document_log_delete(sender, instance, **kwargs):
    """Document 삭제 전 ActivityLogEntry 제거"""
    ActivityLogEntry.objects.filter(sort='5', target_id=instance.pk).delete()

