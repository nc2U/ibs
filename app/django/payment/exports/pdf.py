from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal

from django.core.exceptions import ObjectDoesNotExist
from django.http import HttpResponse
from django.utils import timezone
from django.views.generic import View

from _pdf.mixins import PdfExportMixin
from _pdf.utils import get_contract, get_paid, get_simple_orders
from _utils.contract_price import get_contract_payment_plan, get_contract_price
from _utils.payment_adjustment import (
    calculate_all_installments_payment_allocation,
    calculate_daily_interest,
)
from apiV1.permissions._utils import get_project_ids_with_permission, is_project_locked
from contract.models import Contract
from payment.models import ContractPayment, InstallmentPaymentOrder, SpecialDownPay


def get_today():
    return timezone.localdate()


def _parse_pub_date(raw_date):
    if raw_date:
        s = str(raw_date).strip()
        if s and s.lower() not in ('null', 'none', 'undefined'):
            try:
                return datetime.strptime(s, '%Y-%m-%d').date()
            except ValueError:
                pass
    return get_today()


def _parse_bool_param(raw_val) -> bool:
    if not raw_val:
        return False
    return str(raw_val).strip().lower() in ('1', 'true', 'yes', 'y')


def _authorize_payment_pdf(request):
    """결제 PDF 내보내기 공통 계약 조회, RLS 우선 검증(잠금 오라클 차단) 및 잠금('9') 차단"""
    cont_id = request.GET.get('contract')
    if not cont_id:
        return None, HttpResponse('계약 정보가 지정되지 않았습니다.', status=400, content_type='text/plain; charset=utf-8')
    try:
        contract = get_contract(cont_id)
    except (Contract.DoesNotExist, ValueError):
        return None, HttpResponse('존재하지 않는 계약 건입니다.', status=404, content_type='text/plain; charset=utf-8')

    user = request.user
    if not (user.is_superuser or getattr(user, 'work_manager', False)):
        accessible_projects = get_project_ids_with_permission(user, 'payment.read')
        if contract.project_id not in accessible_projects:
            return None, HttpResponse('해당 프로젝트에 대한 열람 권한이 없습니다.', status=403, content_type='text/plain; charset=utf-8')

    if is_project_locked(getattr(getattr(contract, 'project', None), 'issue_project', None)):
        return None, HttpResponse('잠금 보관된 프로젝트의 문서는 내보낼 수 없습니다.', status=403, content_type='text/plain; charset=utf-8')

    return contract, None


class PdfExportLedgerPayment(PdfExportMixin, View):
    """납부 확인서 (Ledger 기반)"""

    def get(self, request):
        contract, err_resp = _authorize_payment_pdf(request)
        if err_resp is not None:
            return err_resp

        context = {'contract': contract}
        context['is_calc'] = calc = _parse_bool_param(request.GET.get('is_calc'))

        pub_date = _parse_pub_date(request.GET.get('pub_date', None))
        context['pub_date'] = pub_date

        try:
            unit = contract.key_unit.houseunit if (contract and getattr(contract, 'key_unit', None)) else None
        except ObjectDoesNotExist:
            unit = None
        context['unit'] = unit

        # 1. 이 계약 건 분양가격
        price, price_build, price_land, price_tax = get_contract_price(contract)
        context['price'] = price if unit else '동호 지정 후 고지'
        context['price_build'] = price_build if unit else '-'
        context['price_land'] = price_land if unit else '-'
        context['price_tax'] = price_tax if unit else '-'

        # 2. 정확한 결제 계획 및 기준일 기준 도래 약정 원금 누계 (공급가 불포함 제외)
        payment_plan = get_contract_payment_plan(contract)
        due_principal = 0
        for plan_item in payment_plan:
            inst = plan_item.get('installment_order')
            if not inst or getattr(inst, 'is_except_price', False):
                continue
            item_due = plan_item.get('due_date')
            if (item_due and item_due <= pub_date) or inst.pay_sort == '1':
                due_principal += plan_item['amount']
        context['due_amount'] = due_principal

        # 3. 간단 차수 정보
        context['simple_orders'] = PdfExportLedgerPayment.get_simple_orders_from_plan(payment_plan)

        # 4. 납부목록, 완납금액, 조정금액 합계 (Ledger 기반)
        paid_dicts, paid_sum_total, calc_sums = PdfExportLedgerPayment.get_paid_with_adjustment_ledger(
            contract, pub_date, is_calc=calc
        )
        context['paid_dicts'] = paid_dicts
        context['paid_sum_total'] = paid_sum_total
        context['calc_sums'] = calc_sums
        context['unpaid_balance'] = (price - paid_sum_total) if unit and isinstance(price, int) else None

        filename = request.GET.get('filename') or 'payments_contractor'
        return self.create_pdf_response('pdf/payments_by_contractor.html', context, filename)

    @staticmethod
    def get_simple_orders_from_plan(payment_plan, contract=None):
        """Create simple orders data structure from the payment plan"""
        simple_orders = []
        amount_total = 0

        for plan_item in payment_plan:
            order = plan_item['installment_order']
            amount = plan_item['amount']
            amount_total += amount

            simple_orders.append({
                'name': order.alias_name if order.alias_name else order.pay_name,
                'pay_code': order.pay_code,
                'due_date': plan_item.get('due_date'),
                'amount': amount,
                'amount_total': amount_total,
            })

        return simple_orders

    @staticmethod
    def get_paid_with_adjustment_ledger(contract, pub_date, **kwargs):
        """
        회차순 납부 내역 및 조정금액 계산 (Ledger 기반 - 선납/이월/미지정 수납 정합성 보장)
        """
        is_calc = bool(kwargs.get('is_calc', False))

        paid_payments = list(
            ContractPayment.objects.valid_payments()
            .select_related('accounting_entry', 'installment_order')
            .filter(contract=contract, deal_date__lte=pub_date)
            .order_by('deal_date', 'id')
        )

        has_unit_type = getattr(contract, 'unit_type', None) is not None
        all_installments = (
            list(
                InstallmentPaymentOrder.objects.filter(
                    project=contract.project,
                    type_sort=contract.unit_type.sort,
                )
                .exclude(excluded_order_groups=contract.order_group)
                .order_by('pay_code', 'pay_time')
            )
            if has_unit_type
            else []
        )

        all_status = (
            calculate_all_installments_payment_allocation(
                contract,
                pub_date,
                prefetched_orders=all_installments,
                prefetched_payments=paid_payments,
            )
            if all_installments
            else {}
        )

        # unit_type 미지정 계약 등 schedule 없는 경우에도 실수납 행/총액 보존
        if not all_status:
            result = []
            cumulative = 0
            for p in paid_payments:
                payment_amount = p.accounting_entry.amount if p.accounting_entry else 0
                cumulative += payment_amount
                result.append({
                    'paid': p,
                    'sum': cumulative,
                    'order': p.installment_order.pay_name if p.installment_order else None,
                    'installment_order': p.installment_order,
                    'due_date': None,
                    'paid_amount': payment_amount,
                    'diff': 0,
                    'delay_days': 0,
                    'penalty': 0,
                    'discount': 0,
                    'is_fully_paid': False,
                    'promised_amount': 0,
                })
            return result, cumulative, (0, 0, [])

        # 워터폴 할당에서 payment_id별 전체 연체/선납할인 집계 (회차 이월 충당 누락 방지)
        penalty_by_pid = defaultdict(int)
        penalty_days_by_pid = defaultdict(int)
        penalty_amt_by_pid = defaultdict(int)
        discount_by_pid = defaultdict(int)
        discount_days_by_pid = defaultdict(int)
        discount_amt_by_pid = defaultdict(int)

        for status in all_status.values():
            for d in status.get('late_payment_details', []):
                pid = d.get('payment_id')
                if pid is not None and d.get('type') == 'paid_late':
                    penalty_by_pid[pid] += d.get('late_penalty', 0)
                    penalty_days_by_pid[pid] = max(penalty_days_by_pid[pid], d.get('late_days', 0))
                    penalty_amt_by_pid[pid] += d.get('payment_amount', 0)
            for d in status.get('prepayment_discount_details', []):
                pid = d.get('payment_id')
                if pid is not None:
                    discount_by_pid[pid] += d.get('discount_amount', 0)
                    discount_days_by_pid[pid] = max(discount_days_by_pid[pid], d.get('discount_days', 0))
                    discount_amt_by_pid[pid] += d.get('payment_amount', 0)

        payments_by_order_id = defaultdict(list)
        unassigned_payments = []
        valid_inst_ids = {inst.id for inst in all_installments}
        for p in paid_payments:
            if p.installment_order_id in valid_inst_ids:
                payments_by_order_id[p.installment_order_id].append(p)
            else:
                unassigned_payments.append(p)

        display = []
        for inst in all_installments:
            status = all_status.get(inst.id)
            if not status:
                continue
            adj_due = status['due_date']
            if (
                (adj_due and adj_due <= pub_date)
                or payments_by_order_id.get(inst.id)
                or status['paid_amount'] > 0
                or status['total_discount'] > 0
                or inst.pay_sort == '1'
            ):
                display.append(inst)

        result = []
        penalty_total = 0
        discount_total = 0
        unpaid_indices = []
        cumulative = 0

        def _append_payment_row(p, inst_obj, due_dt, is_paid_flag, promised_amt):
            nonlocal cumulative, penalty_total, discount_total
            payment_amount = p.accounting_entry.amount if p.accounting_entry else 0
            cumulative += payment_amount
            p_penalty = penalty_by_pid.get(p.id, 0) if is_calc else 0
            p_disc = discount_by_pid.get(p.id, 0) if is_calc else 0
            p_days = (
                penalty_days_by_pid.get(p.id, 0)
                if p_penalty > 0
                else (discount_days_by_pid.get(p.id, 0) if p_disc > 0 else 0)
            )
            diff_val = (
                penalty_amt_by_pid.get(p.id, 0)
                if p_penalty > 0
                else (discount_amt_by_pid.get(p.id, 0) if p_disc > 0 else 0)
            )
            penalty_total += p_penalty
            discount_total += p_disc
            result.append({
                'paid': p,
                'sum': cumulative,
                'order': inst_obj.pay_name if inst_obj else None,
                'installment_order': inst_obj,
                'due_date': due_dt,
                'paid_amount': payment_amount,
                'diff': diff_val,
                'delay_days': p_days,
                'penalty': p_penalty,
                'discount': p_disc,
                'is_fully_paid': is_paid_flag,
                'promised_amount': promised_amt,
            })

        for inst in display:
            status = all_status[inst.id]
            is_paid = status['is_fully_paid']
            promised = status['promised_amount']
            remaining = status['remaining_amount']
            due_date = status['due_date']
            late_payment_details = status.get('late_payment_details', [])

            for p in payments_by_order_id.get(inst.id, []):
                _append_payment_row(p, inst, due_date, is_paid, promised)

            # 일반용(is_calc=True)일 때만 미납/잔여 회차 행 추가
            if is_calc and not is_paid and remaining > 0 and ((due_date and due_date <= pub_date) or inst.pay_sort == '1'):
                unpaid_indices.append(len(result))
                u_detail = next((d for d in late_payment_details if d.get('type') == 'unpaid'), None)
                u_penalty = u_detail['late_penalty'] if u_detail else 0
                u_days = u_detail['late_days'] if u_detail else 0
                penalty_total += u_penalty
                result.append({
                    'paid': None,
                    'sum': cumulative,
                    'order': inst.pay_name,
                    'installment_order': inst,
                    'due_date': due_date,
                    'paid_amount': 0,
                    'diff': remaining,
                    'delay_days': u_days,
                    'penalty': u_penalty,
                    'discount': 0,
                    'is_fully_paid': False,
                    'promised_amount': promised,
                })

        # 회차 미지정(installment_order=None) 또는 비표시 회차 납부도 실입금 합계·행에 누락 없이 반영
        for p in unassigned_payments:
            _append_payment_row(p, p.installment_order, None, False, 0)

        return result, cumulative, (penalty_total, discount_total, unpaid_indices)


class PdfExportLedgerDailyLateFee(PdfExportMixin, View):
    """일자별 연체료 (Ledger 기반)"""

    def get(self, request):
        contract, err_resp = _authorize_payment_pdf(request)
        if err_resp is not None:
            return err_resp

        context = {'contract': contract}
        pub_date = _parse_pub_date(request.GET.get('pub_date', None))
        context['pub_date'] = pub_date

        try:
            unit = contract.key_unit.houseunit if (contract and getattr(contract, 'key_unit', None)) else None
        except ObjectDoesNotExist:
            unit = None
        context['unit'] = unit

        unpaid_data = PdfExportLedgerDailyLateFee.get_unpaid_summary_ledger(contract, pub_date)
        context['unpaid_amount'] = unpaid_data['total_unpaid']
        context['unpaid_installments'] = unpaid_data['installments']

        current_penalty = PdfExportLedgerDailyLateFee.calculate_current_penalty(
            unpaid_data['installments']
        )
        context['current_penalty'] = current_penalty
        context['current_total_payment'] = unpaid_data['total_unpaid'] + current_penalty

        daily_fees = PdfExportLedgerDailyLateFee.calculate_daily_late_fees(
            unpaid_data['total_unpaid'],
            unpaid_data['penalty_rate'],
            pub_date,
            current_penalty,
            installments=unpaid_data['installments'],
        )
        context['daily_fees'] = daily_fees

        filename = request.GET.get('filename') or 'daily_late_fee'
        return self.create_pdf_response('pdf/daily_late_fee.html', context, filename)

    @staticmethod
    def get_unpaid_summary_ledger(contract, pub_date):
        """미납 회차 및 총 미납금액 계산 (조정 납기일 및 회차별 연체 기준 반영)"""
        unpaid_installments = PdfExportLedgerDailyLateFee.get_unpaid_installments_ledger(contract, pub_date)

        total_unpaid = 0
        installment_details = []
        max_penalty_rate = Decimal('0')

        for unpaid_info in unpaid_installments:
            installment = unpaid_info['installment_order']
            remaining = unpaid_info['remaining_amount']
            total_unpaid += remaining

            if installment.is_late_penalty and installment.late_penalty_ratio:
                penalty_rate = Decimal(str(installment.late_penalty_ratio))
                if penalty_rate > max_penalty_rate:
                    max_penalty_rate = penalty_rate

            installment_details.append({
                'order_name': installment.pay_name,
                'due_date': unpaid_info['due_date'],
                'remaining_amount': remaining,
                'late_days': unpaid_info['late_days'],
                'penalty_rate': installment.late_penalty_ratio if installment.is_late_penalty else None,
                'paid_late_penalty': unpaid_info.get('paid_late_penalty', 0),
            })

        return {
            'total_unpaid': total_unpaid,
            'installments': installment_details,
            'penalty_rate': max_penalty_rate,
        }

    @staticmethod
    def get_unpaid_installments_ledger(contract, as_of_date):
        """미납 회차 목록 조회 (조정된 납기일 및 기납부 지연 이자 포함)"""
        all_status = calculate_all_installments_payment_allocation(contract, as_of_date)
        unpaid_list = []

        for inst_id, status in all_status.items():
            if not status['is_fully_paid'] and status['remaining_amount'] > 0:
                installment = status.get('installment_order') or InstallmentPaymentOrder.objects.get(pk=inst_id)
                due_date = status['due_date']
                if due_date and due_date <= as_of_date:
                    unpaid_detail = next(
                        (d for d in status.get('late_payment_details', []) if d.get('type') == 'unpaid'),
                        None,
                    )
                    unpaid_days = (
                        unpaid_detail['late_days']
                        if unpaid_detail
                        else max(0, (as_of_date - due_date).days)
                    )
                    paid_late_pen = sum(
                        d.get('late_penalty', 0)
                        for d in status.get('late_payment_details', [])
                        if d.get('type') == 'paid_late'
                    )
                    unpaid_list.append({
                        'installment_order': installment,
                        'due_date': due_date,
                        'remaining_amount': status['remaining_amount'],
                        'late_days': unpaid_days,
                        'paid_late_penalty': paid_late_pen,
                    })

        return unpaid_list

    @staticmethod
    def calculate_current_penalty(installment_details):
        """금일 기준 누적 연체료 계산"""
        total_penalty = 0
        for inst in installment_details:
            total_penalty += inst.get('paid_late_penalty', 0)
            if inst.get('penalty_rate') and inst.get('late_days', 0) > 0:
                total_penalty += calculate_daily_interest(
                    inst['remaining_amount'],
                    Decimal(str(inst['penalty_rate'])),
                    inst['late_days'],
                )
        return total_penalty

    @staticmethod
    def calculate_daily_late_fees(unpaid_amount, annual_rate, start_date, current_penalty=0, *, installments=None):
        """
        일자별 연체료 계산 (회차별 요율·비과세 제외·정수 절삭 누적 오차 방지)
        """
        if unpaid_amount <= 0 or annual_rate <= 0:
            return []

        daily_fees = []
        if installments is not None:
            chargeable = [
                inst for inst in installments
                if inst.get('penalty_rate') and Decimal(str(inst['penalty_rate'])) > 0
            ]
            if not chargeable:
                return []
            rates = {Decimal(str(inst['penalty_rate'])) for inst in chargeable}
            rate_label = f"{next(iter(rates))}%" if len(rates) == 1 else f"회차별 (최대 {annual_rate}%)"
            paid_late_base = sum(inst.get('paid_late_penalty', 0) for inst in installments)

            prev_cum = current_penalty
            for day in range(1, 31):
                current_date = start_date + timedelta(days=day)
                cum_unpaid_pen = 0
                for inst in chargeable:
                    cum_unpaid_pen += calculate_daily_interest(
                        inst['remaining_amount'],
                        Decimal(str(inst['penalty_rate'])),
                        inst.get('late_days', 0) + day,
                    )
                cumulative_penalty = paid_late_base + cum_unpaid_pen
                daily_penalty = max(0, cumulative_penalty - prev_cum)
                prev_cum = cumulative_penalty
                daily_fees.append({
                    'date': current_date,
                    'days': day,
                    'penalty_rate': rate_label,
                    'daily_penalty': daily_penalty,
                    'cumulative_penalty': cumulative_penalty,
                    'total_payment': unpaid_amount + cumulative_penalty,
                })
            return daily_fees

        # 하위 호환 스칼라 호출 경로
        prev_cum = current_penalty
        for day in range(1, 31):
            current_date = start_date + timedelta(days=day)
            cumulative_penalty = current_penalty + calculate_daily_interest(unpaid_amount, Decimal(str(annual_rate)), day)
            daily_penalty = max(0, cumulative_penalty - prev_cum)
            prev_cum = cumulative_penalty
            daily_fees.append({
                'date': current_date,
                'days': day,
                'penalty_rate': f"{annual_rate}%",
                'daily_penalty': daily_penalty,
                'cumulative_penalty': cumulative_penalty,
                'total_payment': unpaid_amount + cumulative_penalty,
            })
        return daily_fees


class PdfExportLedgerCalculation(PdfExportMixin, View):
    """선납할인/연체가산 내역서 (Ledger 기반)"""

    def get(self, request):
        contract, err_resp = _authorize_payment_pdf(request)
        if err_resp is not None:
            return err_resp

        context = {'contract': contract}
        pub_date = _parse_pub_date(request.GET.get('pub_date', None))
        context['pub_date'] = pub_date

        type_sort = contract.unit_type.sort if getattr(contract, 'unit_type', None) else '1'
        payment_orders = list(
            InstallmentPaymentOrder.objects.filter(
                project=contract.project_id,
                type_sort=type_sort,
            )
            .exclude(excluded_order_groups=contract.order_group)
            .order_by('pay_code', 'pay_time')
        )

        try:
            unit = contract.key_unit.houseunit if (contract and getattr(contract, 'key_unit', None)) else None
        except ObjectDoesNotExist:
            unit = None
        context['unit'] = unit

        price, price_build, price_land, price_tax = get_contract_price(contract)
        context['price'] = price if unit else '동호 지정 후 고지'
        context['price_build'] = price_build if unit else '-'
        context['price_land'] = price_land if unit else '-'
        context['price_tax'] = price_tax if unit else '-'

        down1, down2 = self.get_down_pay(contract)
        amount = {'1': down1, '2': down2}

        simple_orders = get_simple_orders(payment_orders, contract, amount, True)
        context['simple_orders'] = simple_orders
        context['due_amount'] = sum(o['amount'] for o in simple_orders)

        paid_dicts, paid_sum_total, calc_sums = get_paid(
            contract, simple_orders, pub_date, is_calc=True, is_past=True
        )
        context['paid_dicts'] = paid_dicts
        context['paid_sum_total'] = paid_sum_total
        context['calc_sums'] = calc_sums

        filename = request.GET.get('filename') or 'calculation_contractor'
        return self.create_pdf_response('pdf/calculation_by_contractor.html', context, filename)

    @staticmethod
    def get_down_pay(contract):
        down = SpecialDownPay.objects.filter(
            project=contract.project,
            order_group=contract.order_group,
            unit_type=contract.unit_type,
        ).first()
        if down:
            return down.payment_amount, down.payment_remain
        return 0, 0
