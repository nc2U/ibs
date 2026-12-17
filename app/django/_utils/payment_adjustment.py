"""
Payment Adjustment Utilities

선납 할인 및 연체 가산금 계산을 위한 유틸리티 함수들
"""

from datetime import date
from decimal import Decimal
from typing import Dict, Optional, Any

from django.utils import timezone

from _utils.contract_price import get_contract_payment_plan, get_due_date_per_order, get_payment_amount
from payment.models import ContractPayment, InstallmentPaymentOrder


def get_effective_contract_date(contract) -> Optional[date]:
    """유효한 계약일 반환"""
    try:
        sup_cont_date = getattr(contract, 'sup_cont_date', None)
        contractor_date = None
        if hasattr(contract, 'contractor') and contract.contractor:
            contractor_date = getattr(contract.contractor, 'contract_date', None)

        if not sup_cont_date and not contractor_date:
            return None
        if sup_cont_date and not contractor_date:
            return sup_cont_date
        if contractor_date and not sup_cont_date:
            return contractor_date
        return max(sup_cont_date, contractor_date)
    except AttributeError:
        return None


def calculate_daily_interest(principal: int, annual_rate: Decimal, days: int) -> int:
    """일할 계산 (연이율 기준, 선곱셈·후나눗셈으로 정밀도 손실 방지)"""
    if principal <= 0 or annual_rate <= 0 or days <= 0:
        return 0
    return int((Decimal(principal) * Decimal(annual_rate) * Decimal(days)) / Decimal('36500'))


def calculate_all_installments_payment_allocation(
    contract,
    as_of_date: Optional[date] = None,
    *,
    prefetched_orders=None,
    prefetched_payments=None,
) -> Dict[int, Dict[str, Any]]:
    """계약의 모든 회차에 대해 Waterfall 충당 방식으로 납부 할당 계산 (특별 약정금액·조정 날짜 반영)"""
    if not contract or not getattr(contract, 'unit_type', None):
        return {}

    if as_of_date is None:
        as_of_date = timezone.localdate()

    if prefetched_orders is not None:
        all_installments = sorted(prefetched_orders, key=lambda inst: (inst.pay_code, inst.pay_time))
    else:
        all_installments = list(
            InstallmentPaymentOrder.objects.filter(
                project=contract.project,
                type_sort=contract.unit_type.sort,
            ).exclude(excluded_order_groups=contract.order_group).order_by('pay_code', 'pay_time')
        )

    if prefetched_payments is not None:
        all_payments = sorted(
            [p for p in prefetched_payments if p.deal_date and p.deal_date <= as_of_date],
            key=lambda p: (p.deal_date, p.id),
        )
    else:
        all_payments = list(
            ContractPayment.objects.valid_payments().filter(
                contract=contract,
                deal_date__lte=as_of_date,
            ).order_by('deal_date', 'id').select_related('accounting_entry')
        )

    payment_plan = get_contract_payment_plan(contract)
    plan_by_order_id = {
        item['installment_order'].pk: item
        for item in payment_plan
        if item.get('installment_order') is not None
    }

    installment_status = {}
    for inst in all_installments:
        plan_item = plan_by_order_id.get(inst.id)
        if plan_item is not None:
            promised = plan_item['amount']
            due_date = plan_item.get('due_date') or get_due_date_per_order(contract, inst, all_installments)
        else:
            promised = get_payment_amount(contract, inst)
            due_date = get_due_date_per_order(contract, inst, all_installments)

        installment_status[inst.id] = {
            'installment_order': inst,
            'promised_amount': promised,
            'paid_amount': 0,
            'remaining_amount': promised,
            'is_fully_paid': False,
            'fully_paid_date': None,
            'due_date': due_date,
            'is_late': False,
            'late_days': 0,
            'late_payment_amount': 0,
            'late_payment_details': [],
            'total_late_penalty': 0,
            'payment_sources': [],
        }

    for payment in all_payments:
        payment_amount = payment.accounting_entry.amount
        payment_date = payment.deal_date
        remaining_payment = payment_amount

        for inst in all_installments:
            if remaining_payment <= 0:
                break
            status = installment_status[inst.id]
            if not status['is_fully_paid']:
                allocated = min(remaining_payment, status['remaining_amount'])
                status['paid_amount'] += allocated
                status['remaining_amount'] -= allocated
                remaining_payment -= allocated
                status['payment_sources'].append({
                    'payment_id': payment.id,
                    'payment_date': payment_date,
                    'allocated_amount': allocated,
                })
                if status['remaining_amount'] <= 0:
                    status['is_fully_paid'] = True
                    status['fully_paid_date'] = payment_date

    # 지연 가산금 및 선납 할인 계산
    for inst_id, status in installment_status.items():
        due_date = status['due_date']
        inst = status['installment_order']

        total_penalty = 0
        penalty_details = []
        max_late_days = 0

        total_discount = 0
        discount_details = []
        max_discount_days = 0

        prep_date = inst.prep_ref_date or due_date

        for source in status['payment_sources']:
            payment_date = source['payment_date']
            allocated_amount = source['allocated_amount']

            if due_date and inst.is_late_penalty and inst.late_penalty_ratio:
                if payment_date > due_date:
                    days = (payment_date - due_date).days
                    penalty = calculate_daily_interest(allocated_amount, inst.late_penalty_ratio, days)
                    penalty_details.append({
                        'payment_id': source['payment_id'],
                        'payment_date': payment_date,
                        'payment_amount': allocated_amount,
                        'late_days': days,
                        'late_penalty': penalty,
                        'type': 'paid_late',
                    })
                    total_penalty += penalty
                    max_late_days = max(max_late_days, days)
                    status['is_late'] = True

            if prep_date and inst.is_prep_discount and inst.prep_discount_ratio:
                if payment_date < prep_date:
                    days = (prep_date - payment_date).days
                    discount = calculate_daily_interest(allocated_amount, inst.prep_discount_ratio, days)
                    discount_details.append({
                        'payment_id': source['payment_id'],
                        'payment_date': payment_date,
                        'payment_amount': allocated_amount,
                        'discount_days': days,
                        'discount_amount': discount,
                        'type': 'prepaid',
                    })
                    total_discount += discount
                    max_discount_days = max(max_discount_days, days)

        if not status['is_fully_paid'] and status['remaining_amount'] > 0:
            if due_date and inst.is_late_penalty and inst.late_penalty_ratio:
                if as_of_date > due_date:
                    days = (as_of_date - due_date).days
                    penalty = calculate_daily_interest(status['remaining_amount'], inst.late_penalty_ratio, days)
                    penalty_details.append({
                        'payment_date': None,
                        'payment_amount': status['remaining_amount'],
                        'late_days': days,
                        'late_penalty': penalty,
                        'type': 'unpaid',
                    })
                    total_penalty += penalty
                    max_late_days = max(max_late_days, days)
                    status['is_late'] = True

        # 연체/선납 적용 원금 저장 (연체료 자체 total_penalty가 아닌 원금 합계)
        if penalty_details:
            applicable_principal = sum(d.get('payment_amount', 0) for d in penalty_details)
        elif discount_details:
            applicable_principal = sum(d.get('payment_amount', 0) for d in discount_details)
        else:
            applicable_principal = 0

        status['late_days'] = max_late_days
        status['late_payment_amount'] = applicable_principal
        status['late_payment_details'] = penalty_details
        status['total_late_penalty'] = total_penalty

        status['discount_days'] = max_discount_days
        status['prepayment_discount_details'] = discount_details
        status['total_discount'] = total_discount

    return installment_status


def get_installment_adjustment_summary(contract, installment_order, as_of_date: Optional[date] = None) -> Dict[str, Any]:
    """회차별 선납 할인 및 연체 가산금 종합 정보"""
    all_status = calculate_all_installments_payment_allocation(contract, as_of_date)
    status = all_status.get(installment_order.id, {})
    return {
        'total_penalty': status.get('total_late_penalty', 0),
        'total_discount': status.get('total_discount', 0),
        'is_fully_paid': status.get('is_fully_paid', False),
        'late_days': status.get('late_days', 0),
        'discount_days': status.get('discount_days', 0),
        'remaining_amount': status.get('remaining_amount', 0),
        'late_payment_details': status.get('late_payment_details', []),
        'prepayment_discount_details': status.get('prepayment_discount_details', []),
    }


def aggregate_installment_adjustments(
    contract,
    payment_orders,
    now_due_order,
    pub_date,
    *,
    prefetched_payments=None,
) -> Dict[str, Any]:
    """분할 납부를 회차별로 집계하여 할인/가산금 계산 (고지서용)"""
    is_list = isinstance(payment_orders, list)
    all_status = calculate_all_installments_payment_allocation(
        contract,
        pub_date,
        prefetched_orders=payment_orders if is_list else None,
        prefetched_payments=prefetched_payments,
    )
    if is_list:
        display_installments = sorted(
            [inst for inst in payment_orders if inst.pay_code <= now_due_order],
            key=lambda inst: (inst.pay_code, inst.pay_time),
        )
    else:
        display_installments = payment_orders.filter(
            pay_code__lte=now_due_order
        ).order_by('pay_code', 'pay_time')

    total_late_fee, total_discount, details = 0, 0, []

    for inst in display_installments:
        status = all_status.get(inst.id, {})
        if not status:
            continue

        due_date = status['due_date']
        penalty = status.get('total_late_penalty', 0)
        discount = status.get('total_discount', 0)
        # 조정된 납기일이 발행일 이후라도 이미 선납 할인이 발생한 회차는 집계에 포함
        if due_date and due_date > pub_date and discount <= 0:
            continue

        eff_amount, eff_days = calculate_effective_late_metrics(status.get('late_payment_details', []))

        details.append({
            'installment': inst,
            'order_name': inst.pay_name,
            'is_fully_paid': status['is_fully_paid'],
            'late_days': status.get('late_days', 0),
            'prepay_days': status.get('discount_days', 0),
            'penalty_amount': penalty,
            'discount_amount': discount,
            'late_amount': status.get('late_payment_amount', 0) if (penalty > 0 or discount > 0) else 0,
            'effective_late_amount': eff_amount,
            'effective_late_days': eff_days,
        })
        total_late_fee += penalty
        total_discount += discount

    return {
        'total_late_fee': total_late_fee,
        'total_discount': total_discount,
        'installment_details': details,
        'penalty_count': sum(1 for d in details if d['penalty_amount'] > 0),
        'discount_count': sum(1 for d in details if d['discount_amount'] > 0),
    }


def calculate_effective_late_metrics(late_payment_details):
    """분할 납부(기납부 지연 + 미납 연체 포함) 시 가중 평균 지연 지표 계산"""
    late_entries = [d for d in late_payment_details if d.get('type') in ('paid_late', 'unpaid')]
    if not late_entries:
        return None, None
    total_amount = sum(d.get('payment_amount', 0) for d in late_entries)
    if total_amount == 0:
        return None, None
    weighted_days_sum = sum(d.get('payment_amount', 0) * d.get('late_days', 0) for d in late_entries)
    return total_amount, round(weighted_days_sum / total_amount)


def get_first_due_date_after_contract(contract, current_date=None) -> Optional[date]:
    """계약일 이후 첫 번째 도래 회차 납부기한 (유틸리티)"""
    if current_date is None:
        current_date = timezone.localdate()
    contract_date = get_effective_contract_date(contract)
    if not contract_date:
        return None
    all_insts = InstallmentPaymentOrder.objects.filter(
        project=contract.project,
        type_sort=contract.unit_type.sort,
    ).exclude(excluded_order_groups=contract.order_group).order_by('pay_code')

    for inst in all_insts:
        due = get_due_date_per_order(contract, inst, all_insts)
        if due and due > contract_date:
            return due
    return None
