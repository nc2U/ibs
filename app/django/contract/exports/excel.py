"""
Contract Excel Export Views

계약 관련 Excel 내보내기 뷰들
"""
import datetime

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Q, Max, OuterRef, Subquery, Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.utils import timezone

from _excel.mixins import ExcelExportMixin
from _utils.rrn_crypto import decrypt_rrn, get_client_ip
from apiV1.permissions._utils import get_project_ids_with_permission, is_project_locked
from contract.models import Contract, Succession, ContractorRelease, ContractorAddress, ContractorSensitiveAccessLog
from items.models import HouseUnit, BuildingUnit
from project.models import Project


def get_today_str() -> str:
    return timezone.localdate().strftime('%Y-%m-%d')


class ContractExportMixin(ExcelExportMixin):
    """
    계약 관련 Excel 내보내기 공통 믹스인
    - 프로젝트 ID 파라미터 유효성 검증 (누락 시 400, 존재하지 않거나 잘못된 형식 시 404)
    - 멀티테넌트 데이터 접근 권한 검증 (슈퍼유저 또는 work_manager가 아닌 경우 contract.read 권한 확인, 불일치 시 403)
    """

    def get_project_or_error(self, request, required_perm: str = 'contract.read'):
        user = getattr(request, 'user', None)
        if user is not None:
            if not user.is_authenticated:
                return None, HttpResponse("로그인이 필요합니다.", status=401, content_type='text/plain; charset=utf-8')

        project_id = request.GET.get('project')
        if not project_id:
            return None, HttpResponse("프로젝트 ID('project') 파라미터가 필요합니다.", status=400, content_type='text/plain; charset=utf-8')

        try:
            project = Project.objects.select_related('issue_project').get(pk=project_id)
        except (Project.DoesNotExist, ValueError):
            return None, HttpResponse("존재하지 않거나 유효하지 않은 프로젝트 ID입니다.", status=404, content_type='text/plain; charset=utf-8')

        if is_project_locked(getattr(project, 'issue_project', None)):
            return None, HttpResponse("잠금 보관된 프로젝트의 데이터는 내보낼 수 없습니다.", status=403, content_type='text/plain; charset=utf-8')

        if user is not None and user.is_authenticated and not (user.is_superuser or getattr(user, 'work_manager', False)):
            allowed_project_ids = get_project_ids_with_permission(user, required_perm)
            if project.pk not in allowed_project_ids:
                return None, HttpResponse("해당 프로젝트의 데이터를 내보낼 권한이 없습니다.", status=403, content_type='text/plain; charset=utf-8')

        return project, None


class ExportContracts(ContractExportMixin):
    """계약자 리스트"""

    def get(self, request):
        project, err_response = self.get_project_or_error(request)
        if err_response:
            return err_response

        # 컬럼 파라미터 처리 (누락되거나 형식 오류/범위 밖 인덱스 시 기본 컬럼 1~14 적용하여 500 방지)
        col_param = request.GET.get('col')
        if col_param:
            try:
                cols = sorted({n for n in map(int, col_param.split('-')) if 1 <= n <= 28})
                if not cols:
                    cols = list(range(1, 15))
            except (ValueError, TypeError):
                cols = list(range(1, 15))
        else:
            cols = list(range(1, 15))

        # 워크북 생성
        status = request.GET.get('status')
        t_name = '계약' if status == '2' else '청약'
        output, workbook, worksheet = self.create_workbook(f'{t_name}목록_정보')

        # 포맷 생성
        title_format = self.create_title_format(workbook)
        h_format = self.create_header_format(workbook)
        body_format = {
            'border': True,
            'valign': 'vcenter',
            'num_format': '#,##0',
            'align': 'center',
        }

        # 1. Title
        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.merge_range(row_num, 0, row_num, len(cols), str(project) + f' {t_name}자 리스트', title_format)

        # 2. Pre Header - Date
        today_str = get_today_str()
        row_num = 1
        worksheet.set_row(row_num, 18)
        worksheet.write(row_num, len(cols), today_str + ' 현재', workbook.add_format({'align': 'right'}))

        # 3. Header
        row_num = 2
        worksheet.set_row(row_num, 23, workbook.add_format({'bold': True}))

        # title_list
        header_src = [[],
                      ['일련번호', 'serial_number', 10],
                      ['등록상태', 'contractor__qualification', 8],
                      ['차수', 'order_group__name', 10],
                      ['타입', 'unit_type__name', 7],
                      [f'{t_name}자', 'contractor__name', 10],
                      ['동', 'key_unit__houseunit__building_unit__name', 7],
                      ['호수', 'key_unit__houseunit__name', 7],
                      [f'가입{t_name}일', 'contractor__contract_date', 12],
                      [f'공급계약일', 'sup_cont_date', 12],
                      ['건물가', 'contractor__contract__contractprice__price_build', 12],
                      ['대지가', 'contractor__contract__contractprice__price_land', 12],
                      ['부가세', 'contractor__contract__contractprice__price_tax', 11],
                      ['공급가액', 'contractor__contract__contractprice__price', 12],
                      ['납입금합계', '', 12],
                      ['생년월일', 'contractor__birth_date', 12],
                      ['연락처[1]', 'contractor__contractorcontact__cell_phone', 14],
                      ['연락처[2]', 'contractor__contractorcontact__home_phone', 14],
                      ['연락처[3]', 'contractor__contractorcontact__other_phone', 14],
                      ['이메일', 'contractor__contractorcontact__email', 15],
                      ['주소[등본]', 'contractor__addresses__id_zipcode', 7],
                      ['', 'contractor__addresses__id_address1', 35],
                      ['', 'contractor__addresses__id_address2', 20],
                      ['', 'contractor__addresses__id_address3', 40],
                      ['주소[우편]', 'contractor__addresses__dm_zipcode', 7],
                      ['', 'contractor__addresses__dm_address1', 35],
                      ['', 'contractor__addresses__dm_address2', 20],
                      ['', 'contractor__addresses__dm_address3', 40],
                      ['비고', 'contractor__note', 45]]

        titles = ['No']
        params = ['pk']
        widths = [7]

        for n in cols:  # 요청된 컬럼 개수 만큼 반복 (1-2-3... -> i)
            titles.append(header_src[n][0])  # 일련번호
            params.append(header_src[n][1])  # serial_number
            widths.append(header_src[n][2])  # 10

        while '' in params:
            params.remove('')

        # Adjust the column width.
        for i, cw in enumerate(widths):  # 각 컬럼 넙이 세팅
            worksheet.set_column(i, i, cw)

        # Write header (병합 중첩 방지를 위해 연속된 빈 하위 헤더만 병합)
        merged_end = -1
        for col_num, col in enumerate(titles):  # 헤더 줄 제목 세팅
            if col_num <= merged_end:
                continue
            if '주소' in col:
                end_col = col_num
                while end_col + 1 < len(titles) and end_col + 1 <= col_num + 3 and titles[end_col + 1] == '':
                    end_col += 1
                if end_col > col_num:
                    worksheet.merge_range(row_num, col_num, row_num, end_col, titles[col_num], h_format)
                    merged_end = end_col
                else:
                    worksheet.write(row_num, col_num, titles[col_num], h_format)
            else:
                worksheet.write(row_num, col_num, titles[col_num], h_format)

        # 4. Body

        # Turn off some warnings:
        worksheet.ignore_errors({'number_stored_as_text': 'B:Y'})

        # ----------------- get_queryset start ----------------- #
        # Get some data to write to the spreadsheet.
        # Use select_related to optimize and ensure we get the current address
        status = request.GET.get('status')
        group = request.GET.get('group')
        unit_type = request.GET.get('type')
        dong = request.GET.get('dong')
        is_null = request.GET.get('is_null')
        quali = request.GET.get('quali')
        change_type = request.GET.get('change_type')
        sup = request.GET.get('sup')
        completed = request.GET.get('completed')
        sdate = request.GET.get('sdate')
        edate = request.GET.get('edate')
        q = request.GET.get('q')

        # status='2'(계약) 탭 선택 시 '3'(변경처리중)도 유효한 계약자이므로 함께 포함
        # is_contract 파라미터 우선: True → status__in=['2','3'], False → status='1'
        is_contract_str = request.GET.get('is_contract')
        if is_contract_str is not None:
            if is_contract_str.lower() == 'true':
                base_status_filter = {'contractor__status__in': ['2', '3']}
            else:
                base_status_filter = {'contractor__status': '1'}
        elif status == '2':
            base_status_filter = {'contractor__status__in': ['2', '3']}
        elif status:
            base_status_filter = {'contractor__status': status}
        else:
            base_status_filter = {}

        queryset = Contract.objects.filter(project=project,
                                           is_active=True,
                                           **base_status_filter).select_related(
            'contractor'
        ).order_by('contractor__contract_date')

        for param_name, raw_val in (('group', group), ('type', unit_type), ('dong', dong)):
            if raw_val:
                try:
                    int(raw_val)
                except (ValueError, TypeError):
                    return HttpResponse(
                        f"유효하지 않은 '{param_name}' 파라미터입니다.",
                        status=400,
                        content_type='text/plain; charset=utf-8',
                    )
        for param_name, raw_date in (('sdate', sdate), ('edate', edate)):
            if raw_date:
                try:
                    datetime.date.fromisoformat(str(raw_date).strip())
                except (ValueError, TypeError):
                    return HttpResponse(
                        f"유효하지 않은 '{param_name}' 날짜 형식입니다 (YYYY-MM-DD).",
                        status=400,
                        content_type='text/plain; charset=utf-8',
                    )

        queryset = queryset.filter(order_group=int(group)) if group else queryset
        queryset = queryset.filter(unit_type=int(unit_type)) if unit_type else queryset
        queryset = queryset.filter(key_unit__houseunit__building_unit=int(dong)) if dong else queryset
        null_qry = True if is_null == '1' else False
        queryset = queryset.filter(key_unit__houseunit__isnull=null_qry) if is_null else queryset
        queryset = queryset.filter(contractor__qualification=quali) if quali else queryset
        queryset = queryset.filter(contractor__change_type=change_type) if change_type else queryset
        sup_qry = True if sup == 'true' else False
        queryset = queryset.filter(is_sup_cont=sup_qry) if sup else queryset
        if completed is not None and completed != '':
            queryset = queryset.filter(is_completed=(completed.lower() in ('true', '1')))
        queryset = queryset.filter(contractor__contract_date__gte=sdate) if sdate else queryset
        queryset = queryset.filter(contractor__contract_date__lte=edate) if edate else queryset
        queryset = queryset.filter(
            Q(serial_number__icontains=q) |
            Q(contractor__name__icontains=q) |
            Q(contractor__note__icontains=q) |
            Q(contractor__contractorcontact__cell_phone__icontains=q)).distinct() if q else queryset

        order_qry = request.GET.get('order')
        order_list = ['-created', 'created', '-contractor__contract_date',
                      'contractor__contract_date', '-serial_number',
                      'serial_number', '-contractor__name', 'contractor__name']
        if order_qry is not None and order_qry != '':
            try:
                order_idx = int(order_qry)
                if 0 <= order_idx < len(order_list):
                    queryset = queryset.order_by(order_list[order_idx])
            except (ValueError, TypeError):
                pass

        # ----------------- get_queryset finish ----------------- #
        # Use annotations to get current address fields

        # Annotate with current address fields using Subquery
        current_address_subquery = ContractorAddress.objects.filter(
            contractor=OuterRef('contractor'),
            is_current=True
        )

        queryset = queryset.annotate(
            current_id_zipcode=Subquery(current_address_subquery.values('id_zipcode')[:1]),
            current_id_address1=Subquery(current_address_subquery.values('id_address1')[:1]),
            current_id_address2=Subquery(current_address_subquery.values('id_address2')[:1]),
            current_id_address3=Subquery(current_address_subquery.values('id_address3')[:1]),
            current_dm_zipcode=Subquery(current_address_subquery.values('dm_zipcode')[:1]),
            current_dm_address1=Subquery(current_address_subquery.values('dm_address1')[:1]),
            current_dm_address2=Subquery(current_address_subquery.values('dm_address2')[:1]),
            current_dm_address3=Subquery(current_address_subquery.values('dm_address3')[:1]),
        )

        # Replace address field references with annotated fields
        updated_params = []
        for param in params:
            if param == 'contractor__addresses__id_zipcode':
                updated_params.append('current_id_zipcode')
            elif param == 'contractor__addresses__id_address1':
                updated_params.append('current_id_address1')
            elif param == 'contractor__addresses__id_address2':
                updated_params.append('current_id_address2')
            elif param == 'contractor__addresses__id_address3':
                updated_params.append('current_id_address3')
            elif param == 'contractor__addresses__dm_zipcode':
                updated_params.append('current_dm_zipcode')
            elif param == 'contractor__addresses__dm_address1':
                updated_params.append('current_dm_address1')
            elif param == 'contractor__addresses__dm_address2':
                updated_params.append('current_dm_address2')
            elif param == 'contractor__addresses__dm_address3':
                updated_params.append('current_dm_address3')
            else:
                updated_params.append(param)

        data = queryset.values_list(*updated_params)

        is_date = []  # ('생년월일', '계약일자')
        is_left = []  # ('주소', '비고')
        is_num = []  # ('공급가액', '납입금합계', '회당계약금', '회당중도금', '회장잔금')
        reg_col = None  # ('등록상태',)
        sum_col = None  # 납입금합계 컬럼 위치

        # Write body
        for col_num, title in enumerate(titles):
            if title in ('생년월일', f'가입{t_name}일', '공급계약일'):
                is_date.append(col_num)
            if title == '등록상태':
                reg_col = col_num
            if title in ('건물가', '대지가', '부가세', '공급가액', '납입금합계', '회당계약금', '회당중도금', '회당잔금'):
                is_num.append(col_num)
                if title == '납입금합계':
                    sum_col = col_num
            if title in ('', '비고'):
                is_left.append(col_num)

        paid_map = {}
        if sum_col is not None:
            from payment.models import ContractPayment
            contract_ids = [r[0] for r in data]
            if contract_ids:
                paid_qs = ContractPayment.objects.valid_payments().filter(
                    contract_id__in=contract_ids
                ).values('contract_id').annotate(
                    total_paid=Sum('accounting_entry__amount')
                )
                paid_map = {p['contract_id']: (p['total_paid'] or 0) for p in paid_qs}

        quali_str = {'1': '일반분양', '2': '미인가', '3': '인가', '4': '부적격', }

        fmt_center_num = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'center', 'num_format': '#,##0'})
        fmt_currency = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'right', 'num_format': 41})
        fmt_left = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'left', 'num_format': '@'})
        fmt_date = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'center', 'num_format': 'yyyy-mm-dd'})
        fmt_center_text = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'center', 'num_format': '@'})

        for i, row in enumerate(data):
            row_num += 1
            row = list(row)

            if sum_col is not None:
                paid_sum = paid_map.get(row[0], 0)
                row.insert(sum_col, paid_sum)  # 순서 삽입

            row[0] = i + 1  # pk 대신 순서 삽입

            for col_num, cell_data in enumerate(row):
                if col_num == 0:
                    bf = fmt_center_num
                elif col_num in is_num:
                    bf = fmt_currency
                elif col_num in is_left:
                    bf = fmt_left
                elif col_num in is_date:
                    bf = fmt_date
                else:
                    bf = fmt_center_text

                # 인가 여부 데이터 치환
                cell_value = quali_str.get(cell_data, '') if reg_col == col_num else cell_data
                worksheet.write(row_num, col_num, cell_value, bf)

        # Close the workbook before sending the data.
        workbook.close()

        # Rewind the buffer.
        output.seek(0)

        # Set up the Http response.
        filename = request.GET.get('filename') or 'contracts'
        filename = f'{filename}-{today_str}'
        return self.create_response(output, workbook, filename)


class ExportSuccessions(ContractExportMixin):
    """권리의무승계 리스트"""

    def get(self, request):
        project, err_response = self.get_project_or_error(request)
        if err_response:
            return err_response

        # 워크북 생성
        output, workbook, worksheet = self.create_workbook('권리의무승계_목록')

        # 포맷 생성
        title_format = self.create_title_format(workbook)
        h_format = self.create_header_format(workbook)
        body_format = {
            'border': True,
            'valign': 'vcenter',
            'num_format': 'yyyy-mm-dd'
        }

        # title_list
        header_src = [[],
                      ['계약 정보', 'contract', 15],
                      ['양도계약자', 'seller', 13],
                      ['양수계약자', 'buyer', 13],
                      ['승계신청일', 'apply_date', 15],
                      ['매매계약일', 'trading_date', 15],
                      ['변경인가일', 'approval_date', 15],
                      ['상태', 'status', 13],
                      ['비고', 'note', 45]]

        # 1. Title
        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.merge_range(row_num, 0, row_num, len(header_src) - 1, str(project) + ' 권리의무승계 목록', title_format)

        # 2. Pre Header - Date
        today_str = get_today_str()
        row_num = 1
        worksheet.set_row(row_num, 18)
        worksheet.write(row_num, len(header_src) - 1, today_str + ' 현재', workbook.add_format({'align': 'right'}))

        # 3. Header - 1
        row_num = 2
        worksheet.set_row(row_num, 20, workbook.add_format({'bold': True}))

        titles = ['No']  # header titles
        params = []  # ORM 추출 field
        widths = [7]  # No. 컬럼 넓이

        for ds in header_src:
            if ds:
                titles.append(ds[0])
                params.append(ds[1])
                widths.append(ds[2])

        # Adjust the column width.
        for i, col_width in enumerate(widths):
            worksheet.set_column(i, i, col_width)

        # Write header - 1
        for col_num, title in enumerate(titles):
            worksheet.write(row_num, col_num, title, h_format)

        # 4. Body
        # Get some data to write to the spreadsheet.
        obj_list = Succession.objects.filter(contract__project=project).select_related(
            'contract__project', 'seller', 'buyer'
        ).order_by('-apply_date', '-trading_date', '-id')

        # Turn off some of the warnings:
        worksheet.ignore_errors({'number_stored_as_text': 'F:G'})

        format_center_text = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'center', 'num_format': '@'})
        format_center_num = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'center', 'num_format': '#,##0'})
        format_date = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'center', 'num_format': 'yyyy-mm-dd'})
        format_left = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'left', 'num_format': '@'})

        status_dict = dict(Succession.SUCCESSION_STATUS_CHOICES)

        for i, s in enumerate(obj_list):
            row_num += 1
            row_data = [
                i + 1,
                str(s.contract),
                s.seller.name if s.seller else '',
                s.buyer.name if s.buyer else '',
                s.apply_date or '',
                s.trading_date or '',
                s.approval_date or '',
                status_dict.get(s.status, s.status),
                s.note or '',
            ]
            for col_num, cell_data in enumerate(row_data):
                if col_num == 0:
                    bf = format_center_num
                elif col_num in (4, 5, 6) and cell_data:
                    bf = format_date
                elif col_num == 8:
                    bf = format_left
                else:
                    bf = format_center_text
                worksheet.write(row_num, col_num, cell_data, bf)

        # Close the workbook before sending the data.
        workbook.close()

        # Rewind the buffer.
        output.seek(0)

        # Set up the Http response.
        filename = request.GET.get('filename') or 'successions'
        filename = f'{filename}-{today_str}'
        return self.create_response(output, workbook, filename)


class ExportReleases(ContractExportMixin):
    """해지자 리스트"""

    def get(self, request):
        project, err_response = self.get_project_or_error(request)
        if err_response:
            return err_response

        # 워크북 생성
        output, workbook, worksheet = self.create_workbook('해지자목록_정보')

        # 포맷 생성
        title_format = self.create_title_format(workbook)
        h_format = self.create_header_format(workbook)
        body_format = {
            'border': True,
            'valign': 'vcenter',
            'num_format': 'yyyy-mm-dd'
        }

        # title_list
        header_src = [[],
                      ['해지자', 'contractor__name', 10],
                      ['해지일련번호', 'serial_number_resolved', 30],
                      ['현재상태', 'status', 12],
                      ['환불(예정)금액', 'refund_amount', 15],
                      ['환불 은행', 'refund_account_bank', 15],
                      ['환불 계좌번호', 'refund_account_number', 18],
                      ['예금주', 'refund_account_depositor', 12],
                      ['해지 신청일', 'request_date', 14],
                      ['환불 처리일', 'refund_completion_date', 14],
                      ['해지 확정일', 'completion_date', 14],
                      ['비고', 'note', 45]]

        # 1. Title
        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.merge_range(row_num, 0, row_num, len(header_src) - 1, str(project) + ' 해지자 리스트', title_format)

        # 2. Pre Header - Date
        today_str = get_today_str()
        row_num = 1
        worksheet.set_row(row_num, 18)
        worksheet.write(row_num, len(header_src) - 1, today_str + ' 현재', workbook.add_format({'align': 'right'}))

        # 3. Header - 1
        row_num = 2
        worksheet.set_row(row_num, 20, workbook.add_format({'bold': True}))

        titles = ['No']  # header titles
        params = []  # ORM 추출 field
        widths = [7]  # No. 컬럼 넓이

        for ds in header_src:
            if ds:
                titles.append(ds[0])
                params.append(ds[1])
                widths.append(ds[2])

        # Adjust the column width.
        for i, col_width in enumerate(widths):
            worksheet.set_column(i, i, col_width)

        # Write header - 1
        for col_num, title in enumerate(titles):
            if col_num == 5:
                worksheet.merge_range(row_num, col_num, row_num, col_num + 2, '환불 계좌', h_format)
            elif col_num in [6, 7]:
                pass
            else:
                worksheet.write(row_num, col_num, title, h_format)

        # Write Header - 2
        row_num = 3
        for col_num, title in enumerate(titles):
            if col_num in [5, 6, 7]:
                worksheet.write(row_num, col_num, title, h_format)
            else:
                worksheet.merge_range(row_num - 1, col_num, row_num, col_num, title, h_format)

        # 4. Body
        # Get some data to write to the spreadsheet.
        queryset = ContractorRelease.objects.filter(project=project).annotate(
            serial_number_resolved=Coalesce(
                'contractor__contract__serial_number',
                'contractor__prev_contract__serial_number'
            )
        )

        data = queryset.values_list(*params)

        # Turn off some of the warnings:
        worksheet.ignore_errors({'number_stored_as_text': 'F:G'})

        fmt_center_num = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'center', 'num_format': '#,##0'})
        fmt_currency = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'right', 'num_format': 41})
        fmt_date = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'center', 'num_format': 'yyyy-mm-dd'})
        fmt_left = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'left', 'num_format': '@'})
        fmt_center_text = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'center', 'num_format': '@'})

        # Write header
        choice = dict(ContractorRelease.STATUS_CHOICES)
        for i, row in enumerate(data):
            row = list(row)
            row_num += 1
            row.insert(0, i + 1)
            for col_num, cell_data in enumerate(row):
                if col_num == 0:
                    bformat = fmt_center_num
                elif col_num == 4 and cell_data is not None:
                    bformat = fmt_currency
                elif col_num in (8, 9, 10) and cell_data:
                    bformat = fmt_date
                elif col_num == 11:
                    bformat = fmt_left
                else:
                    bformat = fmt_center_text

                if col_num == 3:
                    cell_data = choice.get(cell_data, cell_data)
                worksheet.write(row_num, col_num, cell_data, bformat)

        # Close the workbook before sending the data.
        workbook.close()

        # Rewind the buffer.
        output.seek(0)

        # Set up the Http response.
        filename = request.GET.get('filename') or 'releases'
        filename = f'{filename}-{today_str}'
        return self.create_response(output, workbook, filename)


class ExportUnitStatus(ContractExportMixin):
    """동호수 현황표"""

    def get(self, request):
        project, err_response = self.get_project_or_error(request)
        if err_response:
            return err_response

        # 워크북 생성
        output, workbook, worksheet = self.create_workbook('동호수현황표', False, 15)

        # data start --------------------------------------------- #
        max_floor = HouseUnit.objects.filter(building_unit__project=project).aggregate(Max('floor_no'))
        floor_no__max = max_floor['floor_no__max'] if max_floor['floor_no__max'] else 1
        max_floor_range = range(0, floor_no__max)

        all_units = list(
            HouseUnit.objects.filter(building_unit__project=project).select_related(
                'unit_type', 'building_unit', 'key_unit__contract__contractor'
            )
        )
        dong_obj = list(BuildingUnit.objects.filter(project=project).values('name').order_by('name'))
        is_contor = True if request.GET.get('iscontor') == 'true' else False

        # 사전 메모리 맵 구성 (3중 루프 쿼리 제거)
        unit_map = {}
        dong_lines = {}
        for u in all_units:
            d_name = u.building_unit.name if u.building_unit else ''
            unit_map[(d_name, u.floor_no, u.bldg_line)] = u
            if d_name not in dong_lines:
                dong_lines[d_name] = set()
            dong_lines[d_name].add(u.bldg_line)

        dong_lines_sorted = {
            d_name: sorted(list(lines))
            for d_name, lines in dong_lines.items()
        }

        # 포맷 생성 및 캐시
        title_format = self.create_title_format(workbook)
        unit_format_cache = {}
        status_format_cache = {}

        def get_unit_format(color):
            if color not in unit_format_cache:
                unit_format_cache[color] = workbook.add_format({
                    'border': True,
                    'font_size': 8,
                    'align': 'center',
                    'valign': 'vcenter',
                    'bg_color': color
                })
            return unit_format_cache[color]

        def get_status_format(bg_color, font_color='black'):
            key = (bg_color, font_color)
            if key not in status_format_cache:
                status_format_cache[key] = workbook.add_format({
                    'border': True,
                    'font_size': 8,
                    'align': 'center',
                    'valign': 'vcenter',
                    'bg_color': bg_color,
                    'font_color': font_color
                })
            return status_format_cache[key]

        dong_title_format = workbook.add_format()
        dong_title_format.set_bold()
        dong_title_format.set_border()
        dong_title_format.set_font_size(11)
        dong_title_format.set_align('center')
        dong_title_format.set_align('vcenter')
        dong_title_format.set_bg_color('#777777')
        dong_title_format.set_font_color('#FFFFFF')

        # 1. Title
        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.write(row_num, 0, str(project) + ' 동호수 현황표', title_format)

        # 2. Sub Description
        max_col = 0
        row_num = 1

        for dong in dong_obj:
            lines = dong_lines_sorted.get(dong['name'], [])
            max_col += len(lines) + 1

        today_str = get_today_str()
        worksheet.write(row_num, max_col, today_str + ' 현재', workbook.add_format({'align': 'right', 'font_size': '9'}))

        # 3. Unit status board
        row_num = 3
        worksheet.set_column(0, max_col, 5.5)

        # 최고층수 만큼 반복
        for mf in max_floor_range:
            row_num += 2
            floor_no = floor_no__max - mf  # 현재 층수
            col_num = 1
            # 동 수 만큼 반복
            for dong in dong_obj:  # 동호수 표시 라인
                d_name = dong['name']
                lines = dong_lines_sorted.get(d_name, [])
                for bldg_line in lines:
                    unit = unit_map.get((d_name, floor_no, bldg_line))
                    if unit or floor_no <= 2:
                        color = unit.unit_type.color if unit and unit.unit_type and unit.unit_type.color else '#BBBBBB'
                        unit_formats = get_unit_format(color)
                        if not unit:
                            worksheet.merge_range(row_num, col_num, row_num + 1, col_num, '', unit_formats)
                        else:
                            val = int(unit.name) if str(unit.name).isdigit() else unit.name
                            worksheet.write(row_num, col_num, val, unit_formats)

                            key_unit = getattr(unit, 'key_unit', None)
                            contract = getattr(key_unit, 'contract', None) if key_unit else None
                            contractor = getattr(contract, 'contractor', None) if contract else None

                            if contractor:
                                if contractor.status in ('2', '3'):
                                    status_formats = get_status_format('#DDDDDD', 'black')
                                else:
                                    status_formats = get_status_format('#FFFF99', 'black')
                            elif unit.is_hold:
                                status_formats = get_status_format('#999999', 'black')
                            else:
                                status_formats = get_status_format('white', 'black')

                            cont = contractor.name if (contractor and is_contor) else ''
                            worksheet.write(row_num + 1, col_num, cont, status_formats)
                    col_num += 1
                col_num += 1

        row_num += 2
        col_num = 1

        # 동 수 만큼 반복
        for dong in dong_obj:  # 호수 상태 표시 라인
            d_name = dong['name']
            lines = dong_lines_sorted.get(d_name, [])
            line_count = len(lines)
            if line_count > 0:
                worksheet.merge_range(row_num, col_num, row_num + 1, col_num + line_count - 1,
                                      d_name + '동',
                                      dong_title_format)
            col_num = col_num + line_count + 1
        # data end ----------------------------------------------- #

        # Close the workbook before sending the data.
        workbook.close()

        # Rewind the buffer.
        output.seek(0)

        # Set up the Http response.
        filename = request.GET.get('filename') or 'unit-status-board'
        filename = f'{filename}-{today_str}'
        return self.create_response(output, workbook, filename)


class ExportCoopRegistry(ContractExportMixin):
    """
    조합설립/변경인가·행정청 제출용 명부 엑셀 다운로드 (주민등록번호 포함)
    - 슈퍼유저(is_superuser) 및 업무관리자(work_manager)만 허용
    - 다운로드 사유(purpose) 필수 및 감사 로그 영구 기록
    """

    def get(self, request):
        project, err_response = self.get_project_or_error(request)
        if err_response:
            return err_response

        user = request.user
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            return HttpResponse(
                '슈퍼유저 또는 업무관리자만 주민등록번호가 포함된 명부를 출력할 수 있습니다.',
                status=403,
                content_type='text/plain; charset=utf-8',
            )

        issue_project = getattr(project, 'issue_project', None)
        if is_project_locked(issue_project):
            return HttpResponse(
                '잠금 보관된 프로젝트의 민감정보는 출력할 수 없습니다.',
                status=403,
                content_type='text/plain; charset=utf-8',
            )

        purpose = str(request.GET.get('purpose') or '').strip()
        if not purpose:
            return HttpResponse(
                "다운로드 사유('purpose') 파라미터가 필요합니다.",
                status=400,
                content_type='text/plain; charset=utf-8',
            )

        quali = request.GET.get('quali')
        group = request.GET.get('group')
        unit_type = request.GET.get('type')

        queryset = (
            Contract.objects.filter(
                project=project,
                is_active=True,
                contractor__status__in=['2', '3'],
            )
            .select_related(
                'order_group',
                'unit_type',
                'key_unit__houseunit__building_unit',
                'contractor',
                'contractor__contractorcontact',
                'contractor__sensitive_info',
            )
            .prefetch_related('contractor__addresses')
            .order_by('contractor__contract_date', 'serial_number')
        )
        for param_name, raw_val in (('group', group), ('type', unit_type)):
            if raw_val:
                try:
                    int(raw_val)
                except (ValueError, TypeError):
                    return HttpResponse(
                        f"유효하지 않은 '{param_name}' 파라미터입니다.",
                        status=400,
                        content_type='text/plain; charset=utf-8',
                    )
        if quali:
            queryset = queryset.filter(contractor__qualification=quali)
        if group:
            queryset = queryset.filter(order_group_id=int(group))
        if unit_type:
            queryset = queryset.filter(unit_type_id=int(unit_type))

        contracts = list(queryset)
        today_str = get_today_str()
        output, workbook, worksheet = self.create_workbook('행정제출용_명부')

        title_format = self.create_title_format(workbook)
        h_format = self.create_header_format(workbook)
        fmt_center = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'center', 'num_format': '@'})
        fmt_num = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'center', 'num_format': '#,##0'})
        fmt_left = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'left', 'num_format': '@'})
        fmt_date = workbook.add_format({'border': True, 'valign': 'vcenter', 'align': 'center', 'num_format': 'yyyy-mm-dd'})

        headers = [
            ('No', 6),
            ('일련번호', 14),
            ('차수', 14),
            ('등록상태', 10),
            ('타입', 10),
            ('동', 8),
            ('호수', 8),
            ('성명', 12),
            ('주민등록번호', 18),
            ('생년월일', 12),
            ('휴대전화', 15),
            ('주민등록주소', 45),
            ('우편송달주소', 45),
            ('계약일자', 12),
        ]

        row_num = 0
        worksheet.set_row(row_num, 45)
        worksheet.merge_range(row_num, 0, row_num, len(headers) - 1, f'{project.name} 조합원·계약자 명부 (제출용)', title_format)

        row_num = 1
        worksheet.set_row(row_num, 18)
        worksheet.write(row_num, 0, f'출력사유: {purpose}', workbook.add_format({'align': 'left'}))
        worksheet.write(row_num, len(headers) - 1, f'{today_str} 현재', workbook.add_format({'align': 'right'}))

        row_num = 2
        worksheet.set_row(row_num, 24)
        for idx, (label, width) in enumerate(headers):
            worksheet.set_column(idx, idx, width)
            worksheet.write(row_num, idx, label, h_format)

        quali_str = {'1': '일반분양', '2': '미인가', '3': '인가', '4': '부적격'}
        ip_addr = get_client_ip(request)
        audit_logs = []

        for seq, cont in enumerate(contracts, start=1):
            row_num += 1
            contractor = getattr(cont, 'contractor', None)
            if not contractor:
                continue

            house_unit = getattr(getattr(cont, 'key_unit', None), 'houseunit', None)
            building_name = house_unit.building_unit.name if (house_unit and house_unit.building_unit) else ''
            unit_name = house_unit.name if house_unit else ''

            try:
                sensitive = contractor.sensitive_info
            except ObjectDoesNotExist:
                sensitive = None

            if sensitive:
                try:
                    rrn_value = decrypt_rrn(sensitive.encrypted_rrn, formatted=True)
                except Exception:
                    rrn_value = '복호화오류'
            else:
                rrn_value = '미등록'

            try:
                contact = contractor.contractorcontact
                cell_phone = contact.cell_phone if contact else ''
            except ObjectDoesNotExist:
                cell_phone = ''

            curr_addr = contractor.contractoraddress
            id_addr = (
                f'({curr_addr.id_zipcode}) {curr_addr.id_address1} {curr_addr.id_address2} {curr_addr.id_address3}'.strip()
                if curr_addr else ''
            )
            dm_addr = (
                f'({curr_addr.dm_zipcode}) {curr_addr.dm_address1} {curr_addr.dm_address2} {curr_addr.dm_address3}'.strip()
                if curr_addr else ''
            )

            values = [
                (seq, fmt_num),
                (cont.serial_number, fmt_center),
                (cont.order_group.name if cont.order_group else '', fmt_center),
                (quali_str.get(contractor.qualification, ''), fmt_center),
                (cont.unit_type.name if cont.unit_type else '', fmt_center),
                (building_name, fmt_center),
                (unit_name, fmt_center),
                (contractor.name, fmt_center),
                (rrn_value, fmt_center),
                (contractor.birth_date or '', fmt_date),
                (cell_phone, fmt_center),
                (id_addr, fmt_left),
                (dm_addr, fmt_left),
                (contractor.contract_date or '', fmt_date),
            ]
            for col_idx, (val, cell_fmt) in enumerate(values):
                worksheet.write(row_num, col_idx, val, cell_fmt)

            if sensitive:
                audit_logs.append(ContractorSensitiveAccessLog(
                    contractor=contractor,
                    project_id_snapshot=project.pk,
                    contractor_name_snapshot=(contractor.name or '')[:50],
                    contract_serial_snapshot=(cont.serial_number or '')[:30],
                    actor=user,
                    action='EXPORT_EXCEL',
                    purpose=purpose[:150],
                    ip_address=ip_addr,
                ))

        if audit_logs:
            ContractorSensitiveAccessLog.objects.bulk_create(audit_logs)
        else:
            ContractorSensitiveAccessLog.objects.create(
                contractor=None,
                project_id_snapshot=project.pk,
                contractor_name_snapshot=f'[{project.name}] 명부일괄'[:50],
                contract_serial_snapshot='',
                actor=user,
                action='EXPORT_EXCEL',
                purpose=f'{purpose} (식별정보 포함 0건)'[:150],
                ip_address=ip_addr,
            )

        workbook.close()
        output.seek(0)

        filename = request.GET.get('filename') or 'coop-registry'
        response = self.create_response(output, workbook, f'{filename}-{today_str}')
        response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        response['Pragma'] = 'no-cache'
        return response
