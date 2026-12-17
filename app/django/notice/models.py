import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


_KOREAN_PHONE_RE = re.compile(r'^0(?:1[016789]|2|[3-6][1-5]|70|50\d)\d{6,8}$')
_KOREAN_REP_PHONE_RE = re.compile(r'^1[568]\d{6}$')


def normalize_korean_phone_digits(phone: str) -> str:
    """전화번호에서 공백/하이픈을 제거한 ASCII 숫자만 추출 (형식 오류 시 빈 문자열)"""
    if not isinstance(phone, str):
        return ''
    cleaned = re.sub(r'[\s\-().]', '', phone.strip())
    if not cleaned or not (cleaned.isascii() and cleaned.isdigit()):
        return ''
    return cleaned


def is_valid_korean_phone(phone: str, allow_representative: bool = False) -> bool:
    """국내 유/무선(및 옵션 시 8자리 대표번호) 전화번호 유효성 검증"""
    digits = normalize_korean_phone_digits(phone)
    if not digits:
        return False
    if allow_representative and _KOREAN_REP_PHONE_RE.fullmatch(digits):
        return True
    if not _KOREAN_PHONE_RE.fullmatch(digits):
        return False
    # 02 국번은 9~10자리, 그 외 0XX 국번은 10~11자리 허용
    if digits.startswith('02'):
        return len(digits) in (9, 10)
    return len(digits) in (10, 11)


def format_korean_phone_canonical(phone: str, allow_representative: bool = True) -> str:
    """국내 전화번호를 표준 하이픈 형식으로 정규화"""
    digits = normalize_korean_phone_digits(phone)
    if not digits:
        return ''
    if allow_representative and _KOREAN_REP_PHONE_RE.fullmatch(digits):
        return f'{digits[:4]}-{digits[4:]}'
    if digits.startswith('02'):
        if len(digits) == 9:
            return f'02-{digits[2:5]}-{digits[5:]}'
        if len(digits) == 10:
            return f'02-{digits[2:6]}-{digits[6:]}'
    elif len(digits) == 10:
        return f'{digits[:3]}-{digits[3:6]}-{digits[6:]}'
    elif len(digits) == 11:
        if digits.startswith('050'):
            return f'{digits[:4]}-{digits[4:7]}-{digits[7:]}'
        return f'{digits[:3]}-{digits[3:7]}-{digits[7:]}'
    return digits


class SalesBillIssue(models.Model):
    project = models.OneToOneField('project.Project', on_delete=models.CASCADE, verbose_name='프로젝트')
    now_payment_order = models.ForeignKey('payment.InstallmentPaymentOrder', on_delete=models.SET_NULL,
                                          null=True, blank=True, verbose_name='현재 발행회차')
    host_name = models.CharField('시행자명', max_length=20)
    host_tel = models.CharField('시행사 전화', max_length=13)
    agency = models.CharField('대행사명', max_length=20, blank=True)
    agency_tel = models.CharField('대행사 전화', max_length=13, blank=True)
    bank_account1 = models.CharField('수납은행[1]', max_length=20)
    bank_number1 = models.CharField('계좌번호[1]', max_length=25)
    bank_host1 = models.CharField('예금주[1]', max_length=20)
    bank_account2 = models.CharField('수납은행[2]', max_length=20, blank=True)
    bank_number2 = models.CharField('계좌번호[2]', max_length=25, blank=True)
    bank_host2 = models.CharField('예금주[2]', max_length=20, blank=True)
    zipcode = models.CharField('우편번호', max_length=5)
    address1 = models.CharField('주소', max_length=35)
    address2 = models.CharField('상세주소', max_length=50, blank=True)
    address3 = models.CharField('참고항목', max_length=30, blank=True)
    title = models.CharField('고지서 제목', max_length=80, db_index=True)
    content = models.TextField('고지서 내용')
    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='등록자'
    )
    created = models.DateTimeField('등록일', auto_now_add=True, null=True, blank=True)
    updated = models.DateTimeField('최종 변경일', auto_now=True)

    class Meta:
        ordering = ['id']
        verbose_name = "01. 프로젝트 고지서 정보"
        verbose_name_plural = "01. 프로젝트 고지서 정보"

    def __str__(self):
        return f'{self.project}-고지서 정보' if self.project_id else '고지서 정보'

    def clean(self):
        super().clean()
        if self.now_payment_order_id and self.project_id:
            from payment.models import InstallmentPaymentOrder
            belongs = InstallmentPaymentOrder.objects.using('default').filter(
                pk=self.now_payment_order_id, project_id=self.project_id
            ).exists()
            if not belongs:
                raise ValidationError({'now_payment_order': '현재 발행회차의 프로젝트와 고지서의 프로젝트가 일치하지 않습니다.'})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        if update_fields is None or 'now_payment_order' in update_fields or 'project' in update_fields:
            self.clean()
        super().save(*args, **kwargs)


class RegisteredSenderNumber(models.Model):
    """등록된 발신번호 (iwinv API에서 사전 등록 필요)"""
    phone_number = models.CharField('발신번호', max_length=20,
                                    help_text='iwinv 관리자 페이지에서 사전 등록된 발신번호')
    label = models.CharField('설명', max_length=50, blank=True,
                             help_text='발신번호에 대한 설명 (예: 본사, 고객센터)')
    is_active = models.BooleanField('활성화', default=True, db_index=True)
    created_at = models.DateTimeField('등록일', auto_now_add=True)
    updated_at = models.DateTimeField('수정일', auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "02. 등록된 발신번호"
        verbose_name_plural = "02. 등록된 발신번호"
        constraints = [
            models.UniqueConstraint(
                fields=['phone_number'],
                condition=Q(is_active=True),
                name='notice_uniq_active_sender_phone',
            ),
        ]

    def __str__(self):
        if self.label:
            return f'{self.phone_number} ({self.label})'
        return self.phone_number

    def clean(self):
        super().clean()
        if not self.phone_number or not is_valid_korean_phone(self.phone_number, allow_representative=True):
            raise ValidationError({'phone_number': '올바른 국내 발신번호 형식이 아닙니다.'})
        canonical = format_korean_phone_canonical(self.phone_number, allow_representative=True)
        self.phone_number = canonical
        if self.is_active:
            target_digits = normalize_korean_phone_digits(canonical)
            qs = RegisteredSenderNumber.objects.using('default').filter(is_active=True)
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            for existing_num in qs.values_list('phone_number', flat=True):
                if normalize_korean_phone_digits(existing_num) == target_digits:
                    raise ValidationError({'phone_number': '이미 등록된 활성 발신번호입니다.'})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        if update_fields is None or 'phone_number' in update_fields or 'is_active' in update_fields:
            self.clean()
        super().save(*args, **kwargs)


class MessageTemplate(models.Model):
    """메시지 템플릿"""
    MESSAGE_TYPE_CHOICES = [
        ('SMS', 'SMS'),
        ('LMS', 'LMS'),
        ('MMS', 'MMS'),
        ('KAKAO', '카카오 알림톡'),
    ]

    template_code = models.CharField('템플릿 코드', max_length=50, blank=True,
                                     help_text='카카오 알림톡 승인 템플릿 코드 (알림톡 필수)')
    title = models.CharField('템플릿 제목', max_length=100,
                             help_text='템플릿 이름 (LMS 전송 시 제목으로도 사용 가능)')
    message_type = models.CharField('메시지 타입', max_length=10,
                                    choices=MESSAGE_TYPE_CHOICES, default='SMS', db_index=True)
    content = models.TextField('메시지 내용')
    variables = models.JSONField('변수 목록', default=list, blank=True,
                                 help_text='템플릿에서 사용하는 변수 예: ["이름", "금액"]')
    is_active = models.BooleanField('활성화', default=True, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                   null=True, blank=True, verbose_name='등록자')
    created_at = models.DateTimeField('등록일', auto_now_add=True)
    updated_at = models.DateTimeField('수정일', auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "03. 메시지 템플릿"
        verbose_name_plural = "03. 메시지 템플릿"
        indexes = [
            models.Index(fields=['is_active', 'message_type']),
        ]

    def __str__(self):
        return f'{self.title} ({self.message_type})'

    def clean(self):
        super().clean()
        if self.message_type == 'KAKAO' and not (self.template_code or '').strip():
            raise ValidationError({'template_code': '카카오 알림톡 템플릿은 템플릿 코드가 필수입니다.'})
        if self.variables is not None:
            if not isinstance(self.variables, list) or len(self.variables) > 50 or not all(
                isinstance(v, str) and len(v) <= 50 for v in self.variables
            ):
                raise ValidationError({'variables': '변수 목록은 50자 이하 문자열 배열(최대 50개)이어야 합니다.'})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        if update_fields is None or any(
            f in update_fields for f in ('message_type', 'template_code', 'variables')
        ):
            self.clean()
        super().save(*args, **kwargs)


class MessageSendHistory(models.Model):
    """메시지 발송 기록 (성공한 발송만 저장)"""
    # 기본 정보
    company_id = models.CharField('조직 구분 ID', max_length=100, blank=True)
    project = models.ForeignKey('project.Project', on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='프로젝트')
    request_no = models.CharField('요청번호', max_length=100, blank=True, db_index=True,
                                  help_text='iwinv API 요청번호')

    # 발송 정보
    MESSAGE_TYPE_CHOICES = [
        ('SMS', 'SMS'),
        ('LMS', 'LMS'),
        ('MMS', 'MMS'),
        ('KAKAO', '카카오 알림톡'),
    ]
    message_type = models.CharField('메시지 타입', max_length=10, choices=MESSAGE_TYPE_CHOICES, db_index=True)
    sender_number = models.CharField('발신번호', max_length=20, db_index=True)
    title = models.CharField('제목', max_length=100, blank=True, help_text='LMS 발송 시 제목')
    message_content = models.TextField('메시지 내용')

    # 수신자 정보 (JSONField로 전체 배열 저장)
    recipients = models.JSONField('수신번호 목록', default=list, help_text='발송된 전체 수신번호 배열')
    recipient_count = models.PositiveIntegerField('수신자 수', default=0, db_index=True)

    # 예약 발송 정보
    scheduled_send = models.BooleanField('예약 발송', default=False)
    schedule_datetime = models.DateTimeField('예약 일시', null=True, blank=True)

    # 발송 시간 및 발송자
    sent_at = models.DateTimeField('발송 일시', db_index=True)
    sent_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='발송자')

    # 메타 정보
    created = models.DateTimeField('등록일', auto_now_add=True)

    class Meta:
        ordering = ['-created']
        verbose_name = "04. 메시지 발송 기록"
        verbose_name_plural = "04. 메시지 발송 기록"
        indexes = [
            models.Index(fields=['project', '-created']),
            models.Index(fields=['project', '-sent_at']),
            models.Index(fields=['-created']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(scheduled_send=False) | Q(schedule_datetime__isnull=False),
                name='notice_history_schedule_dt_required',
            ),
        ]

    def __str__(self):
        sent_str = timezone.localtime(self.sent_at).strftime('%Y-%m-%d %H:%M') if self.sent_at else '-'
        return f'{self.message_type} - {self.sender_number} ({self.recipient_count}명) - {sent_str}'


class EmailNotice(models.Model):
    """계약자 대상 대량 이메일 발송"""
    STATUS_CHOICES = (
        ('pending', '발송 대기'),
        ('sending', '발송 중'),
        ('completed', '발송 완료'),
        ('failed', '발송 실패'),
    )

    project = models.ForeignKey('project.Project', on_delete=models.CASCADE,
                                related_name='email_notices', verbose_name='프로젝트')
    title = models.CharField('이메일 제목', max_length=150)
    content = models.TextField('이메일 본문 (HTML)')
    sender_name = models.CharField('발신자명', max_length=50, blank=True, default='')
    sender_email = models.EmailField('발신 이메일', blank=True, default='')
    total_recipients = models.PositiveIntegerField('총 수신자 수', default=0)
    success_count = models.PositiveIntegerField('발송 성공 건수', default=0)
    fail_count = models.PositiveIntegerField('발송 실패 건수', default=0)
    status = models.CharField('발송 상태', max_length=15, choices=STATUS_CHOICES, default='pending', db_index=True)
    sent_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='발송자')
    created = models.DateTimeField('등록일시', auto_now_add=True)
    completed_at = models.DateTimeField('완료일시', null=True, blank=True)

    class Meta:
        ordering = ['-created']
        verbose_name = "05. 이메일 발송 관리"
        verbose_name_plural = "05. 이메일 발송 관리"
        indexes = [
            models.Index(fields=['project', '-created']),
            models.Index(fields=['-created']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(success_count__lte=F('total_recipients')) & Q(fail_count__lte=F('total_recipients')),
                name='notice_email_counts_lte_total',
            ),
        ]

    def __str__(self):
        return f'[{self.get_status_display()}] {self.title} ({self.success_count}/{self.total_recipients}건)'


class EmailSendLog(models.Model):
    """개별 계약자 이메일 발송 로그"""
    STATUS_CHOICES = (
        ('pending', '대기'),
        ('success', '성공'),
        ('fail', '실패'),
    )

    email_notice = models.ForeignKey(EmailNotice, on_delete=models.CASCADE,
                                     related_name='send_logs', verbose_name='이메일 공지')
    contractor = models.ForeignKey('contract.Contractor', on_delete=models.SET_NULL,
                                   null=True, blank=True, verbose_name='계약자')
    recipient_name = models.CharField('수신자명', max_length=50)
    recipient_email = models.EmailField('수신 이메일')
    unit_info = models.CharField('동호수 정보', max_length=50, blank=True, default='')
    status = models.CharField('발송 상태', max_length=10, choices=STATUS_CHOICES, default='pending', db_index=True)
    error_message = models.TextField('오류/실패 사유', blank=True, default='')
    sent_at = models.DateTimeField('발송일시', null=True, blank=True)

    class Meta:
        ordering = ['id']
        verbose_name = "06. 이메일 발송 로그"
        verbose_name_plural = "06. 이메일 발송 로그"
        indexes = [
            models.Index(fields=['email_notice', 'status']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['email_notice', 'recipient_email'],
                name='notice_uniq_email_log_recipient',
            ),
        ]

    def __str__(self):
        return f'{self.recipient_name}({self.recipient_email}) - {self.get_status_display()}'

    def clean(self):
        super().clean()
        if self.contractor_id and self.email_notice_id:
            contractor_project_id = (
                getattr(getattr(self.contractor, 'contract', None), 'project_id', None)
                or getattr(getattr(self.contractor, 'prev_contract', None), 'project_id', None)
            )
            if contractor_project_id and contractor_project_id != self.email_notice.project_id:
                raise ValidationError({'contractor': '계약자의 프로젝트와 이메일 공지의 프로젝트가 일치하지 않습니다.'})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        if update_fields is None or 'contractor' in update_fields or 'email_notice' in update_fields:
            self.clean()
        super().save(*args, **kwargs)
