import logging

import requests
from celery import shared_task
from django.contrib.auth import get_user_model

from _utils.slack_notifications import send_slack_delete_snapshot, send_slack_notification
from project.models import Site, SiteContract, SiteOwner

logger = logging.getLogger(__name__)


@shared_task(
    name='project.send_slack_notification',
    ignore_result=True,
    autoretry_for=(requests.RequestException,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=3,
    default_retry_delay=30,
)
def send_project_slack_notification_task(
    model_name: str,
    object_id: int | None,
    action: str,
    user_id: int | None = None,
    project_id: int | None = None,
    delete_message: dict | None = None,
):
    """사업부지 도메인 변경/삭제 Slack 알림 비동기 태스크 (Master DB 조회로 Replica Lag 방지)"""
    try:
        if action == '삭제' and delete_message is not None:
            send_slack_delete_snapshot(project_id, delete_message, raise_on_error=True)
            return

        if not object_id:
            return

        User = get_user_model()
        user = User.objects.using('default').filter(pk=user_id).first() if user_id else None

        model_map = {
            'Site': Site.objects.using('default').select_related(
                'project__issue_project', 'creator', 'updator'
            ).prefetch_related('owners'),
            'SiteOwner': SiteOwner.objects.using('default').select_related(
                'project__issue_project', 'creator', 'updator'
            ),
            'SiteContract': SiteContract.objects.using('default').select_related(
                'project__issue_project', 'owner', 'creator', 'updator'
            ),
        }
        qs = model_map.get(model_name)
        if qs is None:
            return
        instance = qs.filter(pk=object_id).first()
        if not instance:
            return
        send_slack_notification(instance, action, user, raise_on_error=True)
    except requests.RequestException:
        raise
    except Exception:
        logger.warning(
            '사업부지 Slack 알림 태스크 처리 실패 (model=%s, id=%s, action=%s)',
            model_name,
            object_id,
            action,
            exc_info=True,
        )
