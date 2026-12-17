"""Ledger Excel Export Views

원장 관련 Excel 내보내기 뷰들
"""
import calendar
import datetime
import logging
import os
import tempfile
from collections import defaultdict

import xlsxwriter
from dateutil.relativedelta import relativedelta
from django.core.exceptions import PermissionDenied
from django.db.models import Sum, When, F, PositiveBigIntegerField, Case
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone

from _excel.mixins import ExcelExportMixin
from apiV1.permissions._utils import (
    get_company_ids_with_permission,
    get_project_ids_with_permission,
    is_project_locked,
)
from company.models import Company
from ledger.models import (
    CompanyBankTransaction, CompanyAccountingEntry,
    ProjectBankTransaction, ProjectAccountingEntry,
)
from ledger.services.company_monthly_summary import build_company_monthly_summary
from ledger.services.company_transaction import get_company_transactions
from ledger.services.project_transaction import get_project_transactions, prefetch_project_transactions
from project.models import Project, ProjectOutBudget


logger = logging.getLogger(__name__)


def _get_today_str():
    return timezone.localdate().strftime('%Y-%m-%d')


def _clean_cell(value):
    return ExcelExportMixin.sanitize_excel_cell('' if value is None else value)


def _is_truthy(val):
    return str(val or '').strip().lower() in ('true', '1', 'yes')


def _parse_date_param(request, param='date'):
    raw = request.GET.get(param)
    if not raw or raw == 'undefined':
        d = timezone.localdate()
        return d, d.strftime('%Y-%m-%d'), None
    try:
        d = datetime.date.fromisoformat(str(raw).strip())
        return d, d.strftime('%Y-%m-%d'), None
    except (ValueError, TypeError):
        return None, None, HttpResponse(
            f'유효하지 않은 날짜 형식입니다({param}). YYYY-MM-DD 형식을 사용해 주세요.',
            status=400,
            content_type='text/plain; charset=utf-8',
        )


def _compute_run_lengths(items, key_fn):
    """정렬된 리스트에서 인접한 동일 키의 연속 길이 맵(start_idx -> count)을 계산 (비연속 병합 오류 방지)"""
    runs = {}
    n = len(items)
    i = 0
    while i < n:
        key = key_fn(items[i])
        j = i + 1
        while j < n and key is not None and key_fn(items[j]) == key:
            j += 1
        if key is not None:
            runs[i] = j - i
        i = j
    return runs


def _write_or_merge_range(worksheet, first_row, first_col, last_row, last_col, data, cell_format):
    """단일 셀 범위일 경우 write, 2개 이상 셀 범위일 경우 merge_range를 호출합니다."""
    if first_row == last_row and first_col == last_col:
        worksheet.write(first_row, first_col, data, cell_format)
    else:
        worksheet.merge_range(first_row, first_col, last_row, last_col, data, cell_format)


def _get_authorized_company(request):
    """요청 사용자의 본사 원장 조회 권한 및 소속 회사 접근 권한(RLS, 잠금 제외)을 검증하고 Company를 반환합니다."""
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        raise PermissionDenied('로그인이 필요합니다.')
    try:
        company_id = int(request.GET.get('company'))
    except (ValueError, TypeError):
        raise Http404('유효하지 않은 회사 식별자입니다.')
    company = get_object_or_404(Company, pk=company_id)
    if company.pk not in get_company_ids_with_permission(user, 'hq.ledger.read'):
        raise PermissionDenied('해당 회사의 원장 데이터를 조회할 권한이 없습니다.')
    return company


def _get_authorized_project(request):
    """요청 사용자의 프로젝트 원장 조회 권한(ledger.read) 및 접근 권한(RLS, 잠금 제외)을 검증하고 Project를 반환합니다."""
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        raise PermissionDenied('로그인이 필요합니다.')
    try:
        project_id = int(request.GET.get('project'))
    except (ValueError, TypeError):
        raise Http404('유효하지 않은 프로젝트 식별자입니다.')
    project = get_object_or_404(Project.objects.select_related('issue_project'), pk=project_id)
    if getattr(project, 'issue_project', None) and is_project_locked(project.issue_project):
        raise PermissionDenied('잠금보관된 프로젝트의 데이터에는 접근할 수 없습니다.')
    if user.is_superuser or getattr(user, 'work_manager', False):
        return project
    if project.pk not in get_project_ids_with_permission(user, 'ledger.read'):
        raise PermissionDenied('해당 프로젝트의 원장 데이터를 조회할 권한이 없습니다.')
    return project


class ExportLedgerBalanceByAcc(ExcelExportMixin):
    """본사 계좌별 잔고 내역 (원장 기반)"""

    def get(self, request):
        company = _get_authorized_company(request)
        com_name = company.name.replace('주식회사 ', '(주)')
        date_obj, date, err_resp = _parse_date_param(request, 'date')
        if err_resp:
            return err_resp
        is_balance = _is_truthy(request.GET.get('is_balance'))

        output, workbook, worksheet = self.create_workbook('본사_계좌별_자금현황')

        title_format = self.create_title_format(workbook)
        h_format = self.create_header_format(workbook)
        number_format = self.create_number_format(workbook)
        center_format = self.create_center_format(workbook)
        left_format = self.create_left_format(workbook)
        sume_format = self.create_sum_format(workbook)

        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.write(row_num, 0, _clean_cell(com_name + ' 계좌별 자금현황'), title_format)
        row_num += 1

        worksheet.set_row(row_num, 18)
        worksheet.write(row_num, 6, date + ' 현재', workbook.add_format({'align': 'right'}))
        row_num += 1

        worksheet.set_column(0, 0, 10)
        worksheet.merge_range(row_num, 0, row_num, 2, '계좌 구분', h_format)
        worksheet.set_column(1, 1, 30)
        worksheet.set_column(2, 2, 30)
        worksheet.set_column(3, 3, 20)
        worksheet.write(row_num, 3, '전일잔고', h_format)
        worksheet.set_column(4, 4, 20)
        worksheet.write(row_num, 4, '금일입금(증가)', h_format)
        worksheet.set_column(5, 5, 20)
        worksheet.write(row_num, 5, '금일출금(감소)', h_format)
        worksheet.set_column(6, 6, 20)
        worksheet.write(row_num, 6, '금일잔고', h_format)

        qs = CompanyBankTransaction.objects.filter(
            company_id=company.pk,
            deal_date__lte=date_obj,
        ).order_by('bank_account')

        balance_set = qs.values(
            bank_id=F('bank_account_id'),
            bank_acc=F('bank_account__alias_name'),
            bank_num=F('bank_account__number')
        ).annotate(
            inc_sum=Sum(Case(
                When(sort_id=1, then=F('amount')),
                default=0
            )),
            out_sum=Sum(Case(
                When(sort_id=2, then=F('amount')),
                default=0
            )),
            date_inc=Sum(Case(
                When(sort_id=1, deal_date=date_obj, then=F('amount')),
                default=0
            )),
            date_out=Sum(Case(
                When(sort_id=2, deal_date=date_obj, then=F('amount')),
                default=0
            ))
        ).annotate(
            balance=F('inc_sum') - F('out_sum')
        )

        if is_balance:
            balance_set = balance_set.exclude(balance=0)

        total_inc = 0
        total_out = 0
        total_inc_sum = 0
        total_out_sum = 0

        worksheet.ignore_errors({'number_stored_as_text': 'B:C'})

        balance_list = list(balance_set)
        balance_count = len(balance_list)

        for row, balance in enumerate(balance_list):
            row_num += 1
            inc_sum = balance['inc_sum'] or 0
            out_sum = balance['out_sum'] or 0
            date_inc = balance['date_inc'] or 0
            date_out = balance['date_out'] or 0

            total_inc += date_inc
            total_out += date_out
            total_inc_sum += inc_sum
            total_out_sum += out_sum

            for col in range(7):
                if col == 0 and row == 0:
                    worksheet.write(row_num, col, '현금', center_format)
                if col == 0 and row == 1:
                    _write_or_merge_range(worksheet, row_num, col, balance_count + 2, col, '보통예금', center_format)
                if col == 1:
                    worksheet.write(row_num, col, _clean_cell(balance['bank_acc']), left_format)
                if col == 2:
                    worksheet.write(row_num, col, _clean_cell(balance['bank_num']), left_format)
                if col == 3:
                    worksheet.write(row_num, col, inc_sum - out_sum - date_inc + date_out, number_format)
                if col == 4:
                    worksheet.write(row_num, col, date_inc, number_format)
                if col == 5:
                    worksheet.write(row_num, col, date_out, number_format)
                if col == 6:
                    worksheet.write(row_num, col, inc_sum - out_sum, number_format)

        row_num += 1
        worksheet.merge_range(row_num, 0, row_num, 2, '현금성 자산 계', sume_format)
        worksheet.write(row_num, 3, total_inc_sum - total_out_sum - total_inc + total_out, sume_format)
        worksheet.write(row_num, 4, total_inc, sume_format)
        worksheet.write(row_num, 5, total_out, sume_format)
        worksheet.write(row_num, 6, total_inc_sum - total_out_sum, sume_format)

        filename = request.GET.get('filename')
        filename = f'{filename}-{date}' if filename else f'balance-{date}'
        return ExcelExportMixin.create_response(output, workbook, filename)


class ExportLedgerDateCashbook(ExcelExportMixin):
    """본사 일별 입출금 내역 (원장 기반)"""

    def get(self, request):
        company = _get_authorized_company(request)
        com_name = company.name.replace('주식회사 ', '(주)')
        date_obj, date, err_resp = _parse_date_param(request, 'date')
        if err_resp:
            return err_resp

        output, workbook, worksheet = self.create_workbook('당일_입출금내역')

        title_format = self.create_title_format(workbook)
        h_format = self.create_header_format(workbook)
        number_format = self.create_number_format(workbook)
        center_format = self.create_center_format(workbook)
        left_format = self.create_left_format(workbook)
        sum_format = self.create_sum_format(workbook)

        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.write(row_num, 0, _clean_cell(com_name + ' 당일 입출금내역 [' + date + ' 기준]'), title_format)
        row_num += 1

        worksheet.set_row(row_num, 18)
        row_num += 1

        worksheet.set_column(0, 0, 12)
        worksheet.write(row_num, 0, '일시', h_format)
        worksheet.set_column(1, 1, 20)
        worksheet.write(row_num, 1, '메모', h_format)
        worksheet.set_column(2, 2, 20)
        worksheet.write(row_num, 2, '계좌', h_format)
        worksheet.set_column(3, 3, 25)
        worksheet.write(row_num, 3, '적요', h_format)
        worksheet.set_column(4, 4, 15)
        worksheet.write(row_num, 4, '입금액', h_format)
        worksheet.set_column(5, 5, 15)
        worksheet.write(row_num, 5, '출금액', h_format)
        worksheet.set_column(6, 6, 20)
        worksheet.write(row_num, 6, '계정', h_format)
        worksheet.set_column(7, 7, 15)
        worksheet.write(row_num, 7, '거래처', h_format)
        worksheet.set_column(8, 8, 15)
        worksheet.write(row_num, 8, '분류금액', h_format)
        worksheet.set_column(9, 9, 15)
        worksheet.write(row_num, 9, '증빙', h_format)

        transactions = list(CompanyBankTransaction.objects.filter(
            company_id=company.pk,
            deal_date=date_obj
        ).select_related(
            'bank_account', 'sort', 'creator'
        ).order_by('sort_id', 'created_at'))

        transaction_ids = [t.transaction_id for t in transactions]
        entries_map = defaultdict(list)

        if transaction_ids:
            accounting_entries = CompanyAccountingEntry.objects.filter(
                company_id=company.pk,
                transaction_id__in=transaction_ids,
            ).select_related('account')

            for entry in accounting_entries:
                entries_map[entry.transaction_id].append(entry)

        inc_sum = 0
        out_sum = 0

        for trans in transactions:
            entries = entries_map.get(trans.transaction_id, [])

            if trans.sort_id == 1:
                inc_sum += trans.amount or 0
            elif trans.sort_id == 2:
                out_sum += trans.amount or 0

            bank_alias = _clean_cell(trans.bank_account.alias_name if trans.bank_account else '')
            note_val = _clean_cell(trans.note)
            content_val = _clean_cell(trans.content)
            deal_str = trans.deal_date.strftime('%Y-%m-%d')

            if not entries:
                row_num += 1
                worksheet.write(row_num, 0, deal_str, center_format)
                worksheet.write(row_num, 1, note_val, left_format)
                worksheet.write(row_num, 2, bank_alias, left_format)
                worksheet.write(row_num, 3, content_val, left_format)
                worksheet.write(row_num, 4, trans.amount if trans.sort_id == 1 else 0, number_format)
                worksheet.write(row_num, 5, trans.amount if trans.sort_id == 2 else 0, number_format)
                worksheet.write(row_num, 6, '', left_format)
                worksheet.write(row_num, 7, '', left_format)
                worksheet.write(row_num, 8, '', number_format)
                worksheet.write(row_num, 9, '', center_format)
            else:
                for i, acc_entry in enumerate(entries):
                    row_num += 1
                    if i == 0:
                        worksheet.write(row_num, 0, deal_str, center_format)
                        worksheet.write(row_num, 1, note_val, left_format)
                        worksheet.write(row_num, 2, bank_alias, left_format)
                        worksheet.write(row_num, 3, content_val, left_format)
                        worksheet.write(row_num, 4, trans.amount if trans.sort_id == 1 else 0, number_format)
                        worksheet.write(row_num, 5, trans.amount if trans.sort_id == 2 else 0, number_format)
                    else:
                        worksheet.write(row_num, 0, '', center_format)
                        worksheet.write(row_num, 1, '', left_format)
                        worksheet.write(row_num, 2, '', left_format)
                        worksheet.write(row_num, 3, '', left_format)
                        worksheet.write(row_num, 4, '', number_format)
                        worksheet.write(row_num, 5, '', number_format)

                    worksheet.write(row_num, 6, _clean_cell(acc_entry.account.name if acc_entry.account else ''), left_format)
                    worksheet.write(row_num, 7, _clean_cell(acc_entry.trader), left_format)
                    worksheet.write(row_num, 8, acc_entry.amount or 0, number_format)
                    worksheet.write(row_num, 9, _clean_cell(acc_entry.get_evidence_type_display()), center_format)

        row_num += 1
        worksheet.merge_range(row_num, 0, row_num, 3, '합계', sum_format)
        worksheet.write(row_num, 4, inc_sum, sum_format)
        worksheet.write(row_num, 5, out_sum, sum_format)
        worksheet.write(row_num, 6, '', sum_format)
        worksheet.write(row_num, 7, '', sum_format)
        worksheet.write(row_num, 8, '', sum_format)
        worksheet.write(row_num, 9, '', sum_format)

        filename = request.GET.get('filename')
        filename = f'{filename}-{date}' if filename else f'date-transactions-{date}'
        return ExcelExportMixin.create_response(output, workbook, filename)


def _create_streaming_tx_styles(workbook):
    """xlsxwriter constant_memory 모드용 최소 스타일 사전 생성 (루프 내 format 생성 금지)"""
    return {
        'title': workbook.add_format({'bold': True, 'font_size': 15, 'valign': 'vcenter'}),
        'header': workbook.add_format({
            'bold': True, 'border': 1, 'bg_color': '#C0C0C0',
            'align': 'center', 'valign': 'vcenter',
        }),
        'date': workbook.add_format({'border': 1, 'align': 'center', 'valign': 'vcenter'}),
        'default': workbook.add_format({'border': 1, 'valign': 'vcenter'}),
        'amount': workbook.add_format({'border': 1, 'valign': 'vcenter', 'num_format': '#,##0'}),
    }


def export_com_transaction_xls(request):
    """본사 입출금 내역 (xlsxwriter constant_memory 스트리밍 .xlsx 변환)"""
    company = _get_authorized_company(request)
    com_name = company.name.replace('주식회사 ', '(주)')

    base_qs = CompanyBankTransaction.objects.filter(company_id=company.pk)
    obj_list = list(get_company_transactions(request.GET, base_qs=base_qs).order_by('deal_date', 'created_at'))

    entries_map = defaultdict(list)
    transaction_ids = [t.transaction_id for t in obj_list if t.transaction_id]
    if transaction_ids:
        accounting_entries = CompanyAccountingEntry.objects.filter(
            company_id=company.pk,
            transaction_id__in=transaction_ids,
        ).select_related('account')
        for entry in accounting_entries:
            entries_map[entry.transaction_id].append(entry)

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False) as tf:
            tmp_path = tf.name

        wb = xlsxwriter.Workbook(
            tmp_path,
            {
                'constant_memory': True,
                'strings_to_formulas': False,
                'strings_to_urls': False,
            },
        )
        ws = wb.add_worksheet('본사_입출금_내역')
        styles = _create_streaming_tx_styles(wb)

        col_widths = [14, 18, 24, 28, 16, 16, 24, 20, 16, 16]
        for col_idx, width in enumerate(col_widths):
            ws.set_column(col_idx, col_idx, width)

        ws.set_row(0, 32)
        ws.write_string(0, 0, _clean_cell(com_name + ' 입출금 내역'), styles['title'])

        columns = ['일시', '메모', '계좌', '적요', '입금액', '출금액', '계정', '거래처', '분류금액', '증빙']
        for col_num, col_name in enumerate(columns):
            ws.write_string(1, col_num, col_name, styles['header'])

        row_num = 1
        f_date = styles['date']
        f_def = styles['default']
        f_amt = styles['amount']

        for trans in obj_list:
            entries = entries_map.get(trans.transaction_id, ())
            deal_str = trans.deal_date.strftime('%Y-%m-%d')
            note_val = _clean_cell(trans.note)
            bank_alias = _clean_cell(trans.bank_account.alias_name if trans.bank_account else '')
            content_val = _clean_cell(trans.content)
            in_amt = trans.amount if trans.sort_id == 1 else 0
            out_amt = trans.amount if trans.sort_id == 2 else 0

            if not entries:
                row_num += 1
                ws.write_string(row_num, 0, deal_str, f_date)
                ws.write_string(row_num, 1, note_val, f_def)
                ws.write_string(row_num, 2, bank_alias, f_def)
                ws.write_string(row_num, 3, content_val, f_def)
                ws.write_number(row_num, 4, in_amt, f_amt)
                ws.write_number(row_num, 5, out_amt, f_amt)
                for col_i in range(6, 10):
                    ws.write_blank(row_num, col_i, None, f_def)
            else:
                for i, acc_entry in enumerate(entries):
                    row_num += 1
                    if i == 0:
                        ws.write_string(row_num, 0, deal_str, f_date)
                        ws.write_string(row_num, 1, note_val, f_def)
                        ws.write_string(row_num, 2, bank_alias, f_def)
                        ws.write_string(row_num, 3, content_val, f_def)
                        ws.write_number(row_num, 4, in_amt, f_amt)
                        ws.write_number(row_num, 5, out_amt, f_amt)
                    else:
                        for col_i in range(6):
                            ws.write_blank(row_num, col_i, None, f_def)

                    ws.write_string(row_num, 6, _clean_cell(acc_entry.account.name if acc_entry.account else ''), f_def)
                    ws.write_string(row_num, 7, _clean_cell(acc_entry.trader), f_def)
                    ws.write_number(row_num, 8, acc_entry.amount or 0, f_amt)
                    ws.write_string(row_num, 9, _clean_cell(acc_entry.get_evidence_type_display()), f_def)

        wb.close()
        with open(tmp_path, 'rb') as fp:
            data = fp.read()
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    response = HttpResponse(
        data,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = ExcelExportMixin.build_content_disposition(
        request.GET.get('filename'),
        default=f'cashbook-{_get_today_str()}',
        ext='.xlsx',
    )
    return response


class ExportProjectLedgerBalance(ExcelExportMixin):
    """프로젝트 계좌별 잔고 내역"""

    def get(self, request):
        project = _get_authorized_project(request)
        date_obj, date, err_resp = _parse_date_param(request, 'date')
        if err_resp:
            return err_resp
        directpay = request.GET.get('bank_account__directpay', '0')
        is_balance = _is_truthy(request.GET.get('is_balance'))

        output, workbook, worksheet = self.create_workbook('계좌별_자금현황')

        title_format = self.create_title_format(workbook)
        h_format = self.create_header_format(workbook)
        number_format = self.create_number_format(workbook)
        center_format = self.create_center_format(workbook)
        left_format = self.create_left_format(workbook)

        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.write(row_num, 0, _clean_cell(f'{project} 계좌별 자금현황'), title_format)
        row_num += 1

        worksheet.set_row(row_num, 18)
        worksheet.write(row_num, 6, f'{date} 현재', workbook.add_format({'align': 'right'}))
        row_num += 1

        worksheet.set_column(0, 0, 10)
        worksheet.merge_range(row_num, 0, row_num, 2, '계좌 구분', h_format)
        worksheet.set_column(1, 1, 30)
        worksheet.set_column(2, 2, 20)
        worksheet.set_column(3, 3, 20)
        worksheet.write(row_num, 3, '전일잔고', h_format)
        worksheet.set_column(4, 4, 20)
        worksheet.write(row_num, 4, '금일입금(증가)', h_format)
        worksheet.set_column(5, 5, 20)
        worksheet.write(row_num, 5, '금일출금(감소)', h_format)
        worksheet.set_column(6, 6, 20)
        worksheet.write(row_num, 6, '금일잔고', h_format)
        row_num += 1

        balance_set = self._get_balance_data(project.pk, date_obj, directpay, is_balance)
        worksheet.ignore_errors({'number_stored_as_text': 'B:C'})

        totals = {'inc': 0, 'out': 0, 'inc_sum': 0, 'out_sum': 0}
        balance_list = list(balance_set)

        for row_idx, balance in enumerate(balance_list):
            inc_sum = balance['inc_sum'] or 0
            out_sum = balance['out_sum'] or 0
            date_inc = balance['date_inc'] or 0
            date_out = balance['date_out'] or 0

            totals['inc'] += date_inc
            totals['out'] += date_out
            totals['inc_sum'] += inc_sum
            totals['out_sum'] += out_sum

            if row_idx == 0:
                _write_or_merge_range(
                    worksheet, row_num, 0, row_num + len(balance_list) - 1, 0, '보통예금', center_format
                )

            worksheet.write(row_num, 1, _clean_cell(balance['bank_acc']), left_format)
            worksheet.write(row_num, 2, _clean_cell(balance['bank_num']), left_format)
            worksheet.write(row_num, 3, inc_sum - out_sum - date_inc + date_out, number_format)
            worksheet.write(row_num, 4, date_inc, number_format)
            worksheet.write(row_num, 5, date_out, number_format)
            worksheet.write(row_num, 6, inc_sum - out_sum, number_format)
            row_num += 1

        worksheet.merge_range(row_num, 0, row_num, 2, '현금성 자산 계', center_format)
        worksheet.write(row_num, 3, totals['inc_sum'] - totals['out_sum'] - totals['inc'] + totals['out'],
                        number_format)
        worksheet.write(row_num, 4, totals['inc'], number_format)
        worksheet.write(row_num, 5, totals['out'], number_format)
        worksheet.write(row_num, 6, totals['inc_sum'] - totals['out_sum'], number_format)

        filename = request.GET.get('filename') or 'project-balance'
        filename = f'{filename}-{date}'
        return self.create_response(output, workbook, filename)

    @staticmethod
    def _get_balance_data(project, date_obj, directpay='0', is_balance=False):
        """잔고 데이터 조회"""
        is_directpay = str(directpay).lower() in ('i', 'true', '1')

        qs = ProjectBankTransaction.objects.filter(
            project_id=project,
            deal_date__lte=date_obj,
        ).order_by('bank_account')

        if not is_directpay:
            qs = qs.filter(bank_account__directpay=False)

        result = qs.values(
            bank_id=F('bank_account_id'),
            bank_acc=F('bank_account__alias_name'),
            bank_num=F('bank_account__number'),
        ).annotate(
            inc_sum=Sum(Case(When(sort_id=1, then=F('amount')), default=0)),
            out_sum=Sum(Case(When(sort_id=2, then=F('amount')), default=0)),
            date_inc=Sum(Case(When(sort_id=1, deal_date=date_obj, then=F('amount')), default=0)),
            date_out=Sum(Case(When(sort_id=2, deal_date=date_obj, then=F('amount')), default=0)),
            balance=Sum(Case(
                When(sort_id=1, then=F('amount')),
                When(sort_id=2, then=F('amount') * -1),
                default=0
            ))
        )

        if isinstance(is_balance, str):
            is_balance = _is_truthy(is_balance)
        if is_balance:
            result = result.exclude(balance=0)

        return result


class ExportProjectLedgerDateCashbook(ExcelExportMixin):
    """프로젝트 일별 입출금 내역"""

    def get(self, request):
        project = _get_authorized_project(request)
        date_obj, date, err_resp = _parse_date_param(request, 'date')
        if err_resp:
            return err_resp

        output, workbook, worksheet = self.create_workbook('당일_입출금내역')

        title_format = self.create_title_format(workbook)
        h_format = self.create_header_format(workbook)
        number_format = self.create_number_format(workbook)
        center_format = self.create_center_format(workbook)
        left_format = self.create_left_format(workbook)
        sum_format = self.create_sum_format(workbook)

        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.write(row_num, 0, _clean_cell(str(project) + ' 당일 입출금내역 [' + date + ' 기준]'), title_format)
        row_num += 1

        worksheet.set_row(row_num, 18)
        row_num += 1

        worksheet.set_column(0, 0, 12)
        worksheet.write(row_num, 0, '일시', h_format)
        worksheet.set_column(1, 1, 20)
        worksheet.write(row_num, 1, '메모', h_format)
        worksheet.set_column(2, 2, 20)
        worksheet.write(row_num, 2, '계좌', h_format)
        worksheet.set_column(3, 3, 25)
        worksheet.write(row_num, 3, '적요', h_format)
        worksheet.set_column(4, 4, 15)
        worksheet.write(row_num, 4, '입금액', h_format)
        worksheet.set_column(5, 5, 15)
        worksheet.write(row_num, 5, '출금액', h_format)
        worksheet.set_column(6, 6, 20)
        worksheet.write(row_num, 6, '계정', h_format)
        worksheet.set_column(7, 7, 15)
        worksheet.write(row_num, 7, '거래처', h_format)
        worksheet.set_column(8, 8, 15)
        worksheet.write(row_num, 8, '분류금액', h_format)
        worksheet.set_column(9, 9, 15)
        worksheet.write(row_num, 9, '증빙', h_format)

        transactions = list(ProjectBankTransaction.objects.filter(
            project_id=project.pk,
            deal_date=date_obj
        ).select_related(
            'bank_account', 'sort', 'creator'
        ).order_by('sort_id', 'created_at'))

        transaction_ids = [t.transaction_id for t in transactions]
        entries_map = defaultdict(list)

        if transaction_ids:
            accounting_entries = ProjectAccountingEntry.objects.filter(
                project_id=project.pk,
                transaction_id__in=transaction_ids
            ).select_related('account')

            for entry in accounting_entries:
                entries_map[entry.transaction_id].append(entry)

        inc_sum = 0
        out_sum = 0

        for trans in transactions:
            entries = entries_map.get(trans.transaction_id, [])

            if trans.sort_id == 1:
                inc_sum += trans.amount or 0
            elif trans.sort_id == 2:
                out_sum += trans.amount or 0

            bank_alias = _clean_cell(trans.bank_account.alias_name if trans.bank_account else '')
            note_val = _clean_cell(trans.note)
            content_val = _clean_cell(trans.content)
            deal_str = trans.deal_date.strftime('%Y-%m-%d')

            if not entries:
                row_num += 1
                worksheet.write(row_num, 0, deal_str, center_format)
                worksheet.write(row_num, 1, note_val, left_format)
                worksheet.write(row_num, 2, bank_alias, left_format)
                worksheet.write(row_num, 3, content_val, left_format)
                worksheet.write(row_num, 4, trans.amount if trans.sort_id == 1 else 0, number_format)
                worksheet.write(row_num, 5, trans.amount if trans.sort_id == 2 else 0, number_format)
                worksheet.write(row_num, 6, '', left_format)
                worksheet.write(row_num, 7, '', left_format)
                worksheet.write(row_num, 8, '', number_format)
                worksheet.write(row_num, 9, '', center_format)
            else:
                for i, acc_entry in enumerate(entries):
                    row_num += 1
                    if i == 0:
                        worksheet.write(row_num, 0, deal_str, center_format)
                        worksheet.write(row_num, 1, note_val, left_format)
                        worksheet.write(row_num, 2, bank_alias, left_format)
                        worksheet.write(row_num, 3, content_val, left_format)
                        worksheet.write(row_num, 4, trans.amount if trans.sort_id == 1 else 0, number_format)
                        worksheet.write(row_num, 5, trans.amount if trans.sort_id == 2 else 0, number_format)
                    else:
                        worksheet.write(row_num, 0, '', center_format)
                        worksheet.write(row_num, 1, '', left_format)
                        worksheet.write(row_num, 2, '', left_format)
                        worksheet.write(row_num, 3, '', left_format)
                        worksheet.write(row_num, 4, '', number_format)
                        worksheet.write(row_num, 5, '', number_format)

                    worksheet.write(row_num, 6, _clean_cell(acc_entry.account.name if acc_entry.account else ''), left_format)
                    worksheet.write(row_num, 7, _clean_cell(acc_entry.trader), left_format)
                    worksheet.write(row_num, 8, acc_entry.amount or 0, number_format)
                    worksheet.write(row_num, 9, _clean_cell(acc_entry.get_evidence_type_display()), center_format)

        row_num += 1
        worksheet.merge_range(row_num, 0, row_num, 3, '합계', sum_format)
        worksheet.write(row_num, 4, inc_sum, sum_format)
        worksheet.write(row_num, 5, out_sum, sum_format)
        worksheet.write(row_num, 6, '', sum_format)
        worksheet.write(row_num, 7, '', sum_format)
        worksheet.write(row_num, 8, '', sum_format)
        worksheet.write(row_num, 9, '', sum_format)

        filename = request.GET.get('filename')
        filename = f'{filename}-{date}' if filename else f'project-date-cashbook-{date}'
        return ExcelExportMixin.create_response(output, workbook, filename)


class ExportLedgerBudgetExecutionStatus(ExcelExportMixin):
    """프로젝트 예산 대비 현황 (ledger 기반)"""

    def get(self, request):
        project = _get_authorized_project(request)
        date_obj, date, err_resp = _parse_date_param(request, 'date')
        if err_resp:
            return err_resp
        revised = request.GET.get('revised')
        is_revised = int(revised) if revised in ('0', '1') else 0

        output, workbook, worksheet = self.create_workbook('예산집행_현황')

        title_format = self.create_title_format(workbook)
        h_format = self.create_header_format(workbook)
        number_format = self.create_number_format(workbook)
        center_format = self.create_center_format(workbook)
        left_format = self.create_left_format(workbook)

        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.write(row_num, 0, _clean_cell(str(project) + ' 예산집행 현황'), title_format)
        row_num += 1

        worksheet.set_row(row_num, 18)
        worksheet.write(row_num, 8, date + ' 현재', workbook.add_format({'align': 'right'}))
        row_num += 1

        worksheet.set_column(0, 0, 10)
        worksheet.set_column(1, 1, 10)
        worksheet.set_column(2, 2, 12)
        worksheet.set_column(3, 3, 18)
        worksheet.merge_range(row_num, 0, row_num, 3, '구분', h_format)
        worksheet.set_column(4, 4, 20)
        budget_str = '현황 예산' if is_revised else '기초 예산'
        worksheet.write(row_num, 4, budget_str, h_format)
        worksheet.set_column(5, 5, 20)
        worksheet.write(row_num, 5, '전월 인출 금액 누계', h_format)
        worksheet.set_column(6, 6, 20)
        worksheet.write(row_num, 6, '당월 인출 금액', h_format)
        worksheet.set_column(7, 7, 20)
        worksheet.write(row_num, 7, '인출 금액 합계', h_format)
        worksheet.set_column(8, 8, 20)
        worksheet.write(row_num, 8, '가용 예산 합계', h_format)

        budgets = ProjectOutBudget.objects.filter(
            project=project,
            account__isnull=False,
            account__depth=2,
            account__category='expense',
            account__is_category_only=False
        ).select_related('account', 'account__parent').order_by('order', 'id')

        all_transaction_ids = ProjectBankTransaction.objects.filter(
            project_id=project.pk,
            sort_id=2,
            deal_date__lte=date_obj
        ).values_list('transaction_id', flat=True)

        month_first = date_obj.replace(day=1)
        month_transaction_ids = ProjectBankTransaction.objects.filter(
            project_id=project.pk,
            sort_id=2,
            deal_date__gte=month_first,
            deal_date__lte=date_obj
        ).values_list('transaction_id', flat=True)

        total_amount_by_account = {
            row['account_id']: (row['total'] or 0)
            for row in ProjectAccountingEntry.objects.filter(
                project_id=project.pk,
                transaction_id__in=all_transaction_ids,
            ).values('account_id').annotate(total=Sum('amount'))
        }
        month_amount_by_account = {
            row['account_id']: (row['total'] or 0)
            for row in ProjectAccountingEntry.objects.filter(
                project_id=project.pk,
                transaction_id__in=month_transaction_ids,
            ).values('account_id').annotate(total=Sum('amount'))
        }

        budgets_list = list(budgets)
        budget_count = len(budgets_list)
        parent_runs = _compute_run_lengths(
            budgets_list,
            lambda b: b.account.parent_id if b.account and b.account.parent_id else None,
        )
        opt_runs = _compute_run_lengths(
            budgets_list,
            lambda b: (b.account.parent_id if b.account else None, b.account_opt) if b.account_opt else None,
        )

        for row, budget in enumerate(budgets_list):
            row_num += 1

            co_budget_month = month_amount_by_account.get(budget.account_id, 0)
            calc_budget = (budget.revised_budget or budget.budget if is_revised else budget.budget) or 0
            co_budget_total = total_amount_by_account.get(budget.account_id, 0)

            for col in range(9):
                if col == 0 and row == 0:
                    _write_or_merge_range(worksheet, row_num, col, row_num + budget_count - 1, col, '사업비', center_format)
                if col == 1:
                    if row in parent_runs:
                        parent_name = _clean_cell(budget.account.parent.name if budget.account and budget.account.parent else '')
                        _write_or_merge_range(
                            worksheet, row_num, col, row_num + parent_runs[row] - 1, col, parent_name, center_format
                        )
                if col == 2:
                    if budget.account_opt:
                        if row in opt_runs:
                            _write_or_merge_range(
                                worksheet, row_num, col, row_num + opt_runs[row] - 1, col,
                                _clean_cell(budget.account_opt), left_format
                            )
                    else:
                        account_name = _clean_cell(budget.account.name if budget.account else '')
                        worksheet.merge_range(row_num, col, row_num, col + 1, account_name, left_format)
                if col == 3:
                    if budget.account_opt:
                        worksheet.write(row_num, col, _clean_cell(budget.account.name if budget.account else ''), left_format)
                if col == 4:
                    worksheet.write(row_num, col, calc_budget, number_format)
                if col == 5:
                    worksheet.write(row_num, col, co_budget_total - co_budget_month, number_format)
                if col == 6:
                    worksheet.write(row_num, col, co_budget_month, number_format)
                if col == 7:
                    worksheet.write(row_num, col, co_budget_total, number_format)
                if col == 8:
                    worksheet.write(row_num, col, calc_budget - co_budget_total, number_format)

        row_num += 1
        sum_format = self.create_sum_format(workbook)
        worksheet.merge_range(row_num, 0, row_num, 3, '합 계', sum_format)

        if budget_count > 0:
            data_start_row = 4
            data_end_row = row_num
            worksheet.write_formula(row_num, 4, f'=SUM(E{data_start_row}:E{data_end_row})', sum_format)
            worksheet.write_formula(row_num, 5, f'=SUM(F{data_start_row}:F{data_end_row})', sum_format)
            worksheet.write_formula(row_num, 6, f'=SUM(G{data_start_row}:G{data_end_row})', sum_format)
            worksheet.write_formula(row_num, 7, f'=SUM(H{data_start_row}:H{data_end_row})', sum_format)
            worksheet.write_formula(row_num, 8, f'=SUM(I{data_start_row}:I{data_end_row})', sum_format)
        else:
            for col_i in range(4, 9):
                worksheet.write(row_num, col_i, 0, sum_format)

        filename = request.GET.get('filename')
        filename = f'{filename}-{date}' if filename else f'budget_status-{date}'
        return ExcelExportMixin.create_response(output, workbook, filename)

    @staticmethod
    def get_sub_title(project, sub, parent_pk):
        """ledger 기반: account.parent_id 사용"""
        return ProjectOutBudget.objects.filter(
            project=project,
            account_opt=sub,
            account__parent_id=parent_pk
        ).order_by('account').values_list()


class ExportLedgerCashFlowForm(ExcelExportMixin):
    """프로젝트 자금집행 내역 반영 캐시 플로우 폼"""

    def get(self, request):
        project = _get_authorized_project(request)
        date_obj, date, err_resp = _parse_date_param(request, 'date')
        if err_resp:
            return err_resp
        revised = request.GET.get('revised')
        is_revised = int(revised) if revised in ('0', '1') else 0

        output, workbook, worksheet = self.create_workbook('캐시_플로우_폼')

        title_format = self.create_title_format(workbook)
        h_format = self.create_header_format(workbook)
        number_format = self.create_number_format(workbook)
        center_format = self.create_center_format(workbook)
        left_format = self.create_left_format(workbook)
        sum_format = self.create_sum_format(workbook)

        monthly_aggr_start = project.monthly_aggr_start_date
        construction_start = project.construction_start_date
        construction_months = project.construction_period_months
        buffer_months = 5

        cumulative_end_date = monthly_aggr_start - relativedelta(days=1)
        monthly_start_date = monthly_aggr_start
        monthly_start_year = monthly_start_date.year
        monthly_start_month = monthly_start_date.month

        end_date = construction_start + relativedelta(months=construction_months + buffer_months)
        monthly_end_year = end_date.year
        monthly_end_month = end_date.month

        months = []
        current_year, current_month = monthly_start_year, monthly_start_month
        while (current_year, current_month) <= (monthly_end_year, monthly_end_month):
            months.append((current_year, current_month))
            current_month += 1
            if current_month > 12:
                current_month = 1
                current_year += 1

        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.write(row_num, 0, _clean_cell(str(project) + ' 월별 자금집행 현황'), title_format)
        row_num += 1

        worksheet.set_row(row_num, 18)
        worksheet.write(row_num, len(months) + 6, date + ' 현재', workbook.add_format({'align': 'right'}))
        row_num += 1

        worksheet.set_column(0, 0, 10)
        worksheet.write(row_num, 0, '대분류', h_format)
        worksheet.set_column(1, 1, 12)
        worksheet.write(row_num, 1, '중분류', h_format)
        worksheet.set_column(2, 2, 18)
        worksheet.write(row_num, 2, '소분류', h_format)
        worksheet.set_column(3, 3, 15)
        budget_str = '현황 예산' if is_revised else '기초 예산'
        worksheet.write(row_num, 3, budget_str, h_format)

        worksheet.set_column(4, 4, 15)
        cumulative_label = f"{cumulative_end_date.strftime('%Y-%m-%d')} 이전 누계"
        worksheet.write(row_num, 4, cumulative_label, h_format)

        for idx, (year, month) in enumerate(months):
            col = 5 + idx
            worksheet.set_column(col, col, 12)
            worksheet.write(row_num, col, f'{year}-{month:02d}', h_format)

        total_col = 5 + len(months)
        remaining_col = total_col + 1
        worksheet.set_column(total_col, total_col, 15)
        worksheet.write(row_num, total_col, '집행금액 합계', h_format)
        worksheet.set_column(remaining_col, remaining_col, 15)
        worksheet.write(row_num, remaining_col, '미집행금액', h_format)

        budgets = ProjectOutBudget.objects.filter(
            project=project,
            account__isnull=False,
            account__depth=2,
            account__category='expense',
            account__is_category_only=False
        ).select_related('account', 'account__parent').order_by('order', 'id')

        cumulative_transaction_ids = ProjectBankTransaction.objects.filter(
            project_id=project.pk,
            sort_id=2,
            deal_date__lte=cumulative_end_date
        ).values_list('transaction_id', flat=True)

        cumulative_data = ProjectAccountingEntry.objects.filter(
            project_id=project.pk,
            transaction_id__in=cumulative_transaction_ids
        ).values('account_id').annotate(total=Sum('amount'))

        cumulative_dict = {item['account_id']: item['total'] or 0 for item in cumulative_data}

        last_day_of_end_month = calendar.monthrange(monthly_end_year, monthly_end_month)[1]
        monthly_end_date_obj = datetime.date(monthly_end_year, monthly_end_month, last_day_of_end_month)
        monthly_transaction_ids = ProjectBankTransaction.objects.filter(
            project_id=project.pk,
            sort_id=2,
            deal_date__gte=monthly_start_date,
            deal_date__lte=monthly_end_date_obj
        ).values_list('transaction_id', flat=True)

        bank_transactions_with_dates = ProjectBankTransaction.objects.filter(
            project_id=project.pk,
            transaction_id__in=monthly_transaction_ids
        ).values('transaction_id', 'deal_date')

        transaction_date_map = {t['transaction_id']: t['deal_date'] for t in bank_transactions_with_dates}

        monthly_accounting_entries = ProjectAccountingEntry.objects.filter(
            project_id=project.pk,
            transaction_id__in=monthly_transaction_ids
        ).values('account_id', 'transaction_id', 'amount')

        monthly_dict = defaultdict(int)
        for entry in monthly_accounting_entries:
            deal_date = transaction_date_map.get(entry['transaction_id'])
            if deal_date:
                monthly_dict[(entry['account_id'], deal_date.year, deal_date.month)] += entry['amount'] or 0

        total_budget = 0
        total_cumulative = 0
        total_monthly = [0] * len(months)

        budgets_list = list(budgets)
        budget_count = len(budgets_list)
        parent_runs = _compute_run_lengths(
            budgets_list,
            lambda b: b.account.parent_id if b.account and b.account.parent_id else None,
        )

        for row_idx, budget in enumerate(budgets_list):
            row_num += 1

            calc_budget = (budget.revised_budget or budget.budget if is_revised else budget.budget) or 0
            total_budget += calc_budget

            cumulative_amount = cumulative_dict.get(budget.account_id, 0)
            total_cumulative += cumulative_amount

            monthly_amounts = [monthly_dict.get((budget.account_id, year, month), 0) for year, month in months]
            for idx, amount in enumerate(monthly_amounts):
                total_monthly[idx] += amount

            if row_idx == 0:
                _write_or_merge_range(worksheet, row_num, 0, row_num + budget_count - 1, 0, '사업비', center_format)

            if row_idx in parent_runs:
                parent_name = _clean_cell(budget.account.parent.name if budget.account and budget.account.parent else '')
                _write_or_merge_range(
                    worksheet, row_num, 1, row_num + parent_runs[row_idx] - 1, 1, parent_name, center_format
                )

            worksheet.write(row_num, 2, _clean_cell(budget.account.name if budget.account else ''), left_format)
            worksheet.write(row_num, 3, calc_budget, number_format)
            worksheet.write(row_num, 4, cumulative_amount, number_format)

            for idx, amount in enumerate(monthly_amounts):
                worksheet.write(row_num, 5 + idx, amount, number_format)

            total_col = 5 + len(months)
            first_col = 'E'
            last_col = self.get_excel_column(total_col - 1)
            worksheet.write_formula(row_num, total_col, f'=SUM({first_col}{row_num + 1}:{last_col}{row_num + 1})',
                                    number_format)

            remaining_col = total_col + 1
            budget_col = 'D'
            total_col_letter = self.get_excel_column(total_col)
            worksheet.write_formula(row_num, remaining_col,
                                    f'={budget_col}{row_num + 1}-{total_col_letter}{row_num + 1}', number_format)

        row_num += 1

        worksheet.merge_range(row_num, 0, row_num, 2, '합 계', sum_format)
        worksheet.write(row_num, 3, total_budget, sum_format)
        worksheet.write(row_num, 4, total_cumulative, sum_format)

        for idx, total in enumerate(total_monthly):
            worksheet.write(row_num, 5 + idx, total, sum_format)

        total_col = 5 + len(months)
        remaining_col = total_col + 1
        first_col = 'E'
        last_col = self.get_excel_column(total_col - 1)
        worksheet.write_formula(row_num, total_col,
                                f'=SUM({first_col}{row_num + 1}:{last_col}{row_num + 1})',
                                sum_format)

        budget_col = 'D'
        total_col_letter = self.get_excel_column(total_col)
        worksheet.write_formula(row_num, remaining_col,
                                f'={budget_col}{row_num + 1}-{total_col_letter}{row_num + 1}',
                                sum_format)

        filename = request.GET.get('filename')
        filename = f'{filename}-{date}' if filename else f'{str(project)}-cash-flow-form-{date}'
        return ExcelExportMixin.create_response(output, workbook, filename)

    @staticmethod
    def get_excel_column(col_num):
        """Convert zero-indexed column number to Excel column letter (0 -> A, 25 -> Z, 26 -> AA, etc.)"""
        result = ""
        while col_num >= 0:
            result = chr(col_num % 26 + 65) + result
            col_num = col_num // 26 - 1
        return result

    @staticmethod
    def get_sub_title(project, sub, parent_pk):
        """ledger 기반: account.parent_id 사용"""
        return ProjectOutBudget.objects.filter(
            project=project,
            account_opt=sub,
            account__parent_id=parent_pk
        ).order_by('account').values_list()


def export_pro_transaction_xls(request):
    """프로젝트별 입출금 내역 (xlsxwriter constant_memory 스트리밍 .xlsx 변환)"""
    project = _get_authorized_project(request)
    pro_name = project.name

    obj_list = list(
        get_project_transactions(request.GET, user=request.user)
        .filter(project_id=project.pk)
        .order_by('deal_date', 'created_at')
    )
    prefetch_project_transactions(obj_list, request.GET)

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False) as tf:
            tmp_path = tf.name

        wb = xlsxwriter.Workbook(
            tmp_path,
            {
                'constant_memory': True,
                'strings_to_formulas': False,
                'strings_to_urls': False,
            },
        )
        ws = wb.add_worksheet('프로젝트_입출금_내역')
        styles = _create_streaming_tx_styles(wb)

        col_widths = [14, 18, 24, 28, 16, 16, 24, 20, 16, 16]
        for col_idx, width in enumerate(col_widths):
            ws.set_column(col_idx, col_idx, width)

        ws.set_row(0, 32)
        ws.write_string(0, 0, _clean_cell(pro_name + ' 입출금 내역'), styles['title'])

        columns = ['일시', '메모', '계좌', '적요', '입금액', '출금액', '계정', '거래처', '분류금액', '증빙']
        for col_num, col_name in enumerate(columns):
            ws.write_string(1, col_num, col_name, styles['header'])

        row_num = 1
        f_date = styles['date']
        f_def = styles['default']
        f_amt = styles['amount']

        for trans in obj_list:
            entries = getattr(trans, 'prefetched_accounting_entries', ())
            deal_str = trans.deal_date.strftime('%Y-%m-%d')
            note_val = _clean_cell(trans.note)
            bank_alias = _clean_cell(trans.bank_account.alias_name if trans.bank_account else '')
            content_val = _clean_cell(trans.content)
            in_amt = trans.amount if trans.sort_id == 1 else 0
            out_amt = trans.amount if trans.sort_id == 2 else 0

            if not entries:
                row_num += 1
                ws.write_string(row_num, 0, deal_str, f_date)
                ws.write_string(row_num, 1, note_val, f_def)
                ws.write_string(row_num, 2, bank_alias, f_def)
                ws.write_string(row_num, 3, content_val, f_def)
                ws.write_number(row_num, 4, in_amt, f_amt)
                ws.write_number(row_num, 5, out_amt, f_amt)
                for col_i in range(6, 10):
                    ws.write_blank(row_num, col_i, None, f_def)
            else:
                for i, acc_entry in enumerate(entries):
                    row_num += 1
                    if i == 0:
                        ws.write_string(row_num, 0, deal_str, f_date)
                        ws.write_string(row_num, 1, note_val, f_def)
                        ws.write_string(row_num, 2, bank_alias, f_def)
                        ws.write_string(row_num, 3, content_val, f_def)
                        ws.write_number(row_num, 4, in_amt, f_amt)
                        ws.write_number(row_num, 5, out_amt, f_amt)
                    else:
                        for col_i in range(6):
                            ws.write_blank(row_num, col_i, None, f_def)

                    ws.write_string(row_num, 6, _clean_cell(acc_entry.account.name if acc_entry.account else ''), f_def)
                    ws.write_string(row_num, 7, _clean_cell(acc_entry.trader), f_def)
                    ws.write_number(row_num, 8, acc_entry.amount or 0, f_amt)
                    ws.write_string(row_num, 9, _clean_cell(acc_entry.get_evidence_type_display()), f_def)

        wb.close()
        with open(tmp_path, 'rb') as fp:
            data = fp.read()
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    response = HttpResponse(
        data,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = ExcelExportMixin.build_content_disposition(
        request.GET.get('filename'),
        default=f'pro_transaction-{_get_today_str()}',
        ext='.xlsx',
    )
    return response


class ExportCompanyTransactions(ExcelExportMixin):
    """본사 입출금 내역 엑셀 내보내기 (CBV)"""

    def get(self, request, *args, **kwargs):
        return export_com_transaction_xls(request)


class ExportProjectTransactions(ExcelExportMixin):
    """프로젝트별 입출금 내역 엑셀 내보내기 (CBV)"""

    def get(self, request, *args, **kwargs):
        return export_pro_transaction_xls(request)


class ExportCompanyMonthlySummary(ExcelExportMixin):
    """본사 월별 자금 집계 엑셀 내보내기 (수입/지출 집계, 전월·당월·증감·누계)"""

    def get(self, request):
        company = _get_authorized_company(request)
        com_name = company.name.replace('주식회사 ', '(주)')
        raw_from = request.GET.get('from_date')
        raw_to = request.GET.get('to_date')
        if raw_from and raw_to:
            try:
                from_date = datetime.date.fromisoformat(str(raw_from).strip())
                to_date = datetime.date.fromisoformat(str(raw_to).strip())
            except (ValueError, TypeError):
                return HttpResponse(
                    'from_date 및 to_date는 YYYY-MM-DD 형식이어야 합니다.',
                    status=400,
                    content_type='text/plain; charset=utf-8',
                )
        else:
            from_date = to_date = timezone.localdate()

        try:
            data = build_company_monthly_summary(company.pk, from_date, to_date)
        except ValueError:
            logger.warning(
                'Failed to build company monthly summary. company_id=%s from_date=%s to_date=%s',
                company.pk, from_date, to_date,
                exc_info=True,
            )
            return HttpResponse(
                '요청한 기간의 월별 집계를 생성할 수 없습니다.',
                status=400,
                content_type='text/plain; charset=utf-8',
            )

        output, workbook, worksheet = self.create_workbook('월별_자금집계')
        title_format = self.create_title_format(workbook)
        h_format = self.create_header_format(workbook)
        number_format = self.create_number_format(workbook)
        left_format = self.create_left_format(workbook)
        sum_format = self.create_sum_format(workbook)

        worksheet.set_column(0, 0, 22)
        worksheet.set_column(1, 1, 28)
        worksheet.set_column(2, 5, 18)

        row = 0
        worksheet.set_row(row, 50)
        worksheet.write(row, 0, _clean_cell(f'{com_name} 월별 자금 집계 [{data["from_date"]} ~ {data["to_date"]}]'), title_format)
        row += 1
        worksheet.write(row, 5, '(단위: 원)', workbook.add_format({'align': 'right'}))
        row += 1
        for col, head in enumerate(('구분', '계정과목', '전월 동기', '당월', '전월 대비', '당해 누계')):
            worksheet.write(row, col, head, h_format)

        def write_amounts(r, amounts, fmt):
            worksheet.write(r, 2, amounts['prev'], fmt)
            worksheet.write(r, 3, amounts['cur'], fmt)
            worksheet.write(r, 4, amounts['cur'] - amounts['prev'], fmt)
            worksheet.write(r, 5, amounts['ytd'], fmt)

        def write_block(title, groups, total):
            nonlocal row
            for group in groups:
                for item in group['rows']:
                    row += 1
                    worksheet.write(row, 0, _clean_cell(f'{title} > {group["name"]}'), left_format)
                    worksheet.write(row, 1, _clean_cell(item['name']), left_format)
                    write_amounts(row, item, number_format)
            row += 1
            worksheet.merge_range(row, 0, row, 1, f'{title} 계', sum_format)
            write_amounts(row, total, sum_format)

        def write_single(title, amounts, fmt=None):
            nonlocal row
            row += 1
            worksheet.merge_range(row, 0, row, 1, title, fmt or left_format)
            write_amounts(row, amounts, fmt or number_format)

        income, expense = data['income'], data['expense']
        write_block('수익', income['revenue']['groups'], income['revenue']['total'])
        write_block('기타 수입', income['other']['groups'], income['other']['total'])
        write_single('미분류 입금', data['unclassified']['in'])
        write_single('수입 합계', income['total'], sum_format)
        write_block('비용', expense['cost']['groups'], expense['cost']['total'])
        write_block('기타 지출', expense['other']['groups'], expense['other']['total'])
        write_single('미분류 출금', data['unclassified']['out'])
        write_single('지출 합계', expense['total'], sum_format)
        write_single('영업수지 (수익 - 비용)', data['operating_net'], sum_format)
        write_single('순증감 (수입 - 지출)', data['net'], sum_format)
        write_single('[참고] 내부 대체 입금', data['transfer']['in'])
        write_single('[참고] 내부 대체 출금', data['transfer']['out'])
        write_single('[참고] 거래취소 입금', data['cancel']['in'])
        write_single('[참고] 거래취소 출금', data['cancel']['out'])

        row += 2
        worksheet.merge_range(row, 0, row, 1, '기초 잔고', left_format)
        worksheet.write(row, 3, data['opening_balance'], number_format)
        row += 1
        worksheet.merge_range(row, 0, row, 1, '기말 잔고', sum_format)
        worksheet.write(row, 3, data['closing_balance'], sum_format)

        if data['affiliates']:
            row += 2
            for col, head in enumerate(('관계회사/프로젝트', '구분', '대여', '회수', '차입', '상환')):
                worksheet.write(row, col, head, h_format)
            worksheet.write(row, 6, '당월 순유출입', h_format)
            worksheet.set_column(6, 6, 18)
            for aff in data['affiliates']:
                row += 1
                cur = aff['cur']
                worksheet.write(row, 0, _clean_cell(aff['label']), left_format)
                worksheet.write(row, 1, '관계회사' if aff['sort'] == 'company' else '프로젝트', left_format)
                worksheet.write(row, 2, cur['lend'], number_format)
                worksheet.write(row, 3, cur['collect'], number_format)
                worksheet.write(row, 4, cur['borrow'], number_format)
                worksheet.write(row, 5, cur['repay'], number_format)
                worksheet.write(row, 6, cur['net'], number_format)

        filename = request.GET.get('filename') or '본사_월별자금집계'
        return ExcelExportMixin.create_response(output, workbook, f'{filename}-{data["to_date"]}')
