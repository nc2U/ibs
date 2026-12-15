import logging

from celery import shared_task
from django.contrib.auth import get_user_model
from django.db import OperationalError

from _utils.slack_notifications import send_slack_delete_snapshot, send_slack_notification
from contract.models import Contract, ContractorRelease, Succession
from contract.services import ContractorSensitiveService

logger = logging.getLogger(__name__)


@shared_task(
    name='contract.purge_expired_contractor_rrns',
    autoretry_for=(OperationalError,),
    max_retries=3,
    retry_backoff=True,
)
def purge_expired_contractor_rrns_task():
    """보존기한(retention_until)이 도래한 계약자 고유식별정보(주민등록번호) 일괄 파기"""
    return ContractorSensitiveService.purge_expired_rrns()


@shared_task(
    name='contract.send_slack_notification',
    ignore_result=True,
)
def send_contract_slack_notification_task(
    model_name: str,
    object_id: int | None,
    action: str,
    user_id: int | None = None,
    project_id: int | None = None,
    delete_message: dict | None = None,
):
    """계약 도메인 변경/삭제 Slack 알림 비동기 태스크 (Master DB 기준 조회로 Replica Lag 방지)"""
    try:
        if action == '삭제' and delete_message is not None:
            send_slack_delete_snapshot(project_id, delete_message)
            return

        if not object_id:
            return

        User = get_user_model()
        user = User.objects.using('default').filter(pk=user_id).first() if user_id else None

        model_map = {
            'Contract': Contract.objects.using('default').select_related('project', 'creator', 'updator'),
            'Succession': Succession.objects.using('default').select_related(
                'contract__project', 'seller', 'buyer', 'creator', 'updator'
            ),
            'ContractorRelease': ContractorRelease.objects.using('default').select_related(
                'project', 'contractor', 'creator', 'updator'
            ),
        }
        qs = model_map.get(model_name)
        if qs is None:
            return
        instance = qs.filter(pk=object_id).first()
        if not instance:
            return
        send_slack_notification(instance, action, user)
    except Exception:
        logger.warning(
            '계약 Slack 알림 태스크 처리 실패 (model=%s, id=%s, action=%s)',
            model_name,
            object_id,
            action,
            exc_info=True,
        )
