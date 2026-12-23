from decimal import Decimal, InvalidOperation
import os

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q, Sum

from _utils.file_cleanup import file_cleanup_signals
from _utils.file_service import BLOCKED_UPLOAD_EXTENSIONS, MAX_UPLOAD_FILE_SIZE
from _utils.file_upload import get_site_file_path, populate_file_meta

PROJECT_KIND_CHOICES = (
    ('1', '공동주택(아파트)'),
    ('2', '공동주택(타운하우스)'),
    ('3', '주상복합(아파트)'),
    ('4', '주상복합(오피스텔)'),
    ('5', '근린생활시설'),
    ('6', '생활형숙박시설'),
    ('7', '지식산업센터'),
    ('8', '기타'),
)


def _to_decimal(value, field_name: str, label: str) -> Decimal:
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError({field_name: f'{label}은(는) 올바른 숫자여야 합니다.'})


def validate_site_uploaded_file(upload_file):
    """부지/계약 첨부파일 크기(50MB) 및 위험 확장자 공통 검증"""
    if not upload_file:
        return
    file_size = getattr(upload_file, 'size', None)
    if file_size is not None and file_size > MAX_UPLOAD_FILE_SIZE:
        raise ValidationError('업로드 파일 크기는 50MB를 초과할 수 없습니다.')
    ext = os.path.splitext(getattr(upload_file, 'name', '') or '')[1].lower()
    if ext in BLOCKED_UPLOAD_EXTENSIONS:
        raise ValidationError(f'보안상 허용되지 않는 파일 확장자({ext})입니다.')


def _validate_project_immutable(instance, update_fields=None):
    """기존 레코드의 project 변경을 방지합니다."""
    if update_fields is not None and 'project' not in update_fields and 'project_id' not in update_fields:
        return
    if instance.pk is not None and instance.project_id is not None:
        orig_project_id = (
            type(instance).objects.using('default')
            .filter(pk=instance.pk)
            .values_list('project_id', flat=True)
            .first()
        )
        if orig_project_id is not None and orig_project_id != instance.project_id:
            raise ValidationError({'project': '기존 데이터의 프로젝트는 변경할 수 없습니다.'})


def _should_skip_clean_for_update_fields(instance, update_fields, relevant_fields):
    if update_fields is None:
        return False
    update_set = set(update_fields)
    if update_set.isdisjoint(relevant_fields):
        return True
    return bool(instance.get_deferred_fields())


class Project(models.Model):
    issue_project = models.OneToOneField('work.IssueProject', on_delete=models.PROTECT, verbose_name="업무 프로젝트")
    name = models.CharField('프로젝트명', max_length=30, unique=True)
    order = models.PositiveSmallIntegerField('정렬순서', default=100)
    kind = models.CharField('프로젝트종류', max_length=1, choices=PROJECT_KIND_CHOICES)
    start_year = models.PositiveSmallIntegerField('사업개시년도')
    is_direct_manage = models.BooleanField('직영운영여부', default=False,
                                           help_text='본사 직접 운영하는 프로젝트인 경우 체크, 즉 시행대행이나 업무대행이 아닌 경우')
    is_returned_area = models.BooleanField('토지환지여부', default=False, help_text='해당 사업부지가 환지방식 도시개발사업구역인 경우 체크')
    is_unit_set = models.BooleanField('동호지정여부', default=False, help_text='현재 동호수를 지정하지 않는 경우 체크하지 않음')
    # 사업 일정 필드 (캐시 플로우 동적 생성용) - 필수 입력
    monthly_aggr_start_date = models.DateField('월별집계시작일', help_text='이 날짜 이전은 누계로 집계됩니다.')
    construction_start_date = models.DateField('착공월(예상)', help_text='착공 예정일 또는 실제 착공일. 이 날짜부터 공사기간을 계산합니다.')
    construction_period_months = models.PositiveSmallIntegerField('공사기간(개월)',
                                                                  help_text='예상 공사기간 (개월 단위). 착공월부터 이 기간 + 5개월까지 월별 집계됩니다.')
    location = models.CharField('대지위치', max_length=255, blank=True, default='')
    area_usage = models.CharField('용도지역지구', max_length=50, blank=True, default='')
    build_size = models.CharField('건축규모', max_length=50, blank=True, default='')
    num_unit = models.PositiveSmallIntegerField('세대(호/실)수', null=True, blank=True)
    buy_land_extent = models.DecimalField('대지매입면적', max_digits=12, decimal_places=4, null=True, blank=True,
                                          validators=[MinValueValidator(Decimal('0'))])
    scheme_land_extent = models.DecimalField('계획대지면적', max_digits=12, decimal_places=4, null=True, blank=True,
                                             validators=[MinValueValidator(Decimal('0'))])
    donation_land_extent = models.DecimalField('기부채납면적', max_digits=11, decimal_places=4, null=True, blank=True,
                                               validators=[MinValueValidator(Decimal('0'))])
    on_floor_area = models.DecimalField('지상연면적', max_digits=12, decimal_places=4, null=True, blank=True,
                                        validators=[MinValueValidator(Decimal('0'))])
    under_floor_area = models.DecimalField('지하연면적', max_digits=11, decimal_places=4, null=True, blank=True,
                                           validators=[MinValueValidator(Decimal('0'))])
    total_floor_area = models.DecimalField('총 연면적', max_digits=12, decimal_places=4, null=True, blank=True,
                                           validators=[MinValueValidator(Decimal('0'))])
    build_area = models.DecimalField('건축면적', max_digits=11, decimal_places=4, null=True, blank=True,
                                     validators=[MinValueValidator(Decimal('0'))])
    floor_area_ratio = models.DecimalField('용적율', max_digits=8, decimal_places=4, null=True, blank=True,
                                           validators=[MinValueValidator(Decimal('0'))])
    build_to_land_ratio = models.DecimalField(
        '건폐율', max_digits=7, decimal_places=4, null=True, blank=True,
        validators=[MinValueValidator(Decimal('0')), MaxValueValidator(Decimal('100'))],
    )
    num_legal_parking = models.PositiveSmallIntegerField('법정주차대수', null=True, blank=True)
    num_planed_parking = models.PositiveSmallIntegerField('계획주차대수', null=True, blank=True)

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.pk is not None and self.issue_project_id is not None:
            orig_ip_id = (
                Project.objects.using('default')
                .filter(pk=self.pk)
                .values_list('issue_project_id', flat=True)
                .first()
            )
            if orig_ip_id is not None and orig_ip_id != self.issue_project_id:
                raise ValidationError({'issue_project': '기존 프로젝트의 연결 워크스페이스는 변경할 수 없습니다.'})
        if self.issue_project_id and getattr(self, 'issue_project', None):
            if self.issue_project.type != '2':
                raise ValidationError({'issue_project': '부동산 개발 유형(type=2)의 워크스페이스만 연결할 수 있습니다.'})
        if self.start_year is not None and not (1900 <= int(self.start_year) <= 2100):
            raise ValidationError({'start_year': '사업개시년도는 1900년 이상 2100년 이하이어야 합니다.'})
        if self.construction_period_months is not None and not (1 <= int(self.construction_period_months) <= 600):
            raise ValidationError({'construction_period_months': '공사기간은 1개월 이상 600개월 이하이어야 합니다.'})
        for field_name, label in (
            ('buy_land_extent', '대지매입면적'),
            ('scheme_land_extent', '계획대지면적'),
            ('donation_land_extent', '기부채납면적'),
            ('on_floor_area', '지상연면적'),
            ('under_floor_area', '지하연면적'),
            ('total_floor_area', '총 연면적'),
            ('build_area', '건축면적'),
            ('floor_area_ratio', '용적율'),
        ):
            val = getattr(self, field_name)
            if val is not None and _to_decimal(val, field_name, label) < Decimal('0'):
                raise ValidationError({field_name: f'{label}은(는) 0 이상이어야 합니다.'})
        if self.build_to_land_ratio is not None:
            btl = _to_decimal(self.build_to_land_ratio, 'build_to_land_ratio', '건폐율')
            if btl < Decimal('0') or btl > Decimal('100'):
                raise ValidationError({'build_to_land_ratio': '건폐율은 0 이상 100 이하이어야 합니다.'})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        relevant = {
            'issue_project', 'issue_project_id', 'start_year', 'construction_period_months',
            'buy_land_extent', 'scheme_land_extent', 'donation_land_extent',
            'on_floor_area', 'under_floor_area', 'total_floor_area',
            'build_area', 'floor_area_ratio', 'build_to_land_ratio',
        }
        if not _should_skip_clean_for_update_fields(self, update_fields, relevant):
            self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['order', '-start_year', 'id']
        verbose_name = '01. 프로젝트'
        verbose_name_plural = '01. 프로젝트'
        constraints = [
            models.CheckConstraint(
                condition=Q(start_year__gte=1900) & Q(start_year__lte=2100),
                name='project_start_year_range',
            ),
            models.CheckConstraint(
                condition=Q(construction_period_months__gte=1) & Q(construction_period_months__lte=600),
                name='project_construction_months_range',
            ),
            models.CheckConstraint(
                condition=Q(buy_land_extent__isnull=True) | Q(buy_land_extent__gte=0),
                name='project_buy_land_gte_0',
            ),
            models.CheckConstraint(
                condition=Q(scheme_land_extent__isnull=True) | Q(scheme_land_extent__gte=0),
                name='project_scheme_land_gte_0',
            ),
            models.CheckConstraint(
                condition=Q(donation_land_extent__isnull=True) | Q(donation_land_extent__gte=0),
                name='project_donation_land_gte_0',
            ),
            models.CheckConstraint(
                condition=Q(on_floor_area__isnull=True) | Q(on_floor_area__gte=0),
                name='project_on_floor_gte_0',
            ),
            models.CheckConstraint(
                condition=Q(under_floor_area__isnull=True) | Q(under_floor_area__gte=0),
                name='project_under_floor_gte_0',
            ),
            models.CheckConstraint(
                condition=Q(total_floor_area__isnull=True) | Q(total_floor_area__gte=0),
                name='project_total_floor_gte_0',
            ),
            models.CheckConstraint(
                condition=Q(build_area__isnull=True) | Q(build_area__gte=0),
                name='project_build_area_gte_0',
            ),
            models.CheckConstraint(
                condition=Q(floor_area_ratio__isnull=True) | Q(floor_area_ratio__gte=0),
                name='project_floor_area_ratio_gte_0',
            ),
            models.CheckConstraint(
                condition=Q(build_to_land_ratio__isnull=True) | (
                    Q(build_to_land_ratio__gte=0) & Q(build_to_land_ratio__lte=100)
                ),
                name='project_build_to_land_ratio_0_100',
            ),
        ]


class ProjectIncBudget(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.PROTECT, verbose_name='프로젝트')
    account = models.ForeignKey('ledger.ProjectAccount', on_delete=models.PROTECT, verbose_name='계정')
    account_d2 = models.ForeignKey('ibs.ProjectAccountD2', on_delete=models.SET_NULL, null=True, blank=True,
                                   verbose_name='대분류')
    account_d3 = models.ForeignKey('ibs.ProjectAccountD3', on_delete=models.SET_NULL, null=True, blank=True,
                                   verbose_name='소분류')
    order_group = models.ForeignKey('contract.OrderGroup', on_delete=models.SET_NULL, null=True, blank=True,
                                    verbose_name='차수', help_text='해당 차수가 없는 경우 생략가능')
    unit_type = models.ForeignKey('items.UnitType', on_delete=models.SET_NULL, null=True, blank=True, verbose_name='타입',
                                  help_text='해당 타입이 없는 경우 생략가능')
    item_name = models.CharField('항목명칭', max_length=20, blank=True, default='',
                                 help_text='차수와 타입을 선택하지 않은 경우 기재. 그렇지 않은 경우 생략할 것')
    average_price = models.PositiveBigIntegerField(verbose_name='평균 가격', null=True, blank=True,
                                                   help_text='이 항목 생략 시 수량 및 수입 예산을 바탕으로 자동 계산')
    quantity = models.PositiveSmallIntegerField(verbose_name='수량')
    budget = models.PositiveBigIntegerField(verbose_name='기초(인준) 수입 예산')
    revised_budget = models.PositiveBigIntegerField(verbose_name='현황(변경) 수입 예산', null=True, blank=True)

    def __str__(self):
        return self.item_name or f'수입예산 #{self.pk}'

    def clean(self, update_fields=None):
        super().clean()
        _validate_project_immutable(self, update_fields=update_fields)
        if self.project_id:
            if self.order_group_id and self.order_group.project_id != self.project_id:
                raise ValidationError({'order_group': '차수의 프로젝트가 예산의 프로젝트와 일치하지 않습니다.'})
            if self.unit_type_id and self.unit_type.project_id != self.project_id:
                raise ValidationError({'unit_type': '타입의 프로젝트가 예산의 프로젝트와 일치하지 않습니다.'})
        if self.account_id and getattr(self, 'account', None):
            if self.account.is_category_only or not self.account.is_active:
                raise ValidationError({'account': '사용 가능한 실거래 계정을 선택해야 합니다.'})
            if self.account.category in ('expense', 'transfer', 'cancel') or self.account.direction == 'withdraw':
                raise ValidationError({'account': '수입 예산에는 수익/입금 계정을 선택해야 합니다.'})
        if self.account_d3_id and not self.account_d2_id:
            self.account_d2_id = self.account_d3.d2_id
        if self.account_d2_id and self.account_d3_id and self.account_d3.d2_id != self.account_d2_id:
            raise ValidationError({'account_d3': '소분류가 선택한 대분류에 속하지 않습니다.'})
        if not self.order_group_id and not self.unit_type_id and not (self.item_name or '').strip():
            raise ValidationError({'item_name': '차수와 타입을 선택하지 않은 경우 항목명칭을 입력해야 합니다.'})
        if self.quantity is not None and self.quantity <= 0:
            raise ValidationError({'quantity': '수량은 1 이상이어야 합니다.'})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        relevant = {
            'project', 'project_id', 'account', 'account_id', 'account_d2', 'account_d2_id',
            'account_d3', 'account_d3_id', 'order_group', 'order_group_id',
            'unit_type', 'unit_type_id', 'item_name', 'quantity',
        }
        if not _should_skip_clean_for_update_fields(self, update_fields, relevant):
            self.clean(update_fields=update_fields)
        if self.average_price is None and self.quantity and self.quantity > 0 and self.budget is not None:
            self.average_price = self.budget // self.quantity
            if update_fields is not None and 'average_price' not in update_fields:
                kwargs['update_fields'] = list(update_fields) + ['average_price']
        super().save(*args, **kwargs)

    class Meta:
        ordering = ('-project', 'id')
        verbose_name = '02. 프로젝트 수입예산'
        verbose_name_plural = '02. 프로젝트 수입예산'
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'order_group', 'unit_type'],
                condition=Q(order_group__isnull=False, unit_type__isnull=False),
                name='uniq_proj_inc_budget_proj_og_ut',
            ),
            models.CheckConstraint(condition=Q(quantity__gt=0), name='project_inc_budget_qty_gt_0'),
        ]
        indexes = [
            models.Index(fields=['project', 'order_group', 'unit_type']),
        ]


class ProjectOutBudget(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.PROTECT, verbose_name='프로젝트')
    order = models.PositiveSmallIntegerField('순서', blank=True, null=True)
    account = models.ForeignKey('ledger.ProjectAccount', on_delete=models.PROTECT, verbose_name='계정')
    account_d2 = models.ForeignKey('ibs.ProjectAccountD2', on_delete=models.SET_NULL, null=True, blank=True,
                                   verbose_name='대분류')
    account_d3 = models.ForeignKey('ibs.ProjectAccountD3', on_delete=models.SET_NULL, null=True, blank=True,
                                   verbose_name='소분류')
    account_opt = models.CharField('중분류', max_length=10, blank=True, default='')
    basis_calc = models.CharField('산출근거', max_length=255, blank=True, default='',
                                  help_text='사업수지표 항목 상 해당 금액의 산출 근거 기재')
    budget = models.PositiveBigIntegerField(verbose_name='기초(인준) 지출 예산')
    revised_budget = models.PositiveBigIntegerField(verbose_name='현황(변경) 지출 예산', null=True, blank=True)

    def __str__(self):
        if self.account_id and getattr(self, 'account', None):
            return self.account.name
        if self.account_d3_id and getattr(self, 'account_d3', None):
            return self.account_d3.name
        return self.account_opt or f'지출예산 #{self.pk}'

    def clean(self, update_fields=None):
        super().clean()
        _validate_project_immutable(self, update_fields=update_fields)
        if self.account_id and getattr(self, 'account', None):
            if self.account.is_category_only or not self.account.is_active:
                raise ValidationError({'account': '사용 가능한 실거래 지출 계정을 선택해야 합니다.'})
            if self.account.category != 'expense':
                raise ValidationError({'account': '지출 예산에는 비용(expense) 계정만 선택할 수 있습니다.'})
            if self.account.depth != 2:
                raise ValidationError({'account': '지출 예산에는 2단계(depth=2) 비용 계정만 선택할 수 있습니다.'})
        if self.account_d3_id and not self.account_d2_id:
            self.account_d2_id = self.account_d3.d2_id
        if self.account_d2_id and self.account_d3_id and self.account_d3.d2_id != self.account_d2_id:
            raise ValidationError({'account_d3': '소분류가 선택한 대분류에 속하지 않습니다.'})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        relevant = {
            'project', 'project_id', 'account', 'account_id',
            'account_d2', 'account_d2_id', 'account_d3', 'account_d3_id',
        }
        if not _should_skip_clean_for_update_fields(self, update_fields, relevant):
            self.clean(update_fields=update_fields)
        super().save(*args, **kwargs)

    class Meta:
        ordering = ('order', 'id', '-project')
        verbose_name = '03. 프로젝트 지출예산'
        verbose_name_plural = '03. 프로젝트 지출예산'
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'account'],
                name='uniq_proj_out_budget_proj_acc',
            ),
        ]
        indexes = [
            models.Index(fields=['project', 'order', 'id']),
        ]


class Site(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.PROTECT, verbose_name='프로젝트')
    order = models.PositiveSmallIntegerField('순서')
    district = models.CharField('행정동', max_length=30)
    lot_number = models.CharField('지번', max_length=20, db_index=True)
    site_purpose = models.CharField('지목', max_length=10)
    official_area = models.DecimalField('대지면적', max_digits=12, decimal_places=7,
                                        validators=[MinValueValidator(Decimal('0'))])
    returned_area = models.DecimalField('환지면적', max_digits=12, decimal_places=7, null=True, blank=True,
                                        validators=[MinValueValidator(Decimal('0'))])
    incorporated_area = models.DecimalField('편입면적', max_digits=12, decimal_places=7, null=True, blank=True,
                                            validators=[MinValueValidator(Decimal('0'))])
    notice_price = models.PositiveBigIntegerField('공시지가', null=True, blank=True)
    dup_issue_date = models.DateField('등본발급일', null=True, blank=True)
    rights_a = models.TextField('갑구 권리 제한사항', blank=True, default='')
    rights_b = models.TextField('을구 권리 제한사항', blank=True, default='')
    note = models.TextField('비고', blank=True, default='')
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='등록자')
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='updated_sites', verbose_name='편집자')
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)

    @property
    def max_base_area(self):
        off = _to_decimal(self.official_area, 'official_area', '대지면적') if self.official_area is not None else None
        if self.project_id and self.project.is_returned_area and self.returned_area is not None:
            ret = _to_decimal(self.returned_area, 'returned_area', '환지면적')
            if off is None:
                return ret
            return max(off, ret)
        return off

    @property
    def effective_incorporated_area(self):
        if self.incorporated_area is not None:
            return self.incorporated_area
        if self.project.is_returned_area and self.returned_area is not None:
            return self.returned_area
        return self.official_area

    def clean(self, update_fields=None):
        super().clean()
        _validate_project_immutable(self, update_fields=update_fields)
        if self.official_area is not None and _to_decimal(self.official_area, 'official_area', '대지면적') < Decimal('0'):
            raise ValidationError({'official_area': '대지면적은 0보다 작을 수 없습니다.'})
        if self.returned_area is not None and _to_decimal(self.returned_area, 'returned_area', '환지면적') < Decimal('0'):
            raise ValidationError({'returned_area': '환지면적은 0보다 작을 수 없습니다.'})
        if self.incorporated_area is not None:
            inc = _to_decimal(self.incorporated_area, 'incorporated_area', '편입면적')
            if inc < Decimal('0'):
                raise ValidationError({'incorporated_area': '편입면적은 0보다 작을 수 없습니다.'})
            base_area = self.max_base_area
            if base_area is not None:
                base_dec = _to_decimal(base_area, 'official_area', '기준면적')
                if inc > base_dec:
                    label = '기준면적(대지면적/환지면적)' if (self.project_id and self.project.is_returned_area and self.returned_area is not None) else '공부상 면적(대지면적)'
                    raise ValidationError({'incorporated_area': f'편입면적은 {label}보다 클 수 없습니다.'})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        relevant = {'project', 'project_id', 'official_area', 'returned_area', 'incorporated_area'}
        if not _should_skip_clean_for_update_fields(self, update_fields, relevant):
            self.clean(update_fields=update_fields)
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.district} {self.lot_number}'

    class Meta:
        ordering = ('-project', 'order', 'lot_number', 'id')
        verbose_name = '04. 사업부지 목록'
        verbose_name_plural = '04. 사업부지 목록'
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'district', 'lot_number'],
                name='uniq_site_proj_district_lot',
            ),
            models.CheckConstraint(condition=Q(official_area__gte=0), name='project_site_official_area_gte_0'),
            models.CheckConstraint(
                condition=Q(returned_area__isnull=True) | Q(returned_area__gte=0),
                name='project_site_returned_area_gte_0',
            ),
            models.CheckConstraint(
                condition=Q(incorporated_area__isnull=True) | (
                    Q(incorporated_area__gte=0) & (
                        Q(incorporated_area__lte=F('official_area'))
                        | (Q(returned_area__isnull=False) & Q(incorporated_area__lte=F('returned_area')))
                    )
                ),
                name='project_site_inc_area_valid',
            ),
        ]
        indexes = [
            models.Index(fields=['project', 'order', 'lot_number']),
        ]


class SiteInfoFile(models.Model):
    site = models.ForeignKey(Site, on_delete=models.CASCADE, verbose_name='등기사항전부증명서',
                             related_name='site_info_files')
    file = models.FileField(upload_to=get_site_file_path, verbose_name='파일경로', max_length=255)
    file_name = models.CharField('파일명', max_length=255, blank=True, db_index=True)
    file_type = models.CharField('타입', max_length=80, blank=True)
    file_size = models.PositiveBigIntegerField('사이즈', blank=True, null=True)
    created = models.DateTimeField(auto_now_add=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='사용자')

    def __str__(self):
        return self.file_name or f'부지파일 #{self.pk}'

    def clean(self):
        super().clean()
        if self.file and (not self.pk or not getattr(self.file, '_committed', True)):
            try:
                validate_site_uploaded_file(self.file)
            except ValidationError as exc:
                raise ValidationError({'file': exc.messages})

    def save(self, *args, **kwargs):
        file_changed = not self.pk or not getattr(self.file, '_committed', True)
        if not file_changed and self.pk:
            old_name = SiteInfoFile.objects.using('default').filter(pk=self.pk).values_list('file', flat=True).first()
            file_changed = old_name != (self.file.name if self.file else '')
        if file_changed:
            self.clean()
            populate_file_meta(self)
        super().save(*args, **kwargs)

    class Meta:
        ordering = ('id',)
        verbose_name = '04-1. 부지 첨부파일'
        verbose_name_plural = '04-1. 부지 첨부파일'


file_cleanup_signals(SiteInfoFile)  # 파일 인스턴스 직접 삭제시


class SiteOwner(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.PROTECT, verbose_name='프로젝트')
    owner = models.CharField('소유자', max_length=50, db_index=True)
    use_consent = models.BooleanField('사용동의 여부', default=False)
    date_of_birth = models.DateField('생년월일', null=True, blank=True)
    phone1 = models.CharField('주연락처', max_length=20, blank=True)
    phone2 = models.CharField('비상연락처', max_length=20, blank=True)
    zipcode = models.CharField('우편번호', max_length=5, blank=True)
    address1 = models.CharField('주소', max_length=100, blank=True)
    address2 = models.CharField('상세주소', max_length=100, blank=True)
    address3 = models.CharField('참고항목', max_length=50, blank=True)
    OWN_CHOICES = (('1', '개인'), ('2', '법인'), ('3', '국공유지'))
    own_sort = models.CharField('소유구분', max_length=1, choices=OWN_CHOICES, default='1')
    sites = models.ManyToManyField(Site, through='SiteOwnshipRelationship', through_fields=('site_owner', 'site'),
                                   related_name='owners', verbose_name='소유부지')
    note = models.TextField('특이사항', blank=True, default='')
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='등록자')
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='updated_site_owners', verbose_name='편집자')
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)

    def __str__(self):
        return self.owner

    def clean(self, update_fields=None):
        super().clean()
        _validate_project_immutable(self, update_fields=update_fields)

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        if not _should_skip_clean_for_update_fields(self, update_fields, {'project', 'project_id'}):
            self.clean(update_fields=update_fields)
        super().save(*args, **kwargs)

    class Meta:
        ordering = ('-id',)
        verbose_name = '05. 사업부지 소유자'
        verbose_name_plural = '05. 사업부지 소유자'
        indexes = [
            models.Index(fields=['project', '-id']),
        ]


class SiteOwnshipRelationship(models.Model):
    site = models.ForeignKey(Site, on_delete=models.CASCADE)
    site_owner = models.ForeignKey(SiteOwner, on_delete=models.CASCADE, related_name='relations')
    ownership_ratio = models.DecimalField(
        '소유지분', max_digits=10, decimal_places=7, null=True, blank=True,
        validators=[MinValueValidator(Decimal('0')), MaxValueValidator(Decimal('100'))],
    )
    owned_area = models.DecimalField(
        '소유면적', max_digits=12, decimal_places=7, null=True, blank=True,
        validators=[MinValueValidator(Decimal('0'))],
    )
    acquisition_date = models.DateField('취득일자', null=True, blank=True)

    def __str__(self):
        return f'{self.site} {self.site_owner}' if (self.site_id and self.site_owner_id) else f'소유관계 #{self.pk}'

    def clean(self):
        super().clean()
        if self.site_id and self.site_owner_id:
            if self.site.project_id != self.site_owner.project_id:
                raise ValidationError('부지의 프로젝트와 소유자의 프로젝트가 일치해야 합니다.')
            if self.pk is not None:
                orig_proj_id = (
                    SiteOwnshipRelationship.objects.using('default')
                    .filter(pk=self.pk)
                    .values_list('site__project_id', flat=True)
                    .first()
                )
                if orig_proj_id is not None and orig_proj_id != self.site.project_id:
                    raise ValidationError('기존 소유관계의 프로젝트는 변경할 수 없습니다.')
        if self.ownership_ratio is not None:
            ratio = _to_decimal(self.ownership_ratio, 'ownership_ratio', '소유지분')
            if ratio < Decimal('0') or ratio > Decimal('100'):
                raise ValidationError({'ownership_ratio': '소유지분은 0 이상 100 이하이어야 합니다.'})
            if self.site_id:
                other_ratio = (
                    SiteOwnshipRelationship.objects.using('default')
                    .filter(site_id=self.site_id)
                    .exclude(pk=self.pk)
                    .aggregate(total=Sum('ownership_ratio'))['total']
                    or Decimal('0')
                )
                if other_ratio + ratio > Decimal('100'):
                    raise ValidationError({'ownership_ratio': '해당 부지의 총 소유지분 합계는 100%를 초과할 수 없습니다.'})
        if self.owned_area is not None:
            area = _to_decimal(self.owned_area, 'owned_area', '소유면적')
            if area < Decimal('0'):
                raise ValidationError({'owned_area': '소유면적은 0보다 작을 수 없습니다.'})
            if self.site_id and getattr(self, 'site', None) is not None:
                base_area = self.site.max_base_area
                if base_area is not None and area > _to_decimal(base_area, 'official_area', '기준면적'):
                    label = '기준면적(대지면적/환지면적)' if (self.site.project_id and self.site.project.is_returned_area and self.site.returned_area is not None) else '대지면적'
                    raise ValidationError({'owned_area': f'소유면적은 해당 부지의 {label}보다 클 수 없습니다.'})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        relevant = {'site', 'site_id', 'site_owner', 'site_owner_id', 'ownership_ratio', 'owned_area'}
        if not _should_skip_clean_for_update_fields(self, update_fields, relevant):
            self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ('-id',)
        verbose_name = '06. 사업부지 소유관계'
        verbose_name_plural = '06. 사업부지 소유관계'
        constraints = [
            models.UniqueConstraint(
                fields=['site', 'site_owner'],
                name='uniq_site_ownership_site_owner',
            ),
            models.CheckConstraint(
                condition=Q(ownership_ratio__isnull=True) | (
                    Q(ownership_ratio__gte=0) & Q(ownership_ratio__lte=100)
                ),
                name='project_rel_ownership_ratio_0_100',
            ),
            models.CheckConstraint(
                condition=Q(owned_area__isnull=True) | Q(owned_area__gte=0),
                name='project_rel_owned_area_gte_0',
            ),
        ]


class SiteOwnerConsultationLogs(models.Model):
    site_owner = models.ForeignKey('SiteOwner', on_delete=models.CASCADE, verbose_name='토지소유자',
                                   related_name='consultation_logs')
    # 상담 기본 정보
    consultation_date = models.DateField('상담일자')
    CHANNEL_CHOICES = (('visit', '방문'), ('phone', '전화'), ('email', '이메일'),
                       ('sms', '문자'), ('kakao', '카카오톡'), ('other', '기타'))
    channel = models.CharField('상담채널', max_length=10, choices=CHANNEL_CHOICES)
    # 상담 관련
    title = models.CharField('상담제목', max_length=255, blank=True, default='')
    content = models.TextField('상담내용', blank=True, default='')
    consultant = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='site_owner_consultations', verbose_name='상담담당자')
    # 후속 조치
    follow_up_required = models.BooleanField('후속조치 필요', default=False)
    follow_up_note = models.TextField('후속조치 내용', blank=True, default='')
    completion_date = models.DateField('처리완료일', null=True, blank=True)
    # 시스템 필드
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('수정일시', auto_now=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='created_site_consultations', verbose_name='등록자')
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='updated_site_consultations', verbose_name='수정자')

    def __str__(self):
        owner_name = self.site_owner.owner if self.site_owner_id else '미지정'
        return f'[{self.consultation_date}] {owner_name} - {self.title}'

    def clean(self):
        super().clean()
        if self.pk is not None and self.site_owner_id:
            orig_proj_id = (
                SiteOwnerConsultationLogs.objects.using('default')
                .filter(pk=self.pk)
                .values_list('site_owner__project_id', flat=True)
                .first()
            )
            if orig_proj_id is not None and orig_proj_id != self.site_owner.project_id:
                raise ValidationError({'site_owner': '기존 상담 기록의 프로젝트는 변경할 수 없습니다.'})
        if self.consultation_date and self.completion_date and self.completion_date < self.consultation_date:
            raise ValidationError({'completion_date': '처리완료일은 상담일자보다 빠를 수 없습니다.'})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        relevant = {'site_owner', 'site_owner_id', 'consultation_date', 'completion_date'}
        if not _should_skip_clean_for_update_fields(self, update_fields, relevant):
            self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['-consultation_date', '-created']
        verbose_name = '07. 소유자 상담 기록'
        verbose_name_plural = '07. 소유자 상담 기록'
        constraints = [
            models.CheckConstraint(
                condition=Q(completion_date__isnull=True) | Q(completion_date__gte=F('consultation_date')),
                name='project_consult_completion_gte_date',
            ),
        ]
        indexes = [
            models.Index(fields=['site_owner', '-consultation_date']),
        ]


class SiteContract(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.PROTECT, verbose_name='프로젝트')
    owner = models.ForeignKey(SiteOwner, on_delete=models.PROTECT, verbose_name='소유자')
    contract_date = models.DateField('계약체결일')
    total_price = models.PositiveBigIntegerField('총매매대금')
    contract_area = models.DecimalField('계약면적', max_digits=12, decimal_places=7, null=True, blank=True,
                                        validators=[MinValueValidator(Decimal('0'))])
    down_pay1 = models.PositiveBigIntegerField('계약금1', null=True, blank=True)
    down_pay1_date = models.DateField('계약금1 지급일', null=True, blank=True)
    down_pay1_is_paid = models.BooleanField('계약금1 지급여부', default=False)
    down_pay2 = models.PositiveBigIntegerField('계약금2', null=True, blank=True)
    down_pay2_date = models.DateField('계약금2 지급일', null=True, blank=True)
    down_pay2_is_paid = models.BooleanField('계약금2 지급여부', default=False)
    inter_pay1 = models.PositiveBigIntegerField('중도금1', null=True, blank=True)
    inter_pay1_date = models.DateField('중도금1 지급일', null=True, blank=True)
    inter_pay1_is_paid = models.BooleanField('중도금1 지급여부', default=False)
    inter_pay2 = models.PositiveBigIntegerField('중도금2', null=True, blank=True)
    inter_pay2_date = models.DateField('중도금2 지급일', null=True, blank=True)
    inter_pay2_is_paid = models.BooleanField('중도금2 지급여부', default=False)
    remain_pay = models.PositiveBigIntegerField('잔금', null=True, blank=True)
    remain_pay_date = models.DateField('잔금 지급일', null=True, blank=True)
    remain_pay_is_paid = models.BooleanField('잔금 지급여부', default=False)
    ownership_completion = models.BooleanField('소유권 확보여부', default=False)
    acc_bank = models.CharField('은행', max_length=20)
    acc_number = models.CharField('계좌번호', max_length=25)
    acc_owner = models.CharField('예금주', max_length=20)
    note = models.TextField('특이사항', blank=True, default='')
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='등록자')
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='updated_site_contracts', verbose_name='편집자')
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)

    def __str__(self):
        owner_name = self.owner.owner if self.owner_id else '미지정'
        return f'{owner_name} - [{self.total_price}]'

    def clean(self, update_fields=None):
        super().clean()
        _validate_project_immutable(self, update_fields=update_fields)
        if self.owner_id and self.project_id:
            if self.project_id != self.owner.project_id:
                raise ValidationError({'owner': '계약의 프로젝트와 소유자의 프로젝트가 일치해야 합니다.'})
        if self.contract_area is not None and _to_decimal(self.contract_area, 'contract_area', '계약면적') < Decimal('0'):
            raise ValidationError({'contract_area': '계약면적은 0보다 작을 수 없습니다.'})
        if self.total_price is not None and self.total_price <= 0:
            raise ValidationError({'total_price': '총매매대금은 0보다 커야 합니다.'})
        if self.total_price is not None:
            installment_sum = sum(
                getattr(self, field) or 0
                for field in ('down_pay1', 'down_pay2', 'inter_pay1', 'inter_pay2', 'remain_pay')
            )
            if installment_sum > self.total_price:
                raise ValidationError({'total_price': '계약금·중도금·잔금 합계는 총매매대금을 초과할 수 없습니다.'})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        relevant = {
            'project', 'project_id', 'owner', 'owner_id', 'contract_area', 'total_price',
            'down_pay1', 'down_pay2', 'inter_pay1', 'inter_pay2', 'remain_pay',
        }
        if not _should_skip_clean_for_update_fields(self, update_fields, relevant):
            self.clean(update_fields=update_fields)
        super().save(*args, **kwargs)

    class Meta:
        ordering = ('-id',)
        verbose_name = '08. 사업부지 계약현황'
        verbose_name_plural = '08. 사업부지 계약현황'
        constraints = [
            models.CheckConstraint(condition=Q(total_price__gt=0), name='project_site_contract_total_price_gt_0'),
            models.CheckConstraint(
                condition=Q(contract_area__isnull=True) | Q(contract_area__gte=0),
                name='project_site_contract_area_gte_0',
            ),
        ]
        indexes = [
            models.Index(fields=['project', '-id']),
            models.Index(fields=['project', 'owner']),
        ]


class SiteContractFile(models.Model):
    site_contract = models.ForeignKey(SiteContract, on_delete=models.CASCADE, verbose_name='계약서',
                                      related_name='site_cont_files')
    file = models.FileField(upload_to=get_site_file_path, verbose_name='파일경로', max_length=255)
    file_name = models.CharField('파일명', max_length=255, blank=True, db_index=True)
    file_type = models.CharField('타입', max_length=80, blank=True)
    file_size = models.PositiveBigIntegerField('사이즈', blank=True, null=True)
    created = models.DateTimeField(auto_now_add=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='등록자')

    def __str__(self):
        return self.file_name or f'계약파일 #{self.pk}'

    def clean(self):
        super().clean()
        if self.file and (not self.pk or not getattr(self.file, '_committed', True)):
            try:
                validate_site_uploaded_file(self.file)
            except ValidationError as exc:
                raise ValidationError({'file': exc.messages})

    def save(self, *args, **kwargs):
        file_changed = not self.pk or not getattr(self.file, '_committed', True)
        if not file_changed and self.pk:
            old_name = SiteContractFile.objects.using('default').filter(pk=self.pk).values_list('file', flat=True).first()
            file_changed = old_name != (self.file.name if self.file else '')
        if file_changed:
            self.clean()
            populate_file_meta(self)
        super().save(*args, **kwargs)

    class Meta:
        ordering = ('id',)
        verbose_name = '08-1. 계약 첨부파일'
        verbose_name_plural = '08-1. 계약 첨부파일'


file_cleanup_signals(SiteContractFile)  # 파일 인스턴스 직접 삭제시
