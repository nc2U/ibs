from collections import defaultdict
from datetime import datetime

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Max, Sum
from django.http import HttpResponse
from django.utils import timezone
from django.views.generic import View

from _pdf.mixins import PdfExportMixin
from _pdf.utils import get_contract, get_due_date_per_order
from _utils.contract_price import (
    build_project_pricing_context,
    get_contract_payment_plan,
    get_contract_price,
)
from _utils.payment_adjustment import aggregate_installment_adjustments
from contract.models import Contract
from notice.models import SalesBillIssue
from payment.models import ContractPayment, InstallmentPaymentOrder

_MAX_INT32 = 2_147_483_647
MAX_BILL_BATCH_SIZE = 200


def _parse_positive_int(raw_val):
    if raw_val is None or isinstance(raw_val, bool):
        return None
    try:
        val = int(raw_val)
    except (ValueError, TypeError):
        return None
    if not (1 <= val <= _MAX_INT32):
        return None
    return val


def _parse_bool_param(raw_val) -> bool:
    if not raw_val:
        return False
    return str(raw_val).strip().lower() in ('1', 'true', 'yes', 'y')


class PdfExportBill(PdfExportMixin, View):
    """고지서 리스트"""

    def get(self, request):
        """고지서 PDF 파일 생성"""
        project = request.GET.get('project')
        proj_pk = _parse_positive_int(project)

        user = request.user
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            from apiV1.permissions._utils import get_project_ids_with_permission
            accessible_projects = get_project_ids_with_permission(user, 'notice.read')
            if proj_pk is None or proj_pk not in accessible_projects:
                return HttpResponse(
                    '해당 프로젝트의 고지서 출력 권한이 없습니다.',
                    status=403,
                    content_type='text/plain; charset=utf-8',
                )
        elif project and proj_pk is None:
            return HttpResponse(
                '유효하지 않은 프로젝트 ID입니다.',
                status=400,
                content_type='text/plain; charset=utf-8',
            )

        pub_date_raw = request.GET.get('date')
        if pub_date_raw:
            try:
                pub_date = datetime.strptime(pub_date_raw, '%Y-%m-%d').date()
            except ValueError:
                return HttpResponse(
                    '유효하지 않은 날짜 형식입니다. (YYYY-MM-DD)',
                    status=400,
                    content_type='text/plain; charset=utf-8',
                )
        else:
            pub_date = timezone.localdate()

        bill_info = (
            SalesBillIssue.objects.select_related('project__issue_project', 'now_payment_order')
            .filter(project_id=proj_pk)
            .first()
            if proj_pk is not None else None
        )
        if not bill_info:
            return HttpResponse('고지서 발행 정보가 존재하지 않습니다.', status=404, content_type='text/plain; charset=utf-8')

        issue_project = getattr(getattr(bill_info, 'project', None), 'issue_project', None)
        if issue_project and issue_project.status == '9':
            return HttpResponse('잠금 보관된 프로젝트의 고지서는 출력할 수 없습니다.', status=403, content_type='text/plain; charset=utf-8')

        np = _parse_bool_param(request.GET.get('np'))
        nl = _parse_bool_param(request.GET.get('nl'))

        raw_tokens = [c for c in request.GET.get('seq', '').split('-') if c]
        if not raw_tokens:
            return HttpResponse('고지서 발행 대상 계약 건이 지정되지 않았습니다.', status=400, content_type='text/plain; charset=utf-8')

        parsed_seq = []
        for token in raw_tokens:
            parsed_id = _parse_positive_int(token)
            if parsed_id is None:
                return HttpResponse('유효하지 않은 계약 건 ID가 포함되어 있습니다.', status=400, content_type='text/plain; charset=utf-8')
            parsed_seq.append(parsed_id)

        unique_seq = list(dict.fromkeys(parsed_seq))
        if len(unique_seq) > MAX_BILL_BATCH_SIZE:
            return HttpResponse(
                f'한 번에 최대 {MAX_BILL_BATCH_SIZE}건까지만 출력할 수 있습니다.',
                status=400,
                content_type='text/plain; charset=utf-8',
            )

        now_due_order = bill_info.now_payment_order.pay_code if bill_info.now_payment_order else 2

        # O(1) 벌크 로드: 프로젝트 단가/회차 컨텍스트, 계약, 유효 수납 내역 일괄 조회
        pricing_ctx = build_project_pricing_context(bill_info.project)
        contracts_qs = (
            Contract.objects.filter(
                pk__in=unique_seq,
                project_id=bill_info.project_id,
                unit_type__isnull=False,
                contractor__isnull=False,
            )
            .select_related(
                'project',
                'unit_type',
                'order_group',
                'contractor',
                'contractprice',
                'key_unit__houseunit__floor_type',
                'key_unit__houseunit__building_unit',
            )
        )
        contracts_by_id = {c.pk: c for c in contracts_qs}

        payments_by_contract = defaultdict(list)
        if contracts_by_id:
            valid_payments = (
                ContractPayment.objects.valid_payments()
                .filter(contract_id__in=contracts_by_id.keys(), deal_date__lte=pub_date)
                .select_related('accounting_entry')
                .order_by('deal_date', 'id')
            )
            for cp in valid_payments:
                payments_by_contract[cp.contract_id].append(cp)

        data_list = []
        for cont_id in unique_seq:
            contract = contracts_by_id.get(cont_id)
            if contract is None:
                continue
            contract._project_pricing_ctx = pricing_ctx
            raw_type_orders = pricing_ctx['insts_by_type'].get(contract.unit_type.sort, [])
            contract_orders = [
                inst for inst in raw_type_orders
                if contract.order_group_id not in pricing_ctx['excluded_og_ids_by_inst'].get(inst.pk, set())
            ]
            b_data = self.get_bill_data(
                contract,
                contract_orders,
                now_due_order,
                pub_date,
                np,
                nl,
                prefetched_payments=payments_by_contract.get(cont_id, []),
            )
            if b_data:
                data_list.append(b_data)

        if not data_list:
            return HttpResponse('출력 가능한 계약 건 데이터가 없습니다.', status=400, content_type='text/plain; charset=utf-8')

        context = {
            'pub_date': pub_date,
            'bill_info': bill_info,
            'data_list': data_list,
        }

        base_filename = (request.GET.get('filename') or '').strip() or 'payment_bill'
        filename = f'{base_filename}({len(data_list)}건)'
        return self.create_pdf_response('pdf/bill_control.html', context, filename)

    def get_bill_data(
        self,
        cont_id_or_contract,
        payment_orders,
        now_due_order,
        pub_date,
        np,
        nl,
        *,
        prefetched_payments=None,
    ):
        """계약 건 당 고지서 전달 데이터 생성"""
        bill_data = {}

        if isinstance(cont_id_or_contract, Contract):
            contract = cont_id_or_contract
        else:
            try:
                contract = get_contract(cont_id_or_contract)
            except (ObjectDoesNotExist, ValueError, TypeError):
                return None

        bill_data['contract'] = contract
        if not contract or not getattr(contract, 'unit_type', None):
            return None
        try:
            if not contract.contractor:
                return None
        except ObjectDoesNotExist:
            return None

        if isinstance(payment_orders, list):
            orders_list = payment_orders
        else:
            orders_list = list(
                payment_orders.filter(
                    type_sort=contract.unit_type.sort
                ).exclude(excluded_order_groups=contract.order_group).order_by('pay_code', 'pay_time')
            )

        try:
            unit = contract.key_unit.houseunit if getattr(contract, 'key_unit', None) else None
        except ObjectDoesNotExist:
            unit = None

        bill_data['unit'] = unit

        price, price_build, price_land, price_tax = get_contract_price(contract)
        bill_data['price'] = price if unit else '동호 지정 후 고지'
        bill_data['price_build'] = price_build if unit else '-'
        bill_data['price_land'] = price_land if unit else '-'
        bill_data['price_tax'] = price_tax if unit else '-'

        payment_plan = get_contract_payment_plan(contract)
        due_date_by_order_id = {
            item['installment_order'].pk: item.get('due_date')
            for item in payment_plan
            if item.get('installment_order') is not None
        }

        paid_list, paid_sum_total = self.get_paid(
            contract,
            pub_date=pub_date,
            prefetched_payments=prefetched_payments,
        )

        orders_info = self.get_orders_info(orders_list, payment_plan, paid_sum_total)
        paid_code = self.get_paid_code(orders_info, paid_sum_total)

        bill_data['cont_content'] = self.get_cont_content(contract, unit)

        late_fee_data = self.calculate_late_fees_standardized(
            contract,
            orders_list,
            now_due_order,
            pub_date,
            prefetched_payments=prefetched_payments,
        )

        bill_data['this_pay_info'] = self.get_this_pay_info(
            contract,
            orders_info,
            orders_list,
            now_due_order,
            paid_code,
            late_fee_data,
            due_date_by_order_id=due_date_by_order_id,
            no_late=nl,
        )

        bill_data['this_pay_sum'] = {
            'amount_sum': sum(pi['amount'] for pi in bill_data['this_pay_info']),
            'unpaid_sum': sum(pi['unpaid'] for pi in bill_data['this_pay_info']),
            'penalty_sum': 0 if nl else sum(pi['penalty'] for pi in bill_data['this_pay_info']),
            'discount_sum': 0 if nl else sum(pi.get('discount', 0) for pi in bill_data['this_pay_info']),
            'amount_total': sum(pi['sum_amount'] for pi in bill_data['this_pay_info']),
        }

        # ■ 납부방법 안내 (pay_sort == '9' 업무대행비 전용 집계, 이중 합산·누적합 재합산 방지)
        pm_cost_sum = sum(
            pi['sum_amount']
            for pi in bill_data['this_pay_info']
            if pi['order'].pay_sort == '9'
        )
        sale_pay_sum = bill_data['this_pay_sum']['amount_total'] - pm_cost_sum
        bill_data['pay_method'] = (sale_pay_sum, pm_cost_sum)

        bill_data['due_orders'] = self.get_due_orders(
            contract,
            orders_info,
            orders_list,
            now_due_order,
            paid_code,
            pub_date,
            late_fee_data,
            payment_by_order=paid_list,
            due_date_by_order_id=due_date_by_order_id,
        )

        bill_data['remain_orders'] = self.get_remain_orders(
            contract,
            orders_info,
            orders_list,
            now_due_order,
            due_date_by_order_id=due_date_by_order_id,
        )

        bill_data['paid_sum_total'] = paid_sum_total

        bill_data['late_fee_sum'] = late_fee_data.get('total_late_fee', 0)
        bill_data['discount_sum'] = late_fee_data.get('total_discount', 0)
        bill_data['net_adjustment_sum'] = bill_data['late_fee_sum'] - bill_data['discount_sum']
        bill_data['late_fee_details'] = late_fee_data

        bill_data['no_price'] = np
        bill_data['no_late'] = nl

        unpaid_count = len(bill_data['this_pay_info'])
        bill_data['blank_line'] = self.get_blank_line(unpaid_count, pm_cost_sum, len(orders_list))
        return bill_data

    @staticmethod
    def get_paid(contract, pub_date=None, *, prefetched_payments=None):
        """회차별 납부 내역 집계 (pub_date 기준일 이하 유효 납부만 포함)"""
        if prefetched_payments is not None:
            payment_by_order = {}
            paid_sum_total = 0
            for cp in prefetched_payments:
                if pub_date is not None and cp.deal_date and cp.deal_date > pub_date:
                    continue
                amt = cp.accounting_entry.amount if getattr(cp, 'accounting_entry', None) else 0
                paid_sum_total += amt
                if cp.installment_order_id is not None:
                    entry = payment_by_order.setdefault(
                        cp.installment_order_id,
                        {'paid_amt': 0, 'paid_date': None},
                    )
                    entry['paid_amt'] += amt
                    if cp.deal_date and (entry['paid_date'] is None or cp.deal_date > entry['paid_date']):
                        entry['paid_date'] = cp.deal_date
            return payment_by_order, paid_sum_total

        base_qs = contract.payments.valid_payments()
        if pub_date is not None:
            base_qs = base_qs.filter(deal_date__lte=pub_date)

        payment_summary = (
            base_qs.filter(installment_order__isnull=False)
            .values('installment_order')
            .annotate(total_paid=Sum('accounting_entry__amount'), last_payment_date=Max('deal_date'))
        )
        payment_by_order = {
            p['installment_order']: {
                'paid_amt': p['total_paid'] or 0,
                'paid_date': p['last_payment_date'],
            }
            for p in payment_summary
        }
        paid_sum_total = base_qs.aggregate(total=Sum('accounting_entry__amount'))['total'] or 0
        return payment_by_order, paid_sum_total

    @staticmethod
    def get_orders_info(payment_orders, payment_plan, paid_sum_total):
        """회차별 약정액, 누계 및 미납액 계산"""
        order_info_list = []
        sum_pay_amount = 0

        plan_dict = {
            plan_item['installment_order'].pk: plan_item['amount']
            for plan_item in payment_plan
            if plan_item.get('installment_order') is not None
        }

        for order in payment_orders:
            pay_amount = plan_dict.get(order.pk, 0)
            sum_pay_amount += pay_amount
            unpaid = max(0, sum_pay_amount - paid_sum_total)
            order_info_list.append({
                'order': order,
                'pay_amount': pay_amount,
                'sum_pay_amount': sum_pay_amount,
                'unpaid_amount': min(unpaid, pay_amount),
                'is_pm_fee': order.pay_sort == '9',
            })

        return order_info_list

    @staticmethod
    def get_cont_content(contract, unit):
        """계약 내용 요약"""
        contractor = contract.contractor.name
        cont_date = contract.sup_cont_date or contract.contractor.contract_date
        cont_no = unit if unit else contract.serial_number
        cont_type = contract.unit_type
        return {
            'contractor': contractor,
            'cont_date': cont_date,
            'cont_no': cont_no,
            'cont_type': cont_type,
        }

    @staticmethod
    def get_paid_code(orders_info, paid_sum_total):
        """완납 회차 pay_code 구하기"""
        paid_codes = [c['order'].pay_code for c in orders_info if paid_sum_total >= c['sum_pay_amount']]
        return paid_codes[-1] if paid_codes else 0

    @staticmethod
    def get_this_pay_info(
        contract,
        orders_info,
        payment_orders,
        now_due_order,
        paid_code,
        late_fee_details=None,
        *,
        due_date_by_order_id=None,
        no_late: bool = False,
    ):
        """■ 납부대금 안내 목록 (installment.pk 기준 매핑으로 동일 pay_code 충돌 방지)"""
        payment_list = []
        orders_info_map = {o['order'].pk: o for o in orders_info}
        due_date_map = due_date_by_order_id or {}

        detail_by_order_id = {}
        if late_fee_details and late_fee_details.get('installment_details'):
            for detail in late_fee_details['installment_details']:
                detail_by_order_id[detail['installment'].pk] = detail

        def _due_date(order_obj):
            if order_obj.pk in due_date_map:
                return due_date_map[order_obj.pk]
            return get_due_date_per_order(contract, order_obj, payment_orders)

        handled_order_ids = set()

        # 1. 완납(unpaid_amount == 0)되었으나 연체료/선납할인 정산이 남은 도래 회차 (nl=False인 경우만 표시)
        if not no_late and late_fee_details and late_fee_details.get('installment_details'):
            for detail in late_fee_details['installment_details']:
                installment = detail['installment']
                ord_info = orders_info_map.get(installment.pk)
                if not ord_info or installment.pay_code > now_due_order:
                    continue
                if ord_info['unpaid_amount'] == 0 and (detail['penalty_amount'] > 0 or detail['discount_amount'] > 0):
                    penalty = detail['penalty_amount']
                    discount = detail['discount_amount']
                    payment_list.append({
                        'order': installment,
                        'due_date': _due_date(installment),
                        'amount': 0,
                        'unpaid': 0,
                        'penalty': penalty,
                        'discount': discount,
                        'sum_amount': penalty - discount,
                        'is_paid_with_penalty': True,
                    })
                    handled_order_ids.add(installment.pk)

        # 2. 도래 회차 중 실제 미납 잔액(unpaid_amount > 0)이 있는 모든 회차
        for ord_info in orders_info:
            order = ord_info['order']
            if order.pay_code > now_due_order or order.pk in handled_order_ids:
                continue
            if ord_info['unpaid_amount'] <= 0:
                continue

            amount = ord_info['pay_amount']
            unpaid = ord_info['unpaid_amount']
            detail = detail_by_order_id.get(order.pk, {})
            penalty = 0 if no_late else detail.get('penalty_amount', 0)
            discount = 0 if no_late else detail.get('discount_amount', 0)

            payment_list.append({
                'order': order,
                'due_date': _due_date(order),
                'amount': amount,
                'unpaid': unpaid,
                'penalty': penalty,
                'discount': discount,
                'sum_amount': unpaid + penalty - discount,
            })

        return payment_list

    def get_due_orders(
        self,
        contract,
        orders_info,
        payment_orders,
        now_due_order,
        paid_code,
        pub_date,
        late_fee_details=None,
        payment_by_order=None,
        *,
        due_date_by_order_id=None,
    ):
        """■ 납부약정 및 납입내역 - 기 도래 회차 (installment.pk 기준 매핑)"""
        adjustment_by_order_id = {}
        if late_fee_details and late_fee_details.get('installment_details'):
            for detail in late_fee_details['installment_details']:
                installment = detail['installment']
                adjustment_by_order_id[installment.pk] = {
                    'late_amount': detail.get('late_amount', 0),
                    'late_days': detail.get('late_days', 0),
                    'prepay_days': detail.get('prepay_days', 0),
                    'penalty_amount': detail.get('penalty_amount', 0),
                    'discount_amount': detail.get('discount_amount', 0),
                    'effective_late_amount': detail.get('effective_late_amount'),
                    'effective_late_days': detail.get('effective_late_days'),
                }

        if payment_by_order is None:
            payment_by_order, _ = self.get_paid(contract, pub_date=pub_date)

        due_date_map = due_date_by_order_id or {}
        due_orders = [o for o in payment_orders if o.pay_code <= now_due_order]
        orders_info_map = {o['order'].pk: o for o in orders_info}

        paid_amt_list = []
        for order in due_orders:
            due_date = (
                due_date_map[order.pk]
                if order.pk in due_date_map
                else get_due_date_per_order(contract, order, due_orders)
            )
            ord_info = orders_info_map[order.pk]
            amount = ord_info['pay_amount']
            payment_info = payment_by_order.get(order.id, {'paid_amt': 0, 'paid_date': ''})
            adjustment = adjustment_by_order_id.get(order.pk, {})

            paid_dict = {
                'order': order.pay_name,
                'due_date': due_date,
                'amount': amount,
                'paid_date': payment_info['paid_date'] or '',
                'paid_amt': payment_info['paid_amt'],
            }

            penalty = adjustment.get('penalty_amount', 0)
            discount = adjustment.get('discount_amount', 0)
            effective_amount = adjustment.get('effective_late_amount')
            effective_days = adjustment.get('effective_late_days')

            if effective_amount is not None and effective_days is not None:
                paid_dict['unpaid_amt'] = effective_amount
                paid_dict['unpaid_days'] = effective_days
            else:
                paid_dict['unpaid_amt'] = adjustment.get('late_amount', 0)
                late_days = adjustment.get('late_days', 0)
                prepay_days = adjustment.get('prepay_days', 0)
                if discount > 0 and penalty == 0:
                    paid_dict['unpaid_days'] = -prepay_days if prepay_days > 0 else 0
                elif penalty > 0:
                    paid_dict['unpaid_days'] = late_days
                else:
                    paid_dict['unpaid_days'] = 0

            paid_dict['penalty'] = penalty
            paid_dict['discount'] = discount
            paid_dict['unpaid_result'] = penalty - discount
            paid_dict['note'] = ''
            paid_amt_list.append(paid_dict)

        return paid_amt_list

    @staticmethod
    def calculate_late_fees_standardized(
        contract,
        payment_orders,
        now_due_order,
        pub_date,
        *,
        prefetched_payments=None,
    ):
        """표준화된 연체료 및 할인 계산 (waterfall 기반)"""
        return aggregate_installment_adjustments(
            contract,
            payment_orders,
            now_due_order,
            pub_date,
            prefetched_payments=prefetched_payments,
        )

    @staticmethod
    def get_blank_line(unpaid_count, pm, total_orders_count):
        """공백 라인 개수 구하기"""
        num = unpaid_count + 1 if pm else unpaid_count
        blank_line = max(0, 14 - (num + total_orders_count))
        return '.' * blank_line

    @staticmethod
    def get_remain_orders(
        contract,
        orders_info,
        payment_orders,
        now_due_order,
        *,
        due_date_by_order_id=None,
    ):
        """■ 납부약정 및 납입내역 - 미 도래 잔여회차"""
        remain_amt_list = []
        due_date_map = due_date_by_order_id or {}
        orders_info_map = {o['order'].pk: o for o in orders_info}
        remain_orders = [o for o in payment_orders if o.pay_code > now_due_order]

        for order in remain_orders:
            ord_info = orders_info_map[order.pk]
            due_date = (
                due_date_map[order.pk]
                if order.pk in due_date_map
                else get_due_date_per_order(contract, order, payment_orders)
            )
            remain_amt_list.append({
                'order': order.pay_name,
                'due_date': due_date,
                'amount': ord_info['pay_amount'],
                'paid_date': '',
                'paid_amt': 0,
                'penalty_days': 0,
                'penalty_amt': 0,
            })

        return remain_amt_list
