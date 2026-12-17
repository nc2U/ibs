import logging
from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Sum

from payment.models import SalesPriceByGT, DownPayment, InstallmentPaymentOrder, PaymentPerInstallment
from project.models import ProjectIncBudget

logger = logging.getLogger(__name__)


def get_payment_summary_cache_version(project_id: int) -> int:
    if not project_id:
        return 1
    key = f'payment_summary_ver_{project_id}'
    try:
        if cache.add(key, 1, timeout=None):
            return 1
        ver = cache.get(key)
        return int(ver) if ver is not None else 1
    except Exception:
        logger.warning('결제 요약 캐시 버전 조회 실패 (project_pk=%s)', project_id, exc_info=True)
        return 1


def bump_payment_summary_cache_version(project_id: int | None) -> None:
    if not project_id:
        return
    key = f'payment_summary_ver_{project_id}'
    try:
        cache.incr(key)
    except ValueError:
        try:
            cache.set(key, 2, timeout=None)
        except Exception:
            logger.warning('결제 요약 캐시 버전 초기화 실패 (project_pk=%s)', project_id, exc_info=True)
    except Exception:
        logger.warning('결제 요약 캐시 버전 증가 실패 (project_pk=%s)', project_id, exc_info=True)


def get_due_date_per_order(contract, order, payment_orders=None):
    """
    :: 회차 별 납부 일자 구하기 (계약일 기준 조정 로직 적용)
    """
    # 1. 기초 데이터 설정
    if not contract:
        return None
    cont_date = None
    if hasattr(contract, 'contractor') and contract.contractor and contract.contractor.contract_date:
        cont_date = contract.contractor.contract_date
    sup_date = getattr(contract, 'sup_cont_date', None)
    if sup_date and cont_date:
        cont_date = max(sup_date, cont_date)
    elif sup_date:
        cont_date = sup_date

    if not cont_date or not getattr(contract, 'unit_type', None):
        return None

    # 2. 미래 기준점(ff_date) 찾기
    ff_date = getattr(contract, '_first_future_date', None)
    ctx = getattr(contract, '_project_pricing_ctx', None)

    if ff_date is None and not getattr(contract, '_ff_date_resolved', False):
        if ctx is not None:
            type_insts = ctx['insts_by_type'].get(contract.unit_type.sort, [])
            future_middles = [
                i.pay_due_date for i in type_insts
                if i.pay_sort == '2' and i.pay_due_date and i.pay_due_date >= cont_date
            ]
            if future_middles:
                ff_date = min(future_middles)
            else:
                future_remains = [
                    i.pay_due_date for i in type_insts
                    if i.pay_sort == '3' and i.pay_due_date and i.pay_due_date >= cont_date
                ]
                ff_date = min(future_remains) if future_remains else None
        else:
            # [수정] ff_date 탐색 시에는 '제외 차수' 여부와 상관없이 프로젝트 전체 일정을 참조해야 함
            future_middle = InstallmentPaymentOrder.objects.filter(
                project=contract.project,
                type_sort=contract.unit_type.sort,  # 계약 타입 일치
                pay_sort='2',  # 중도금
                pay_due_date__gte=cont_date  # 계약일 이후
            ).order_by('pay_due_date').first()

            if future_middle:
                ff_date = future_middle.pay_due_date
            else:
                # 중도금이 없으면 잔금(3)에서 동일 로직 적용
                future_remain = InstallmentPaymentOrder.objects.filter(
                    project=contract.project,
                    type_sort=contract.unit_type.sort,
                    pay_sort='3',
                    pay_due_date__gte=cont_date
                ).order_by('pay_due_date').first()
                ff_date = future_remain.pay_due_date if future_remain else None

        contract._first_future_date = ff_date
        contract._ff_date_resolved = True

    # 3. 현재 회차 정보 파악
    is_dict = isinstance(order, dict)
    pay_code = order.get('pay_code') if is_dict else order.pay_code
    pay_sort = order.get('pay_sort') if is_dict else order.pay_sort

    # 4. 현재 회차의 '원래(Natural)' 기한 계산
    due_date = None
    if is_dict and order.get('due_date'):
        due_date = order.get('due_date')
    else:
        if pay_sort == '1':
            due_date = cont_date
        else:
            # DB 데이터로부터 날짜 도출
            si_date = order.get('days_since_prev') if is_dict else getattr(order, 'days_since_prev', None)
            pd_date = order.get('pay_due_date') if is_dict else getattr(order, 'pay_due_date', None)
            ed_date = order.get('extra_due_date') if is_dict else getattr(order, 'extra_due_date', None)

            if si_date:
                # 상대 날짜 계산 시에도 전체 일정을 참조해야 정확한 누적 합산 가능
                def _sum_pre_days(items):
                    by_code = {}
                    for inst in items:
                        c = inst.pay_code or 0
                        if c < (pay_code or 0):
                            by_code[c] = max(by_code.get(c, 0), inst.days_since_prev or 0)
                    return sum(by_code.values())

                if ctx is not None:
                    type_insts = ctx['insts_by_type'].get(contract.unit_type.sort, [])
                    pre_si = _sum_pre_days(type_insts)
                elif isinstance(payment_orders, list):
                    pre_si = _sum_pre_days(payment_orders)
                else:
                    if payment_orders is None:
                        payment_orders = InstallmentPaymentOrder.objects.filter(
                            project=contract.project, type_sort=contract.unit_type.sort)
                    pre_si = _sum_pre_days(list(payment_orders.filter(pay_code__lt=pay_code)))
                due_date = cont_date + timedelta(days=pre_si + (si_date or 0))

            fixed_date = ed_date or pd_date
            if fixed_date:
                due_date = max(due_date, fixed_date) if due_date else fixed_date

    # 5. 비즈니스 규칙 적용 (최종 조정)
    if pay_sort == '1':
        # 계약금 Ceiling
        if ff_date and due_date and due_date > ff_date:
            due_date = ff_date
    elif pay_sort == '2':
        # 중도금 Catch-up: 원래 기한이 계약일 이전이면 ff_date로 유예.
        if not due_date or due_date <= cont_date:
            due_date = ff_date
    elif pay_sort == '3':
        # 잔금 유예
        if ff_date and due_date and due_date <= cont_date:
            due_date = ff_date

    return due_date


def get_floor_type(contract):
    if not contract or not contract.key_unit: return None
    try:
        return contract.key_unit.houseunit.floor_type
    except AttributeError:
        return None


def get_sales_price_by_gt(contract, houseunit=None):
    if not contract: return None
    if houseunit is None:
        houseunit = getattr(contract, '_temp_houseunit', None)
    if houseunit is None:
        if not getattr(contract, 'key_unit', None): return None
        try:
            houseunit = contract.key_unit.houseunit
        except AttributeError:
            return None
    if not houseunit or not hasattr(houseunit, 'floor_type'): return None
    ctx = getattr(contract, '_project_pricing_ctx', None)
    if ctx is not None:
        return ctx['sp_map'].get((
            getattr(contract, 'order_group_id', None) or getattr(contract.order_group, 'pk', None),
            getattr(contract, 'unit_type_id', None) or getattr(contract.unit_type, 'pk', None),
            getattr(houseunit, 'floor_type_id', None) or getattr(houseunit.floor_type, 'pk', None),
        ))
    try:
        return SalesPriceByGT.objects.get(project=contract.project, order_group=contract.order_group,
                                          unit_type=contract.unit_type, unit_floor_type=houseunit.floor_type)
    except (SalesPriceByGT.DoesNotExist, AttributeError):
        return None


def get_contract_price(contract, houseunit=None, is_set=False):
    if not contract:
        return 0, 0, 0, 0
    if not is_set:
        try:
            cp = contract.contractprice
            if cp and cp.price is not None:
                return (cp.price or 0, cp.price_build or 0, cp.price_land or 0, cp.price_tax or 0)
        except (ObjectDoesNotExist, AttributeError):
            pass
    try:
        sales_price = get_sales_price_by_gt(contract, houseunit)
        if sales_price:
            return (
                sales_price.price or 0,
                sales_price.price_build or 0,
                sales_price.price_land or 0,
                sales_price.price_tax or 0,
            )
    except (ObjectDoesNotExist, AttributeError) as e:
        logger.debug("get_sales_price_by_gt 실패 폴백: %s", e)
    ctx = getattr(contract, '_project_pricing_ctx', None)
    if ctx is not None:
        og_id = getattr(contract, 'order_group_id', None) or getattr(contract.order_group, 'pk', None)
        ut_id = getattr(contract, 'unit_type_id', None) or getattr(contract.unit_type, 'pk', None)
        budget = ctx['budget_map'].get((og_id, ut_id))
        if budget and budget.average_price:
            return budget.average_price, 0, 0, 0
    else:
        try:
            budget = ProjectIncBudget.objects.get(project=contract.project, order_group=contract.order_group,
                                                  unit_type=contract.unit_type)
            if budget and budget.average_price:
                return budget.average_price, 0, 0, 0
        except (ProjectIncBudget.DoesNotExist, AttributeError) as e:
            logger.debug("ProjectIncBudget 조회 실패 폴백: %s", e)
    try:
        if contract.unit_type and contract.unit_type.average_price:
            return contract.unit_type.average_price, 0, 0, 0
    except AttributeError:
        pass
    fallback_price = getattr(contract, '_fallback_price', 0) or 0
    if fallback_price:
        return fallback_price, 0, 0, 0
    return 0, 0, 0, 0


def get_fixed_payment_amount(installment_order):
    if installment_order and installment_order.pay_amt is not None:
        return installment_order.pay_amt
    return None


def _get_manual_installment_amount(contract, installment_order):
    """계약의 기준 공급가격(SalesPriceByGT)에 등록된 특별 약정금액(PaymentPerInstallment)을 반환합니다."""
    sales_price = get_sales_price_by_gt(contract)
    if not sales_price:
        return None
    ctx = getattr(contract, '_project_pricing_ctx', None)
    if ctx is not None:
        return ctx['ppi_map'].get(sales_price.pk, {}).get(installment_order.pk)
    try:
        return PaymentPerInstallment.objects.get(
            sales_price=sales_price,
            pay_order=installment_order,
        ).amount
    except PaymentPerInstallment.DoesNotExist:
        return None


def get_down_payment(contract, installment_order):
    if not contract or not installment_order or installment_order.pay_sort != '1':
        return None
    calc_method = getattr(installment_order, 'calculation_method', 'auto') or 'auto'
    ctx = getattr(contract, '_project_pricing_ctx', None)

    if calc_method == 'auto':
        fixed = get_fixed_payment_amount(installment_order)
        if fixed is not None:
            return fixed
        manual_amt = _get_manual_installment_amount(contract, installment_order)
        if manual_amt is not None:
            return manual_amt

    if calc_method in ('auto', 'downpayment'):
        if ctx is not None:
            og_id = getattr(contract, 'order_group_id', None) or getattr(contract.order_group, 'pk', None)
            ut_id = getattr(contract, 'unit_type_id', None) or getattr(contract.unit_type, 'pk', None)
            down = ctx['dp_map'].get((og_id, ut_id))
            if down and down.payment_amount is not None:
                return down.payment_amount
        else:
            try:
                down = DownPayment.objects.get(project=contract.project, order_group=contract.order_group,
                                               unit_type=contract.unit_type)
                if down.payment_amount is not None:
                    return down.payment_amount
            except (DownPayment.DoesNotExist, AttributeError):
                pass

    price = get_contract_price(contract)[0]
    if not price:
        return None
    ratio = installment_order.pay_ratio if installment_order.pay_ratio is not None else Decimal('10.0')
    return int(price * (ratio / 100))


def _filter_active_installments_for_contract(contract, ctx):
    ut_sort = getattr(getattr(contract, 'unit_type', None), 'sort', None)
    og_id = getattr(contract, 'order_group_id', None) or getattr(getattr(contract, 'order_group', None), 'pk', None)
    return [
        inst for inst in ctx['insts_by_type'].get(ut_sort, [])
        if og_id not in ctx['excluded_og_ids_by_inst'].get(inst.pk, set())
    ]


def get_total_paid_down_payments(contract):
    if not contract or not getattr(contract, 'unit_type', None):
        return 0
    ctx = getattr(contract, '_project_pricing_ctx', None)
    if ctx is not None:
        orders = [o for o in _filter_active_installments_for_contract(contract, ctx) if o.pay_sort == '1']
    else:
        orders = InstallmentPaymentOrder.objects.filter(
            project=contract.project,
            type_sort=contract.unit_type.sort,
            pay_sort='1',
        ).exclude(excluded_order_groups=contract.order_group)
    amounts = [get_down_payment(contract, o) for o in orders]
    return sum(a for a in amounts if a is not None)


def get_down_payment_settlement(contract, installment_order):
    if not contract or not installment_order or installment_order.pay_ratio is None:
        return 0
    price = get_contract_price(contract)[0]
    if not price:
        return 0
    calculated = int(price * (installment_order.pay_ratio / 100)) - get_total_paid_down_payments(contract)
    return max(0, calculated)


def calculate_remain_payment(contract, remain_installment_order):
    if not contract or not remain_installment_order or not getattr(contract, 'unit_type', None):
        return 0
    price = get_contract_price(contract)[0]
    if not price:
        return 0
    ctx = getattr(contract, '_project_pricing_ctx', None)
    if ctx is not None:
        others = [
            o for o in _filter_active_installments_for_contract(contract, ctx)
            if o.pay_sort != '3' and not o.is_except_price and o.id != remain_installment_order.id
        ]
    else:
        others = InstallmentPaymentOrder.objects.filter(
            project=contract.project,
            type_sort=contract.unit_type.sort,
        ).exclude(pay_sort='3').exclude(is_except_price=True).exclude(
            id=remain_installment_order.id
        ).exclude(excluded_order_groups=contract.order_group)
    total_other_payments = 0
    for installment in others:
        total_other_payments += get_payment_amount(contract, installment)
    return max(0, price - total_other_payments)


def get_payment_amount(contract, installment_order):
    if not contract or not installment_order:
        return 0
    sort = installment_order.pay_sort
    if sort == '1':
        amt = get_down_payment(contract, installment_order)
        return amt if amt is not None else 0
    if sort == '4':
        manual_amt = _get_manual_installment_amount(contract, installment_order)
        if manual_amt is not None:
            return manual_amt
        return get_down_payment_settlement(contract, installment_order)
    fixed = get_fixed_payment_amount(installment_order)
    if fixed is not None:
        return fixed
    manual_amt = _get_manual_installment_amount(contract, installment_order)
    if manual_amt is not None:
        return manual_amt
    price = get_contract_price(contract)[0]
    if not price:
        return 0
    if sort == '2':
        ratio = installment_order.pay_ratio if installment_order.pay_ratio is not None else Decimal('10.0')
        return int(price * (ratio / 100))
    if sort == '3':
        return calculate_remain_payment(contract, installment_order)
    if installment_order.pay_ratio is not None:
        return int(price * (installment_order.pay_ratio / 100))
    return 0


def build_project_pricing_context(project):
    """프로젝트 단위의 납부 계획/가격 계산용 룩업 컨텍스트를 일괄 로드합니다."""
    all_project_insts = list(
        InstallmentPaymentOrder.objects.filter(project=project)
        .prefetch_related('excluded_order_groups')
        .order_by('pay_code', 'pay_time')
    )
    insts_by_type = {}
    excluded_og_ids_by_inst = {}
    for inst in all_project_insts:
        insts_by_type.setdefault(inst.type_sort, []).append(inst)
        excluded_og_ids_by_inst[inst.pk] = {og.pk for og in inst.excluded_order_groups.all()}

    sp_map = {
        (sp.order_group_id, sp.unit_type_id, sp.unit_floor_type_id): sp
        for sp in SalesPriceByGT.objects.filter(project=project)
    }
    ppi_map = {}
    for ppi in PaymentPerInstallment.objects.filter(sales_price__project=project):
        ppi_map.setdefault(ppi.sales_price_id, {})[ppi.pay_order_id] = ppi.amount
    dp_map = {
        (dp.order_group_id, dp.unit_type_id): dp
        for dp in DownPayment.objects.filter(project=project)
    }
    budget_map = {
        (b.order_group_id, b.unit_type_id): b
        for b in ProjectIncBudget.objects.filter(project=project)
    }
    return {
        'all_project_insts': all_project_insts,
        'insts_by_type': insts_by_type,
        'excluded_og_ids_by_inst': excluded_og_ids_by_inst,
        'sp_map': sp_map,
        'ppi_map': ppi_map,
        'dp_map': dp_map,
        'budget_map': budget_map,
    }


def get_contract_payment_plan(contract, raise_on_error: bool = False):
    if not contract: return []
    cached = contract.get_cached_payment_plan()
    if cached is not None: return cached
    ctx = getattr(contract, '_project_pricing_ctx', None)
    try:
        if not getattr(contract, 'unit_type', None):
            raise ValueError('유닛 타입이 지정되지 않았습니다.')
        sp = get_sales_price_by_gt(contract)
        if ctx is not None:
            manuals = ctx['ppi_map'].get(sp.pk, {}) if sp else {}
            all_type_insts = ctx['insts_by_type'].get(contract.unit_type.sort, [])
            installments = _filter_active_installments_for_contract(contract, ctx)
        else:
            manuals = {p.pay_order_id: p.amount for p in
                       PaymentPerInstallment.objects.filter(sales_price=sp).select_related('pay_order')} if sp else {}
            all_type_insts = list(
                InstallmentPaymentOrder.objects.filter(
                    project=contract.project,
                    type_sort=contract.unit_type.sort,
                ).prefetch_related('excluded_order_groups').order_by('pay_code', 'pay_time')
            )
            og_id = getattr(contract, 'order_group_id', None) or getattr(getattr(contract, 'order_group', None), 'pk', None)
            installments = [
                inst for inst in all_type_insts
                if og_id not in {og.pk for og in inst.excluded_order_groups.all()}
            ]
        plan = []
        for inst in installments:
            due = get_due_date_per_order(contract, inst, all_type_insts)
            calc_method = getattr(inst, 'calculation_method', 'auto') or 'auto'
            if inst.pay_sort == '1' and calc_method != 'auto':
                amt = get_payment_amount(contract, inst)
                src = 'calculated'
            else:
                manual_amt = manuals.get(inst.id)
                if manual_amt is not None:
                    amt = manual_amt
                    src = 'payment_per_installment'
                else:
                    amt = get_payment_amount(contract, inst)
                    src = 'calculated'
            plan.append({'installment_order': inst, 'amount': amt, 'due_date': due, 'source': src})
        contract.set_cached_payment_plan(plan)
        return plan
    except Exception:
        if raise_on_error:
            raise
        logger.exception('get_contract_payment_plan 계산 실패 (contract_pk=%s)', getattr(contract, 'pk', None))
        return []


def get_project_payment_summary(project, order_group=None, unit_type=None):
    if not project: return {'installment_summaries': [], 'grand_total': 0, 'total_contracts': 0}
    try:
        contracts_q = project.contract_set.filter(is_active=True).select_related(
            'contractor',
            'contractprice',
            'order_group',
            'unit_type',
            'key_unit__houseunit__floor_type',
        )
        if order_group: contracts_q = contracts_q.filter(order_group=order_group)
        if unit_type: contracts_q = contracts_q.filter(unit_type=unit_type)
        contracts = list(contracts_q)
        if not contracts: return {'installment_summaries': [], 'grand_total': 0, 'total_contracts': 0}

        pricing_ctx = build_project_pricing_context(project)
        all_project_insts = pricing_ctx['all_project_insts']
        excluded_og_ids_by_inst = pricing_ctx['excluded_og_ids_by_inst']

        og_pk = getattr(order_group, 'pk', order_group) if order_group else None
        ut_sort = getattr(unit_type, 'sort', None) if unit_type else None
        insts = [
            inst for inst in all_project_insts
            if (not og_pk or og_pk not in excluded_og_ids_by_inst.get(inst.pk, set()))
            and (not ut_sort or inst.type_sort == ut_sort)
        ]

        summaries = {i.id: {'installment_order': i, 'total_amount': 0, 'contract_count': 0,
                            'source_breakdown': {'calculated': 0, 'payment_per_installment': 0}} for i in insts}
        total, processed = 0, 0
        for c in contracts:
            c._project_pricing_ctx = pricing_ctx
            try:
                plan = get_contract_payment_plan(c)
                has_pay = False
                for p in plan:
                    iid, amt, src = p['installment_order'].id, p['amount'], p['source']
                    if iid in summaries:
                        summaries[iid]['total_amount'] += amt
                        summaries[iid]['source_breakdown'][src] += amt
                        total += amt
                        has_pay = True
                if has_pay:
                    processed += 1
                    for p in plan:
                        iid = p['installment_order'].id
                        if iid in summaries and p['amount'] > 0:
                            summaries[iid]['contract_count'] += 1
            except Exception:
                continue
        res = []
        for s in summaries.values():
            s['average_amount'] = s['total_amount'] // s['contract_count'] if s['contract_count'] > 0 else 0
            if s['total_amount'] > 0: res.append(s)
        res.sort(key=lambda x: (x['installment_order'].pay_code, x['installment_order'].pay_time))
        return {'installment_summaries': res, 'grand_total': total, 'total_contracts': processed}
    except Exception:
        logger.exception('get_project_payment_summary 계산 실패 (project_pk=%s)', getattr(project, 'pk', None))
        return {'installment_summaries': [], 'grand_total': 0, 'total_contracts': 0}


def get_multiple_projects_payment_summary(projects, order_group=None, unit_type=None):
    if not projects: return {'installment_summaries': [], 'grand_total': 0, 'total_contracts': 0}
    combined, total_g, total_c = {}, 0, 0
    for p in projects:
        try:
            s = get_project_payment_summary(p, order_group, unit_type)
            total_c += s['total_contracts'];
            total_g += s['grand_total']
            for item in s['installment_summaries']:
                iid = item['installment_order'].id
                if iid not in combined: combined[iid] = {'installment_order': item['installment_order'],
                                                         'total_amount': 0, 'contract_count': 0,
                                                         'source_breakdown': {'calculated': 0,
                                                                              'payment_per_installment': 0}}
                combined[iid]['total_amount'] += item['total_amount']
                combined[iid]['contract_count'] += item['contract_count']
                combined[iid]['source_breakdown']['calculated'] += item['source_breakdown']['calculated']
                combined[iid]['source_breakdown']['payment_per_installment'] += item['source_breakdown'][
                    'payment_per_installment']
        except Exception:
            continue
    res = []
    for s in combined.values():
        s['average_amount'] = s['total_amount'] // s['contract_count'] if s['contract_count'] > 0 else 0
        res.append(s)
    res.sort(key=lambda x: (x['installment_order'].pay_code, x['installment_order'].pay_time))
    return {'installment_summaries': res, 'grand_total': total_g, 'total_contracts': total_c}
