from decimal import Decimal

from django.db.models import Q
from django.http import HttpResponse, HttpResponseBadRequest
from django.utils import timezone

from _excel.mixins import ExcelExportMixin, AdvancedExcelMixin
from apiV1.permissions._utils import (
    _parse_bounded_int,
    get_project_ids_with_permission,
    is_project_locked,
)
from project.models import Project, Site, SiteOwner, SiteContract

PYEONG_FACTOR = Decimal('0.3025')
_OWNER_SORT_LABELS = ('', '개인', '법인', '국공유지')
_VALID_OWN_SORTS = ('1', '2', '3')


def get_today():
    return timezone.localdate().strftime('%Y-%m-%d')


def _parse_bool_flag(raw_value):
    if not raw_value:
        return False
    return str(raw_value).strip().lower() in ('true', '1', 'yes', 'on')


def _safe_filename(raw_name, default_name, today_str):
    base = str(raw_name or '').strip() or default_name
    return f'{base}-{today_str}'


def _get_sort_label(code):
    try:
        idx = int(code)
        if 0 <= idx < len(_OWNER_SORT_LABELS):
            return _OWNER_SORT_LABELS[idx]
    except (ValueError, TypeError):
        pass
    return ''


def _to_pyeong(area):
    if area is None:
        return None
    return Decimal(str(area)) * PYEONG_FACTOR


def _authorize_site_excel(request):
    """공통 프로젝트 엑셀 권한·잠금·파라미터 검증 (RLS 선검사)"""
    raw_project_id = request.GET.get('project')
    if not raw_project_id:
        return None, HttpResponseBadRequest('프로젝트 ID가 필요합니다.')

    project_id = _parse_bounded_int(raw_project_id)
    if project_id is None:
        return None, HttpResponseBadRequest('유효하지 않은 프로젝트 ID입니다.')

    user = request.user
    if not (user.is_superuser or getattr(user, 'work_manager', False)):
        accessible_projects = get_project_ids_with_permission(user, 'site.read')
        if project_id not in accessible_projects:
            return None, HttpResponse(
                '해당 프로젝트에 대한 열람 권한이 없습니다.',
                status=403,
                content_type='text/plain; charset=utf-8',
            )

    project = Project.objects.select_related('issue_project').filter(pk=project_id).first()
    if project is None:
        return None, HttpResponseBadRequest('유효하지 않은 프로젝트 ID입니다.')

    try:
        issue_project = project.issue_project
    except Project.issue_project.RelatedObjectDoesNotExist:
        issue_project = None
    if is_project_locked(issue_project):
        return None, HttpResponse(
            '잠금 보관된 프로젝트의 데이터는 열람할 수 없습니다.',
            status=403,
            content_type='text/plain; charset=utf-8',
        )

    return project, None


class _SiteExcelBase(ExcelExportMixin, AdvancedExcelMixin):
    def _sanitize_cell(self, value):
        if isinstance(value, str):
            return self.sanitize_excel_cell(value)
        return value


class ExportSites(_SiteExcelBase):
    """프로젝트 지번별 토지목록"""

    def get(self, request):
        project, err_response = _authorize_site_excel(request)
        if err_response is not None:
            return err_response

        today = get_today()
        output, workbook, worksheet = self.create_workbook('지번별_토지목록')
        formats = self.create_format_objects(workbook)

        # 불변 셀 포맷 사전 생성 (루프 내 add_format/dict 변이 방지)
        date_caption_fmt = workbook.add_format({'align': 'right'})
        bold_row_fmt = workbook.add_format({'bold': True})
        center_text_fmt = workbook.add_format({'border': True, 'align': 'center', 'valign': 'vcenter'})
        area_fmt = workbook.add_format({'border': True, 'align': 'center', 'valign': 'vcenter', 'num_format': 43})
        price_fmt = workbook.add_format({'border': True, 'align': 'right', 'valign': 'vcenter', 'num_format': '#,##0'})
        left_text_fmt = workbook.add_format({'border': True, 'align': 'left', 'valign': 'vcenter'})

        sum_area_fmt = workbook.add_format({
            'border': True, 'align': 'center', 'valign': 'vcenter',
            'bold': True, 'bg_color': '#eeeeee', 'num_format': 43,
        })
        sum_blank_fmt = workbook.add_format({
            'border': True, 'align': 'center', 'valign': 'vcenter',
            'bold': True, 'bg_color': '#eeeeee',
        })

        # -------------------- get_queryset start -------------------- #
        search = (request.GET.get('search') or '').strip()
        rights = _parse_bool_flag(request.GET.get('rights'))
        obj_list = Site.objects.filter(project=project).order_by('order', 'lot_number', 'id')
        if search:
            obj_list = obj_list.filter(
                Q(district__icontains=search) |
                Q(lot_number__icontains=search) |
                Q(site_purpose__icontains=search) |
                Q(owners__owner__icontains=search)
            ).distinct()
        # -------------------- get_queryset finish -------------------- #

        rows_cnt = 11 if project.is_returned_area else 9
        if rights:
            rows_cnt += 2

        # 1. Title
        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.merge_range(
            row_num, 0, row_num, rows_cnt,
            self._sanitize_cell(f'{project} 토지목록 조서'),
            formats['title'],
        )

        # 2. Pre Header - Date
        row_num = 1
        worksheet.set_row(row_num, 18)
        worksheet.write(row_num, rows_cnt, f'{today} 현재', date_caption_fmt)

        # 3. Header
        row_num = 2
        worksheet.set_row(row_num, 23, bold_row_fmt)

        header_src = [
            ['No', 'order', 10],
            ['행정동', 'district', 15],
            ['지번', 'lot_number', 15],
            ['지목', 'site_purpose', 12],
            ['대지면적', 'official_area', 13],
            ['', '', 13],
        ]
        if project.is_returned_area:
            header_src.append(['환지면적', 'returned_area', 13])
            header_src.append(['', '', 13])
        header_src.append(['편입면적', 'incorporated_area', 13])
        header_src.append(['', '', 13])
        header_src.append(['공시지가', 'notice_price', 14])
        if rights:
            header_src.append(['갑구 권리제한사항', 'rights_a', 18])
            header_src.append(['을구 권리제한사항', 'rights_b', 18])
        header_src.append(['비고', 'note', 30])

        titles = [src[0] for src in header_src]
        params = [src[1] for src in header_src if src[1]]
        widths = [src[2] for src in header_src]

        for i, cw in enumerate(widths):
            worksheet.set_column(i, i, cw)

        area_col_num = (4, 5, 6, 7, 8, 9) if project.is_returned_area else (4, 5, 6, 7)
        for col_num, title in enumerate(titles):
            if '면적' in title:
                worksheet.merge_range(row_num, col_num, row_num, col_num + 1, title, formats['header'])
            elif col_num not in area_col_num:
                worksheet.merge_range(row_num, col_num, row_num + 1, col_num, title, formats['header'])

        row_num = 3
        worksheet.set_row(row_num, 23, bold_row_fmt)
        area_col1 = (4, 6, 8) if project.is_returned_area else (4, 6)
        area_col2 = (5, 7, 9) if project.is_returned_area else (5, 7)
        for col_num in range(len(titles)):
            if col_num in area_col1:
                worksheet.write(row_num, col_num, '㎡', formats['header'])
            elif col_num in area_col2:
                worksheet.write(row_num, col_num, '평', formats['header'])

        # 4. Body
        rows = obj_list.values_list(*params)
        worksheet.ignore_errors({'number_stored_as_text': 'C:C'})

        sum_area = Decimal('0')
        sum_ret_area = Decimal('0')
        sum_inc_area = Decimal('0')
        price_col = 10 if project.is_returned_area else 8

        for row in rows:
            row_num += 1
            official_area = row[4]
            if official_area is not None:
                sum_area += Decimal(str(official_area))

            if project.is_returned_area:
                returned_area = row[5]
                if returned_area is not None:
                    sum_ret_area += Decimal(str(returned_area))
                inc_area = row[6] if row[6] is not None else (
                    returned_area if returned_area is not None else (official_area or Decimal('0'))
                )
            else:
                returned_area = None
                inc_area = row[5] if row[5] is not None else (official_area or Decimal('0'))
            sum_inc_area += Decimal(str(inc_area))

            for col_num in range(len(titles)):
                if col_num < 4:
                    worksheet.write(row_num, col_num, self._sanitize_cell(row[col_num]), center_text_fmt)
                elif col_num == 4:
                    worksheet.write(row_num, col_num, official_area, area_fmt)
                elif col_num == 5:
                    worksheet.write(row_num, col_num, _to_pyeong(official_area), area_fmt)
                elif project.is_returned_area and col_num == 6:
                    worksheet.write(row_num, col_num, returned_area, area_fmt)
                elif project.is_returned_area and col_num == 7:
                    worksheet.write(row_num, col_num, _to_pyeong(returned_area), area_fmt)
                elif (project.is_returned_area and col_num == 8) or (not project.is_returned_area and col_num == 6):
                    worksheet.write(row_num, col_num, inc_area, area_fmt)
                elif (project.is_returned_area and col_num == 9) or (not project.is_returned_area and col_num == 7):
                    worksheet.write(row_num, col_num, _to_pyeong(inc_area), area_fmt)
                else:
                    offset = 3 if project.is_returned_area else 2
                    val = row[col_num - offset]
                    if col_num == price_col:
                        worksheet.write(row_num, col_num, val, price_fmt)
                    else:
                        worksheet.write(row_num, col_num, self._sanitize_cell(val), left_text_fmt)

        # 5. Summary Row
        row_num += 1
        worksheet.set_row(row_num, 23)
        worksheet.merge_range(row_num, 0, row_num, 1, '합계', formats['header'])

        for col_num in range(2, len(titles)):
            if col_num == 4:
                worksheet.write(row_num, col_num, sum_area, sum_area_fmt)
            elif col_num == 5:
                worksheet.write(row_num, col_num, sum_area * PYEONG_FACTOR, sum_area_fmt)
            elif project.is_returned_area and col_num == 6:
                worksheet.write(row_num, col_num, sum_ret_area, sum_area_fmt)
            elif project.is_returned_area and col_num == 7:
                worksheet.write(row_num, col_num, sum_ret_area * PYEONG_FACTOR, sum_area_fmt)
            elif (project.is_returned_area and col_num == 8) or (not project.is_returned_area and col_num == 6):
                worksheet.write(row_num, col_num, sum_inc_area, sum_area_fmt)
            elif (project.is_returned_area and col_num == 9) or (not project.is_returned_area and col_num == 7):
                worksheet.write(row_num, col_num, sum_inc_area * PYEONG_FACTOR, sum_area_fmt)
            else:
                worksheet.write(row_num, col_num, '', sum_blank_fmt)

        filename = _safe_filename(request.GET.get('filename'), 'sites', today)
        return self.create_response(output, workbook, filename)


class ExportSitesByOwner(_SiteExcelBase):
    """프로젝트 소유자별 토지목록"""

    def get(self, request):
        project, err_response = _authorize_site_excel(request)
        if err_response is not None:
            return err_response

        today = get_today()
        output, workbook, worksheet = self.create_workbook('소유자별_토지목록')
        formats = self.create_format_objects(workbook)

        date_caption_fmt = workbook.add_format({'align': 'right'})
        bold_row_fmt = workbook.add_format({'bold': True})
        center_text_fmt = workbook.add_format({'border': True, 'align': 'center', 'valign': 'vcenter'})
        date_fmt = workbook.add_format({
            'border': True, 'align': 'center', 'valign': 'vcenter', 'num_format': 'yyyy-mm-dd',
        })
        area_fmt = workbook.add_format({'border': True, 'align': 'center', 'valign': 'vcenter', 'num_format': 43})
        sum_area_fmt = workbook.add_format({
            'border': True, 'align': 'center', 'valign': 'vcenter',
            'bold': True, 'bg_color': '#eeeeee', 'num_format': 43,
        })
        sum_blank_fmt = workbook.add_format({
            'border': True, 'align': 'center', 'valign': 'vcenter',
            'bold': True, 'bg_color': '#eeeeee',
        })

        # -------------------- get_queryset start -------------------- #
        own_sort = (request.GET.get('own_sort') or '').strip()
        use_consent = request.GET.get('use_consent')
        search = (request.GET.get('search') or '').strip()

        obj_list = SiteOwner.objects.prefetch_related('relations__site').filter(project=project).order_by('id')
        if own_sort:
            if own_sort not in _VALID_OWN_SORTS:
                obj_list = obj_list.none()
            else:
                obj_list = obj_list.filter(own_sort=own_sort)
        normalized_consent = (use_consent or '').strip().lower()
        if normalized_consent in ('true', '1', 'yes', 'on'):
            obj_list = obj_list.filter(use_consent=True)
        elif normalized_consent in ('false', '0', 'no', 'off'):
            obj_list = obj_list.filter(use_consent=False)
        if search:
            obj_list = obj_list.filter(
                Q(owner__icontains=search) |
                Q(phone1__icontains=search) |
                Q(phone2__icontains=search) |
                Q(sites__lot_number__icontains=search) |
                Q(note__icontains=search)
            ).distinct()
        # -------------------- get_queryset finish -------------------- #

        rows_cnt = 9

        # 1. Title
        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.merge_range(
            row_num, 0, row_num, rows_cnt,
            self._sanitize_cell(f'{project} 소유자목록 조서'),
            formats['title'],
        )

        # 2. Pre Header - Date
        row_num = 1
        worksheet.set_row(row_num, 18)
        worksheet.write(row_num, rows_cnt, f'{today} 현재', date_caption_fmt)

        # 3. Header
        row_num = 2
        worksheet.set_row(row_num, 25, bold_row_fmt)

        area_title = '소유면적(환지면적 기준)' if project.is_returned_area else '소유면적'
        header_src = [
            ['소유구분', 10],
            ['소유자', 18],
            ['생년월일', 15],
            ['주연락처', 18],
            ['소유부지(지번)', 12],
            ['소유지분(%)', 10],
            [area_title, 12],
            ['', 12],
            ['취득일자', 15],
            ['사용동의', 12],
        ]

        titles = [src[0] for src in header_src]
        for i, (_, cw) in enumerate(header_src):
            worksheet.set_column(i, i, cw)

        for col_num, title in enumerate(titles):
            if '면적' in title:
                worksheet.merge_range(row_num, col_num, row_num, col_num + 1, title, formats['header'])
            elif col_num not in (6, 7):
                worksheet.merge_range(row_num, col_num, row_num + 1, col_num, title, formats['header'])

        row_num = 3
        worksheet.write(row_num, 6, '㎡', formats['header'])
        worksheet.write(row_num, 7, '평', formats['header'])

        # 4. Body (0-relation 소유자 포함, 다필지 소유자 비중첩 1회 병합)
        worksheet.ignore_errors({'number_stored_as_text': 'E:E'})
        sum_area = Decimal('0')

        for owner in obj_list:
            relations = list(owner.relations.all())
            owner_cells = (
                (_get_sort_label(owner.own_sort), center_text_fmt),
                (self._sanitize_cell(owner.owner), center_text_fmt),
                (owner.date_of_birth, date_fmt),
                (self._sanitize_cell(owner.phone1), center_text_fmt),
            )
            consent_text = '동의' if owner.use_consent else ''
            start_row = row_num + 1

            if not relations:
                row_num = start_row
                for col_num, (val, fmt) in enumerate(owner_cells):
                    worksheet.write(row_num, col_num, val, fmt)
                worksheet.write(row_num, 4, '', center_text_fmt)
                worksheet.write(row_num, 5, None, area_fmt)
                worksheet.write(row_num, 6, None, area_fmt)
                worksheet.write(row_num, 7, None, area_fmt)
                worksheet.write(row_num, 8, None, date_fmt)
                worksheet.write(row_num, 9, consent_text, center_text_fmt)
                continue

            span = len(relations)
            end_row = start_row + span - 1
            for idx, relation in enumerate(relations):
                curr_row = start_row + idx
                lot_number = self._sanitize_cell(relation.site.lot_number) if relation.site else ''
                owned_area = relation.owned_area
                if owned_area is not None:
                    sum_area += Decimal(str(owned_area))

                worksheet.write(curr_row, 4, lot_number, center_text_fmt)
                worksheet.write(curr_row, 5, relation.ownership_ratio, area_fmt)
                worksheet.write(curr_row, 6, owned_area, area_fmt)
                worksheet.write(curr_row, 7, _to_pyeong(owned_area), area_fmt)
                worksheet.write(curr_row, 8, relation.acquisition_date, date_fmt)
                if span == 1:
                    worksheet.write(curr_row, 9, consent_text, center_text_fmt)

            for col_num, (val, fmt) in enumerate(owner_cells):
                if span > 1:
                    worksheet.merge_range(start_row, col_num, end_row, col_num, val, fmt)
                else:
                    worksheet.write(start_row, col_num, val, fmt)
            if span > 1:
                worksheet.merge_range(start_row, 9, end_row, 9, consent_text, center_text_fmt)

            row_num = end_row

        # 5. Summary Row
        row_num += 1
        worksheet.set_row(row_num, 23)
        worksheet.merge_range(row_num, 0, row_num, 1, '합계', formats['header'])

        for col_num in range(2, len(titles)):
            if col_num == 6:
                worksheet.write(row_num, col_num, sum_area, sum_area_fmt)
            elif col_num == 7:
                worksheet.write(row_num, col_num, sum_area * PYEONG_FACTOR, sum_area_fmt)
            else:
                worksheet.write(row_num, col_num, None, sum_blank_fmt)

        filename = _safe_filename(request.GET.get('filename'), 'sites-by-owner', today)
        return self.create_response(output, workbook, filename)


class ExportSitesContracts(_SiteExcelBase):
    """프로젝트 토지 계약현황"""

    def get(self, request):
        project, err_response = _authorize_site_excel(request)
        if err_response is not None:
            return err_response

        today = get_today()
        output, workbook, worksheet = self.create_workbook('사업부지_계약현황')
        formats = self.create_format_objects(workbook)

        date_caption_fmt = workbook.add_format({'align': 'right'})
        bold_row_fmt = workbook.add_format({'bold': True})
        center_text_fmt = workbook.add_format({'border': True, 'align': 'center', 'valign': 'vcenter'})
        left_text_fmt = workbook.add_format({'border': True, 'align': 'left', 'valign': 'vcenter'})
        date_fmt = workbook.add_format({
            'border': True, 'align': 'center', 'valign': 'vcenter', 'num_format': 'yyyy-mm-dd',
        })
        area_fmt = workbook.add_format({'border': True, 'align': 'center', 'valign': 'vcenter', 'num_format': 43})
        currency_fmt = workbook.add_format({'border': True, 'align': 'right', 'valign': 'vcenter', 'num_format': 41})

        sum_area_fmt = workbook.add_format({
            'border': True, 'align': 'center', 'valign': 'vcenter',
            'bold': True, 'bg_color': '#eeeeee', 'num_format': 43,
        })
        sum_currency_fmt = workbook.add_format({
            'border': True, 'align': 'right', 'valign': 'vcenter',
            'bold': True, 'bg_color': '#eeeeee', 'num_format': 41,
        })
        sum_blank_fmt = workbook.add_format({
            'border': True, 'align': 'center', 'valign': 'vcenter',
            'bold': True, 'bg_color': '#eeeeee',
        })

        # --------------------- get_queryset start --------------------- #
        own_sort = (request.GET.get('own_sort') or '').strip()
        search = (request.GET.get('search') or '').strip()
        obj_list = SiteContract.objects.filter(project=project).order_by('owner__id', 'id')
        if own_sort:
            if own_sort not in _VALID_OWN_SORTS:
                obj_list = obj_list.none()
            else:
                obj_list = obj_list.filter(owner__own_sort=own_sort)
        if search:
            obj_list = obj_list.filter(
                Q(owner__owner__icontains=search) |
                Q(owner__phone1__icontains=search) |
                Q(acc_bank__icontains=search) |
                Q(acc_owner__icontains=search) |
                Q(note__icontains=search)
            )
        # --------------------- get_queryset finish --------------------- #

        rows_cnt = 19

        # 1. Title
        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.merge_range(
            row_num, 0, row_num, rows_cnt,
            self._sanitize_cell(f'{project} 사업부지 계약현황'),
            formats['title'],
        )

        # 2. Pre Header - Date
        row_num = 1
        worksheet.set_row(row_num, 18)
        worksheet.write(row_num, rows_cnt, f'{today} 현재', date_caption_fmt)

        # 3. Header
        row_num = 2
        worksheet.set_row(row_num, 25, bold_row_fmt)

        header_src = [
            ['소유구분', 'owner__own_sort', 8],
            ['소유자', 'owner__owner', 18],
            ['계약일', 'contract_date', 15],
            ['총 계약면적', 'contract_area', 10],
            ['', '', 10],
            ['총 매매대금', 'total_price', 16],
            ['평당가격', '', 14],
            ['계약금1', 'down_pay1', 15],
            ['지급일', 'down_pay1_date', 13],
            ['지급여부', 'down_pay1_is_paid', 9],
            ['계약금2', 'down_pay2', 15],
            ['지급일', 'down_pay2_date', 13],
            ['중도금1', 'inter_pay1', 15],
            ['지급일', 'inter_pay1_date', 13],
            ['중도금2', 'inter_pay2', 15],
            ['지급일', 'inter_pay2_date', 13],
            ['잔금', 'remain_pay', 16],
            ['지급일', 'remain_pay_date', 13],
            ['지급여부', 'remain_pay_is_paid', 9],
            ['비고', 'note', 30],
        ]

        titles = [src[0] for src in header_src]
        params = [src[1] for src in header_src if src[1]]
        for i, (_, _, cw) in enumerate(header_src):
            worksheet.set_column(i, i, cw)

        for col_num, title in enumerate(titles):
            if '면적' in title:
                worksheet.merge_range(row_num, col_num, row_num, col_num + 1, title, formats['header'])
            elif col_num not in (3, 4):
                worksheet.merge_range(row_num, col_num, row_num + 1, col_num, title, formats['header'])

        row_num = 3
        worksheet.write(row_num, 3, '㎡', formats['header'])
        worksheet.write(row_num, 4, '평', formats['header'])

        # 4. Body
        rows = obj_list.values_list(*params)
        sum_cont_area = Decimal('0')
        sum_cont_price = 0
        sum_cont_down1 = 0
        sum_cont_down2 = 0
        sum_cont_inter1 = 0
        sum_cont_inter2 = 0
        sum_cont_remain = 0

        for row in rows:
            row_num += 1
            cont_area = row[3]
            total_price = row[4]
            down1 = row[5]
            down2 = row[8]
            inter1 = row[10]
            inter2 = row[12]
            remain = row[14]

            if cont_area is not None:
                sum_cont_area += Decimal(str(cont_area))
            sum_cont_price += total_price or 0
            sum_cont_down1 += down1 or 0
            sum_cont_down2 += down2 or 0
            sum_cont_inter1 += inter1 or 0
            sum_cont_inter2 += inter2 or 0
            sum_cont_remain += remain or 0

            area_pyeong = _to_pyeong(cont_area)
            py_price = (
                Decimal(str(total_price or 0)) / (Decimal(str(cont_area)) * PYEONG_FACTOR)
                if cont_area
                else 0
            )

            row_cells = (
                (_get_sort_label(row[0]), center_text_fmt),
                (self._sanitize_cell(row[1]), center_text_fmt),
                (row[2], date_fmt),
                (cont_area, area_fmt),
                (area_pyeong, area_fmt),
                (total_price, currency_fmt),
                (py_price, currency_fmt),
                (down1, currency_fmt),
                (row[6], date_fmt),
                (self.get_row_content(row[7]), center_text_fmt),
                (down2, currency_fmt),
                (row[9], date_fmt),
                (inter1, currency_fmt),
                (row[11], date_fmt),
                (inter2, currency_fmt),
                (row[13], date_fmt),
                (remain, currency_fmt),
                (row[15], date_fmt),
                (self.get_row_content(row[16]), center_text_fmt),
                (self._sanitize_cell(row[17]), left_text_fmt),
            )
            for col_num, (val, fmt) in enumerate(row_cells):
                worksheet.write(row_num, col_num, val, fmt)

        # 5. Summary Row
        row_num += 1
        worksheet.set_row(row_num, 23)
        worksheet.merge_range(row_num, 0, row_num, 1, '합계', formats['header'])

        py_avg_price = (
            Decimal(str(sum_cont_price)) / (sum_cont_area * PYEONG_FACTOR)
            if sum_cont_area
            else 0
        )

        summary_cells = {
            3: (sum_cont_area, sum_area_fmt),
            4: (sum_cont_area * PYEONG_FACTOR, sum_area_fmt),
            5: (sum_cont_price, sum_currency_fmt),
            6: (py_avg_price, sum_currency_fmt),
            7: (sum_cont_down1, sum_currency_fmt),
            10: (sum_cont_down2, sum_currency_fmt),
            12: (sum_cont_inter1, sum_currency_fmt),
            14: (sum_cont_inter2, sum_currency_fmt),
            16: (sum_cont_remain, sum_currency_fmt),
        }
        for col_num in range(2, len(titles)):
            val, fmt = summary_cells.get(col_num, (None, sum_blank_fmt))
            worksheet.write(row_num, col_num, val, fmt)

        filename = _safe_filename(request.GET.get('filename'), 'sites-contracts', today)
        return self.create_response(output, workbook, filename)

    @staticmethod
    def get_row_content(cont):
        if isinstance(cont, bool):
            return '완료' if cont else ''
        return cont
