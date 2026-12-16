import logging

from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model

from _utils.slack_notifications import (
    get_slack_webhook_url,
    send_slack_message,
    send_slack_notification,
)
from docs.models import Document, LawsuitCase
from work.models.project import IssueProject

logger = logging.getLogger(__name__)


@shared_task(
    name='docs.send_slack_notification',
    autoretry_for=(Exception,),
    max_retries=3,
    retry_backoff=True,
    ignore_result=True,
)
def send_docs_slack_notification_task(
    model_name: str,
    object_id: int | None,
    action: str,
    user_id: int | None = None,
    issue_project_id: int | None = None,
    delete_message: dict | None = None,
):
    """문서/소송 변경·삭제 Slack 알림 비동기 태스크 (Master DB 기준 조회로 Replica Lag 방지)"""
    if not getattr(settings, 'SLACK_NOTIFICATIONS_ENABLED', True):
        return

    if action == '삭제' and delete_message is not None:
        if not issue_project_id:
            return
        issue_project = IssueProject.objects.using('default').filter(
            pk=issue_project_id,
            slack_notifications_enabled=True,
        ).first()
        if not issue_project:
            return
        slack_webhook_url = get_slack_webhook_url(issue_project)
        if slack_webhook_url:
            send_slack_message(slack_webhook_url, delete_message)
        return

    if not object_id:
        return

    User = get_user_model()
    user = User.objects.using('default').filter(pk=user_id).first() if user_id else None

    if model_name == 'Document':
        instance = (
            Document.all_objects.using('default')
            .select_related('issue_project', 'lawsuit', 'creator', 'updator')
            .filter(pk=object_id)
            .first()
        )
        if (
            not instance
            or instance.deleted is not None
            or instance.is_blind
            or instance.security_level in (Document.SECURITY_PRIVATE, Document.SECURITY_TEAM)
        ):
            return
    elif model_name == 'LawsuitCase':
        instance = (
            LawsuitCase.objects.using('default')
            .select_related('issue_project', 'creator', 'updator')
            .filter(pk=object_id)
            .first()
        )
    else:
        return

    if not instance:
        return
    send_slack_notification(instance, action, user)
