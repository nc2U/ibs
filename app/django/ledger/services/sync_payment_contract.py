from contextlib import contextmanager
import logging
import threading

from django.apps import apps
from django.db import transaction

from payment.models import ContractPayment

logger = logging.getLogger(__name__)
_thread_locals = threading.local()


def trigger_sync_contract_payment(instance):
    if is_bulk_import_active():
        return
    _sync_contract_payment_for_entry(instance)


def is_bulk_import_active():
    """Check if bulk import is currently active in this thread"""
    return getattr(_thread_locals, 'bulk_import_active', False)


def set_bulk_import_active(active=True):
    """Set a bulk import flag for the current thread"""
    _thread_locals.bulk_import_active = active


@contextmanager
def bulk_import_context():
    """예외 발생 시에도 bulk_import_active 플래그가 안전하게 원복되는 컨텍스트 매니저"""
    prev = is_bulk_import_active()
    set_bulk_import_active(True)
    try:
        yield
    finally:
        set_bulk_import_active(prev)


@transaction.atomic(using='default')
def _sync_contract_payment_for_entry(instance, installment_order_id=None):
    """
    Helper function to synchronize ContractPayment based on a ProjectAccountingEntry instance.
    """
    if not instance.account_id:
        return

    # ✅ 런타임 안전 모델 로딩
    ProjectAccountingEntry = apps.get_model(
        'ledger', 'ProjectAccountingEntry'
    )

    # Re-fetch an instance to ensure it's fully committed/loaded from the current transaction's perspective.
    # This helps prevent "not a valid choice" errors in OneToOneField assignments during bulk imports.
    # ✅ PK 기준 재조회 (import-export FK validation 문제 해결)
    # ✅ 복제본 지연(Replica lag) 방지를 위해 마스터 DB('default') 명시적 사용
    if instance.pk:  # Only try to fetch if it has been saved (i.e., has a primary key)
        try:
            instance = ProjectAccountingEntry.objects.using('default').select_related(
                'account', 'contract', 'project'
            ).get(pk=instance.pk)
        except ProjectAccountingEntry.DoesNotExist:
            logger.warning(
                f"ProjectAccountingEntry(pk={instance.pk}) not found in master DB. Skip sync."
            )
            return

    is_payment_account = instance.account.is_payment

    # ✅ ProjectBankTransaction을 Master DB에서 명시적으로 재조회하여 최신 deal_date/sort를 보장
    # ✅ 두 분기에서 공통으로 사용하므로 분기 전에 단일 조회
    ProjectBankTransaction = apps.get_model('ledger', 'ProjectBankTransaction')
    bank_transaction = None
    if instance.transaction_id:
        try:
            bank_transaction = (
                ProjectBankTransaction.objects.using('default')
                .select_related('sort')
                .get(transaction_id=instance.transaction_id)
            )
        except ProjectBankTransaction.DoesNotExist:
            logger.warning(
                f"ProjectBankTransaction(transaction_id={instance.transaction_id}) not found in master DB. "
                f"Cannot sync ContractPayment deal_date."
            )

    from ledger.models import get_bank_sort_direction

    sort_dir = (
        get_bank_sort_direction(bank_transaction.sort)
        if (bank_transaction and bank_transaction.sort_id)
        else None
    )
    # 출금 거래는 분양대금 수납(양수 ContractPayment)으로 인정하지 않고 불일치(mismatch)로 처리
    is_valid_payment = bool(
        is_payment_account and (bank_transaction is None or sort_dir != 'withdraw')
    )

    if is_valid_payment:
        creator = bank_transaction.creator if bank_transaction else None
        deal_date = bank_transaction.deal_date if bank_transaction else None
        defaults = {
            'project': instance.project,
            'contract': instance.contract,
            'deal_date': deal_date,
            'installment_order_id': installment_order_id,
            'is_payment_mismatch': False,
            'creator': creator,
        }
        contract_payment, created = ContractPayment.objects.using('default').get_or_create(
            accounting_entry=instance,
            defaults=defaults
        )

        update_fields = []
        if not created:
            # project 동기화 (데이터 정합성)
            if contract_payment.project_id != instance.project_id:
                contract_payment.project = instance.project
                update_fields.append('project')

            # contract 동기화
            if contract_payment.contract_id != instance.contract_id:
                contract_payment.contract = instance.contract
                update_fields.append('contract')

            # installment_order 동기화
            if installment_order_id and contract_payment.installment_order_id != installment_order_id:
                contract_payment.installment_order_id = installment_order_id
                update_fields.append('installment_order')

            # deal_date 동기화
            if bank_transaction and contract_payment.deal_date != bank_transaction.deal_date:
                contract_payment.deal_date = bank_transaction.deal_date
                update_fields.append('deal_date')

            if contract_payment.is_payment_mismatch:
                contract_payment.is_payment_mismatch = False
                update_fields.append('is_payment_mismatch')

            if update_fields:
                contract_payment.save(update_fields=update_fields + ['updated_at'])
    else:
        try:
            contract_payment = instance.contract_payment
        except ContractPayment.DoesNotExist:
            return

        update_fields = []

        # project 동기화 (데이터 정합성)
        if contract_payment.project_id != instance.project_id:
            contract_payment.project = instance.project
            update_fields.append('project')

        # contract 동기화
        if contract_payment.contract_id != instance.contract_id:
            contract_payment.contract = instance.contract
            update_fields.append('contract')

        # deal_date 동기화 (bank_transaction은 위에서 이미 조회됨)
        if bank_transaction and contract_payment.deal_date != bank_transaction.deal_date:
            contract_payment.deal_date = bank_transaction.deal_date
            update_fields.append('deal_date')

        if not contract_payment.is_payment_mismatch:
            contract_payment.is_payment_mismatch = True
            update_fields.append('is_payment_mismatch')

        if update_fields:
            contract_payment.save(update_fields=update_fields + ['updated_at'])
