from django.db import transaction
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver

from _utils.slack_notifications import send_slack_notification
from .models import (
    CompanyAccountingEntry,
    CompanyBankTransaction,
    ProjectAccountingEntry,
    ProjectBankTransaction,
)
from .services.sync_payment_contract import is_bulk_import_active


@receiver(post_save, sender=CompanyBankTransaction, dispatch_uid="bank_transaction_slack_notification")
def notify_bank_transaction_change(sender, instance, created, raw=False, **kwargs):
    """bank_transaction 등록/편집 시 Slack 알림 (커밋 완료 후 발송)"""
    if raw:
        return

    # Skip individual notifications during bulk import
    if is_bulk_import_active():
        return

    action = "등록" if created else "편집"
    user = instance.creator if created else instance.updator
    transaction.on_commit(
        lambda inst=instance, act=action, usr=user: send_slack_notification(inst, act, usr)
    )


@receiver(post_save, sender=ProjectBankTransaction, dispatch_uid="project_bank_transaction_slack_notification")
def notify_project_bank_transaction_change(sender, instance, created, raw=False, **kwargs):
    """Project_bank_transaction 등록/편집 시 Slack 알림 (커밋 완료 후 발송)"""
    if raw:
        return

    # Skip individual notifications during bulk import
    if is_bulk_import_active():
        return

    action = "등록" if created else "편집"
    user = instance.creator if created else instance.updator
    transaction.on_commit(
        lambda inst=instance, act=action, usr=user: send_slack_notification(inst, act, usr)
    )


@receiver(post_delete, sender=CompanyBankTransaction, dispatch_uid="bank_transaction_slack_delete_notification")
def notify_bank_transaction_delete(sender, instance, **kwargs):
    """bank_transaction 삭제 시 연관 분개 정리 및 커밋 후 Slack 알림"""
    if instance.transaction_id:
        CompanyAccountingEntry.objects.using('default').filter(
            transaction_id=instance.transaction_id
        ).delete()

    # Skip individual notifications during bulk import
    if is_bulk_import_active():
        return

    user = getattr(instance, 'creator', None)
    transaction.on_commit(
        lambda inst=instance, usr=user: send_slack_notification(inst, "삭제", usr)
    )


@receiver(post_delete, sender=ProjectBankTransaction, dispatch_uid="project_bank_transaction_slack_delete_notification")
def notify_project_bank_transaction_delete(sender, instance, **kwargs):
    """Project_bank_transaction 삭제 시 연관 분개 정리 및 커밋 후 Slack 알림"""
    if instance.transaction_id:
        ProjectAccountingEntry.objects.using('default').filter(
            transaction_id=instance.transaction_id
        ).delete()

    # Skip individual notifications during bulk import
    if is_bulk_import_active():
        return

    user = getattr(instance, 'creator', None)
    transaction.on_commit(
        lambda inst=instance, usr=user: send_slack_notification(inst, "삭제", usr)
    )
