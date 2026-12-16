"""
공문 PDF 생성 및 파일 검증 유틸리티
"""
import base64
import html
import io
import mimetypes
import os
import re
from html.parser import HTMLParser

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import UploadedFile
from django.db.models import prefetch_related_objects
from django.template.loader import render_to_string
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from weasyprint import HTML

from _pdf.mixins import PdfExportMixin
from company.models import Logo

MAX_DOCS_UPLOAD_SIZE = 50 * 1024 * 1024  # 50MB
BLOCKED_DOCS_EXTENSIONS = frozenset({
    '.html', '.htm', '.svg', '.xhtml', '.js', '.mjs',
    '.exe', '.sh', '.bat', '.cmd', '.ps1', '.php', '.jsp', '.asp', '.aspx',
})
SCAN_ALLOWED_EXTENSIONS = frozenset({'.pdf', '.jpg', '.jpeg', '.png', '.gif', '.webp', '.tif', '.tiff'})
IMAGE_ALLOWED_EXTENSIONS = frozenset({'.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.tif', '.tiff'})


def validate_docs_uploaded_file(uploaded_file, pdf_only: bool = False, allowed_extensions=None):
    """문서/공문 업로드 파일 크기·확장자·시그니처(PDF) 검증"""
    if not uploaded_file:
        return uploaded_file
    if not isinstance(uploaded_file, UploadedFile):
        raise ValidationError('실제 업로드 파일 객체만 전송할 수 있습니다.')
    if getattr(uploaded_file, 'size', 0) > MAX_DOCS_UPLOAD_SIZE:
        raise ValidationError('파일 크기는 50MB를 초과할 수 없습니다.')

    ext = os.path.splitext(getattr(uploaded_file, 'name', '') or '')[1].lower()
    if ext in BLOCKED_DOCS_EXTENSIONS:
        raise ValidationError(f'보안상 허용되지 않는 파일 확장자({ext})입니다.')
    if pdf_only and ext != '.pdf':
        raise ValidationError('PDF 파일(.pdf)만 업로드할 수 있습니다.')
    if allowed_extensions is not None and ext not in allowed_extensions:
        raise ValidationError(f'허용되지 않는 파일 형식({ext})입니다.')

    if ext == '.pdf':
        pos = None
        try:
            pos = uploaded_file.tell()
            uploaded_file.seek(0)
            header = uploaded_file.read(16)
        finally:
            try:
                uploaded_file.seek(pos if pos is not None else 0)
            except Exception:
                pass
        if not header.lstrip().startswith(b'%PDF-'):
            raise ValidationError('유효한 PDF 파일 시그니처(%PDF-)가 아닙니다.')

    return uploaded_file


class _OfficialLetterHtmlSanitizer(HTMLParser):
    """공문 본문 HTML에서 위험 태그(link/style/img/script 등)와 속성을 제거하는 화이트리스트 기반 Sanitizer"""

    ALLOWED_TAGS = frozenset({
        'p', 'br', 'strong', 'b', 'em', 'i', 'u', 's', 'del',
        'ul', 'ol', 'li', 'table', 'thead', 'tbody', 'tfoot',
        'tr', 'th', 'td', 'blockquote', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
        'hr', 'span', 'code', 'pre',
    })
    VOID_TAGS = frozenset({'br', 'hr'})
    DROP_CONTENT_TAGS = frozenset({'script', 'style', 'iframe', 'object', 'embed', 'svg', 'math', 'form'})

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self._chunks = []
        self._drop_depth = 0

    def handle_starttag(self, tag, attrs):
        tag_l = tag.lower()
        if tag_l in self.DROP_CONTENT_TAGS:
            self._drop_depth += 1
            return
        if self._drop_depth > 0 or tag_l not in self.ALLOWED_TAGS:
            return
        attr_str = ''
        if tag_l == 'p':
            for k, v in attrs:
                if k.lower() == 'class' and v == 'empty-line':
                    attr_str = ' class="empty-line"'
                    break
        elif tag_l in ('td', 'th'):
            safe_parts = []
            for k, v in attrs:
                kl = k.lower()
                if kl in ('colspan', 'rowspan') and v and str(v).isdigit():
                    safe_parts.append(f' {kl}="{v}"')
            attr_str = ''.join(safe_parts)
        self._chunks.append(f'<{tag_l}{attr_str}>')

    def handle_startendtag(self, tag, attrs):
        tag_l = tag.lower()
        if self._drop_depth > 0 or tag_l not in self.ALLOWED_TAGS:
            return
        if tag_l in self.VOID_TAGS:
            self._chunks.append(f'<{tag_l}>')
        else:
            self.handle_starttag(tag, attrs)
            self._chunks.append(f'</{tag_l}>')

    def handle_endtag(self, tag):
        tag_l = tag.lower()
        if tag_l in self.DROP_CONTENT_TAGS:
            if self._drop_depth > 0:
                self._drop_depth -= 1
            return
        if self._drop_depth > 0 or tag_l not in self.ALLOWED_TAGS or tag_l in self.VOID_TAGS:
            return
        self._chunks.append(f'</{tag_l}>')

    def handle_data(self, data):
        if self._drop_depth == 0:
            self._chunks.append(html.escape(data, quote=False))

    def handle_entityref(self, name):
        if self._drop_depth == 0:
            self._chunks.append(f'&{name};')

    def handle_charref(self, name):
        if self._drop_depth == 0:
            self._chunks.append(f'&#{name};')

    def get_sanitized(self) -> str:
        return ''.join(self._chunks)


def _sanitize_letter_html(raw_html: str) -> str:
    parser = _OfficialLetterHtmlSanitizer()
    parser.feed(raw_html or '')
    parser.close()
    return parser.get_sanitized()


def _field_to_data_uri(file_field) -> str | None:
    if not file_field or not getattr(file_field, 'name', None):
        return None
    try:
        with file_field.open('rb') as f:
            data = f.read()
        mime_type = mimetypes.guess_type(file_field.name)[0] or 'image/png'
        if not mime_type.startswith('image/') or mime_type == 'image/svg+xml':
            return None
        b64 = base64.b64encode(data).decode('ascii')
        return f'data:{mime_type};base64,{b64}'
    except Exception:
        return None


def _strip_drafter_titles(name):
    for token in ('현장소장', '대표이사', '본부장', '대표', '사장', '소장', '팀장'):
        name = name.replace(token, '')
    return name.strip()


def get_letter_approval_line(letter):
    """
    공문과 연동된 ApprovalDocument 또는 수동 정보로부터 렌더링용 결재선 정보 추출
    표기 규칙:
    - 기안자: 무조건 '담당' [성명]
    - 중간단계: 직책(duty)이 있으면 '[직책] [성명]', 팀원이면 '[성명]'만 표기
    - 최종권자: 상단에 승인/전결/시행 일자 배치
    - 대표이사 단독 기안/결재 시: 기안란(담당)은 생략하고 최종권자(대표이사)만 단독 표기
    """
    approval_doc = letter.approval_document
    # 회사의 공식 장부(Executive/Staff)로부터 단독 대표이사 성명 추출
    representative_name = (
        letter.company.get_representative_staff_name()
        if (letter.company and hasattr(letter.company, 'get_representative_staff_name'))
        else ''
    )
    # 대표이사 직함이나 공백 제거 후 순수 성명 비교용
    raw_drafter_name = letter.drafter_name or ''
    clean_drafter_name = _strip_drafter_titles(raw_drafter_name)

    if not approval_doc:
        # 전자결재 연동이 없는 수동 발송의 경우
        # 발송 완료일시가 있으면 발송일(시행), 없으면 발신 요청일(승인)
        if letter.dispatched_at:
            final_date = timezone.localtime(letter.dispatched_at).strftime('%Y. %m. %d.')
            date_label = '시행'
        elif letter.issue_date:
            final_date = letter.issue_date.strftime('%Y. %m. %d.')
            date_label = '승인'
        else:
            final_date = ''
            date_label = '승인'

        final_title = '대표이사'
        if letter.seal and letter.seal.final_approval_duty:
            final_title = letter.seal.final_approval_duty.name

        date_label = '시행' if letter.dispatched_at else ('전결' if final_title in ['현장소장', '프로젝트 PM', '프로젝트PM', 'PM', '소장', '본부장', '팀장'] else '승인')

        # 승인권자 직무(전결직책)에 따른 최종 결재권자 성명 결정:
        # 1) 대표이사 결재인 경우: 회사 대표이사 성명 우선
        # 2) 프로젝트 PM/본부장 등 전결인 경우: 전결권자 직접 기안 시 기안자 성명이 곧 최종 결재권자 성명
        if final_title in ['현장소장', '프로젝트 PM', '프로젝트PM', 'PM', '소장', '본부장', '팀장']:
            final_person_name = clean_drafter_name or raw_drafter_name
        else:
            final_person_name = representative_name or clean_drafter_name

        # 승인(전결)권자 직접 기안 단독 결재 판단:
        # 1순위: 모델의 is_solo_approval 명시적 플래그
        # 2순위: 성명 일치 여부 (폴백)
        if letter.is_solo_approval:
            is_solo = True
        else:
            is_solo = bool(
                clean_drafter_name
                and final_person_name
                and clean_drafter_name == final_person_name
            )

        return {
            'is_solo': is_solo,
            'drafter': None if is_solo else {'display_title': '담당', 'name': clean_drafter_name or raw_drafter_name},
            'middle_steps': [],
            'final_approver': {
                'display_title': final_title,
                'name': final_person_name,
            },
            'final_date': final_date,
            'date_label': date_label,
        }

    def _get_staff_duty_or_name(user, assignment=None, is_final=False):
        """
        결재 선상의 이름 및 직책 추출 원칙:
        - 이름: 무조건 회사의 공식 장부인 Staff 모델의 name(직원 성명) 사용
        - 직책: 임원인 경우 ExecutiveRank 직위명, 보직이 있는 경우 DutyTitle 직책명 사용
        """
        staff = getattr(user, 'staff', None) if user else None
        if not staff and user:
            # 혹시 역참조나 캐싱 문제 방지를 위해 Staff 모델 직접 조회
            from company.models import Staff
            staff = (
                Staff.objects.select_related('executive__rank', 'position')
                .prefetch_related('assignments__duty')
                .filter(user=user)
                .first()
            )

        name = staff.name if staff else ''
        if not name and user:
            # Staff가 등록되지 않은 비정상 계정의 경우에만 최소한의 식별용 표시
            name = getattr(getattr(user, 'profile', None), 'name', '') or user.username

        # 1. 직책(DutyTitle) 확인 (보직 배령 또는 staff.duty)
        duty_obj = None
        if assignment and assignment.duty:
            duty_obj = assignment.duty
        elif staff:
            duty_obj = getattr(staff, 'duty', None)

        if duty_obj and duty_obj.name:
            return duty_obj.name, name

        # 2. 직책이 없으나 임원인 경우 임원 직위(ExecutiveRank) 확인 (사장, 전무, 상무 등)
        staff_exec = getattr(staff, 'executive', None) if staff else None
        if staff_exec and staff_exec.rank:
            rank_name = staff_exec.rank.name
            return rank_name, name

        # 3. 직책이 없는 일반 팀원인 경우
        # 최종 결재권자인 경우는 직위라도 표기, 중간 단계인 경우는 직책 없으면 이름만
        if is_final and staff and staff.position:
            return staff.position.name, name

        return '', name

    # 1. 기안자 정보 (Staff 모델의 직원 성명 원칙)
    drafter = approval_doc.drafter
    drafter_staff = getattr(drafter, 'staff', None) if drafter else None
    if not drafter_staff and drafter:
        from company.models import Staff
        drafter_staff = (
            Staff.objects.select_related('executive__rank', 'position')
            .prefetch_related('assignments__duty')
            .filter(user=drafter)
            .first()
        )

    drafter_name = drafter_staff.name if drafter_staff else (
        getattr(getattr(drafter, 'profile', None), 'name', '') or (drafter.username if drafter else '')
    )

    # 2. 결재 단계 순회
    steps = list(
        approval_doc.steps.all()
        .order_by('step_order')
        .prefetch_related(
            'approvers__profile',
            'approvers__staff__executive__rank',
            'approvers__staff__position',
            'approvers__staff__assignments__duty',
            'actions__approver__profile',
            'actions__approver__staff__executive__rank',
            'actions__approver__staff__position',
            'actions__approver__staff__assignments__duty',
        )
    )
    total_steps = len(steps)

    middle_steps = []
    final_approver_info = None
    final_date = ''

    for idx, step in enumerate(steps):
        is_final = (idx == total_steps - 1)

        approved_action = None
        for action in step.actions.all():
            if action.action == 'approved':
                approved_action = action
                break

        approver_obj = approved_action.approver if approved_action else next(iter(step.approvers.all()), None)
        duty_title, person_name = _get_staff_duty_or_name(approver_obj, is_final=is_final)

        if is_final:
            if not duty_title:
                duty_title = step.role_label or '대표이사'
            final_approver_info = {
                'display_title': duty_title,
                'name': person_name,
            }
            if approved_action and approved_action.acted_at:
                final_date = timezone.localtime(approved_action.acted_at).strftime('%Y. %m. %d.')
        else:
            # 중간 단계: 직책이 있으면 직책 표기, 팀원이면 이름만
            middle_steps.append({
                'display_title': duty_title, # 빈 문자열이면 템플릿에서 이름만 렌더링
                'name': person_name,
            })

    if not final_approver_info:
        duty_title, person_name = _get_staff_duty_or_name(drafter, is_final=True)
        final_approver_info = {
            'display_title': duty_title or '대표이사',
            'name': person_name,
        }

    if not final_date:
        if approval_doc.completed_at:
            final_date = timezone.localtime(approval_doc.completed_at).strftime('%Y. %m. %d.')
        elif letter.issue_date:
            final_date = letter.issue_date.strftime('%Y. %m. %d.')

    # 승인(전결)권자 직접 기안 1인 단독 결재 여부 확인
    if letter.is_solo_approval:
        is_solo = True
    else:
        is_solo = False
        clean_drafter_name = _strip_drafter_titles(drafter_name)
        final_name = (final_approver_info.get('name') or '').strip()
        if len(middle_steps) == 0:
            if clean_drafter_name and final_name and clean_drafter_name == final_name:
                is_solo = True
            elif representative_name and clean_drafter_name == representative_name:
                is_solo = True

    date_label = '시행' if letter.dispatched_at else '승인'
    if not letter.dispatched_at and final_approver_info.get('display_title') in ['현장소장', '프로젝트 PM', '프로젝트PM', 'PM', '소장', '본부장', '팀장']:
        date_label = '전결'

    return {
        'is_solo': is_solo,
        'drafter': None if is_solo else {'display_title': '담당', 'name': drafter_name},
        'middle_steps': middle_steps,
        'final_approver': final_approver_info,
        'final_date': final_date,
        'date_label': date_label,
    }


def generate_official_letter_pdf(letter):
    """
    공문 PDF 생성

    Args:
        letter: OfficialLetter 인스턴스

    Returns:
        ContentFile: 생성된 PDF 파일
    """
    # 회사 로고 Data URI / URL 가져오기
    logo_url = None
    try:
        logo = Logo.objects.get(company=letter.company)
        if logo.generic_logo:
            logo_url = _field_to_data_uri(logo.generic_logo) or logo.generic_logo.url
    except Logo.DoesNotExist:
        pass

    # 날인 인감 이미지 Data URI / URL 가져오기
    seal_url = None
    if letter.seal and letter.seal.seal_image:
        try:
            seal_url = _field_to_data_uri(letter.seal.seal_image) or letter.seal.seal_image.url
        except Exception:
            pass

    co_seal_url = None
    if letter.co_seal and letter.co_seal.seal_image:
        try:
            co_seal_url = _field_to_data_uri(letter.co_seal.seal_image) or letter.co_seal.seal_image.url
        except Exception:
            pass

    # 결재선 추출
    approval_line = get_letter_approval_line(letter)

    # 발신자 연락처 추출 (기안자 Staff 직통 연락처 우선, 미등록 시 회사 대표 연락처)
    drafter_user = letter.approval_document.drafter if letter.approval_document else letter.creator
    drafter_staff = getattr(drafter_user, 'staff', None) if drafter_user else None
    company = letter.company

    sender_contact = {
        'phone': (drafter_staff.direct_phone if drafter_staff and drafter_staff.direct_phone else getattr(company, 'phone', '')) or '',
        'fax': (drafter_staff.direct_fax if drafter_staff and drafter_staff.direct_fax else getattr(company, 'fax', '')) or '',
        'email': (drafter_staff.email if drafter_staff and drafter_staff.email else getattr(company, 'email', '')) or '',
    }

    # 공문 본문 마크다운 -> 안전 HTML 변환 (HTML 태그 이스케이프 및 화이트리스트 정제)
    import markdown2
    letter_content_html = ''
    if letter.content:
        normalized_content = letter.content.replace('\r\n', '\n')
        # 1) 행 시작의 숫자+마침표('1. ', '2. ')가 마크다운 <ol> 리스트로 자동 변환되어 숫자와 텍스트가 분리되는 현상 방지
        list_escaped = re.sub(r'(?m)^(\s*\d+)\.\s+', r'\1\\. ', normalized_content)
        # 2) 3개 이상 연속된 엔터(빈 줄 1개 이상)가 있을 때, 마크다운 파서가 이를 1개 문단 분리로 축약하지 않도록 센티넬 토큰 삽입
        empty_line_token = 'DOCSEMPTYLINESENTINEL9f8e7d'
        preprocessed_content = re.sub(
            r'\n{3,}',
            lambda m: '\n\n' + ((f'{empty_line_token}\n\n') * (len(m.group(0)) - 2)),
            list_escaped
        )
        raw_html = markdown2.markdown(
            preprocessed_content,
            extras=['tables', 'break-on-newline', 'crlf'],
            safe_mode='escape',
        )
        raw_html = raw_html.replace(f'<p>{empty_line_token}</p>', '<p class="empty-line">&nbsp;</p>')
        raw_html = raw_html.replace(empty_line_token, '<p class="empty-line">&nbsp;</p>')
        sanitized_html = _sanitize_letter_html(raw_html)
        # HTML 태그 외부의 2개 이상 연속 스페이스('  +')를 &nbsp;로 변환하여 PDF 렌더링 시 다중 띄어쓰기 보존
        parts = re.split(r'(<[^>]+>)', sanitized_html)
        for i in range(len(parts)):
            if not parts[i].startswith('<'):
                lines = parts[i].split('\n')
                new_lines = []
                for l in lines:
                    if l.strip():
                        l = re.sub(r'  +', lambda m: '&nbsp;' * len(m.group(0)), l)
                    new_lines.append(l)
                parts[i] = '\n'.join(new_lines)
        letter_content_html = ''.join(parts)

    # 대표이사/발송자 정보 (발신 명의 표기용)
    reps_info = company.get_representatives_info() if hasattr(company, 'get_representatives_info') else []
    default_rep_name = reps_info[0]['name'] if reps_info else company.get_representative_staff_name()
    default_rep_title = reps_info[0]['title'] if reps_info else '대표이사'

    # 발신자 직책 및 성명 결정:
    # 1. 공문에 직접 명시된 sender_duty_title / sender_name (단독/수동 발송 시 지정값)
    # 2. 전자결재 승인 건인 경우 최종 승인(전결)권자 직책/성명
    # 3. 인장에 등록된 사내 총괄 관리책임자(internal_manager) 정보
    # 4. 기본값 (대표이사 정보)
    rep_single_title = getattr(letter, 'sender_duty_title', '') or ''
    rep_single_name = getattr(letter, 'sender_name', '') or ''

    if not rep_single_name and letter.approval_document and approval_line.get('final_approver'):
        final_info = approval_line['final_approver']
        rep_single_title = final_info.get('display_title') or default_rep_title
        rep_single_name = final_info.get('name') or default_rep_name

    if not rep_single_name and letter.seal and getattr(letter.seal, 'internal_manager', None):
        mgr = letter.seal.internal_manager
        mgr_duty = getattr(mgr, 'duty', None)
        mgr_pos = getattr(mgr, 'position', None)
        rep_single_title = (mgr_duty.name if mgr_duty else (mgr_pos.name if mgr_pos else '')) or default_rep_title
        rep_single_name = mgr.name

    if not rep_single_title:
        rep_single_title = default_rep_title
    if not rep_single_name:
        rep_single_name = default_rep_name

    prefetch_related_objects([letter], 'attachments')
    attachments_list = list(letter.attachments.all())

    # 템플릿 컨텍스트 준비
    context = {
        'letter': letter,
        'attachments_list': attachments_list,
        'letter_content_html': letter_content_html,
        'company': company,
        'logo_url': logo_url,
        'seal_url': seal_url,
        'co_seal_url': co_seal_url,
        'sender_display_type': getattr(letter, 'sender_display_type', 'company_only'),
        'reps_info': reps_info,
        'rep_single_name': rep_single_name,
        'rep_single_title': rep_single_title,
        'approval_line': approval_line,
        'sender_contact': sender_contact,
    }

    # 1차 렌더링: 최종 페이지의 document-bottom 위치 측정하여 바닥 밀착용 spacer 계산
    base_dir = str(settings.BASE_DIR)
    html_string = render_to_string('pdf/official_letter.html', context)
    doc = HTML(string=html_string, base_url=base_dir, url_fetcher=PdfExportMixin.safe_url_fetcher).render()

    def _find_bottom_box(box):
        elem = getattr(box, 'element', None)
        if elem is not None and getattr(box, 'element_tag', None) == 'div' and elem.get('class') == 'document-bottom':
            return box
        for child in getattr(box, 'children', []):
            res = _find_bottom_box(child)
            if res is not None:
                return res
        return None

    if doc.pages:
        last_page = doc.pages[-1]
        b_box = _find_bottom_box(last_page._page_box)
        if b_box is not None:
            # @page margin-bottom: 1.6cm = 1.6 * 96 / 2.54 px
            bottom_margin = 1.6 * 96 / 2.54
            target_y = last_page.height - bottom_margin - b_box.height
            needed_spacer = int(target_y - b_box.position_y)
            if needed_spacer > 0:
                context['bottom_spacer_height'] = needed_spacer
                html_string = render_to_string('pdf/official_letter.html', context)
                doc = HTML(
                    string=html_string, base_url=base_dir, url_fetcher=PdfExportMixin.safe_url_fetcher
                ).render()

    # 최종 PDF 파일 버퍼에 작성
    pdf_buffer = io.BytesIO()
    doc.write_pdf(target=pdf_buffer)

    # ContentFile 생성
    pdf_buffer.seek(0)
    filename = letter.get_pdf_filename()

    return ContentFile(pdf_buffer.read(), name=filename)
