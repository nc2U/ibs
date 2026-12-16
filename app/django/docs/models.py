import os
import re
from datetime import timedelta

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import UploadedFile
from django.db import models, transaction
from django.db.models import F, Q
from django.utils import timezone

from _utils.file_cleanup import file_cleanup_signals
from _utils.file_upload import (
    generate_safe_filename,
    get_docs_file_path,
    get_docs_image_path,
    get_letter_pdf_path,
    populate_file_meta,
)
from .courts import COURT_CHOICES

DOC_TYPE_CHOICES = (('1', '일반문서'), ('2', '소송기록'))


class Category(models.Model):
    doc_type = models.CharField('유형', max_length=1, choices=DOC_TYPE_CHOICES, null=True, blank=True)
    color = models.CharField('색상', max_length=21, null=True, blank=True)
    name = models.CharField('이름', max_length=100, db_index=True)
    parent = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, verbose_name='상위 카테고리')
    order = models.PositiveSmallIntegerField('정렬 순서', default=0)
    active = models.BooleanField('사용중', default=True)
    default = models.BooleanField('기본값', default=False)

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.parent_id:
            if self.pk and self.parent_id == self.pk:
                raise ValidationError({'parent': '자기 자신을 상위 카테고리로 지정할 수 없습니다.'})
            if self.doc_type and self.parent.doc_type and self.doc_type != self.parent.doc_type:
                raise ValidationError({'parent': '상위 카테고리의 유형(문서/소송)이 일치하지 않습니다.'})
            visited = {self.pk} if self.pk else set()
            curr = self.parent
            while curr is not None:
                if curr.pk in visited:
                    raise ValidationError({'parent': '상위 카테고리 지정에 순환 참조가 발생합니다.'})
                if curr.pk:
                    visited.add(curr.pk)
                curr = curr.parent

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['order', 'id']
        verbose_name = '01. 카테고리'
        verbose_name_plural = '01. 카테고리'


class BaseModel(models.Model):
    deleted = models.DateTimeField('휴지통', null=True, blank=True, db_index=True)

    class Meta:
        abstract = True

    def soft_delete(self):
        """Mark the instance as deleted."""
        self.deleted = timezone.now()
        self.save(update_fields=['deleted'])

    def restore(self):
        """Restore a soft-deleted instance."""
        self.deleted = None
        self.save(update_fields=['deleted'])


class SoftDeleteManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(deleted=None)


class Document(BaseModel):
    issue_project = models.ForeignKey('work.IssueProject', on_delete=models.PROTECT, verbose_name='업무 프로젝트')
    doc_type = models.CharField('유형', max_length=1, choices=DOC_TYPE_CHOICES, null=True, blank=True, db_index=True)
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='카테고리')
    lawsuit = models.ForeignKey('docs.LawsuitCase', on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='사건번호')
    title = models.CharField('제목', max_length=255, db_index=True)
    execution_date = models.DateField('문서 시행일자', null=True, blank=True, help_text='문서 발신/수신/시행일자')
    description = models.CharField('설명', max_length=255, blank=True, default='')
    hit = models.PositiveIntegerField('조회수', default=0)
    ip = models.GenericIPAddressField('아이피', null=True, blank=True)
    device = models.CharField('등록기기', max_length=255, blank=True, default='')
    is_pinned = models.BooleanField('상단 고정', default=False)

    # ── 보안 등급 (4단계) ──────────────────────────────────────────────
    SECURITY_PRIVATE = '1'  # 비공개: 작성자 + 명시적 허가자만
    SECURITY_TEAM = '2'  # 팀 공개: 작성자의 소속 부서원
    SECURITY_PROJECT = '3'  # 프로젝트 공개: 해당 워크스페이스 멤버
    SECURITY_COMPANY = '4'  # 전사 공개: 로그인한 모든 직원
    SECURITY_LEVEL_CHOICES = (
        (SECURITY_PRIVATE, '1등급 비공개 (작성자/허가자)'),
        (SECURITY_TEAM, '2등급 팀 공개 (소속 부서)'),
        (SECURITY_PROJECT, '3등급 프로젝트 공개 (워크스페이스 멤버)'),
        (SECURITY_COMPANY, '4등급 전사 공개'),
    )
    security_level = models.CharField(
        '보안 등급', max_length=1,
        choices=SECURITY_LEVEL_CHOICES, default=SECURITY_PROJECT,
        db_index=True,
        help_text='1:비공개 / 2:팀공개 / 3:프로젝트공개 / 4:전사공개',
    )

    # ── 명시적 열람 허가자 (등급 초월) ────────────────────────────────
    allowed_users = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True,
        related_name='granted_documents',
        verbose_name='개별 열람 허가자',
        help_text='보안 등급과 무관하게 열람을 허가할 사용자',
    )

    is_blind = models.BooleanField('숨김', default=False, db_index=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, verbose_name='등록자')
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='updated_documents', verbose_name='편집자')
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    objects = SoftDeleteManager()  # Default manager (exclude soft-deleted)
    all_objects = models.Manager()  # Include all objects

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if self.category_id and self.doc_type and self.category.doc_type and self.category.doc_type != self.doc_type:
            raise ValidationError({
                'category': '선택한 카테고리의 문서 유형이 일치하지 않습니다.'
            })
        if self.lawsuit and self.issue_project_id:
            if self.lawsuit.issue_project_id != self.issue_project_id:
                raise ValidationError({
                    'lawsuit': '연결된 소송 사건의 프로젝트가 문서의 프로젝트와 일치하지 않습니다.'
                })

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    @property
    def is_new(self):
        if not self.created:
            return False
        return timezone.now() < self.created + timedelta(days=3)

    def is_visible_to(self, user, include_deleted: bool = False) -> bool:
        """
        사용자의 이 문서 열람 가능 여부를 판단합니다.

        판단 순서:
        1. 미인증 / 소프트 삭제(휴지통 제외 옵션 미지정 시) / 잠금보관 워크스페이스 차단
        2. 슈퍼유저 / work_manager → 전체 허용 (단, 잠금보관 제외)
        3. is_blind → 위 관리자만 허용 (일반 사용자 차단)
        4. 작성자 본인 → 허용
        5. allowed_users(명시적 허가자) → 허용
        6. security_level별 조건 판단
        """
        if not user or not user.is_authenticated:
            return False
        if not include_deleted and self.deleted is not None:
            return False
        if getattr(self.issue_project, 'status', None) == '9':
            return False
        if user.is_superuser or getattr(user, 'work_manager', False):
            return True
        if self.is_blind:
            return False
        if self.creator_id and self.creator_id == user.pk:
            return True
        if self.allowed_users.filter(pk=user.pk).exists():
            return True

        level = self.security_level
        if level == self.SECURITY_COMPANY:
            doc_company_id = getattr(self.issue_project, 'company_id', None)
            if not doc_company_id:
                return True
            from company.models import Staff
            from work.models.project import Member
            return (
                Staff.objects.filter(user=user, company_id=doc_company_id).exists()
                or Member.objects.filter(user=user, project__company_id=doc_company_id).exists()
            )
        if level == self.SECURITY_PROJECT:
            return self.issue_project.members.filter(user=user).exists()
        if level == self.SECURITY_TEAM:
            if not self.creator_id:
                return False
            from company.models import StaffAssignment
            creator_dept_ids = StaffAssignment.objects.filter(
                staff__user_id=self.creator_id,
                department_id__isnull=False,
            ).values_list('department_id', flat=True)
            return StaffAssignment.objects.filter(
                staff__user=user,
                department_id__in=creator_dept_ids,
            ).exists()
        # SECURITY_PRIVATE (1등급): 위 조건 모두 불충족
        return False

    class Meta:
        base_manager_name = 'all_objects'
        ordering = ['-is_pinned', '-created']
        verbose_name = '02. 문서'
        verbose_name_plural = '02. 문서'
        indexes = [
            models.Index(
                fields=['issue_project', 'deleted', '-is_pinned', '-created'],
                name='docs_doc_proj_del_pin_crt_idx',
            ),
            GinIndex(fields=['title'], opclasses=['gin_trgm_ops'], name='docs_document_title_trgm'),
            GinIndex(fields=['description'], opclasses=['gin_trgm_ops'], name='docs_document_desc_trgm'),
        ]


class Link(models.Model):
    docs = models.ForeignKey(Document, on_delete=models.CASCADE, verbose_name='문서', related_name='links')
    link = models.URLField(max_length=500, verbose_name='링크')
    description = models.CharField('부가설명', max_length=255, blank=True, default='')
    hit = models.PositiveIntegerField('클릭수', default=0)
    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='등록자'
    )
    created = models.DateTimeField('등록일', auto_now_add=True)

    def __str__(self):
        return self.link


class File(models.Model):
    docs = models.ForeignKey(Document, on_delete=models.CASCADE, verbose_name='문서', related_name='files')
    file = models.FileField(upload_to=get_docs_file_path, storage=default_storage, verbose_name='파일')
    file_name = models.CharField('파일명', max_length=255, blank=True, db_index=True)
    file_type = models.CharField('타입', max_length=80, blank=True)
    file_size = models.PositiveBigIntegerField('사이즈', blank=True, null=True)
    description = models.CharField('부가설명', max_length=255, blank=True, default='')
    hit = models.PositiveIntegerField('다운로드수', default=0)
    created = models.DateTimeField('등록일', auto_now_add=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='등록자')

    def __str__(self):
        return self.file_name or (self.file.name.split('/')[-1] if self.file else str(self.pk))

    def save(self, *args, **kwargs):
        if self.file and (isinstance(getattr(self.file, 'file', None), UploadedFile) or not self.file_name):
            populate_file_meta(self)
        super().save(*args, **kwargs)


file_cleanup_signals(File)  # 파일인스턴스 직접 삭제시


class Image(models.Model):
    docs = models.ForeignKey(Document, on_delete=models.CASCADE, verbose_name='문서',
                             related_name='images')
    image = models.ImageField(upload_to=get_docs_image_path, storage=default_storage, verbose_name='이미지')
    image_name = models.CharField('파일명', max_length=255, blank=True, db_index=True)
    image_type = models.CharField('타입', max_length=30, blank=True)
    image_size = models.PositiveBigIntegerField('사이즈', blank=True, null=True)
    created = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.image_name or (self.image.name.split('/')[-1] if self.image else str(self.pk))

    def save(self, *args, **kwargs):
        if self.image and (isinstance(getattr(self.image, 'file', None), UploadedFile) or not self.image_name):
            populate_file_meta(self, file_field='image', name_field='image_name', type_field='image_type',
                               size_field='image_size')
        super().save(*args, **kwargs)


file_cleanup_signals(Image)  # 파일인스턴스 직접 삭제시


class LawsuitCase(models.Model):
    issue_project = models.ForeignKey('work.IssueProject', on_delete=models.PROTECT, verbose_name='업무 프로젝트')
    SORT_CHOICES = (('1', '민사'), ('2', '형사'), ('3', '행정'), ('4', '신청'), ('5', '집행'))
    sort = models.CharField('유형', max_length=1, choices=SORT_CHOICES)
    LEVEL_CHOICES = (
        ('1', '1심'), ('2', '2심'), ('3', '3심'), ('4', '고소/수사'),
        ('5', '신청'), ('6', '항고/이의'), ('7', '압류/추심'), ('8', '정지/이의'))
    level = models.CharField('심급', max_length=1, choices=LEVEL_CHOICES, blank=True)
    related_case = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, verbose_name='관련사건',
                                     help_text='본안 사건인 경우 원심 사건, 신청/집행 사건인 경우 관련 본안 사건 지정')
    COURT_CHOICES = COURT_CHOICES
    court = models.CharField('법원명', max_length=10, choices=COURT_CHOICES, blank=True, default='')
    other_agency = models.CharField('기타 처리기관', max_length=30, blank=True, default='',
                                    help_text='사건 유형이 기소 전 형사 사건인 경우 해당 수사기관을 기재')
    case_number = models.CharField('사건번호', max_length=20, db_index=True)
    case_name = models.CharField('사건명', max_length=30, db_index=True)
    plaintiff = models.CharField('원고(신청인)', max_length=30, blank=True, default='')
    plaintiff_attorney = models.CharField('원고 대리인', max_length=50, blank=True, default='')
    plaintiff_case_price = models.PositiveBigIntegerField('원고 소가', null=True, blank=True)
    defendant = models.CharField('피고(피신청인)', max_length=30)
    defendant_attorney = models.CharField('피고 대리인', max_length=50, blank=True, default='')
    defendant_case_price = models.PositiveBigIntegerField('피고 소가', null=True, blank=True)
    related_debtor = models.CharField('제3채무자', max_length=30, blank=True, default='')
    case_start_date = models.DateField('사건개시일', db_index=True)
    case_end_date = models.DateField('사건종결일', null=True, blank=True, db_index=True)
    summary = models.TextField('개요 및 경과', blank=True, default='')
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, verbose_name='등록자',
                                related_name='lawsuitcases')
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='updated_lawsuitcases', verbose_name='편집자')
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)

    def __str__(self):
        agency = self.get_court_display() if self.get_court_display() else self.other_agency
        return f'{agency} {self.case_number} {self.case_name}'

    def clean(self):
        super().clean()
        if self.related_case_id:
            if self.pk and self.related_case_id == self.pk:
                raise ValidationError({
                    'related_case': '자기 자신을 관련 사건으로 지정할 수 없습니다.'
                })
            if self.issue_project_id and self.related_case.issue_project_id != self.issue_project_id:
                raise ValidationError({
                    'related_case': '관련 사건의 프로젝트가 현재 소송 사건의 프로젝트와 일치하지 않습니다.'
                })
            visited = {self.pk} if self.pk else set()
            curr = self.related_case
            while curr is not None:
                if curr.pk in visited:
                    raise ValidationError({
                        'related_case': '관련 사건 지정에 순환 참조가 발생합니다.'
                    })
                if curr.pk:
                    visited.add(curr.pk)
                curr = curr.related_case
        if self.case_start_date and self.case_end_date and self.case_start_date > self.case_end_date:
            raise ValidationError({
                'case_end_date': '사건종결일은 사건개시일보다 빠를 수 없습니다.'
            })

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['-case_start_date', '-id']
        verbose_name = '03. 소송사건'
        verbose_name_plural = '03. 소송사건'
        constraints = [
            models.CheckConstraint(
                condition=Q(case_end_date__isnull=True) | Q(case_start_date__isnull=True) | Q(case_end_date__gte=F('case_start_date')),
                name='lawsuitcase_end_gte_start',
            ),
        ]


# ============================================================
# 공문 관리 (Official Letter)
# ============================================================

def _get_company_prefix(company):
    prefix = company.short_name.strip() if getattr(company, 'short_name', None) else ''
    if not prefix and getattr(company, 'name', None):
        prefix = re.sub(r'\(주\)|주식회사|\s+', '', company.name)
    if not prefix and getattr(company, 'pk', None):
        prefix = f'C{company.pk}'
    return prefix


class LetterSequence(models.Model):
    """회사별 연도별 공문 번호 시퀀스 관리"""
    company = models.ForeignKey('company.Company', on_delete=models.PROTECT,
                                related_name='letter_sequences', verbose_name='회사')
    year = models.PositiveIntegerField('연도')
    last_sequence = models.PositiveIntegerField('마지막 번호', default=0)

    class Meta:
        ordering = ['-year']
        unique_together = ['company', 'year']
        verbose_name = '05. 공문 번호 시퀀스'
        verbose_name_plural = '05. 공문 번호 시퀀스'

    def __str__(self):
        return f'{self.company.name} - {self.year}'

    @classmethod
    def _get_prefix(cls, company):
        return _get_company_prefix(company)

    @classmethod
    def peek_next_document_number(cls, company):
        """다음에 발급될 예상 문서번호 조회 (시퀀스를 증가시키지 않음)"""
        current_year = timezone.localdate().year
        sequence = cls.objects.filter(company=company, year=current_year).first()
        next_seq = (sequence.last_sequence + 1) if sequence else 1
        prefix = cls._get_prefix(company)
        if prefix:
            return f'{prefix}-{current_year}-{next_seq:03d}'
        return f'{current_year}-{next_seq:03d}'

    @classmethod
    def get_next_document_number(cls, company):
        """다음 문서번호 생성 ([회사약칭]-YYYY-NNN 형식, 시퀀스 원자적 증가)"""
        current_year = timezone.localdate().year

        with transaction.atomic():
            sequence, created = cls.objects.select_for_update().get_or_create(
                company=company,
                year=current_year,
                defaults={'last_sequence': 0}
            )
            sequence.last_sequence += 1
            sequence.save(update_fields=['last_sequence'])

        prefix = cls._get_prefix(company)
        if prefix:
            return f'{prefix}-{current_year}-{sequence.last_sequence:03d}'
        return f'{current_year}-{sequence.last_sequence:03d}'


class OfficialLetter(models.Model):
    """공문 모델"""
    company = models.ForeignKey('company.Company', on_delete=models.PROTECT, related_name='official_letters',
                                verbose_name='회사')  # 회사
    document_number = models.CharField('문서번호', max_length=50, db_index=True,
                                       editable=False)  # 문서번호 (회사별 고유, 자동 생성)
    recipient_name = models.CharField('수신처명', max_length=100)  # 수신처 정보
    via = models.CharField('경유', max_length=100, blank=True, default='', help_text='최종 수신처로 가기 전 거치는 중간 기관 또는 부서')
    recipient_reference = models.CharField('참조', max_length=100, blank=True, default='', help_text='참조인 또는 부서')
    title = models.CharField('제목', max_length=255, db_index=True)  # 제목
    content = models.TextField('내용')  # 내용
    seal = models.ForeignKey('company.CompanySeal', on_delete=models.SET_NULL, null=True, blank=True,
                             related_name='official_letters', verbose_name='날인 인감')
    co_seal = models.ForeignKey('company.CompanySeal', on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='co_official_letters', verbose_name='공동대표 보조 인감',
                                help_text='공동대표 체제 시 두 번째 대표이사의 날인 인감')

    SENDER_DISPLAY_CHOICES = (
        ('company_only', '회사명만 표기 (주식회사 OOO)'),
        ('company_rep', '회사명 + 대표직함 및 성명 표기 (주식회사 OOO 대표이사 홍길동)'),
        ('co_rep', '공동대표 병기 (공동대표이사 A & B 나란히 날인)'),
    )
    sender_display_type = models.CharField(
        '발신 명의 표기 방식', max_length=20, choices=SENDER_DISPLAY_CHOICES, default='company_only',
        help_text='공문서 하단 중앙 발신 명의 및 인장 날인 형태 선택'
    )
    sender_duty_title = models.CharField(
        '발신 명의 표기 직책', max_length=20, blank=True, default='',
        help_text='예: 대표이사, 본부장, 프로젝트 PM (단독/직접 발송 시 지정, 미지정 시 결재선/기본값 자동 산출)'
    )
    sender_name = models.CharField(
        '발신 명의 표기 성명', max_length=30, blank=True, default='',
        help_text='예: 유용식, 고창균 (단독/직접 발송 시 지정, 미지정 시 결재선/기본값 자동 산출)'
    )

    issue_date = models.DateField(
        '발신 요청일(예정일)',
        db_index=True,
        help_text='기안자가 희망하는 발신 예정일/요청일. 실제 공문서 시행일자는 최종 결재 승인일(또는 발송 완료일)로 자동 확정됩니다.'
    )
    sender_zipcode = models.CharField('발신 우편번호', max_length=5, blank=True, default='')
    sender_address = models.CharField('발신 주소', max_length=255, blank=True, default='')

    drafter_name = models.CharField('기안/담당자명', max_length=50)  # 기안/담당자 정보
    drafter_position = models.CharField('기안/담당 직위', max_length=50, blank=True, default='')
    is_solo_approval = models.BooleanField(
        '승인(전결)권자 직접 기안 (담당 생략)', default=False,
        help_text='대표이사, 본부장, 프로젝트 PM 등 최종 승인(전결)권자가 직접 기안하여 공문서 하단 담당자란을 생략하고 단독 결재로 처리하는 경우'
    )

    recipient_address = models.CharField('수신처 주소', max_length=255, blank=True, default='')
    recipient_contact = models.CharField('수신처 연락처', max_length=50, blank=True, default='')

    attachment_text = models.TextField('붙임 텍스트', blank=True, default='',
                                       help_text='직접 텍스트로 붙임 목록을 기입할 경우 사용')

    DISCLOSURE_CHOICES = (
        ('1', '공개'),
        ('2', '부분공개'),
        ('3', '비공개'),
    )
    disclosure_type = models.CharField(
        '공개 구분', max_length=1, choices=DISCLOSURE_CHOICES, default='1',
        help_text='1: 공개, 2: 부분공개, 3: 비공개(영업비밀/대외비)'
    )

    DISPATCH_METHOD_CHOICES = (
        ('email', '이메일'),
        ('registered_mail', '등기우편'),
        ('direct', '인편/직접교부'),
        ('courier', '퀵/택배'),
        ('fax', '팩스'),
        ('etc', '기타'),
    )
    dispatch_method = models.CharField('발송 방법', max_length=20, choices=DISPATCH_METHOD_CHOICES,
                                       default='email')
    tracking_number = models.CharField('등기/송장 번호', max_length=50, blank=True, default='',
                                       help_text='등기우편 번호, 송장번호, 팩스 확인번호 등')
    dispatched_at = models.DateTimeField('발송 완료일시', null=True, blank=True)

    pdf_file = models.FileField('PDF 파일', max_length=500, upload_to=get_letter_pdf_path, storage=default_storage,
                                null=True, blank=True)  # 생성된 PDF
    APPROVAL_MODE_CHOICES = (
        ('approval', '전자결재 상신 발송'),
        ('manual', '단독 / 직접 발송'),
    )
    approval_mode = models.CharField(
        '발송 결재 방식', max_length=10, choices=APPROVAL_MODE_CHOICES,
        default='approval', db_index=True,
        help_text='approval: 사내 전자결재 품의 연동, manual: 전자결재 생략 단독/직접 발송'
    )
    APPROVAL_STATUS_CHOICES = (
        ('none', '미상신'),
        ('pending', '결재진행중'),
        ('approved', '결재승인'),
        ('rejected', '반려'),
    )
    approval_document = models.ForeignKey(
        'approval.ApprovalDocument', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='official_letters',
        verbose_name='연동 전자결재 문서'
    )
    approval_status = models.CharField(
        '결재 상태', max_length=10, choices=APPROVAL_STATUS_CHOICES,
        default='none', db_index=True
    )
    parent_inbound_letter = models.ForeignKey(
        'docs.InboundLetter', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='reply_letters',
        verbose_name='회신 대상 수신공문',
        help_text='이 공문이 특정 수신 공문에 대한 회신(답신)인 경우 연결'
    )
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, verbose_name='작성자', related_name='created_letters')  # 메타데이터
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='수정자',
                                related_name='updated_letters')
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('수정일시', auto_now=True)

    class Meta:
        ordering = ['-issue_date', '-created']
        verbose_name = '06. 공문'
        verbose_name_plural = '06. 공문'
        constraints = [
            models.UniqueConstraint(
                fields=['company', 'document_number'],
                name='unique_official_letter_number_per_company',
            ),
        ]

    def __str__(self):
        return f'{self.document_number} - {self.title}'

    def clean(self):
        super().clean()
        if self.company_id:
            if self.seal and self.seal.company_id != self.company_id:
                raise ValidationError({
                    'seal': '날인 인감의 소속 회사가 공문 발행 회사와 일치하지 않습니다.'
                })
            if self.co_seal and self.co_seal.company_id != self.company_id:
                raise ValidationError({
                    'co_seal': '공동대표 인감의 소속 회사가 공문 발행 회사와 일치하지 않습니다.'
                })
            if self.seal_id and self.co_seal_id and self.seal_id == self.co_seal_id:
                raise ValidationError({
                    'co_seal': '대표 인감과 공동대표 인감은 서로 달라야 합니다.'
                })
            if self.parent_inbound_letter and self.parent_inbound_letter.company_id != self.company_id:
                raise ValidationError({
                    'parent_inbound_letter': '회신 대상 수신 공문의 회사가 공문 발행 회사와 일치하지 않습니다.'
                })
            if self.approval_document_id and self.approval_document:
                app_company = getattr(self.approval_document, 'company', None)
                if app_company and app_company.pk != self.company_id:
                    raise ValidationError({
                        'approval_document': '연동된 전자결재 문서의 회사가 공문 발행 회사와 일치하지 않습니다.'
                    })

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        skip_clean_fields = {'pdf_file', 'approval_status', 'dispatched_at', 'approval_document'}
        if not (update_fields and set(update_fields).issubset(skip_clean_fields)):
            self.clean()
        # 문서번호 자동 생성과 저장을 동일 트랜잭션으로 묶어 실패 시 채번 소실 방지
        with transaction.atomic():
            if not self.document_number:
                self.document_number = LetterSequence.get_next_document_number(self.company)
            super().save(*args, **kwargs)

    @property
    def effective_issue_date(self):
        """
        공문서(PDF/시행)에 공식 표기되는 유효 시행일자:
        1. 이미 대외 발송이 완료된 경우: dispatched_at의 날짜 (실제 발송 시행일)
        2. 전자결재가 최종 승인된 경우:
           - 승인 완료일(completed_at)이 발신 요청일보다 늦거나 같으면 승인일 확정
           - 기안자가 먼 미래 일자로 발송 요청한 경우 요청일 유지
        3. 그 외 결재 진행 중 또는 수동 발송: 기안 시 입력한 발신 예정일(issue_date)
        """
        if self.dispatched_at:
            return timezone.localdate(self.dispatched_at)

        if self.approval_document and self.approval_document.completed_at:
            app_date = timezone.localdate(self.approval_document.completed_at)
            if not self.issue_date or app_date >= self.issue_date:
                return app_date
            return self.issue_date

        return self.issue_date

    def get_pdf_filename(self):
        """PDF 다운로드용 파일명 생성"""
        raw_title = (self.title or 'official_letter')[:30]
        safe_title = re.sub(r'[\\/:*?"<>|\r\n;\s]+', '_', raw_title).strip('_') or 'official_letter'
        safe_num = re.sub(r'[\\/:*?"<>|\r\n;\s]+', '_', self.document_number or 'doc').strip('_') or 'doc'
        return f'{safe_num}_{safe_title}.pdf'


file_cleanup_signals(OfficialLetter, file_field_names=['pdf_file'])  # PDF 파일 자동 삭제


def get_letter_attachment_path(instance, filename):
    company_id = getattr(getattr(instance, 'letter', None), 'company_id', None) or 'common'
    safe_name = generate_safe_filename(os.path.basename(filename or 'attachment'))
    date_path = timezone.localdate().strftime('%Y/%m')
    return f'official_letters/{company_id}/attachments/{date_path}/{safe_name}'


class OfficialLetterAttachment(models.Model):
    """공문 첨부파일 모델"""
    letter = models.ForeignKey(
        OfficialLetter, on_delete=models.CASCADE,
        related_name='attachments', verbose_name='공문'
    )
    file = models.FileField('첨부파일', max_length=500, upload_to=get_letter_attachment_path, storage=default_storage)
    file_size = models.PositiveBigIntegerField('파일크기', null=True, blank=True)
    name = models.CharField('붙임 명칭', max_length=255, blank=True, default='',
                            help_text='공문에 표기될 명칭 (미입력 시 파일명 사용)')
    quantity = models.CharField('수량/부수', max_length=50, blank=True, default='1부',
                                help_text='예: 1부, 2부, 1식 등')
    ordering = models.PositiveSmallIntegerField('표시 순서', default=1)
    created = models.DateTimeField('등록일시', auto_now_add=True)

    class Meta:
        ordering = ['ordering', 'id']
        verbose_name = '07. 공문 첨부파일'
        verbose_name_plural = '07. 공문 첨부파일'

    def save(self, *args, **kwargs):
        if self.file and (isinstance(getattr(self.file, 'file', None), UploadedFile) or self.file_size is None):
            try:
                self.file_size = self.file.size
            except Exception:
                pass
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name or self.file.name


file_cleanup_signals(OfficialLetterAttachment, file_field_names=['file'])


# ============================================================
# 수신 공문 관리 (Inbound Official Letter)
# ============================================================

class InboundSequence(models.Model):
    """회사별 연도별 수신 공문 접수번호 시퀀스 관리"""
    company = models.ForeignKey('company.Company', on_delete=models.PROTECT,
                                related_name='inbound_sequences', verbose_name='회사')
    year = models.PositiveIntegerField('연도')
    last_sequence = models.PositiveIntegerField('마지막 번호', default=0)

    class Meta:
        ordering = ['-year']
        unique_together = ['company', 'year']
        verbose_name = '08. 수신공문 접수번호 시퀀스'
        verbose_name_plural = '08. 수신공문 접수번호 시퀀스'

    def __str__(self):
        return f'{self.company.name} - {self.year} (수신접수)'

    @classmethod
    def _get_prefix(cls, company):
        return _get_company_prefix(company)

    @classmethod
    def peek_next_receipt_number(cls, company):
        """다음에 발급될 예상 사내 접수번호 조회 (시퀀스를 증가시키지 않음)"""
        current_year = timezone.localdate().year
        sequence = cls.objects.filter(company=company, year=current_year).first()
        next_seq = (sequence.last_sequence + 1) if sequence else 1
        prefix = cls._get_prefix(company)
        if prefix:
            return f'{prefix}-접수-{current_year}-{next_seq:03d}'
        return f'접수-{current_year}-{next_seq:03d}'

    @classmethod
    def get_next_receipt_number(cls, company):
        """다음 사내 접수번호 생성 ([회사약칭]-접수-YYYY-NNN 형식, 시퀀스 원자적 증가)"""
        current_year = timezone.localdate().year

        with transaction.atomic():
            sequence, created = cls.objects.select_for_update().get_or_create(
                company=company,
                year=current_year,
                defaults={'last_sequence': 0}
            )
            sequence.last_sequence += 1
            sequence.save(update_fields=['last_sequence'])

        prefix = cls._get_prefix(company)
        if prefix:
            return f'{prefix}-접수-{current_year}-{sequence.last_sequence:03d}'
        return f'접수-{current_year}-{sequence.last_sequence:03d}'


def get_inbound_scan_path(instance, filename):
    company_id = getattr(instance, 'company_id', None) or 'common'
    safe_name = generate_safe_filename(os.path.basename(filename or 'scan.pdf'))
    date_path = timezone.localdate().strftime('%Y/%m')
    return f'inbound_letters/{company_id}/scans/{date_path}/{safe_name}'


class InboundLetter(models.Model):
    """수신 공문 대장 모델"""
    company = models.ForeignKey(
        'company.Company', on_delete=models.PROTECT,
        related_name='inbound_letters', verbose_name='회사'
    )
    receipt_number = models.CharField(
        '사내 접수번호', max_length=50, db_index=True,
        blank=True, help_text='미입력 시 [회사약칭]-접수-YYYY-NNN 자동 발번'
    )
    document_number = models.CharField(
        '발신처 문서번호', max_length=100, db_index=True,
        help_text='발신 기관/업체에서 부여한 원본 공문 문서번호'
    )
    sender_name = models.CharField('발신처(기관/업체명)', max_length=100, db_index=True)
    sender_contact = models.CharField('발신처 연락처/담당자', max_length=100, blank=True, default='')

    received_date = models.DateField('접수일자', default=timezone.localdate, db_index=True)
    reply_due_date = models.DateField(
        '회신 기한', null=True, blank=True, db_index=True,
        help_text='대외 회신이 필요한 경우 답변 마감 기한 (D-Day 모니터링 연동)'
    )

    title = models.CharField('수신 공문 제목', max_length=255, db_index=True)
    content = models.TextField('주요 내용 및 요약', blank=True, default='')

    scan_file = models.FileField(
        '공문 원본 스캔본', max_length=500, upload_to=get_inbound_scan_path,
        storage=default_storage, null=True, blank=True,
        help_text='접수된 원본 공문서 스캔 PDF 파일'
    )

    recipient_dept = models.ForeignKey(
        'company.Department', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='assigned_inbound_letters',
        verbose_name='배부/주관 부서'
    )
    recipient_manager = models.ForeignKey(
        'company.Staff', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='managed_inbound_letters',
        verbose_name='처리 담당자'
    )

    STATUS_CHOICES = (
        ('received', '접수'),
        ('in_progress', '처리중'),
        ('replied', '회신완료'),
        ('closed', '종결'),
    )
    status = models.CharField(
        '처리 상태', max_length=20, choices=STATUS_CHOICES,
        default='received', db_index=True
    )

    approval_document = models.ForeignKey(
        'approval.ApprovalDocument', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='related_inbound_letters',
        verbose_name='연동 전자결재 품의'
    )

    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, verbose_name='접수 등록자', related_name='created_inbound_letters'
    )
    updator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, verbose_name='수정자', related_name='updated_inbound_letters'
    )
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('수정일시', auto_now=True)

    class Meta:
        ordering = ['-received_date', '-created']
        verbose_name = '09. 수신 공문'
        verbose_name_plural = '09. 수신 공문'
        constraints = [
            models.UniqueConstraint(
                fields=['company', 'receipt_number'],
                name='unique_inbound_letter_number_per_company',
            ),
            models.CheckConstraint(
                condition=Q(reply_due_date__isnull=True) | Q(reply_due_date__gte=F('received_date')),
                name='inboundletter_due_gte_received',
            ),
        ]

    def __str__(self):
        return f'[{self.receipt_number}] {self.title} ({self.sender_name})'

    def clean(self):
        super().clean()
        if self.company_id:
            if self.recipient_dept and self.recipient_dept.company_id != self.company_id:
                raise ValidationError({
                    'recipient_dept': '배부 부서의 소속 회사가 수신 공문 회사와 일치하지 않습니다.'
                })
            if self.recipient_manager and self.recipient_manager.company_id != self.company_id:
                raise ValidationError({
                    'recipient_manager': '처리 담당자의 소속 회사가 수신 공문 회사와 일치하지 않습니다.'
                })
            if self.approval_document_id and self.approval_document:
                app_company = getattr(self.approval_document, 'company', None)
                if app_company and app_company.pk != self.company_id:
                    raise ValidationError({
                        'approval_document': '연동된 전자결재 문서의 회사가 수신 공문 회사와 일치하지 않습니다.'
                    })
        if self.received_date and self.reply_due_date:
            rec_date = getattr(self.received_date, 'date', lambda: self.received_date)()
            due_date = getattr(self.reply_due_date, 'date', lambda: self.reply_due_date)()
            if rec_date > due_date:
                raise ValidationError({
                    'reply_due_date': '회신 기한은 접수일자보다 빠를 수 없습니다.'
                })

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        skip_clean_fields = {'status', 'approval_document', 'scan_file'}
        if not (update_fields and set(update_fields).issubset(skip_clean_fields)):
            self.clean()
        with transaction.atomic():
            if not self.receipt_number:
                self.receipt_number = InboundSequence.get_next_receipt_number(self.company)
            super().save(*args, **kwargs)

    @property
    def d_day(self):
        """회신 기한 D-Day 계산 (null이면 None, 당일이면 0, 지난 경우 음수, 남은 경우 양수)"""
        if not self.reply_due_date:
            return None
        today = timezone.localdate()
        return (self.reply_due_date - today).days


file_cleanup_signals(InboundLetter, file_field_names=['scan_file'])


def get_inbound_attachment_path(instance, filename):
    company_id = getattr(getattr(instance, 'letter', None), 'company_id', None) or 'common'
    safe_name = generate_safe_filename(os.path.basename(filename or 'attachment'))
    date_path = timezone.localdate().strftime('%Y/%m')
    return f'inbound_letters/{company_id}/attachments/{date_path}/{safe_name}'


class InboundLetterAttachment(models.Model):
    """수신 공문 첨부파일 모델"""
    letter = models.ForeignKey(
        InboundLetter, on_delete=models.CASCADE,
        related_name='attachments', verbose_name='수신 공문'
    )
    file = models.FileField('첨부파일', max_length=500, upload_to=get_inbound_attachment_path, storage=default_storage)
    file_size = models.PositiveBigIntegerField('파일크기', null=True, blank=True)
    name = models.CharField('첨부 명칭', max_length=255, blank=True, default='',
                            help_text='미입력 시 파일명 사용')
    quantity = models.CharField('수량/부수', max_length=50, blank=True, default='1부')
    ordering = models.PositiveSmallIntegerField('표시 순서', default=1)
    created = models.DateTimeField('등록일시', auto_now_add=True)

    class Meta:
        ordering = ['ordering', 'id']
        verbose_name = '10. 수신 공문 첨부파일'
        verbose_name_plural = '10. 수신 공문 첨부파일'

    def save(self, *args, **kwargs):
        if self.file and (isinstance(getattr(self.file, 'file', None), UploadedFile) or self.file_size is None):
            try:
                self.file_size = self.file.size
            except Exception:
                pass
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name or self.file.name


file_cleanup_signals(InboundLetterAttachment, file_field_names=['file'])

