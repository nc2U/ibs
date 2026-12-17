from datetime import timedelta
from decimal import Decimal
from itertools import accumulate

from django.db.models import F, Q, Sum
from django.db.utils import DataError
from django.utils import timezone

from contract.models import Contract
from payment.models import OverDueRule, SpecialOverDueRule
from _utils.contract_price import get_due_date_per_order

_MAX_BIGINT = 9_223_372_036_854_775_807


def get_today():
    """동적으로 현재 날짜 반환 (프로세스 캐싱 방지)"""
    return timezone.localdate()


class _TodayProxy:
    """하위 호환성을 위한 동적 오늘 날짜 프록시"""

    @property
    def _current(self):
        return timezone.localdate()

    def __getattr__(self, item):
        return getattr(self._current, item)

    def __str__(self):
        return str(self._current)

    def __repr__(self):
        return repr(self._current)

    def __eq__(self, other):
        return self._current == other

    def __lt__(self, other):
        return self._current < other

    def __le__(self, other):
        return self._current <= other

    def __gt__(self, other):
        return self._current > other

    def __ge__(self, other):
        return self._current >= other

    def __sub__(self, other):
        return self._current - other

    def __rsub__(self, other):
        return other - self._current

    def __add__(self, other):
        return self._current + other

    def __radd__(self, other):
        return other + self._current

    def __hash__(self):
        return hash(self._current)


# 하위 호환성을 위해 TODAY 심볼 유지 (동적 프록시 적용)
TODAY = _TodayProxy()


def get_contract(cont_id):
    """ ■ 계약 가져오기
    :param cont_id: 계약자 아이디
    :return object(contract: 계약 건):
    """
    if cont_id is None or isinstance(cont_id, bool):
        raise Contract.DoesNotExist("Invalid contract id.")
    try:
        cont_pk = int(cont_id)
    except (ValueError, TypeError):
        raise Contract.DoesNotExist("Invalid contract id.")
    if not (1 <= cont_pk <= _MAX_BIGINT):
        raise Contract.DoesNotExist("Contract id out of range.")
    try:
        return Contract.objects.select_related(
            'project__issue_project',
            'order_group',
            'unit_type',
            'key_unit__houseunit__floor_type',
            'contractor',
            'contractprice',
        ).get(pk=cont_pk)
    except (ValueError, TypeError, DataError, OverflowError):
        raise Contract.DoesNotExist("Invalid contract id.")


def get_simple_orders(payment_orders, contract, amount, is_past=False):
    """
    :: 약식 납부회차 구하기
    :param payment_orders:
    :param contract:
    :param amount:
    :param is_past: 종전 선납/연체 계산 여부
    :return: dict 형식 납부회차 리스트
    """
    orders_list = list(payment_orders or [])
    simple_orders = []

    amount_total = 0
    first_calc_order = next(
        (o for o in orders_list if o.is_prep_discount or o.is_late_penalty),
        None,
    )
    calc_start = first_calc_order.pay_code if first_calc_order else 2
    for order in orders_list:
        if is_past:
            amt = amount.get('1', 0) if order.pay_code < 5 else amount.get('2', 0)
        else:
            amt = amount.get(order.pay_sort, 0)
        amount_total += amt
        ord_info = {
            'name': order.alias_name if order.alias_name else order.pay_name,
            'pay_code': order.pay_code,
            'calc_start': calc_start,
            'due_date': get_due_date_per_order(contract, order, orders_list),
            'amount': amt,
            'amount_total': amount_total,
        }
        simple_orders.append(ord_info)

    return simple_orders


def get_due_amount(payment_orders, contract, amount):
    """
    :: 약정금 누계 계산 함수
    :param payment_orders: 전체 납부회차 쿼리셋
    :param contract: contract 객체
    :param amount: {'1': down, '2': middle, '3': remain}
    :return: int 현재 회차까지 납부 약정액 합계
    """
    total_amounts = 0
    # 약정회차 리스트
    due_orders = get_due_orders(contract, payment_orders)
    for order in due_orders:
        total_amounts += amount.get(order.pay_sort, 0)
    return total_amounts


def is_due(due_date, reference_date=None):
    """
    :: 주어진 날짜가 기도래 납부기한에 해당하는지 여부
    :param due_date: 납부기한
    :param reference_date: 기준일자 (기본값: 오늘 날짜)
    :return: bool -> 기도래 기한 여부
    """
    ref_date = reference_date or timezone.localdate()
    return bool(due_date and due_date <= ref_date)


def get_due_orders(contract, payment_orders, reference_date=None):
    """
    :: 기준일자(기본값: 오늘) 기준 기도래 납부 회차 객체 리스트 구하기
    :param contract:
    :param payment_orders:
    :param reference_date:
    :return: list -> 납부회차 객체
    """
    return [o for o in payment_orders if is_due(get_due_date_per_order(contract, o, payment_orders), reference_date)]


def get_late_fee(project, late_amt, days, is_past=False, rules=None):
    """
    :: 회차별 선납할인/연체가산금 계산 함수 (PostgreSQL NULLS LAST 무관, Decimal 정밀도 적용)
    """
    if not project or not late_amt or days == 0:
        return 0

    if rules is None:
        rule_model = SpecialOverDueRule if is_past else OverDueRule
        rules = list(
            rule_model.objects.filter(project=project).order_by(
                F('term_start').asc(nulls_first=True), 'term_end'
            )
        )

    amt_dec = Decimal(str(late_amt))

    # 1. 선납 구간 (days < 0)
    if days < 0:
        for rule in rules:
            start, end = rule.term_start, rule.term_end
            is_neg_rule = (start is None and (end is None or end <= 0)) or (start is not None and start < 0)
            if is_neg_rule and (start is None or days >= start) and (end is None or days <= end):
                rate = Decimal(str(rule.rate_year)) / Decimal('100')
                return int(amt_dec * Decimal(str(days)) * rate / Decimal('365'))
        return 0

    # 2. 연체 구간 (days > 0)
    for rule in rules:
        if rule.term_start is None and rule.term_end is None:
            rate = Decimal(str(rule.rate_year)) / Decimal('100')
            return int(amt_dec * Decimal(str(days)) * rate / Decimal('365'))

    positive_rules = sorted(
        [r for r in rules if r.term_start is not None and r.term_start >= 1],
        key=lambda r: (r.term_start, r.term_end if r.term_end is not None else float('inf')),
    )
    calc_fee = Decimal('0')
    calc_days = 0
    for rule in positive_rules:
        start, end = rule.term_start, rule.term_end
        if days < start:
            return int(calc_fee)
        if start > 1 and calc_days == 0:
            calc_days = start - 1
        rate = Decimal(str(rule.rate_year)) / Decimal('100')
        if end is None or days <= end:
            calc_fee += amt_dec * Decimal(str(days - calc_days)) * rate / Decimal('365')
            return int(calc_fee)
        calc_fee += amt_dec * Decimal(str(end - calc_days)) * rate / Decimal('365')
        calc_days = end

    return int(calc_fee)


def get_paid(contract: Contract, simple_orders, pub_date, **kwargs):
    """
    :: ■ 기 납부금액 구하기
    :param contract: 계약정보
    :param simple_orders: 회차정보
    :param pub_date: 발행일자
    :param kwargs: is_calc => True - 일반용 / False - 확인용 / is_past => 변경 약정에 의한 가산금 산출 여부
    :return list(paid_list: { 납부 건 딕셔너리 }), int(paid_sum_total: 납부 총액):
    """
    calc_start_pay_code = simple_orders[0].get('calc_start') if simple_orders else 2
    paid_list = list(
        contract.payments.valid_payments()
        .annotate(income=F('accounting_entry__amount'))
        .filter(deal_date__lte=pub_date)
        .order_by('deal_date', 'created_at')
    )

    is_past = bool(kwargs.get('is_past'))
    rule_model = SpecialOverDueRule if is_past else OverDueRule
    preloaded_rules = list(
        rule_model.objects.filter(project=contract.project).order_by(
            F('term_start').asc(nulls_first=True), 'term_end'
        )
    )

    pay_list = [p.income for p in paid_list]
    paid_sum_list = list(accumulate(pay_list))
    zip_pay_list = list(zip(paid_list, paid_sum_list))

    def get_date(item):
        d = item[0].deal_date if isinstance(item, tuple) else item.get('due_date')
        return d or pub_date

    calc_orders = [
        item for item in simple_orders
        if item.get('pay_code', 0) >= calc_start_pay_code
        and is_due(item.get('due_date'), pub_date)
    ]
    calc_orders = calc_orders if kwargs.get('is_calc', None) else []

    sorted_combined = sorted(zip_pay_list + calc_orders, key=get_date)

    ord_list = []
    ord_i_list = []
    paid_dict_list = []
    first_date = None

    curr_paid_total = 0
    curr_pay_code = 0
    is_first_pre = True
    curr_amt_total = 0
    penalty_sum = 0
    discount_sum = 0

    for i, paid in enumerate(sorted_combined):
        if i == 0:
            try:
                first_date = paid[0].deal_date
            except (KeyError, TypeError):
                first_date = None

        if i > 0:
            prev_item = sorted_combined[i - 1]
            pre_date = prev_item[0].deal_date if isinstance(prev_item, tuple) else prev_item.get('due_date', None)
        else:
            pre_date = first_date

        if i + 1 < len(sorted_combined):
            next_item = sorted_combined[i + 1]
            next_date = next_item[0].deal_date if isinstance(next_item, tuple) else next_item.get('due_date', None)
        else:
            next_date = pub_date

        if is_past and contract.sup_cont_date and next_date:
            next_date = min(next_date, contract.sup_cont_date)

        if isinstance(paid, tuple):
            curr_paid_total = paid[1]
            paid_ords = [
                o for o in simple_orders
                if o['amount_total'] > 0 and o['amount_total'] <= curr_paid_total
            ]

            paid_pay_code = paid_ords[-1]['pay_code'] if paid_ords else 0
            paid_ord_name = paid_ords[-1]['name'] if paid_ords else None
            paid_ord_name = paid_ord_name if paid_ord_name not in ord_list else None
            ord_list.append(paid_ord_name)

            if curr_amt_total == 0 and paid_pay_code >= calc_start_pay_code:
                curr_amt_total = paid_ords[-1]['amount_total'] if paid_ords else 0

            if curr_paid_total > (curr_amt_total or 0):
                if is_first_pre:
                    diff = curr_amt_total - curr_paid_total if paid_pay_code and paid_pay_code >= calc_start_pay_code else 0
                    contractor_date = getattr(getattr(contract, 'contractor', None), 'contract_date', None)
                    diff = diff if (contractor_date and paid[0].deal_date > contractor_date) else 0
                    if paid_pay_code >= calc_start_pay_code:
                        is_first_pre = False
                else:
                    diff = -paid[0].income

                if curr_pay_code == 0:
                    matched_next = [o for o in simple_orders if o.get('pay_code', 0) >= calc_start_pay_code]
                else:
                    matched_next = [o for o in simple_orders if o.get('pay_code', 0) > curr_pay_code]
                next_due_date = matched_next[0]['due_date'] if matched_next else (
                    simple_orders[-1]['due_date'] if simple_orders else None
                )

                prepay_days = (paid[0].deal_date - next_due_date).days if next_due_date else 0
                diff = diff if prepay_days < -30 else 0

                delay_days = (paid[0].deal_date - pre_date).days if (ord_i_list and ord_i_list[0] < i and pre_date) else 0
            else:
                diff = curr_amt_total - curr_paid_total
                if paid_pay_code >= calc_start_pay_code:
                    is_first_pre = True
                prepay_days = (pre_date - paid[0].deal_date).days if (ord_i_list and ord_i_list[0] < i and diff and pre_date) else 0
                delay_days = (next_date - paid[0].deal_date).days if (ord_i_list and ord_i_list[0] < i and diff and next_date) else 0

            days = prepay_days if diff < 0 else delay_days
            days = days if diff else 0

            calc = get_late_fee(contract.project, diff, days, is_past, rules=preloaded_rules)

            penalty = (calc or 0) if diff > 0 else 0
            discount = (calc or 0) if diff < 0 else 0

            penalty_sum += penalty
            discount_sum += discount
            paid_dict_list.append({
                'paid': paid[0],
                'sum': curr_paid_total,
                'order': paid_ord_name,
                'diff': diff,
                'delay_days': days,
                'penalty': penalty,
                'discount': discount,
            })
        else:
            ord_i_list.append(i)
            curr_pay_code = paid['pay_code'] if paid else 0
            curr_amt_total = paid['amount_total']

            diff = curr_amt_total - curr_paid_total if is_first_pre else 0
            is_first_pre = True

            if diff > 0 and next_date and paid.get('due_date'):
                days = max(0, (next_date - paid['due_date']).days)
            elif diff < 0 and next_date and paid.get('due_date'):
                days = min(0, (paid['due_date'] - next_date).days)
            else:
                days = 0

            calc = get_late_fee(contract.project, diff, days, is_past, rules=preloaded_rules)

            penalty = (calc or 0) if diff > 0 else 0
            discount = (calc or 0) if diff < 0 else 0

            penalty_sum += penalty
            discount_sum += discount
            paid_dict_list.append({
                'paid': paid,
                'sum': 0,
                'order': paid['name'],
                'diff': diff,
                'delay_days': days,
                'penalty': penalty,
                'discount': discount,
            })

    paid_sum_total = paid_sum_list[-1] if paid_sum_list else 0
    calc_sums = (penalty_sum, discount_sum, ord_i_list)
    return paid_dict_list, paid_sum_total, calc_sums
