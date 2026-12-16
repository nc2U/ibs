import re

from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone

from _excel.mixins import ExcelExportMixin
from apiV1.permissions._utils import get_issue_project_ids_with_permission, is_project_locked
from company.models import Company
from docs.courts import COURT_CHOICES
from docs.models import LawsuitCase
from project.models import Project

_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def _escape_excel_cell(value):
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return f"'{value}"
    return value


def _sanitize_excel_filename(raw_name, default):
    cleaned = re.sub(r'[^\w\-가-힣.]', '_', (raw_name or '').strip()).strip('._')
    return (cleaned or default)[:100]


class ExportSuitCases(ExcelExportMixin):
    """프로젝트 소송 사건 목록"""

    def get(self, request):
        today_str = timezone.localdate().strftime('%Y-%m-%d')

        # data start --------------------------------------------- #
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return HttpResponse('인증이 필요합니다.', status=401)

        is_admin = user.is_superuser
        from work.models.project import IssueProject

        com_id = request.GET.get('company')
        company = None
        if com_id:
            try:
                company = Company.objects.get(pk=com_id)
            except (Company.DoesNotExist, ValueError, TypeError):
                return HttpResponse('존재하지 않는 회사입니다.', status=404)

        proj_id = request.GET.get('project')
        project = None
        if proj_id:
            try:
                project = Project.objects.get(pk=proj_id)
            except (Project.DoesNotExist, ValueError, TypeError):
                return HttpResponse('존재하지 않는 프로젝트입니다.', status=404)

        base_qs = LawsuitCase.objects.exclude(issue_project__status='9')
        if is_admin:
            obj_list = base_qs
        else:
            readable_ids = get_issue_project_ids_with_permission(user, 'docs.read')
            if project and not IssueProject.objects.filter(project=project, pk__in=readable_ids).exists():
                return HttpResponse('해당 프로젝트의 소송 사건을 열람할 권한이 없습니다.', status=403)
            obj_list = base_qs.filter(issue_project_id__in=readable_ids)

        if company:
            obj_list = obj_list.filter(issue_project__company=company)

        is_real_dev = request.GET.get('is_real_dev')
        issue_project = request.GET.get('issue_project')
        related_case = request.GET.get('related_case')
        sort = request.GET.get('sort')
        level = request.GET.get('level')
        court = request.GET.get('court')
        in_progress = request.GET.get('in_progress')

        if project:
            obj_list = obj_list.filter(issue_project__project=project)
        if is_real_dev == 'false':
            obj_list = obj_list.exclude(issue_project__type='2')
        elif is_real_dev == 'true':
            obj_list = obj_list.filter(issue_project__type='2')

        if issue_project:
            try:
                obj_list = obj_list.filter(issue_project_id=int(issue_project))
            except (ValueError, TypeError):
                obj_list = obj_list.none()

        if related_case:
            try:
                rc_pk = int(related_case)
                obj_list = obj_list.filter(Q(pk=rc_pk) | Q(related_case_id=rc_pk))
            except (ValueError, TypeError):
                obj_list = obj_list.none()
        obj_list = obj_list.filter(case_end_date__isnull=True) if in_progress == 'true' else obj_list
        obj_list = obj_list.filter(case_end_date__isnull=False) if in_progress == 'false' else obj_list
        obj_list = obj_list.filter(sort=sort) if sort else obj_list
        obj_list = obj_list.filter(level=level) if level else obj_list
        obj_list = obj_list.filter(court=court) if court else obj_list

        search = request.GET.get('search')
        if search:
            obj_list = obj_list.filter(
                Q(other_agency__icontains=search) |
                Q(case_number__icontains=search) |
                Q(case_name__icontains=search) |
                Q(plaintiff__icontains=search) |
                Q(plaintiff_attorney__icontains=search) |
                Q(defendant__icontains=search) |
                Q(defendant_attorney__icontains=search) |
                Q(case_start_date__icontains=search) |
                Q(case_end_date__icontains=search) |
                Q(summary__icontains=search))

        # 워크북 생성 (모든 검증/권한 통과 후 생성)
        output, workbook, worksheet = self.create_workbook('소송_목록')

        # 포맷 생성
        title_format = self.create_title_format(workbook)
        h_format = self.create_header_format(workbook)

        # 사전 포맷 생성 (루프 내 중복 생성 방지)
        center_format = workbook.add_format({
            'border': True,
            'align': 'center',
            'valign': 'vcenter',
            'num_format': '#,##0'
        })
        date_format = workbook.add_format({
            'border': True,
            'align': 'center',
            'valign': 'vcenter',
            'num_format': 'yyyy-mm-dd'
        })
        left_format = workbook.add_format({
            'border': True,
            'align': 'left',
            'valign': 'vcenter',
            'num_format': '#,##0'
        })

        # title_list
        header_src = [[],
                      ['종류', 'sort', 10],
                      ['심급', 'level', 10],
                      ['관련사건', 'related_case', 16],
                      ['처리기관', 'other_agency', 15],
                      ['관할법원', 'court', 22],
                      ['사건번호', 'case_number', 16],
                      ['사건명', 'case_name', 25],
                      ['원고(채권자)', 'plaintiff', 25],
                      ['원고측대리인', 'plaintiff_attorney', 45],
                      ['원고 소가', 'plaintiff_case_price', 20],
                      ['피고(채무자)', 'defendant', 25],
                      ['피고측대리인', 'defendant_attorney', 45],
                      ['피고 소가', 'defendant_case_price', 20],
                      ['제3채무자', 'related_debtor', 20],
                      ['사건개시일', 'case_start_date', 14],
                      ['사건종결일', 'case_end_date', 14],
                      ['개요 및 경과', 'summary', 45]]

        titles = ['No']  # header titles
        params = []  # ORM 추출 field
        widths = [7]  # No. 컬럼 넓이

        for el in header_src:
            if el:
                titles.append(el[0])
                params.append(el[1])
                widths.append(el[2])

        # 1. Title
        row_num = 0
        worksheet.set_row(row_num, 50)
        title_prefix = _escape_excel_cell(str(project or company or '전체'))
        worksheet.merge_range(row_num, 0, row_num, len(header_src) - 1,
                              f"{title_prefix} 소송사건 목록",
                              title_format)

        # 2. Pre Header - Date
        row_num = 1
        worksheet.set_row(row_num, 18)
        worksheet.write(row_num, len(header_src) - 1, today_str + ' 현재', workbook.add_format({'align': 'right'}))

        # 3. Header - 1
        row_num = 2
        worksheet.set_row(row_num, 20, workbook.add_format({'bold': True}))

        # Adjust the column width.
        for i, col_width in enumerate(widths):
            worksheet.set_column(i, i, col_width)

        # Write header - 1
        for col_num, title in enumerate(titles):
            worksheet.write(row_num, col_num, title, h_format)

        # 4. Body
        data = list(obj_list.values_list(*params))

        # 관련 사건(related_case) ID 수집 및 사전 맵핑 (N+1 쿼리 제거)
        # params index 2 = 'related_case'
        related_case_ids = [row[2] for row in data if row[2]]
        related_dict = (
            dict(LawsuitCase.objects.filter(id__in=related_case_ids).values_list('id', 'case_number'))
            if related_case_ids else {}
        )

        sort_dict = dict(LawsuitCase.SORT_CHOICES)
        level_dict = dict(LawsuitCase.LEVEL_CHOICES)
        court_dict = dict(COURT_CHOICES)

        # Write body
        for i, row in enumerate(data):
            row = list(row)
            row_num += 1
            row.insert(0, i + 1)
            for col_num, cell_data in enumerate(row):
                if col_num == 1:
                    cell_data = sort_dict.get(cell_data, cell_data or '')
                elif col_num == 2:
                    cell_data = level_dict.get(cell_data, cell_data or '')
                elif col_num == 3:
                    cell_data = related_dict.get(cell_data, '') if cell_data else ''
                elif col_num == 5:
                    cell_data = court_dict.get(cell_data, cell_data or '') if cell_data else ''

                if col_num in (15, 16):
                    bformat = date_format
                elif col_num < 6:
                    bformat = center_format
                else:
                    bformat = left_format
                worksheet.write(row_num, col_num, _escape_excel_cell(cell_data), bformat)

        # data finish -------------------------------------------- #

        # Set up the Http response.
        safe_filename = _sanitize_excel_filename(request.GET.get('filename'), 'lawsuit_cases')
        filename = f'{safe_filename}-{today_str}'
        return self.create_response(output, workbook, filename)


class ExportSuitCase(ExcelExportMixin):
    """프로젝트 소송 사건 디테일"""

    def get(self, request):
        today_str = timezone.localdate().strftime('%Y-%m-%d')

        # data start --------------------------------------------- #
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return HttpResponse('인증이 필요합니다.', status=401)

        try:
            case_pk = int(request.GET.get('pk'))
        except (TypeError, ValueError):
            return HttpResponse('유효한 사건 ID(pk)가 필요합니다.', status=400)

        is_admin = user.is_superuser
        obj = get_object_or_404(
            LawsuitCase.objects.select_related('issue_project', 'related_case'),
            pk=case_pk,
        )

        if is_project_locked(obj.issue_project):
            return HttpResponse('잠금 보관된 프로젝트의 소송 사건은 열람할 수 없습니다.', status=403)

        # RLS 권한 제어: 관리자가 아닌 경우 해당 사건의 docs.read 권한(상속 포함) 확인
        if not is_admin:
            if obj.issue_project_id not in get_issue_project_ids_with_permission(user, 'docs.read'):
                return HttpResponse('해당 소송 사건을 열람할 권한이 없습니다.', status=403)

        # 워크북 생성 (모든 검증/권한 통과 후 생성)
        output, workbook, worksheet = self.create_workbook('소송_사건', False, 25)

        # 포맷 생성
        title_format = self.create_title_format(workbook)
        h_format = self.create_header_format(workbook)
        center_format = self.create_center_format(workbook)
        num_format = self.create_number_format(workbook)

        # 1. Title
        row_num = 0
        worksheet.set_row(row_num, 50)
        worksheet.merge_range(row_num, 0, row_num, 3, _escape_excel_cell(str(obj)), title_format)

        # 3. Header - 1
        row_num = 1
        worksheet.set_row(row_num, 20, workbook.add_format({'bold': True}))

        # Adjust the column width.
        worksheet.set_column(0, 0, 30)
        worksheet.set_column(1, 1, 50)
        worksheet.set_column(2, 2, 20)
        worksheet.set_column(3, 3, 50)

        # 4. Body

        # Turn off the warnings:
        worksheet.ignore_errors({'number_stored_as_text': 'B:D'})

        # table header
        row_num = 2
        worksheet.write(row_num, 0, '구분', h_format)
        worksheet.merge_range(row_num, 1, row_num, 3, '내용', h_format)

        row_num = 3
        worksheet.write(row_num, 0, '사건 번호', h_format)
        worksheet.merge_range(row_num, 1, row_num, 3, _escape_excel_cell(str(obj.case_number)), center_format)

        row_num = 4
        worksheet.write(row_num, 0, '사건명', h_format)
        worksheet.merge_range(row_num, 1, row_num, 3, _escape_excel_cell(str(obj.case_name)), center_format)

        row_num = 5
        worksheet.write(row_num, 0, '유형', h_format)
        worksheet.merge_range(row_num, 1, row_num, 3, _escape_excel_cell(obj.get_sort_display() or ''), center_format)

        row_num = 6
        worksheet.write(row_num, 0, '심급', h_format)
        worksheet.merge_range(row_num, 1, row_num, 3, _escape_excel_cell(obj.get_level_display() or ''), center_format)

        row_num = 7
        worksheet.write(row_num, 0, '관련 사건', h_format)
        worksheet.merge_range(row_num, 1, row_num, 3, _escape_excel_cell(str(obj.related_case or '')), center_format)

        row_num = 8
        worksheet.write(row_num, 0, '관할 법원', h_format)
        worksheet.merge_range(row_num, 1, row_num, 3, _escape_excel_cell(obj.get_court_display() or ''), center_format)

        row_num = 9
        worksheet.write(row_num, 0, '처리기관', h_format)
        worksheet.merge_range(row_num, 1, row_num, 3, _escape_excel_cell(str(obj.other_agency)), center_format)

        row_num = 10
        worksheet.write(row_num, 0, '원고(채권자)', h_format)
        worksheet.write(row_num, 1, _escape_excel_cell(str(obj.plaintiff)), center_format)
        worksheet.write(row_num, 2, '피고(채무자)', h_format)
        worksheet.write(row_num, 3, _escape_excel_cell(str(obj.defendant)), center_format)

        row_num = 11
        worksheet.write(row_num, 0, '원고측 대리인', h_format)
        worksheet.write(row_num, 1, _escape_excel_cell(str(obj.plaintiff_attorney)), center_format)
        worksheet.write(row_num, 2, '피고측 대리인', h_format)
        worksheet.write(row_num, 3, _escape_excel_cell(str(obj.defendant_attorney)), center_format)

        row_num = 12
        worksheet.write(row_num, 0, '원고 소가', h_format)
        worksheet.write(row_num, 1, obj.plaintiff_case_price, num_format)
        worksheet.write(row_num, 2, '피고 소가', h_format)
        worksheet.write(row_num, 3, obj.defendant_case_price, num_format)

        row_num = 13
        worksheet.write(row_num, 0, '제3채무자', h_format)
        worksheet.merge_range(row_num, 1, row_num, 3, _escape_excel_cell(str(obj.related_debtor)), center_format)

        row_num = 14
        worksheet.write(row_num, 0, '사건개시일', h_format)
        worksheet.write(row_num, 1, str(obj.case_start_date), center_format)
        worksheet.write(row_num, 2, '사건종결일', h_format)
        worksheet.write(row_num, 3, str(obj.case_end_date) if obj.case_end_date else '', center_format)

        row_num = 15
        worksheet.write(row_num, 0, '개요 및 경과', h_format)
        worksheet.merge_range(row_num, 1, row_num, 3, _escape_excel_cell(str(obj.summary)), center_format)

        # data finish -------------------------------------------- #

        # Set up the Http response.
        safe_filename = _sanitize_excel_filename(request.GET.get('filename'), 'lawsuit_case')
        filename = f'{safe_filename}-{today_str}'
        return self.create_response(output, workbook, filename)
