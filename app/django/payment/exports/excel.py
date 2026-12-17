"""
Payment Excel Export Views

납부 관련 Excel 내보내기 뷰들
"""
import datetime
from collections import defaultdict

from django.db.models import Max, Q, Sum
from django.http import HttpResponse
from django.utils import timezone

from _excel.mixins import AdvancedExcelMixin, ExcelExportMixin, ProjectFilterMixin
from _utils.contract_price import build_project_pricing_context, get_contract_payment_plan
from apiV1.permissions._utils import get_project_ids_with_permission, is_project_locked
from contract.models import Contract
from ledger.models import ProjectBankTransaction
from payment.models import ContractPayment, InstallmentPaymentOrder
from project.models import Project

_MAX_BIGINT = 9_223_372_036_854_775_807


def _parse_pos_int_param(raw_val):
    if raw_val is None or raw_val == '' or isinstance(raw_val, bool):
        return None
    try:
        parsed = int(raw_val)
    except (ValueError, TypeError):
        return None
    if not (1 <= parsed <= _MAX_BIGINT):
        return None
    return parsed


def _parse_date_param(raw_val, default=None):
    """날짜 쿼리 파라미터 엄격 파싱: (ISO 문자열, 유효 여부) 반환"""
    if raw_val is None:
        return default, True
    s = str(raw_val).strip()
    if not s or s.lower() in ('null', 'none', 'undefined'):
        return default, True
    try:
        datetime.date.fromisoformat(s)
        return s, True
    except ValueError:
        return None, False


def _authorize_payment_excel(request):
    """결제 Excel 내보내기 공통 프로젝트 검증, 잠금('9') 차단 및 RLS 검증"""
    raw_project = request.GET.get('project')
    if not raw_project:
        return None, HttpResponse(
            '프로젝트 파라미터가 필요합니다.',
            status=400,
            content_type='text/plain; charset=utf-8',
        )
    proj_pk = _parse_pos_int_param(raw_project)
    if proj_pk is None:
        return None, HttpResponse(
            '유효하지 않은 프로젝트 파라미터입니다.',
            status=400,
            content_type='text/plain; charset=utf-8',
        )

    user = request.user
    if not (user.is_superuser or getattr(user, 'work_manager', False)):
        if proj_pk not in get_project_ids_with_permission(user, 'payment.read'):
            return None, HttpResponse(
                '해당 프로젝트에 대한 열람 권한이 없습니다.',
                status=403,
                content_type='text/plain; charset=utf-8',
            )

    project = Project.objects.select_related('issue_project').filter(pk=proj_pk).first()
    if not project:
        return None, HttpResponse(
            '존재하지 않는 프로젝트입니다.',
            status=404,
            content_type='text/plain; charset=utf-8',
        )

    if is_project_locked(getattr(project, 'issue_project', None)):
        return None, HttpResponse(
            '잠금 보관된 프로젝트의 데이터는 내보낼 수 없습니다.',
            status=403,
            content_type='text/plain; charset=utf-8',
        )

    return project, None


def _compute_run_lengths(items, key_fn):
    """연속된 동일 키의 시작 인덱스 → 병합 행 수(count >= 1) 매핑 계산"""
    run_map = {}
    i = 0
    n = len(items)
    while i < n:
        key = key_fn(items[i])
        j = i + 1
        while j < n and key_fn(items[j]) == key:
            j += 1
        run_map[i] = j - i
        i = j
    return run_map


def _excel_col_letter(zero_idx: int) -> str:
    """0-based 열 인덱스를 Excel 열 문자(A..Z, AA..)로 변환"""
    result = []
    n = zero_idx
    while n >= 0:
        result.append(chr(ord('A') + (n % 26)))
        n = n // 26 - 1
    return ''.join(reversed(result))


class ExportLedgerPayments(ExcelExportMixin, ProjectFilterMixin, AdvancedExcelMixin):
    """수납건별 수납내역 리스트 (Ledger 기반 - Mixins 사용)"""

    def get(self, request):
        project, err_resp = _authorize_payment_excel(request)
        if err_resp is not None:
            return err_resp

        sd, sd_ok = _parse_date_param(request.GET.get('sd'), default=None)
        ed, ed_ok = _parse_date_param(request.GET.get('ed'), default=None)
        if not sd_ok or not ed_ok:
            return HttpResponse('유효하지 않은 날짜 형식입니다. (YYYY-MM-DD)', status=400, content_type='text/plain; charset=utf-8')

        filters = {}
        for param_name in ('og', 'ut', 'ipo', 'ba'):
            raw_val = request.GET.get(param_name)
            if raw_val not in (None, ''):
                parsed = _parse_pos_int_param(raw_val)
                if parsed is None:
                    return HttpResponse(
                        f'유효하지 않은 {param_name} 파라미터입니다.',
                        status=400,
                        content_type='text/plain; charset=utf-8',
                    )
                filters[param_name] = parsed
            else:
                filters[param_name] = None

        header_src = [
            ['거래일자', 'deal_date', 12],
            ['차수', 'contract__order_group__name', 12],
            ['타입', 'contract__unit_type__name', 10],
            ['일련번호', 'contract__serial_number', 12],
            ['계약자', 'contract__contractor__name', 11],
            ['입금 금액', 'accounting_entry__amount', 12],
            ['납입회차', 'installment_order__pay_name', 13],
            ['입금자', 'accounting_entry__trader', 20],
            ['공급계약체결일', 'contract__sup_cont_date', 15],
        ]

        if project.is_unit_set:
            header_src.insert(4, ['동', 'contract__key_unit__houseunit__building_unit__name', 7])
            header_src.insert(5, ['호수', 'contract__key_unit__houseunit__name', 7])

        display_date = ed or self.get_today_str()
        data = self._get_ledger_payment_data(request, project, sd, ed, filters, header_src)

        output, workbook, worksheet = self.create_workbook(
            '수납건별_납부내역', in_memory=False, constant_memory=True
        )
        formats = self.create_format_objects(workbook)
        widths = [h[2] for h in header_src]
        self.set_column_widths(worksheet, widths)

        row_num = 0
        col_count = len(header_src) - 1
        row_num = self.write_title(
            worksheet, workbook, row_num, col_count, f'{project} 계약자 대금 납부내역'
        )
        row_num = self.write_date_info(
            worksheet, workbook, row_num, col_count, display_date, formats['right_align']
        )
        row_num = self._write_payment_headers(
            worksheet, workbook, row_num, header_src, project.is_unit_set, formats
        )
        self._write_payment_data(worksheet, workbook, row_num, data, formats, header_src)

        base_name = (request.GET.get('filename') or 'payments')[:80]
        filename = f'{base_name}-{display_date}'
        return self.create_response(output, workbook, filename)

    @staticmethod
    def _write_payment_headers(worksheet, workbook, row_num, header_src, is_unit_set, formats):
        """납부 내역 전용 다단 헤더 작성"""
        titles = [h[0] for h in header_src]
        us_cnt = 2 if is_unit_set else 0

        worksheet.set_row(row_num, 20)
        for col_num, title in enumerate(titles):
            if col_num == 5 + us_cnt:
                worksheet.merge_range(
                    row_num, col_num, row_num, col_num + 2, '건별 수납 정보', formats['header']
                )
            elif col_num not in (6 + us_cnt, 7 + us_cnt):
                worksheet.write(row_num, col_num, title, formats['header'])

        row_num += 1
        for col_num, title in enumerate(titles):
            if col_num in (5 + us_cnt, 6 + us_cnt, 7 + us_cnt):
                worksheet.write(row_num, col_num, title, formats['header'])
            else:
                worksheet.merge_range(row_num - 1, col_num, row_num, col_num, title, formats['header'])

        return row_num + 1

    @staticmethod
    def _get_ledger_payment_data(request, project, sd, ed, filters, header_src):
        """Ledger 기반 납부 데이터 조회 (스트리밍 iterator 사용)"""
        params = [h[1] for h in header_src]
        nc = request.GET.get('nc')
        ni = request.GET.get('ni')
        q = request.GET.get('q')

        is_no_contract = str(nc).strip().lower() in ('true', '1', 'yes', 'y') if nc else False
        is_no_install = str(ni).strip().lower() in ('true', '1', 'yes', 'y') if ni else False

        obj_list = ContractPayment.objects.valid_payments().filter(project=project).order_by(
            'deal_date', 'created_at'
        )
        if sd:
            obj_list = obj_list.filter(deal_date__gte=sd)
        if ed:
            obj_list = obj_list.filter(deal_date__lte=ed)

        if is_no_contract:
            obj_list = obj_list.filter(contract__isnull=True)
        else:
            obj_list = obj_list.filter(contract__isnull=False, contract__is_active=True)

        if filters['og'] is not None:
            obj_list = obj_list.filter(contract__order_group_id=filters['og'])
        if filters['ut'] is not None:
            obj_list = obj_list.filter(contract__unit_type_id=filters['ut'])
        if filters['ipo'] is not None:
            obj_list = obj_list.filter(installment_order_id=filters['ipo'])
        if filters['ba'] is not None:
            tx_ids = ProjectBankTransaction.objects.filter(
                project=project, bank_account_id=filters['ba']
            ).values_list('transaction_id', flat=True)
            obj_list = obj_list.filter(accounting_entry__transaction_id__in=tx_ids)
        if is_no_install:
            obj_list = obj_list.filter(installment_order__isnull=True, contract__isnull=False)
        if q:
            for term in str(q).strip().split():
                q_tx_ids = ProjectBankTransaction.objects.filter(project=project).filter(
                    Q(content__icontains=term)
                    | Q(note__icontains=term)
                    | Q(bank_account__alias_name__icontains=term)
                ).values_list('transaction_id', flat=True)
                obj_list = obj_list.filter(
                    Q(contract__contractor__name__icontains=term)
                    | Q(contract__serial_number__icontains=term)
                    | Q(contract__key_unit__houseunit__name__icontains=term)
                    | Q(contract__key_unit__houseunit__building_unit__name__icontains=term)
                    | Q(accounting_entry__trader__icontains=term)
                    | Q(accounting_entry__transaction_id__in=q_tx_ids)
                )

        return obj_list.values_list(*params).iterator(chunk_size=2000)

    def _write_payment_data(self, worksheet, workbook, row_num, data, formats, header_src):
        """납부 데이터 작성 (수식 인젝션 새니타이징 포함)"""
        header_names = [h[0] for h in header_src]
        ignore_start = _excel_col_letter(2)
        ignore_end = _excel_col_letter(max(2, len(header_names) - 3))
        worksheet.ignore_errors({'number_stored_as_text': f'{ignore_start}:{ignore_end}'})

        date_columns = set()
        currency_columns = set()
        for i, header_name in enumerate(header_names):
            if '일자' in header_name or '날짜' in header_name or '체결일' in header_name:
                date_columns.add(i)
            elif '금액' in header_name:
                currency_columns.add(i)

        for row in data:
            for col_num, cell_data in enumerate(row):
                if col_num in date_columns:
                    cell_format = formats['date']
                elif col_num in currency_columns:
                    cell_format = formats['currency']
                else:
                    cell_format = formats['default']
                worksheet.write(row_num, col_num, self.sanitize_excel_cell(cell_data), cell_format)
            row_num += 1


class ExportLedgerPaymentsByCont(ExcelExportMixin, ProjectFilterMixin, AdvancedExcelMixin):
    """계약자별 수납내역 리스트 (Ledger 기반 - 표준 가격/계획/O(1) 집계 사용)"""

    def get(self, request):
        project, err_resp = _authorize_payment_excel(request)
        if err_resp is not None:
            return err_resp

        raw_date = request.GET.get('to_date') or request.GET.get('date')
        date_str, date_ok = _parse_date_param(raw_date, default=self.get_today_str())
        if not date_ok:
            return HttpResponse('유효하지 않은 날짜 형식입니다. (YYYY-MM-DD)', status=400, content_type='text/plain; charset=utf-8')
        cutoff_date = datetime.date.fromisoformat(date_str)

        pay_orders_qs = InstallmentPaymentOrder.objects.filter(project=project).prefetch_related(
            'excluded_order_groups'
        ).order_by('pay_code', 'pay_time')
        pay_orders = list(pay_orders_qs)
        now_order = pay_orders[0] if pay_orders else None
        for o in pay_orders:
            if o.pay_due_date is None or o.pay_due_date <= cutoff_date:
                now_order = o
            else:
                break

        max_payment = (
            ContractPayment.objects.valid_payments()
            .filter(
                project=project,
                installment_order__isnull=False,
                deal_date__lte=cutoff_date,
            )
            .select_related('installment_order')
            .order_by('-installment_order__pay_code')
            .first()
        )
        if max_payment and max_payment.installment_order:
            max_order = max_payment.installment_order
            calc_order = now_order if (now_order and now_order.pay_code >= max_order.pay_code) else max_order
        else:
            calc_order = now_order

        due_pay_orders = [o for o in pay_orders if calc_order and o.pay_code <= calc_order.pay_code]

        output, workbook, worksheet = self.create_workbook('계약자별_납부내역', in_memory=False)
        formats = self.create_format_objects(workbook)

        add_order_cols = len(due_pay_orders) * 2
        is_us_cn = 2 if project.is_unit_set else 0
        col_cnt = 7 + add_order_cols + is_us_cn

        row_num = 0
        row_num = self.write_title(
            worksheet, workbook, row_num, col_cnt, f'{project} 계약자별 납부내역'
        )
        row_num = self.write_date_info(
            worksheet, workbook, row_num, col_cnt, date_str, formats['right_align']
        )

        # Row 2: 최상위 그룹 헤더
        worksheet.set_row(row_num, 25)
        h_format = formats['header']
        for i in range(col_cnt):
            if i == 0:
                worksheet.merge_range(row_num, i, row_num, i + 2, '계약자 인적사항', h_format)
            elif i == 3:
                worksheet.merge_range(row_num, i, row_num, i + 2 + is_us_cn, '가입 세부사항', h_format)
            elif i == 6 + is_us_cn:
                worksheet.merge_range(row_num, i, row_num, i + 1 + add_order_cols, '분양대금 납부내역', h_format)

        header_src = [
            ['계약번호', 'serial_number', 10],
            ['성명', 'contractor__name', 10],
            ['차수', 'order_group__name', 10],
            ['타입', 'unit_type__name', 7],
            ['계약일', 'contractor__contract_date', 12],
            ['기납부 총액', '', 14],
            ['미납내역', '', 13],
        ]
        if project.is_unit_set:
            header_src.insert(4, ['동', 'key_unit__houseunit__building_unit__name', 7])
            header_src.insert(5, ['호수', 'key_unit__houseunit__name', 7])

        for i, po in enumerate(due_pay_orders):
            header_src.insert(6 + (i * 2) + is_us_cn, [po.pay_name, '', 12])
            header_src.insert(7 + (i * 2) + is_us_cn, ['', '', 13])

        titles = ['번호'] + [h[0] for h in header_src]
        widths = [7] + [h[2] for h in header_src]
        for i, cw in enumerate(widths):
            worksheet.set_column(i, i, cw)

        # Row 3: 회차명 & 세로 병합
        row_num = 3
        worksheet.set_row(row_num, 23)
        digit_col = set()
        date_col = set()
        sum_col = None

        start_order_col = 7 + is_us_cn
        for col_num, title in enumerate(titles):
            if col_num < start_order_col or col_num == col_cnt:
                worksheet.merge_range(
                    row_num, col_num, row_num + 1, col_num, self.sanitize_excel_cell(title), h_format
                )
            elif (col_num - start_order_col) % 2 == 0:
                worksheet.merge_range(
                    row_num, col_num, row_num, col_num + 1, self.sanitize_excel_cell(title), h_format
                )
            if title == '계약일':
                date_col.add(col_num)
            if title in ('기납부 총액', '미납내역'):
                digit_col.add(col_num)
                if title == '기납부 총액':
                    sum_col = col_num

        # Row 4: 회차 세부 헤더(거래일 / 금액) — 병합된 앞뒤 고정 컬럼 덮어쓰기 방지
        row_num = 4
        worksheet.set_row(row_num, 23)
        for col_num in range(start_order_col, col_cnt):
            is_amount_col = (col_num - start_order_col) % 2 == 1
            worksheet.write(row_num, col_num, '금액' if is_amount_col else '거래일', h_format)
            if is_amount_col:
                digit_col.add(col_num)
            else:
                date_col.add(col_num)

        default_body_format = formats['default']
        date_body_format = formats['date']
        digit_body_format = formats['currency']
        worksheet.ignore_errors({'number_stored_as_text': 'E:G'})

        # 계약 일괄 조회 (단일 쿼리)
        contracts = list(
            Contract.objects.filter(
                project=project,
                is_active=True,
                contractor__status__in=['2', '3'],
            )
            .filter(Q(contractor__contract_date__isnull=True) | Q(contractor__contract_date__lte=cutoff_date))
            .select_related(
                'order_group',
                'unit_type',
                'contractor',
                'contractprice',
                'key_unit__unit_type',
                'key_unit__houseunit__building_unit',
                'key_unit__houseunit__floor_type',
            )
            .order_by('contractor__contract_date', 'created')
        )

        # 수납 내역 SQL 일괄 집계 (O(1) 조회)
        paid_qs = ContractPayment.objects.valid_payments().filter(
            project=project,
            deal_date__lte=cutoff_date,
            contract__isnull=False,
            contract__is_active=True,
        )
        paid_sum_by_contract = dict(
            paid_qs.values('contract_id')
            .annotate(total=Sum('accounting_entry__amount'))
            .values_list('contract_id', 'total')
        )
        paid_by_contract_order = {
            (r['contract_id'], r['installment_order_id']): (r['total'] or 0, r['last_date'])
            for r in paid_qs.filter(installment_order__isnull=False)
            .values('contract_id', 'installment_order_id')
            .annotate(total=Sum('accounting_entry__amount'), last_date=Max('deal_date'))
        }

        pricing_ctx = build_project_pricing_context(project)
        excluded_og_map = pricing_ctx['excluded_og_ids_by_inst']

        for i, contract in enumerate(contracts):
            row_num += 1
            contract._project_pricing_ctx = pricing_ctx
            unit_type_obj = contract.unit_type or getattr(contract.key_unit, 'unit_type', None)
            contract_ut_sort = getattr(unit_type_obj, 'sort', None)
            contractor_obj = getattr(contract, 'contractor', None)
            contract_date = getattr(contractor_obj, 'contract_date', None) if contractor_obj else None

            house_unit = getattr(contract.key_unit, 'houseunit', None) if contract.key_unit_id else None
            bldg_name = getattr(getattr(house_unit, 'building_unit', None), 'name', None) if house_unit else None
            unit_name = getattr(house_unit, 'name', None) if house_unit else None

            row = [
                i + 1,
                contract.serial_number,
                getattr(contractor_obj, 'name', None) if contractor_obj else None,
                getattr(contract.order_group, 'name', None) if contract.order_group_id else None,
                getattr(unit_type_obj, 'name', None) if unit_type_obj else None,
            ]
            if project.is_unit_set:
                row.extend([bldg_name, unit_name])
            row.append(contract_date)

            paid_sum = paid_sum_by_contract.get(contract.pk, 0) or 0
            if sum_col is not None:
                row.append(paid_sum)

            plan = get_contract_payment_plan(contract)
            plan_by_order_id = {
                item['installment_order'].pk: item
                for item in plan
                if item.get('installment_order') is not None
            }

            due_amt_sum = 0
            for po in due_pay_orders:
                is_excluded = (
                    contract.order_group_id in excluded_og_map.get(po.id, set())
                    or (contract_ut_sort is not None and po.type_sort != contract_ut_sort)
                )
                if is_excluded:
                    paid_date = '-'
                    paid_amount = 0
                    due_amt = 0
                    is_due_now = False
                else:
                    paid_amount, last_date = paid_by_contract_order.get((contract.pk, po.id), (0, None))
                    paid_date = last_date
                    plan_item = plan_by_order_id.get(po.id)
                    due_amt = plan_item['amount'] if plan_item is not None else 0
                    item_due_date = plan_item.get('due_date') if plan_item is not None else None
                    if item_due_date is not None:
                        is_due_now = item_due_date <= cutoff_date
                    else:
                        is_due_now = bool(now_order and po.pay_code <= now_order.pay_code)

                row.append(paid_date)
                row.append(paid_amount)
                if is_due_now:
                    due_amt_sum += due_amt

            unpaid_amt = max(0, due_amt_sum - paid_sum)
            row.append(unpaid_amt)

            for col_num, cell_data in enumerate(row):
                if col_num <= 4 + is_us_cn:
                    bf = default_body_format
                elif col_num in date_col:
                    bf = date_body_format
                elif col_num in digit_col:
                    bf = digit_body_format
                else:
                    bf = default_body_format
                worksheet.write(row_num, col_num, self.sanitize_excel_cell(cell_data), bf)

        base_name = (request.GET.get('filename') or 'payment-by-cont')[:80]
        filename = f'{base_name}-{date_str}'
        return self.create_response(output, workbook, filename)


def get_ledger_standardized_payment_sum(project, date=None, date_range=None):
    """Ledger 기반 표준화된 납부액 집계 (유효 계약자 입금만)"""
    queryset = ContractPayment.objects.valid_payments().filter(
        project=project,
        contract__isnull=False,
        contract__is_active=True,
    )

    if date_range:
        queryset = queryset.filter(deal_date__range=date_range)
    elif date:
        queryset = queryset.filter(deal_date__lte=date)

    return queryset.aggregate(total=Sum('accounting_entry__amount'))['total'] or 0


class ExportLedgerPaymentStatus(ExcelExportMixin, ProjectFilterMixin, AdvancedExcelMixin):
    """차수 및 타입별 수납 집계 현황 (Ledger 기반)"""

    def get(self, request):
        project, err_resp = _authorize_payment_excel(request)
        if err_resp is not None:
            return err_resp

        date_str, date_ok = _parse_date_param(request.GET.get('date'), default=self.get_today_str())
        if not date_ok:
            return HttpResponse('유효하지 않은 날짜 형식입니다. (YYYY-MM-DD)', status=400, content_type='text/plain; charset=utf-8')

        from apiV1.views.payment import calculate_payment_status_by_unit_type_core

        api_data = calculate_payment_status_by_unit_type_core(project.pk, date_str, use_ledger_join=True)

        # 행별 차수×타입 실수납 금액과 하단 합계 기준 통일
        total_paid_amount = sum(item['paid_amount'] for item in api_data)
        total_contract_amount = sum(item['contract_amount'] for item in api_data)
        totals = {
            'total_sales_amount': sum(item['total_sales_amount'] for item in api_data),
            'contract_units': sum(item['contract_units'] for item in api_data),
            'contract_amount': total_contract_amount,
            'paid_amount': total_paid_amount,
            'unpaid_amount': total_contract_amount - total_paid_amount,
            'non_contract_units': sum(item['non_contract_units'] for item in api_data),
            'non_contract_amount': sum(item['non_contract_amount'] for item in api_data),
            'total_budget': sum(item['total_budget'] for item in api_data),
        }

        output, workbook, worksheet = self.create_workbook('차수_타입별_수납집계', in_memory=False)
        formats = self.create_format_objects(workbook)
        rows_cnt = 9

        row_num = 0
        row_num = self.write_title(
            worksheet, workbook, row_num, rows_cnt, f'{project} 차수 및 타입별 수납 현황'
        )
        row_num = self.write_date_info(
            worksheet, workbook, row_num, rows_cnt, date_str, formats['right_align']
        )

        row_num = 2
        worksheet.set_row(row_num, 23)
        h_format = formats['header']

        header_src = [
            ['차수', 'order_group', 13],
            ['타입', 'unit_type', 13],
            ['전체매출액', 'total_sales_amount', 18],
            ['계약 현황', '', 11],
            ['', '', 18],
            ['', '', 18],
            ['', '', 18],
            ['미계약세대수', 'non_contract_units', 13],
            ['미계약금액', 'non_contract_amount', 18],
            ['합계', 'total_budget', 18],
        ]
        titles = [ds[0] for ds in header_src]
        widths = [ds[2] for ds in header_src]
        self.set_column_widths(worksheet, widths)

        cont_col_num = (3, 4, 5, 6)
        for col_num, title in enumerate(titles):
            if col_num == 3:
                worksheet.merge_range(row_num, col_num, row_num, col_num + 3, title, h_format)
            elif col_num not in cont_col_num:
                worksheet.merge_range(row_num, col_num, row_num + 1, col_num, title, h_format)

        row_num = 3
        worksheet.set_row(row_num, 23)
        for col_num, header_label in ((3, '계약세대수'), (4, '계약금액'), (5, '실수납금액'), (6, '미수금액')):
            worksheet.write(row_num, col_num, header_label, h_format)

        text_body_fmt = formats['default']
        count_body_fmt = formats['number']
        curr_body_fmt = formats['currency']
        worksheet.ignore_errors({'number_stored_as_text': 'B:C'})

        run_lengths = _compute_run_lengths(api_data, lambda d: d['order_group_id'])
        count_cols = {3, 7}

        for idx, item in enumerate(api_data):
            row_num += 1
            if idx in run_lengths:
                span = run_lengths[idx]
                og_name = self.sanitize_excel_cell(item['order_group_name'])
                if span > 1:
                    worksheet.merge_range(row_num, 0, row_num + span - 1, 0, og_name, text_body_fmt)
                else:
                    worksheet.write(row_num, 0, og_name, text_body_fmt)

            row_vals = [
                (1, self.sanitize_excel_cell(item['unit_type_name']), text_body_fmt),
                (2, item['total_sales_amount'], curr_body_fmt),
                (3, item['contract_units'], count_body_fmt),
                (4, item['contract_amount'], curr_body_fmt),
                (5, item['paid_amount'], curr_body_fmt),
                (6, item['unpaid_amount'], curr_body_fmt),
                (7, item['non_contract_units'], count_body_fmt),
                (8, item['non_contract_amount'], curr_body_fmt),
                (9, item['total_budget'], curr_body_fmt),
            ]
            for col_num, val, fmt in row_vals:
                worksheet.write(row_num, col_num, val, fmt)

        row_num += 1
        worksheet.set_row(row_num, 23)
        sum_text_fmt = workbook.add_format({
            'bold': True, 'border': True, 'align': 'center', 'valign': 'vcenter', 'bg_color': '#eeeeee',
        })
        sum_count_fmt = workbook.add_format({
            'bold': True, 'border': True, 'align': 'center', 'valign': 'vcenter', 'bg_color': '#eeeeee',
            'num_format': '#,##0',
        })
        sum_curr_fmt = workbook.add_format({
            'bold': True, 'border': True, 'align': 'right', 'valign': 'vcenter', 'bg_color': '#eeeeee',
            'num_format': '_-* #,##0_-;-* #,##0_-;_-* "-"_-;_-@_-',
        })

        worksheet.merge_range(row_num, 0, row_num, 1, '합계', sum_text_fmt)
        summary_cols = [
            (2, totals['total_sales_amount']),
            (3, totals['contract_units']),
            (4, totals['contract_amount']),
            (5, totals['paid_amount']),
            (6, totals['unpaid_amount']),
            (7, totals['non_contract_units']),
            (8, totals['non_contract_amount']),
            (9, totals['total_budget']),
        ]
        for col_num, val in summary_cols:
            fmt = sum_count_fmt if col_num in count_cols else sum_curr_fmt
            worksheet.write(row_num, col_num, val, fmt)

        base_name = (request.GET.get('filename') or 'paid-status')[:80]
        filename = f'{base_name}-{date_str}'
        return self.create_response(output, workbook, filename)


class ExportLedgerOverallSummary(ExcelExportMixin, ProjectFilterMixin, AdvancedExcelMixin):
    """총괄 집계 현황 (Ledger 기반)"""

    def get(self, request):
        project, err_resp = _authorize_payment_excel(request)
        if err_resp is not None:
            return err_resp

        date_str, date_ok = _parse_date_param(request.GET.get('date'), default=self.get_today_str())
        if not date_ok:
            return HttpResponse('유효하지 않은 날짜 형식입니다. (YYYY-MM-DD)', status=400, content_type='text/plain; charset=utf-8')

        from apiV1.views.payment import ContractPaymentOverallSummaryViewSet

        pay_orders_qs = list(
            InstallmentPaymentOrder.objects.filter(project_id=project.pk).order_by('pay_code', 'pay_time')
        )
        payment_amounts_cache = ContractPaymentOverallSummaryViewSet._get_payment_amounts_cache(
            project.pk, pay_orders_qs
        )
        non_contract_amounts_cache = ContractPaymentOverallSummaryViewSet._get_non_contract_amounts_cache(
            project.pk, pay_orders_qs
        )
        collection_cache = ContractPaymentOverallSummaryViewSet._get_all_collection_data(
            project.pk, date_str, pay_orders_qs
        )
        not_due_unpaid_cache = ContractPaymentOverallSummaryViewSet._get_not_due_unpaid_cache(
            project.pk, date_str, pay_orders_qs, payment_amounts_cache, collection_cache
        )

        pay_orders = []
        for order in pay_orders_qs:
            key = (order.type_sort, order.pay_time)
            contract_amount = payment_amounts_cache.get(key, 0)
            non_contract_amount = non_contract_amounts_cache.get(key, 0)
            collection_data = dict(collection_cache.get(order.pk, {
                'collected_amount': 0,
                'discount_amount': 0,
                'overdue_fee': 0,
                'actual_collected': 0,
                'collection_rate': 0,
            }))
            collection_data['collection_rate'] = round(
                (collection_data['actual_collected'] / contract_amount * 100) if contract_amount > 0 else 0, 2
            )
            due_period_data = ContractPaymentOverallSummaryViewSet._get_due_period_data_optimized(
                order, contract_amount, collection_data, date_str
            )
            not_due_unpaid = not_due_unpaid_cache.get(order.pk, 0)
            total_unpaid = due_period_data['unpaid_amount'] + not_due_unpaid
            total_unpaid_rate = (total_unpaid / contract_amount * 100) if contract_amount > 0 else 0
            order_total_amount = contract_amount + non_contract_amount
            order_contract_rate = (contract_amount / order_total_amount * 100) if order_total_amount > 0 else 0

            pay_orders.append({
                'pk': order.pk,
                'type_sort': order.type_sort,
                'pay_name': order.pay_name,
                'pay_due_date': order.pay_due_date,
                'pay_sort': order.pay_sort,
                'pay_code': order.pay_code,
                'pay_time': order.pay_time,
                'contract_amount': contract_amount,
                'non_contract_amount': non_contract_amount,
                'contract_rate': round(order_contract_rate, 2),
                'collection': collection_data,
                'due_period': due_period_data,
                'not_due_unpaid': not_due_unpaid,
                'total_unpaid': total_unpaid,
                'total_unpaid_rate': round(total_unpaid_rate, 2),
            })

        total_contract_amount = sum(payment_amounts_cache.values())
        total_non_contract_amount = sum(non_contract_amounts_cache.values())
        aggregate_data = ContractPaymentOverallSummaryViewSet._get_aggregate_data(
            project.pk,
            total_contract_amount=total_contract_amount,
            total_non_contract_amount=total_non_contract_amount,
        )

        output, workbook, worksheet = self.create_workbook('총괄_집계_현황', in_memory=False)
        col_count = 2 + len(pay_orders) + 1
        formats = self.create_format_objects(workbook)

        title = f'{project} 총괄 집계 현황'
        row_num = self.write_title(worksheet, workbook, 0, col_count - 1, title)
        row_num = self.write_date_info(
            worksheet, workbook, row_num, col_count - 1, date_str, formats['right_align']
        )

        row_num = 2
        worksheet.set_row(row_num, 23)
        worksheet.set_column(0, 0, 12)
        worksheet.set_column(1, 1, 15)
        for i in range(len(pay_orders)):
            worksheet.set_column(2 + i, 2 + i, 15)
        worksheet.set_column(col_count - 1, col_count - 1, 18)

        h1format = formats['header']
        worksheet.write(row_num, 0, '', h1format)
        worksheet.write(row_num, 1, '구분', h1format)
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, self.sanitize_excel_cell(order['pay_name']), h1format)
        worksheet.write(row_num, col_count - 1, '합계', h1format)

        # 4. 약정일 행
        row_num = 3
        worksheet.set_row(row_num, 20)
        due_date_format = formats['date']
        center_format = formats['default']
        worksheet.write(row_num, 0, '기본', center_format)
        worksheet.write(row_num, 1, '약정일', center_format)
        for i, order in enumerate(pay_orders):
            due_dt = order.get('pay_due_date')
            worksheet.write(row_num, 2 + i, due_dt or '', due_date_format if due_dt else center_format)
        worksheet.write(row_num, col_count - 1, '', center_format)

        # 5. 계약 섹션 (4행)
        body_format = formats['currency']
        section_label_fmt = workbook.add_format({
            'bold': True, 'border': True, 'align': 'center', 'valign': 'vcenter', 'bg_color': '#eeeeee',
        })
        percent_format = formats['percent']

        row_num += 1
        worksheet.merge_range(row_num, 0, row_num + 3, 0, '계약', section_label_fmt)

        # 계약(세대수)
        worksheet.write(row_num, 1, f'계약({aggregate_data.get("conts_num", 0):,})', center_format)
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, order['contract_amount'], body_format)
        worksheet.write(row_num, col_count - 1, total_contract_amount, body_format)

        # 미계약(세대수)
        row_num += 1
        worksheet.write(row_num, 1, f'미계약({aggregate_data.get("non_conts_num", 0):,})', center_format)
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, order['non_contract_amount'], body_format)
        worksheet.write(row_num, col_count - 1, total_non_contract_amount, body_format)

        # 총계(세대수)
        row_num += 1
        worksheet.write(row_num, 1, f'총계({aggregate_data.get("total_units", 0):,})', center_format)
        total_amount = total_contract_amount + total_non_contract_amount
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, order['contract_amount'] + order['non_contract_amount'], body_format)
        worksheet.write(row_num, col_count - 1, total_amount, body_format)

        # 계약율
        row_num += 1
        worksheet.write(row_num, 1, '계약율', center_format)
        total_contract_rate = float(aggregate_data.get('contract_rate', 0) or 0)
        for i, order in enumerate(pay_orders):
            order_total = order['contract_amount'] + order['non_contract_amount']
            order_rate = (order['contract_amount'] / order_total * 100) if order_total > 0 else 0
            worksheet.write(row_num, 2 + i, order_rate / 100, percent_format)
        worksheet.write(row_num, col_count - 1, total_contract_rate / 100, percent_format)

        # 6. 수납 섹션 (5행) — 행 합계 = 열 합계 일관화
        row_num += 1
        worksheet.merge_range(row_num, 0, row_num + 4, 0, '수납', section_label_fmt)

        worksheet.write(row_num, 1, '수납액', center_format)
        total_collected_amount = sum(order['collection']['collected_amount'] for order in pay_orders)
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, order['collection']['collected_amount'], body_format)
        worksheet.write(row_num, col_count - 1, total_collected_amount, body_format)

        row_num += 1
        worksheet.write(row_num, 1, '할인료', center_format)
        total_discount_amount = sum(order['collection']['discount_amount'] for order in pay_orders)
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, order['collection']['discount_amount'], body_format)
        worksheet.write(row_num, col_count - 1, total_discount_amount, body_format)

        row_num += 1
        worksheet.write(row_num, 1, '연체료', center_format)
        total_overdue_fee = sum(order['collection']['overdue_fee'] for order in pay_orders)
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, order['collection']['overdue_fee'], body_format)
        worksheet.write(row_num, col_count - 1, total_overdue_fee, body_format)

        row_num += 1
        worksheet.write(row_num, 1, '실수납액', center_format)
        total_actual_collected = sum(order['collection']['actual_collected'] for order in pay_orders)
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, order['collection']['actual_collected'], body_format)
        worksheet.write(row_num, col_count - 1, total_actual_collected, body_format)

        row_num += 1
        worksheet.write(row_num, 1, '수납율', center_format)
        total_collection_rate = (
            total_actual_collected / total_contract_amount * 100
        ) if total_contract_amount > 0 else 0
        for i, order in enumerate(pay_orders):
            order_c_amt = order['contract_amount']
            order_c_rate = (order['collection']['actual_collected'] / order_c_amt * 100) if order_c_amt > 0 else 0
            worksheet.write(row_num, 2 + i, order_c_rate / 100, percent_format)
        worksheet.write(row_num, col_count - 1, total_collection_rate / 100, percent_format)

        # 7. 기간도래 섹션 (5행)
        row_num += 1
        worksheet.merge_range(row_num, 0, row_num + 4, 0, '기간도래', section_label_fmt)

        worksheet.write(row_num, 1, '약정금액', center_format)
        total_due_contract_amount = sum(order['due_period']['contract_amount'] for order in pay_orders)
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, order['due_period']['contract_amount'], body_format)
        worksheet.write(row_num, col_count - 1, total_due_contract_amount, body_format)

        row_num += 1
        worksheet.write(row_num, 1, '미수금', center_format)
        total_due_unpaid_amount = sum(order['due_period']['unpaid_amount'] for order in pay_orders)
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, order['due_period']['unpaid_amount'], body_format)
        worksheet.write(row_num, col_count - 1, total_due_unpaid_amount, body_format)

        row_num += 1
        worksheet.write(row_num, 1, '미수율', center_format)
        total_due_unpaid_rate = (
            total_due_unpaid_amount / total_due_contract_amount * 100
        ) if total_due_contract_amount > 0 else 0
        for i, order in enumerate(pay_orders):
            unpaid_rate = float(order['due_period']['unpaid_rate'])
            worksheet.write(row_num, 2 + i, unpaid_rate / 100, percent_format)
        worksheet.write(row_num, col_count - 1, total_due_unpaid_rate / 100, percent_format)

        row_num += 1
        worksheet.write(row_num, 1, '연체료', center_format)
        total_due_overdue_fee = sum(order['due_period']['overdue_fee'] for order in pay_orders)
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, order['due_period']['overdue_fee'], body_format)
        worksheet.write(row_num, col_count - 1, total_due_overdue_fee, body_format)

        row_num += 1
        worksheet.write(row_num, 1, '소계', center_format)
        total_due_subtotal = sum(order['due_period']['subtotal'] for order in pay_orders)
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, order['due_period']['subtotal'], body_format)
        worksheet.write(row_num, col_count - 1, total_due_subtotal, body_format)

        # 8. 기간미도래 섹션 (1행)
        row_num += 1
        worksheet.write(row_num, 0, '기간미도래', section_label_fmt)
        worksheet.write(row_num, 1, '미수금', center_format)
        total_not_due_unpaid = sum(order['not_due_unpaid'] for order in pay_orders)
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, order['not_due_unpaid'], body_format)
        worksheet.write(row_num, col_count - 1, total_not_due_unpaid, body_format)

        # 9. 총계 섹션 (2행)
        row_num += 1
        worksheet.merge_range(row_num, 0, row_num + 1, 0, '총계', section_label_fmt)

        worksheet.write(row_num, 1, '미수금', center_format)
        total_overall_unpaid = sum(order['total_unpaid'] for order in pay_orders)
        for i, order in enumerate(pay_orders):
            worksheet.write(row_num, 2 + i, order['total_unpaid'], body_format)
        worksheet.write(row_num, col_count - 1, total_overall_unpaid, body_format)

        row_num += 1
        worksheet.write(row_num, 1, '미수율', center_format)
        total_overall_unpaid_rate = (
            total_overall_unpaid / total_contract_amount * 100
        ) if total_contract_amount > 0 else 0
        for i, order in enumerate(pay_orders):
            total_unpaid_rate = float(order['total_unpaid_rate'])
            worksheet.write(row_num, 2 + i, total_unpaid_rate / 100, percent_format)
        worksheet.write(row_num, col_count - 1, total_overall_unpaid_rate / 100, percent_format)

        base_name = (request.GET.get('filename') or 'overall-summary')[:80]
        filename = f'{base_name}-{date_str}'
        return self.create_response(output, workbook, filename)
