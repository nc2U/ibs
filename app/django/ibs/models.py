import json

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone


class AccountSort(models.Model):
    name = models.CharField(max_length=2, db_index=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ['id']
        verbose_name = "01. (공통) - 입출금 구분"
        verbose_name_plural = "01. (공통) - 입출금 구분"


class AccountSubD1(models.Model):
    sorts = models.ManyToManyField('ibs.AccountSort')
    code = models.CharField(max_length=3)
    name = models.CharField(max_length=10, db_index=True)
    description = models.CharField(max_length=20)

    def __str__(self):
        return f'[{self.code}] {self.name} 계정'

    class Meta:
        ordering = ['id']
        verbose_name = "02. (공통) - 회계계정 과목"
        verbose_name_plural = "02. (공통) - 회계계정 과목"


class AccountSubD2(models.Model):
    d1 = models.ForeignKey(AccountSubD1, on_delete=models.PROTECT, related_name='acc_d2s')
    code = models.CharField(max_length=3)
    name = models.CharField(max_length=20, db_index=True)
    description = models.CharField(max_length=50)

    def __str__(self):
        return f'[{self.code}] {self.name}'

    class Meta:
        ordering = ['id']
        verbose_name = "03. 본사 계정"
        verbose_name_plural = "03. 본사 계정"


class AccountSubD3(models.Model):
    sort = models.ForeignKey(AccountSort, on_delete=models.PROTECT)
    d2 = models.ForeignKey(AccountSubD2, on_delete=models.PROTECT, related_name='acc_d3s')
    code = models.CharField(max_length=3)
    name = models.CharField(max_length=20, db_index=True)
    is_hide = models.BooleanField(default=False)
    is_special = models.BooleanField(default=False)
    description = models.CharField(max_length=50)

    def __str__(self):
        return f'[{self.code}] {self.name}'

    class Meta:
        ordering = ['id']
        verbose_name = "04. 본사 세부계정"
        verbose_name_plural = "04. 본사 세부계정"


class ProjectAccountD2(models.Model):
    d1 = models.ForeignKey(AccountSubD1, on_delete=models.PROTECT, related_name='pro_d2s')
    code = models.CharField(max_length=3)
    name = models.CharField(max_length=20, db_index=True)
    description = models.CharField(max_length=50, blank=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ('id',)
        verbose_name = "05. 프로젝트 계정"
        verbose_name_plural = "05. 프로젝트 계정"


class ProjectAccountD3(models.Model):
    sort = models.ForeignKey(AccountSort, on_delete=models.PROTECT)
    d2 = models.ForeignKey(ProjectAccountD2, on_delete=models.PROTECT, related_name='pro_d3s')
    code = models.CharField(max_length=3)
    is_payment = models.BooleanField(default=False)
    is_related_contract = models.BooleanField(default=False)
    name = models.CharField(max_length=20, db_index=True)
    description = models.CharField(max_length=50, blank=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ('id',)
        verbose_name = "06. 프로젝트 세부계정"
        verbose_name_plural = "06. 프로젝트 세부계정"


class UserWidgetConfig(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='dashboard_config')
    layouts = models.JSONField('레이아웃 설정', default=dict, help_text='브레이크포인트별(lg, md, sm 등) 위젯 배치 및 크기 정보')
    visible_widgets = models.JSONField('표시 위젯 목록', default=list, help_text='현재 활성화되어 화면에 노출되는 위젯 ID 리스트')
    version = models.PositiveIntegerField('데이터 버전', default=1, help_text='포맷 변경 시 하위 호환성 관리를 위한 버전 번호')
    created = models.DateTimeField('생성일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)

    def __str__(self):
        return f'{self.user.username}의 대시보드 설정'

    class Meta:
        ordering = ['-id']
        verbose_name = '07. 대시보드 위젯 설정'
        verbose_name_plural = '07. 대시보드 위젯 설정'


class CalendarSchedule(models.Model):
    title = models.CharField('일정 제목', max_length=100, db_index=True)
    all_day = models.BooleanField(default=True)
    start_date = models.DateField('시작 일자', null=True, blank=True, db_index=True)
    end_date = models.DateField('종료 일자', null=True, blank=True, db_index=True)
    start_time = models.DateTimeField('시작 시간', null=True, blank=True)
    end_time = models.DateTimeField('종료 시간', null=True, blank=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='등록자')
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)

    def __str__(self):
        return self.title

    @staticmethod
    def _extract_local_date(dt_or_str):
        from django.utils.dateparse import parse_datetime, parse_date
        if hasattr(dt_or_str, 'date'):
            if timezone.is_aware(dt_or_str):
                return timezone.localtime(dt_or_str).date()
            return dt_or_str.date()
        if isinstance(dt_or_str, str):
            parsed = parse_datetime(dt_or_str)
            if parsed:
                if timezone.is_aware(parsed):
                    return timezone.localtime(parsed).date()
                return parsed.date()
            return parse_date(dt_or_str[:10])
        return None

    def clean(self):
        super().clean()
        effective_start_date = self.start_date
        effective_end_date = self.end_date
        if not self.all_day:
            if self.start_time:
                effective_start_date = self._extract_local_date(self.start_time) or effective_start_date
            if self.end_time:
                effective_end_date = self._extract_local_date(self.end_time) or effective_end_date
        else:
            if not effective_start_date and self.start_time:
                effective_start_date = self._extract_local_date(self.start_time)
            if not effective_end_date and self.end_time:
                effective_end_date = self._extract_local_date(self.end_time)

        if not effective_start_date and not self.start_time:
            raise ValidationError({'start_date': '시작 일자 또는 시작 시간 중 하나는 필수입니다.'})
        if effective_start_date and effective_end_date and effective_start_date > effective_end_date:
            raise ValidationError({'end_date': '종료 일자는 시작 일자 이후여야 합니다.'})
        if not self.all_day and self.start_time and self.end_time and self.start_time > self.end_time:
            raise ValidationError({'end_time': '종료 시간은 시작 시간 이후여야 합니다.'})

    def save(self, *args, **kwargs):
        if not self.all_day:
            if self.start_time:
                extracted_start = self._extract_local_date(self.start_time)
                if extracted_start is not None:
                    self.start_date = extracted_start
            if self.end_time:
                extracted_end = self._extract_local_date(self.end_time)
                if extracted_end is not None:
                    self.end_date = extracted_end
        else:
            if not self.start_date and self.start_time:
                self.start_date = self._extract_local_date(self.start_time)
            if not self.end_date and self.end_time:
                self.end_date = self._extract_local_date(self.end_time)

        super().save(*args, **kwargs)

    class Meta:
        ordering = ['-id']
        verbose_name = '08. 캘린더 일정'
        verbose_name_plural = '08. 캘린더 일정'


class WiseSaying(models.Model):
    saying_ko = models.CharField(max_length=300)
    saying_en = models.CharField(max_length=300)
    spoked_by = models.CharField(max_length=50, blank=True)

    def __str__(self):
        return f'{self.saying_ko} - {self.spoked_by}'

    class Meta:
        ordering = ['id']
        verbose_name = "오늘의 한마디"
        verbose_name_plural = "오늘의 한마디"


def default_core_values():
    return [
        {
            'no': '01',
            'en': 'RESPECT',
            'sub': 'Human Experience First',
            'title': '존중',
            'copy': '인간의 삶이 모든 판단의 기준이다.',
            'desc': (
                '공간은 삶을 담는 그릇이다. \n'
                '우리는 설계의 첫 줄부터 입주 후 일상까지, \n'
                '고객, 파트너, 구성원의 경험과 존엄을 모든 결정의 출발점으로 삼는다.'
            ),
            'quote': None,
        },
        {
            'no': '02',
            'en': 'INNOVATION',
            'sub': 'Challenge & Innovation',
            'title': '혁신',
            'copy': '우리는 익숙한 기준에 끊임없이 질문한다.',
            'desc': (
                '좋은 공간은 시대마다 다시 정의되어야 한다. \n'
                '공간뿐 아니라, 일하는 방식과 의사결정 과정도 고객에게 전달되는 가치다.\n\n'
                '우리는 공간과 일하는 방식을 지속적으로 검토하며, 더 나은 기준을 직접 만든다.'
            ),
            'quote': '더 나은 방식으로 일하는 조직이 더 좋은 공간을 만든다.',
        },
        {
            'no': '03',
            'en': 'LEGACY',
            'sub': 'Legacy & Sustainability',
            'title': '미래가치',
            'copy': '우리는 오늘을 짓지만, 내일을 생각한다.',
            'desc': (
                '완공은 끝이 아니라 시작이다. \n'
                '우리는 시간이 흘러도 다음 세대에게 가치 있는 커뮤니티와 도시를 남긴다. \n'
                '눈앞의 성과보다 시간이 증명하는 가치를 택한다.'
            ),
            'quote': None,
        },
        {
            'no': '04',
            'en': 'TRUST',
            'sub': 'Trust & Accountability',
            'title': '신뢰',
            'copy': '신뢰는 말이 아니라 결과로 증명된다.',
            'desc': (
                '우리는 계약서의 문장 하나, 준공일 하루도 가볍게 여기지 않는다. \n'
                '고객과 사회에 한 약속은 어떤 상황에서도 끝까지 책임지고 이행한다.'
            ),
            'quote': None,
        },
        {
            'no': '05',
            'en': 'EXCELLENCE',
            'sub': 'Design Excellence',
            'title': '품격',
            'copy': '아름다움은 선택이 아니라 기준이다.',
            'desc': (
                '기능을 갖추는 것은 최소한이다. \n'
                '우리는 설계, 시공, 디테일의 모든 과정에서 타협하지 않는 원칙을 적용한다. \n'
                '설명하지 않아도 차이가 느껴지는 수준을 완성도의 척도로 삼는다.'
            ),
            'quote': None,
        },
    ]


DEFAULT_COMPANY_PHILOSOPHY = {
    'pk': None,
    'purpose_label': 'PURPOSE',
    'purpose_title': '목적',
    'purpose_lead': (
        '우리는 삶을 깊이 이해하고,\n'
        '사람이 머물고 일하고 쉬는 모든 순간에\n'
        '감성과 품격을 담은 공간으로,'
    ),
    'purpose_headline': '사람과 도시의 가치를 높인다.',
    'mission_label': 'MISSION 2035',
    'mission_title': '사명 (BHAG)',
    'mission_badge': '목표',
    'mission_headline': '2035년,\n고객과 파트너가\n가장 먼저 찾는 이름이 된다.',
    'values_label': 'CORE VALUES',
    'values_title': '5대 핵심 가치관',
    'core_values': default_core_values(),
    'highlighted_value_no': '',
    'is_active': True,
    'updated_at': None,
}


def validate_company_philosophy_core_values(value):
    """기업 철학 핵심 가치관 목록의 구조, 크기 및 필수/선택 필드 타입을 검증합니다."""
    if not isinstance(value, list):
        raise ValidationError('핵심 가치관 목록(core_values)은 배열(list) 형식이어야 합니다.')
    if not value:
        raise ValidationError('핵심 가치관 목록(core_values)은 최소 1개 이상의 항목이 필요합니다.')
    if len(value) > 20:
        raise ValidationError('핵심 가치관 목록(core_values)은 최대 20개까지 등록할 수 있습니다.')
    try:
        serialized_size = len(json.dumps(value, ensure_ascii=False).encode('utf-8'))
    except (TypeError, ValueError):
        raise ValidationError('핵심 가치관 목록(core_values)을 JSON으로 직렬화할 수 없습니다.')
    if serialized_size > 65536:
        raise ValidationError('핵심 가치관 목록(core_values)의 크기는 64KB를 초과할 수 없습니다.')

    seen_nos = set()
    for idx, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise ValidationError(f'{idx}번째 핵심 가치관 항목은 객체(dict)여야 합니다.')
        for key in ('no', 'title', 'copy'):
            field_val = item.get(key)
            if not isinstance(field_val, str) or not field_val.strip():
                raise ValidationError(f'{idx}번째 핵심 가치관 항목에 {key}(문자열)가 필요합니다.')
        no_val = item['no'].strip()
        if no_val in seen_nos:
            raise ValidationError(f'핵심 가치관 번호({no_val})가 중복되었습니다.')
        seen_nos.add(no_val)
        for opt_key in ('en', 'sub', 'desc'):
            if opt_key in item and item[opt_key] is not None and not isinstance(item[opt_key], str):
                raise ValidationError(f'{idx}번째 핵심 가치관 항목의 {opt_key} 필드는 문자열이어야 합니다.')
        if 'quote' in item and item['quote'] is not None and not isinstance(item['quote'], str):
            raise ValidationError(f'{idx}번째 핵심 가치관 항목의 quote 필드는 문자열 또는 null이어야 합니다.')
    return value


class CompanyPhilosophy(models.Model):
    purpose_label = models.CharField('목적 영문 라벨', max_length=50, default='PURPOSE')
    purpose_title = models.CharField('목적 제목', max_length=50, default='목적')
    purpose_lead = models.TextField(
        '목적 리드 문구',
        default='우리는 삶을 깊이 이해하고,\n사람이 머물고 일하고 쉬는 모든 순간에\n감성과 품격을 담은 공간으로,',
    )
    purpose_headline = models.CharField(
        '목적 핵심 문구',
        max_length=200,
        default='사람과 도시의 가치를 높인다.',
    )
    mission_label = models.CharField('사명 영문 라벨', max_length=50, default='MISSION 2035')
    mission_title = models.CharField('사명 제목', max_length=50, default='사명 (BHAG)')
    mission_badge = models.CharField('사명 배지', max_length=30, default='목표')
    mission_headline = models.TextField(
        '사명 핵심 문구',
        default='2035년,\n고객과 파트너가\n가장 먼저 찾는 이름이 된다.',
    )
    values_label = models.CharField('가치관 영문 라벨', max_length=50, default='CORE VALUES')
    values_title = models.CharField('가치관 제목', max_length=50, default='5대 핵심 가치관')
    core_values = models.JSONField('핵심 가치관 목록', default=default_core_values)
    highlighted_value_no = models.CharField(
        '이달의 강조 가치관 번호',
        max_length=10,
        blank=True,
        default='',
        help_text='비워두면 날짜 기준 자동 로테이션, 입력 시(예: 02) 이달의 핵심가치로 고정 강조',
    )
    is_active = models.BooleanField('활성 여부', default=True)
    updated_at = models.DateTimeField('수정일시', auto_now=True)

    def __str__(self):
        return f'{self.purpose_headline} ({self.mission_label})'

    def clean(self):
        super().clean()
        try:
            validate_company_philosophy_core_values(self.core_values)
        except ValidationError as exc:
            raise ValidationError({'core_values': exc.messages})
        pinned_no = (self.highlighted_value_no or '').strip()
        if pinned_no:
            valid_nos = {str(item.get('no', '')).strip() for item in self.core_values}
            if pinned_no not in valid_nos:
                raise ValidationError({
                    'highlighted_value_no': f'강조 가치관 번호({pinned_no})가 core_values 목록에 존재하지 않습니다.'
                })

    def save(self, *args, **kwargs):
        self.clean()
        with transaction.atomic():
            super().save(*args, **kwargs)
            if self.is_active:
                CompanyPhilosophy.objects.filter(is_active=True).exclude(pk=self.pk).update(is_active=False)

    class Meta:
        ordering = ['-is_active', '-updated_at', '-id']
        verbose_name = '기업 철학 및 핵심 가치관'
        verbose_name_plural = '기업 철학 및 핵심 가치관'
