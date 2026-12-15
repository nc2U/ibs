import logging
import threading
from contextlib import contextmanager

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import pre_delete
from django.dispatch import receiver

from _utils.contract_price import get_contract_payment_plan
from _utils.file_cleanup import file_cleanup_signals
from _utils.file_upload import get_contract_file_path, get_upload_path, populate_file_meta
from payment.models import InstallmentPaymentOrder

logger = logging.getLogger(__name__)


class OrderGroup(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.CASCADE, verbose_name='프로젝트')
    order_number = models.PositiveSmallIntegerField('차수')
    SORT_CHOICES = (('1', '조합모집'), ('2', '일반분양'))
    sort = models.CharField('구분', max_length=1, choices=SORT_CHOICES, default='1')
    name = models.CharField('차수명', max_length=20, db_index=True)
    is_default_for_uncontracted = models.BooleanField('미계약세대 기본설정', default=False,
                                                      help_text='미계약 세대 ContractPrice 생성 시 적용할 기본 차수 여부')

    def __str__(self):
        return self.name

    @classmethod
    def get_default_for_project(cls, project):
        """
        프로젝트의 기본 미계약 차수를 반환합니다.
        Args: project: Project 인스턴스
        Returns: OrderGroup 인스턴스 또는 None
        """
        if not project:
            return None

        return cls.objects.filter(
            project=project,
            is_default_for_uncontracted=True
        ).first()

    def clean(self):
        """모델 검증"""
        super().clean()

        if self.is_default_for_uncontracted and self.project_id:
            # 동일 프로젝트에서 이미 기본으로 설정된 다른 OrderGroup이 있는지 확인
            existing_default = OrderGroup.objects.filter(
                project=self.project,
                is_default_for_uncontracted=True
            ).exclude(pk=self.pk)

            if existing_default.exists():
                raise ValidationError({
                    'is_default_for_uncontracted':
                        f'프로젝트 "{self.project.name}"에서는 하나의 차수만 미계약세대 기본설정으로 지정할 수 있습니다. '
                        f'현재 "{existing_default.first().name}"이(가) 이미 설정되어 있습니다.'
                })

    class Meta:
        ordering = ['-project', 'id']
        verbose_name = '01. 계약 차수 그룹'
        verbose_name_plural = '01. 계약 차수 그룹'
        constraints = [
            models.UniqueConstraint(
                fields=['project'],
                condition=models.Q(is_default_for_uncontracted=True),
                name='unique_default_uncontracted_per_project'
            )
        ]


class DocumentType(models.Model):
    """서류 유형 마스터 테이블"""
    DOCUMENT_SORT = (('proof', '증명서류'), ('pledge', '동의서류'))
    sort = models.CharField('서류구분', max_length=20, choices=DOCUMENT_SORT, default='proof')
    name = models.CharField('서류명', max_length=100, unique=True)
    default_quantity = models.PositiveIntegerField('기본 수량', default=1)
    DOCUMENT_REQUIRE_TYPE = (('required', '필수'), ('optional', '선택'), ('conditional', '조건부 필수'))
    require_type = models.CharField('필수 여부', max_length=20, choices=DOCUMENT_REQUIRE_TYPE, default='required')
    is_default_item = models.BooleanField('기본 서류 여부', default=True,
                                          help_text='프로젝트 생성 시 자동으로 추가될 필수 서류')
    description = models.CharField('설명', max_length=255, blank=True, default='')
    is_active = models.BooleanField('사용 여부', default=True)
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='등록자')
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='updated_document_types', verbose_name='편집자')

    def __str__(self):
        return self.name

    class Meta:
        db_table = 'contract_document_type'
        ordering = ['id']
        verbose_name = '02. 필요 서류 유형 [템플릿]'
        verbose_name_plural = '02. 필요 서류 유형 [템플릿]'


class RequiredDocument(models.Model):
    """계약 시 필요 서류 (프로젝트별 관리)"""
    project = models.ForeignKey('project.Project', on_delete=models.CASCADE,
                                verbose_name='프로젝트', related_name='contract_required_documents')
    sort = models.CharField('서류구분', max_length=20, choices=DocumentType.DOCUMENT_SORT, default='proof')
    document_type = models.ForeignKey(DocumentType, on_delete=models.PROTECT,
                                      verbose_name='서류 유형', related_name='project_requirements')
    quantity = models.PositiveIntegerField('필요 수량', blank=True, default=1)
    require_type = models.CharField('필수 여부', max_length=20, choices=DocumentType.DOCUMENT_REQUIRE_TYPE,
                                    default='required')
    description = models.CharField('설명', max_length=255, blank=True, default='',
                                   help_text='프로젝트별 특이사항, 요구 조건 또는 추가 요구사항')
    display_order = models.PositiveIntegerField('표시 순서', blank=True, default=0, help_text='서류 목록 표시 시 정렬 순서')
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='등록자')
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='updated_required_documents', verbose_name='편집자')

    def __str__(self):
        return f'{self.project.name} - {self.document_type.name}'

    class Meta:
        ordering = ['display_order', 'id']
        unique_together = [['project', 'document_type']]
        verbose_name = '03. 프로젝트별 필요 서류'
        verbose_name_plural = '03. 프로젝트별 필요 서류'


class Contract(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.PROTECT, verbose_name='프로젝트')
    serial_number = models.CharField('계약 일련 번호', max_length=30, unique=True, db_index=True)
    order_group = models.ForeignKey(OrderGroup, on_delete=models.PROTECT, verbose_name='차수')
    unit_type = models.ForeignKey('items.UnitType', on_delete=models.PROTECT, verbose_name='타입',
                                  null=True, blank=True)
    key_unit = models.OneToOneField('items.KeyUnit', on_delete=models.SET_NULL, null=True, blank=True,
                                    verbose_name='계약유닛', related_name='contract')
    is_sup_cont = models.BooleanField('공급계약 체결여부', default=False)
    sup_cont_date = models.DateField('공급계약 체결일', null=True, blank=True)
    is_active = models.BooleanField('계약 활성 여부', default=True)
    is_completed = models.BooleanField('계약 완료 여부', default=False)
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                verbose_name='등록자')
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='updated_contracts', verbose_name='편집자')

    def __str__(self):
        return f'[{self.project_id}] {self.serial_number}'

    def get_cached_payment_plan(self):
        """
        Get a cached payment plan if available.
        Returns: list or None: Cached payment plan data if available, None otherwise
        """
        return getattr(self, '_cached_payment_plan', None)

    def set_cached_payment_plan(self, payment_plan):
        """
        Set cached payment plan data.
        Args: payment_plan: Payment plan data to cache
        """
        self._cached_payment_plan = payment_plan

    def clear_cached_payment_plan(self):
        """인스턴스에 캐시된 납부 계획 및 미래 기준일 캐시를 초기화합니다."""
        for attr in ('_cached_payment_plan', '_first_future_date', '_ff_date_resolved'):
            if hasattr(self, attr):
                delattr(self, attr)

    @property
    def document_completion_rate(self):
        """서류 제출 완료율 (백분율) - 현재 계약자 기준"""
        if not hasattr(self, 'contractor'):
            return 0
        total = RequiredDocument.objects.filter(project_id=self.project_id).count()
        if total == 0:
            return 0
        completed = self.contractor.submitted_documents.filter(
            required_document__project_id=self.project_id,
            submitted_quantity__gte=models.F('required_document__quantity')
        ).count()
        return round((completed / total) * 100, 1)

    @property
    def all_required_documents_submitted(self):
        """필수 서류가 모두 제출되었는지 확인 - 현재 계약자 기준"""
        if not hasattr(self, 'contractor'):
            return False
        required_total = RequiredDocument.objects.filter(
            project_id=self.project_id,
            require_type='required',
        ).count()
        if required_total == 0:
            return True
        submitted_completed = self.contractor.submitted_documents.filter(
            required_document__project_id=self.project_id,
            required_document__require_type='required',
            submitted_quantity__gte=models.F('required_document__quantity'),
        ).count()
        return submitted_completed >= required_total

    def get_missing_documents(self):
        """미비 서류 목록 조회 - 현재 계약자 기준"""
        if not hasattr(self, 'contractor'):
            return ContractDocument.objects.none()
        return self.contractor.submitted_documents.filter(
            submitted_quantity__lt=models.F('required_document__quantity')
        )

    def get_pending_required_documents(self):
        """미제출 필수 서류 목록 조회 - 현재 계약자 기준"""
        if not hasattr(self, 'contractor'):
            return ContractDocument.objects.none()
        return self.contractor.submitted_documents.filter(
            required_document__require_type='required',
            submitted_quantity__lt=models.F('required_document__quantity')
        )

    @property
    def contract_files(self):
        """하위 호환성: 계약자의 계약서 파일 접근"""
        if hasattr(self, 'contractor'):
            return self.contractor.contractor_files.all()
        return ContractFile.objects.none()

    def clean(self):
        super().clean()
        if self.project_id:
            if self.order_group_id and self.order_group.project_id != self.project_id:
                raise ValidationError({
                    'order_group': '차수의 프로젝트가 계약의 프로젝트와 일치하지 않습니다.'
                })
            if self.unit_type_id and self.unit_type.project_id != self.project_id:
                raise ValidationError({
                    'unit_type': '유닛 타입의 프로젝트가 계약의 프로젝트와 일치하지 않습니다.'
                })
            if self.key_unit_id:
                if self.key_unit.unit_type and self.key_unit.unit_type.project_id != self.project_id:
                    raise ValidationError({
                        'key_unit': '유닛의 프로젝트가 계약의 프로젝트와 일치하지 않습니다.'
                    })
        if self.key_unit_id and self.unit_type_id:
            if self.key_unit.unit_type_id != self.unit_type_id:
                raise ValidationError({
                    'unit_type': '계약의 타입과 유닛의 타입이 일치하지 않습니다.'
                })

    class Meta:
        ordering = ('-project', '-created', '-pk')  # pk로 정렬 안정성 보장
        verbose_name = '04. 계약 정보'
        verbose_name_plural = '04. 계약 정보'


class ContractPrice(models.Model):
    contract = models.OneToOneField(Contract, on_delete=models.SET_NULL, null=True, blank=True)
    house_unit = models.OneToOneField('items.HouseUnit', on_delete=models.PROTECT,
                                      verbose_name='세대정보', related_name='contract_price',
                                      null=True, blank=True)
    order_group = models.ForeignKey('OrderGroup', on_delete=models.PROTECT,
                                    null=True, blank=True, verbose_name='차수',
                                    help_text='분양 차수 - 생성 시 자동 설정, 수정 시 유지')
    price = models.PositiveBigIntegerField('분양가격')
    price_build = models.PositiveBigIntegerField('건물가', null=True, blank=True)
    price_land = models.PositiveBigIntegerField('대지가', null=True, blank=True)
    price_tax = models.PositiveBigIntegerField('부가세', null=True, blank=True)

    # 회차별 납부 금액 저장 (JSON 필드)
    payment_amounts = models.JSONField('회차별 납부금액', default=dict, blank=True,
                                       help_text='납부순서별 납부 금액 {"1": 10000000, "2": 30000000, "3": 20000000} (pay_time 기준)')

    # 캐시 갱신 관련 필드
    calculated = models.DateTimeField('계산일시', auto_now=True, help_text='마지막 계산 수행 시각')
    is_cache_valid = models.BooleanField('캐시 유효성', default=False, help_text='저장된 계산값이 유효한지 여부')

    def clean(self):
        super().clean()
        target_project_id = None
        if self.contract_id and self.contract:
            target_project_id = self.contract.project_id
        elif self.house_unit_id and self.house_unit and self.house_unit.unit_type_id:
            target_project_id = self.house_unit.unit_type.project_id

        if target_project_id:
            if self.house_unit_id and self.house_unit and self.house_unit.unit_type_id:
                if self.house_unit.unit_type.project_id != target_project_id:
                    raise ValidationError({'house_unit': '세대 정보의 프로젝트가 계약의 프로젝트와 일치하지 않습니다.'})
            if self.order_group_id and self.order_group:
                if self.order_group.project_id != target_project_id:
                    raise ValidationError({'order_group': '차수의 프로젝트가 일치하지 않습니다.'})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        cache_only_fields = {'is_cache_valid', 'payment_amounts', 'calculated'}
        if update_fields is not None and set(update_fields).issubset(cache_only_fields):
            super().save(*args, **kwargs)
            return

        # order_group은 생성 시에만 자동 설정 (수정 시에는 기존값 유지)
        if not self.pk and not self.order_group:  # 새로 생성하는 경우에만
            if self.contract and self.contract.order_group:
                # 계약이 있으면 계약의 차수 사용
                self.order_group = self.contract.order_group
            elif self.house_unit and self.house_unit.unit_type:
                # 미계약이면 프로젝트의 기본 차수 사용
                default_og = OrderGroup.get_default_for_project(
                    self.house_unit.unit_type.project
                )
                if default_og:
                    self.order_group = default_og

        # 저장 시 자동으로 납부 금액 계산 및 캐시
        if self.contract:
            # 계약이 있는 경우 일반 계산
            self.calculate_and_cache_payments()
        elif self.house_unit and self.house_unit.unit_type:
            # 미계약 상태이지만 house_unit이 있는 경우 임시 계약으로 계산
            self.calculate_uncontracted_payments()
        super().save(*args, **kwargs)

    def calculate_and_cache_payments(self):
        """계약의 납부 계획을 계산하여 JSON 필드에 저장"""
        if not self.contract or not getattr(self.contract, 'unit_type_id', None):
            self.payment_amounts = {}
            self.is_cache_valid = False
            return

        try:
            # 메모리 상의 최신 ContractPrice(self.price)가 계산에 반영되도록 캐시 바인딩/초기화
            self.contract.clear_cached_payment_plan()
            self.contract._state.fields_cache['contractprice'] = self
            ctx = getattr(self, '_project_pricing_ctx', None)
            if ctx is not None:
                self.contract._project_pricing_ctx = ctx

            payment_plan = get_contract_payment_plan(self.contract, raise_on_error=True)
            payment_amounts = {}

            # pay_time별 금액 저장 (고유 식별자)
            for plan_item in payment_plan:
                installment = plan_item['installment_order']
                amount = plan_item['amount']
                pay_time = str(installment.pay_time)  # JSON 키는 문자열

                payment_amounts[pay_time] = amount

            self.payment_amounts = payment_amounts
            self.is_cache_valid = True

        except Exception as e:
            self.is_cache_valid = False
            logger.warning('ContractPrice(pk=%s) 납부 계획 계산 실패: %s', self.pk, e)

    def calculate_uncontracted_payments(self):
        """미계약 상태에서 house_unit 기반으로 납부 계획을 계산하여 JSON 필드에 저장"""
        try:
            project = self.house_unit.unit_type.project

            # 명시된 차수 우선, 없으면 프로젝트의 기본 미계약 차수 사용
            target_order_group = self.order_group or OrderGroup.get_default_for_project(project)
            if not target_order_group:
                self.is_cache_valid = False
                return

            # InstallmentPaymentOrder 직접 조회하여 납부 계획 계산 (상단 import 사용)
            from _utils.contract_price import get_payment_amount, get_sales_price_by_gt
            from payment.models import PaymentPerInstallment

            # 임시 계약 객체 생성 - get_payment_amount 함수용 (세대 층별 SalesPriceByGT 및 폴백 가격 연결)
            class TempContract:
                def __init__(self, _project, order_group, unit_type, house_unit, fallback_price):
                    self.project = _project
                    self.project_id = getattr(_project, 'pk', None)
                    self.order_group = order_group
                    self.order_group_id = getattr(order_group, 'pk', None)
                    self.unit_type = unit_type
                    self.unit_type_id = getattr(unit_type, 'pk', None)
                    self.key_unit = getattr(house_unit, 'key_unit', None)
                    self._temp_houseunit = house_unit
                    self._fallback_price = fallback_price

            temp_contract = TempContract(
                project,
                target_order_group,
                self.house_unit.unit_type,
                self.house_unit,
                self.price,
            )
            ctx = getattr(self, '_project_pricing_ctx', None)
            if ctx is not None:
                temp_contract._project_pricing_ctx = ctx

            sp = get_sales_price_by_gt(temp_contract, self.house_unit)
            if ctx is not None:
                manuals = ctx['ppi_map'].get(sp.pk, {}) if sp else {}
                ut_sort = self.house_unit.unit_type.sort
                installments = [
                    inst for inst in ctx['insts_by_type'].get(ut_sort, [])
                    if target_order_group.pk not in ctx['excluded_og_ids_by_inst'].get(inst.pk, set())
                ]
            else:
                manuals = {
                    p.pay_order_id: p.amount
                    for p in PaymentPerInstallment.objects.filter(sales_price=sp)
                } if sp else {}
                installments = list(
                    InstallmentPaymentOrder.objects.filter(
                        project=project,
                        type_sort=self.house_unit.unit_type.sort
                    ).exclude(excluded_order_groups=target_order_group).order_by('pay_code', 'pay_time')
                )

            payment_amounts = {}

            # 각 분할납부차수별 금액 계산 (PaymentPerInstallment 수동 설정 우선)
            for installment in installments:
                amount = manuals[installment.id] if installment.id in manuals else get_payment_amount(temp_contract, installment)
                pay_time = str(installment.pay_time)  # JSON 키는 문자열
                payment_amounts[pay_time] = amount

            # 근린생활시설(sort='5')의 경우 InstallmentPaymentOrder가 없으면 기본 납부회차 적용
            if not payment_amounts and self.house_unit.unit_type.sort == '5':
                # 기본 납부회차: 잔금 100%
                # 잔금(pay_sort='3')에 해당하는 pay_time 찾기 (동일 type_sort 우선, 다중 회차 시 마지막 회차 적용)
                final_payment_order = (
                    InstallmentPaymentOrder.objects.filter(
                        project=project,
                        type_sort=self.house_unit.unit_type.sort,
                        pay_sort='3',
                    ).order_by('-pay_time').first()
                    or InstallmentPaymentOrder.objects.filter(
                        project=project,
                        pay_sort='3',
                    ).order_by('-pay_time').first()
                )
                if final_payment_order:
                    final_pay_time = str(final_payment_order.pay_time)
                    payment_amounts = {
                        final_pay_time: self.price  # 잔금 100%
                    }
                else:
                    # 잔금 InstallmentPaymentOrder가 없으면 기본적으로 "10" 사용
                    payment_amounts = {
                        "10": self.price  # 잔금 100%
                    }

            self.payment_amounts = payment_amounts
            self.is_cache_valid = True

        except Exception as e:
            self.is_cache_valid = False
            logger.warning('ContractPrice(pk=%s) 미계약 납부 계획 계산 실패: %s', self.pk, e)

    def get_payment_amount_by_time(self, pay_time):
        """납부순서별 납부 금액 조회"""
        if not self.is_cache_valid:
            if self.contract_id:
                self.calculate_and_cache_payments()
                self.save(update_fields=['payment_amounts', 'is_cache_valid', 'calculated'])
            elif self.house_unit_id and self.house_unit.unit_type_id:
                self.calculate_uncontracted_payments()
                self.save(update_fields=['payment_amounts', 'is_cache_valid', 'calculated'])

        return self.payment_amounts.get(str(pay_time), 0)

    def get_payment_amount_by_sort(self, pay_sort):
        """납부종류별 납부 금액 합계 조회 (동일 pay_sort의 모든 pay_time 합계)"""
        if not self.contract_id:
            return 0

        if not self.is_cache_valid:
            self.calculate_and_cache_payments()
            self.save(update_fields=['payment_amounts', 'is_cache_valid', 'calculated'])

        # pay_sort와 매칭되는 모든 pay_time의 금액 합계
        # 해당 계약의 프로젝트 및 유닛 타입(type_sort)에서 pay_sort에 해당하는 모든 pay_time 조회
        qs = InstallmentPaymentOrder.objects.filter(
            project=self.contract.project,
            pay_sort=pay_sort,
        ).exclude(excluded_order_groups=self.contract.order_group)
        if getattr(self.contract, 'unit_type', None) and getattr(self.contract.unit_type, 'sort', None):
            qs = qs.filter(type_sort=self.contract.unit_type.sort)
        pay_times = qs.values_list('pay_time', flat=True)

        total_amount = 0
        for pay_time in pay_times:
            total_amount += self.payment_amounts.get(str(pay_time), 0)

        return total_amount

    def __str__(self):
        return f'{self.price}'

    class Meta:
        ordering = ('-contract__project', 'contract')
        verbose_name = '05. 계약 공급가격'
        verbose_name_plural = '05. 계약 공급가격'


class Contractor(models.Model):
    contract = models.OneToOneField('Contract', on_delete=models.PROTECT, null=True, blank=True, verbose_name='계약 정보')
    prev_contract = models.ForeignKey('Contract', on_delete=models.SET_NULL, null=True, blank=True,
                                      related_name='prev_contractors', verbose_name='종전 계약건',
                                      help_text='계약해지/양도승계 전 계약건')
    name = models.CharField('계약자명', max_length=20, db_index=True)
    birth_date = models.DateField('생년월일', null=True, blank=True)
    GENDER_CHOICES = (('M', '남자'), ('F', '여자'))
    gender = models.CharField('성별', max_length=1, choices=GENDER_CHOICES, blank=True)
    QUA_CHOICES = (('1', '일반분양'), ('2', '미인가조합원'), ('3', '인가조합원'))
    qualification = models.CharField('등록상태', max_length=1, choices=QUA_CHOICES, default='1')

    STATUS_CHOICES = (('1', '청약'), ('2', '계약'), ('3', '변경처리중'), ('4', '계약종결'))
    status = models.CharField('계약자 상태', max_length=1, choices=STATUS_CHOICES, default='1')
    CHANGE_TYPE_CHOICES = (('1', '해지신청'), ('2', '부적격확인'), ('3', '승계신청'), ('4', '해지통보'))
    change_type = models.CharField('변경 유형', max_length=1, choices=CHANGE_TYPE_CHOICES, null=True, blank=True)

    reservation_date = models.DateField('청약일자', null=True, blank=True)
    contract_date = models.DateField('계약일자', null=True, blank=True)
    is_active = models.BooleanField('유효계약자여부', default=True)
    note = models.TextField('비고', blank=True, default='')
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='등록자')

    def __str__(self):
        contract = getattr(self, 'contract', None) or getattr(self, 'prev_contract', None)
        serial = contract.serial_number if contract else '미계약'
        return f'{self.name}({serial})'

    @property
    def contractoraddress(self):
        """현주소 반환 (하위 호환성을 위한 프로퍼티, N+1 방지 프리페치 캐시 우선 조회)"""
        if hasattr(self, '_prefetched_objects_cache') and 'addresses' in self._prefetched_objects_cache:
            for addr in self._prefetched_objects_cache['addresses']:
                if addr.is_current:
                    return addr
            return None
        return self.addresses.filter(is_current=True).first()

    def clean(self):
        super().clean()
        if self.status in ['3', '4']:
            if not self.change_type:
                status_display = self.get_status_display()
                raise ValidationError({
                    'change_type': f"상태가 '{status_display}'인 경우 변경 유형(change_type)을 등록해야 합니다."
                })
        else:
            # status가 '1'(청약), '2'(계약)인 경우 change_type은 null이어야 함
            if self.change_type is not None:
                raise ValidationError({
                    'change_type': f"상태가 '{self.get_status_display()}'인 경우 변경 유형(change_type)은 없어야(null) 합니다."
                })

    class Meta:
        verbose_name = '06. 계약자 정보'
        verbose_name_plural = '06. 계약자 정보'


class ContractFile(models.Model):
    contractor = models.ForeignKey('Contractor', on_delete=models.CASCADE, verbose_name='계약자',
                                   related_name='contractor_files')
    file = models.FileField(upload_to=get_contract_file_path, verbose_name='파일경로')
    file_name = models.CharField('파일명', max_length=255, blank=True, db_index=True)
    file_type = models.CharField('타입', max_length=80, blank=True)
    file_size = models.PositiveBigIntegerField('사이즈', null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='사용자')

    def __str__(self):
        return self.file_name

    def save(self, *args, **kwargs):
        if self.file and (not getattr(self.file, '_committed', True) or not self.file_name):
            populate_file_meta(self)
        super().save(*args, **kwargs)


file_cleanup_signals(ContractFile)  # ContractFile 파일인스턴스 직접 삭제시


class ContractDocument(models.Model):
    """계약자별 서류 제출 기록"""
    contractor = models.ForeignKey('Contractor', on_delete=models.CASCADE,
                                   verbose_name='계약자', related_name='submitted_documents')
    required_document = models.ForeignKey(RequiredDocument, on_delete=models.PROTECT,
                                          verbose_name='필요 서류', related_name='contractor_submissions')
    submitted_quantity = models.PositiveIntegerField('제출 수량', default=0)
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='등록자')
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, blank=True, related_name='updated_contract_documents',
                                verbose_name='편집자')

    def __str__(self):
        if self.required_document:
            return f'{self.contractor.name} - {self.required_document.document_type.name}'
        return f'{self.contractor.name} - (서류 미지정)'

    def clean(self):
        super().clean()
        if self.contractor_id and self.required_document_id:
            cont = getattr(self.contractor, 'contract', None) or getattr(self.contractor, 'prev_contract', None)
            if cont and cont.project_id != self.required_document.project_id:
                raise ValidationError({
                    'required_document': '제출 서류의 프로젝트가 계약자의 프로젝트와 일치하지 않습니다.'
                })

    @property
    def is_complete(self):
        """제출 완료 여부 확인"""
        if not self.required_document:
            return False
        return self.submitted_quantity >= self.required_document.quantity

    @property
    def document_type(self):
        """하위 호환성을 위한 속성"""
        return self.required_document.document_type if self.required_document else None

    @property
    def required_quantity(self):
        """필요 수량 (RequiredDocument에서 가져옴)"""
        return self.required_document.quantity if self.required_document else 0

    @property
    def require_type(self):
        """필수 여부 (RequiredDocument에서 가져옴)"""
        return self.required_document.require_type if self.required_document else 'required'

    class Meta:
        db_table = 'contract_document'
        ordering = ['required_document__display_order', 'id']
        unique_together = [['contractor', 'required_document']]
        verbose_name = '계약자 제출 서류'
        verbose_name_plural = '계약자 제출 서류'


def get_contract_docs_file_name(instance, filename):
    """계약자 제출 서류 파일 업로드 경로"""
    return get_upload_path(instance, filename, 'documents', 'files')


class ContractDocumentFile(models.Model):
    """계약자 제출 서류 첨부 파일"""
    contract_document = models.ForeignKey(ContractDocument, on_delete=models.CASCADE,
                                          verbose_name='계약 서류', related_name='files')
    file = models.FileField(upload_to=get_contract_docs_file_name, verbose_name='파일')
    file_name = models.CharField('파일명', max_length=255, blank=True, db_index=True)
    file_type = models.CharField('파일 타입', max_length=80, blank=True)
    file_size = models.PositiveBigIntegerField('파일 크기', null=True, blank=True)
    uploaded_date = models.DateTimeField('업로드일시', auto_now_add=True)
    uploader = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                 null=True, blank=True, verbose_name='업로드자')

    def __str__(self):
        return f'{self.contract_document} - {self.file_name}'

    def save(self, *args, **kwargs):
        if self.file and (not getattr(self.file, '_committed', True) or not self.file_name):
            populate_file_meta(self)
        super().save(*args, **kwargs)

    class Meta:
        db_table = 'contract_document_file'
        ordering = ['-uploaded_date']
        verbose_name = '제출 서류 파일'
        verbose_name_plural = '제출 서류 파일'


# 파일 삭제 시그널 설정
file_cleanup_signals(ContractDocumentFile)


class ContractorAddress(models.Model):
    contractor = models.ForeignKey('Contractor', on_delete=models.CASCADE, verbose_name='계약자 정보',
                                   related_name='addresses')
    id_zipcode = models.CharField('우편번호', max_length=5)
    id_address1 = models.CharField('주민등록 주소', max_length=50)
    id_address2 = models.CharField('상세주소', max_length=30, blank=True)
    id_address3 = models.CharField('참고항목', max_length=30, blank=True)
    dm_zipcode = models.CharField('우편번호', max_length=5)
    dm_address1 = models.CharField('우편송부 주소', max_length=50)
    dm_address2 = models.CharField('상세주소', max_length=50, blank=True)
    dm_address3 = models.CharField('참고항목', max_length=30, blank=True)
    is_current = models.BooleanField('현주소 여부', default=True)
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                null=True, blank=True, verbose_name='등록자')

    def __str__(self):
        return f'[주소] - {self.contractor}'

    class Meta:
        verbose_name = '07. 계약자 주소'
        verbose_name_plural = '07. 계약자 주소'
        ordering = ['-created']
        constraints = [
            models.UniqueConstraint(
                fields=['contractor'],
                condition=models.Q(is_current=True),
                name='unique_current_address_per_contractor'
            )
        ]


class ContractorContact(models.Model):
    contractor = models.OneToOneField('Contractor', on_delete=models.CASCADE, verbose_name='계약자 정보')
    cell_phone = models.CharField('휴대전화', max_length=13)
    home_phone = models.CharField('집 전화', max_length=13, blank=True)
    other_phone = models.CharField('기타 전화', max_length=13, blank=True)
    email = models.EmailField('이메일', max_length=30, blank=True)
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                verbose_name='등록자')

    def __str__(self):
        return f'[연락처] - {self.contractor}'


class ContractorConsultationLogs(models.Model):
    contractor = models.ForeignKey('Contractor', on_delete=models.CASCADE, verbose_name='계약자',
                                   related_name='consultation_logs')
    # 상담 기본 정보
    consultation_date = models.DateField('상담일자')
    CHANNEL_CHOICES = (('visit', '방문'), ('phone', '전화'), ('email', '이메일'),
                       ('sms', '문자'), ('kakao', '카카오톡'), ('other', '기타'))
    channel = models.CharField('상담채널', max_length=10, choices=CHANNEL_CHOICES)
    CATEGORY_CHOICES = (('payment', '납부상담'), ('contract', '계약상담'), ('change', '변경상담'),
                        ('complaint', '민원/불만'), ('question', '문의'), ('succession', '승계상담'),
                        ('release', '해지상담'), ('document', '서류관련'), ('etc', '기타'))
    category = models.CharField('상담유형', max_length=20, choices=CATEGORY_CHOICES)
    # 상담 내용
    title = models.CharField('상담제목', max_length=255, blank=True, default='')
    content = models.TextField('상담내용', blank=True, default='')
    # 상담 처리 상태
    STATUS_CHOICES = (('1', '처리대기'), ('2', '처리중'), ('3', '처리완료'), ('4', '보류'))
    status = models.CharField('처리상태', max_length=1, choices=STATUS_CHOICES, default='1')
    PRIORITY_CHOICES = (('low', '낮음'), ('normal', '보통'), ('high', '높음'), ('urgent', '긴급'))
    priority = models.CharField('중요도', max_length=10, choices=PRIORITY_CHOICES, default='normal')
    # 상담 담당자
    consultant = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='consultations', verbose_name='상담담당자')
    # 후속 조치
    follow_up_required = models.BooleanField('후속조치 필요', default=False)
    # follow_up_date = models.DateField('후속조치일', null=True, blank=True)
    follow_up_note = models.TextField('후속조치 내용', blank=True)
    completion_date = models.DateField('처리완료일', null=True, blank=True)
    # 기타
    is_important = models.BooleanField('중요표시', default=False)
    # 시스템 필드
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('수정일시', auto_now=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='created_consultations', verbose_name='등록자')
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='updated_consultations', verbose_name='수정자')

    def __str__(self):
        return f'[{self.consultation_date}] {self.contractor.name} - {self.get_category_display()}'

    class Meta:
        ordering = ['-consultation_date', '-created']
        verbose_name = '08. 계약자 상담 기록'
        verbose_name_plural = '08. 계약자 상담 기록'


class Succession(models.Model):
    contract = models.ForeignKey('Contract', on_delete=models.PROTECT, verbose_name='계약 정보')
    seller = models.OneToOneField('Contractor', on_delete=models.PROTECT, verbose_name='양도계약자',
                                  related_name='prev_contractor')
    buyer = models.OneToOneField('Contractor', on_delete=models.PROTECT, verbose_name='양수계약자',
                                 related_name='curr_contractor')
    apply_date = models.DateField('승계신청일')
    trading_date = models.DateField('매매계약일')
    approval_date = models.DateField('변경인가일', null=True, blank=True)
    SUCCESSION_STATUS_CHOICES = (('1', '신청접수'), ('2', '변경인가대기'), ('3', '승계완료'), ('9', '승계취소'))
    status = models.CharField('상태', max_length=1, choices=SUCCESSION_STATUS_CHOICES, default='1')
    note = models.TextField('비고', blank=True, default='')
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                verbose_name='등록자')
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='updated_successions', verbose_name='편집자')

    def __str__(self):
        return f'{self.seller}'

    def clean(self):
        super().clean()
        if self.seller_id and self.buyer_id and self.seller_id == self.buyer_id:
            raise ValidationError({'buyer': '양도계약자와 양수계약자는 동일할 수 없습니다.'})
        if self.contract_id and self.seller_id:
            seller_contract_id = self.seller.contract_id or self.seller.prev_contract_id
            if seller_contract_id and seller_contract_id != self.contract_id:
                raise ValidationError({
                    'seller': '양도계약자의 계약 정보가 승계 대상 계약과 일치하지 않습니다.'
                })
        if self.contract_id and self.buyer_id:
            if self.buyer.contract_id and self.buyer.contract_id != self.contract_id:
                raise ValidationError({
                    'buyer': '양수계약자가 이미 다른 계약에 소속되어 있습니다.'
                })

    class Meta:
        ordering = ['-apply_date', '-trading_date', '-id']
        verbose_name = '09. 권리 의무 승계'
        verbose_name_plural = '09. 권리 의무 승계'


class ContractorRelease(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.PROTECT, verbose_name='프로젝트')
    contractor = models.OneToOneField('Contractor', on_delete=models.PROTECT, verbose_name='계약자 정보')
    request_date = models.DateField('해지신청일')
    RELEASE_TYPE_CHOICES = (('1', '해지신청 (계약자)'), ('2', '부적격확인 (계약자)'), ('3', '해지통보 (공급자)'))
    release_type = models.CharField('해지 유형', choices=RELEASE_TYPE_CHOICES, max_length=1, default='1')
    STATUS_CHOICES = (('1', '접수등록'), ('2', '해지승인대기'), ('3', '변경인가대기'), ('4', '해지확정'), ('9', '신청취소'))
    status = models.CharField('상태', choices=STATUS_CHOICES, max_length=1, default='1')
    refund_amount = models.PositiveBigIntegerField('환불(예정)금액', null=True, blank=True)
    refund_account_bank = models.CharField('환불계좌(은행)', max_length=20, null=True, blank=True)
    refund_account_number = models.CharField('환불계좌(번호)', max_length=25, null=True, blank=True)
    refund_account_depositor = models.CharField('환불계좌(예금주)', max_length=20, null=True, blank=True)
    refund_completion_date = models.DateField('해지(환불)처리일', null=True, blank=True)
    completion_date = models.DateField('해지 확정 처리일', null=True, blank=True)
    note = models.TextField('비고', blank=True, default='')
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                verbose_name='등록자')
    updator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='updated_contractor_releases', verbose_name='편집자')

    def __str__(self):
        return f'{self.contractor}'

    def clean(self):
        super().clean()
        if self.project_id and self.contractor_id:
            cont = getattr(self.contractor, 'contract', None) or getattr(self.contractor, 'prev_contract', None)
            if cont and cont.project_id != self.project_id:
                raise ValidationError({
                    'project': '해지 대상 계약자의 프로젝트와 일치하지 않습니다.'
                })

    class Meta:
        verbose_name = '10. 계약 해지 정보'
        verbose_name_plural = '10. 계약 해지 정보'


class ContractorSensitiveInfo(models.Model):
    """계약자 고유식별정보(주민등록번호) 분리 보관 모델"""
    LEGAL_BASIS_CHOICES = (
        ('1', '조합설립·변경인가 제출 (주택법)'),
        ('2', '부동산 거래신고 (부동산거래신고법)'),
        ('3', '세무신고·환불지급 (소득세법 등)'),
    )

    contractor = models.OneToOneField(
        'Contractor',
        on_delete=models.CASCADE,
        related_name='sensitive_info',
        verbose_name='계약자',
    )
    encrypted_rrn = models.TextField('암호화된 주민등록번호')
    rrn_hash = models.CharField('식별 해시(중복검사용)', max_length=64, db_index=True)
    rrn_masked = models.CharField('마스킹 주민등록번호', max_length=14)
    legal_basis = models.CharField('수집 법적 근거', max_length=1, choices=LEGAL_BASIS_CHOICES, default='1')
    retention_until = models.DateField('보존 만료일', null=True, blank=True, db_index=True)
    created = models.DateTimeField('등록일시', auto_now_add=True)
    updated = models.DateTimeField('편집일시', auto_now=True)
    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_sensitive_infos',
        verbose_name='등록자',
    )
    updator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='updated_sensitive_infos',
        verbose_name='편집자',
    )

    def __str__(self):
        return f'{self.contractor.name} ({self.rrn_masked})'

    class Meta:
        db_table = 'contract_contractor_sensitive_info'
        verbose_name = '11. 계약자 민감식별정보'
        verbose_name_plural = '11. 계약자 민감식별정보'


class ContractorSensitiveAccessLog(models.Model):
    """고유식별정보 등록/열람/엑셀출력/파기 감사 로그"""
    ACTION_CHOICES = (
        ('CREATE_UPDATE', '등록/수정'),
        ('VIEW_PLAIN', '단건 평문 열람'),
        ('EXPORT_EXCEL', '제출용 엑셀 다운로드'),
        ('PURGE', '파기'),
    )

    contractor = models.ForeignKey(
        'Contractor',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sensitive_access_logs',
        verbose_name='계약자',
    )
    project_id_snapshot = models.PositiveIntegerField('프로젝트 ID 스냅샷', null=True, blank=True, db_index=True)
    contractor_name_snapshot = models.CharField('계약자명 스냅샷', max_length=50)
    contract_serial_snapshot = models.CharField('계약번호 스냅샷', max_length=30, blank=True, default='')
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='contractor_sensitive_logs',
        verbose_name='처리자',
    )
    action = models.CharField('수행 작업', max_length=20, choices=ACTION_CHOICES, db_index=True)
    purpose = models.CharField('조회/처리 사유', max_length=150)
    ip_address = models.GenericIPAddressField('접속 IP', null=True, blank=True)
    accessed_at = models.DateTimeField('처리일시', auto_now_add=True, db_index=True)

    def __str__(self):
        actor_name = self.actor.username if self.actor else 'SYSTEM'
        return f'[{self.get_action_display()}] {self.contractor_name_snapshot} by {actor_name}'

    class Meta:
        db_table = 'contract_sensitive_access_log'
        ordering = ['-accessed_at', '-id']
        verbose_name = '12. 계약자 민감정보 접속기록'
        verbose_name_plural = '12. 계약자 민감정보 접속기록'


_sensitive_purge_state = threading.local()


@contextmanager
def suppress_sensitive_purge_audit_signal():
    """서비스 레이어에서 일괄 PURGE 감사 로그를 기록할 때 pre_delete 폴백 로그 중복 방지"""
    prev = getattr(_sensitive_purge_state, 'suppressed', False)
    _sensitive_purge_state.suppressed = True
    try:
        yield
    finally:
        _sensitive_purge_state.suppressed = prev


@receiver(pre_delete, sender=ContractorSensitiveInfo, dispatch_uid='contract_sensitive_info_audit_pre_delete')
def audit_sensitive_info_delete(sender, instance, **kwargs):
    """직접 ORM/Cascade 삭제로 인한 주민등록번호 파기 시 감사 로그 누락 방지"""
    if getattr(_sensitive_purge_state, 'suppressed', False) or getattr(instance, '_purge_logged', False):
        return
    contractor = getattr(instance, 'contractor', None)
    if not contractor:
        return
    cont = getattr(contractor, 'contract', None) or getattr(contractor, 'prev_contract', None)
    ContractorSensitiveAccessLog.objects.create(
        contractor=None,
        project_id_snapshot=cont.project_id if cont else None,
        contractor_name_snapshot=contractor.name,
        contract_serial_snapshot=cont.serial_number if cont else '',
        actor=None,
        action='PURGE',
        purpose='직접/연쇄 삭제로 인한 식별정보 파기(시스템 기록)',
        ip_address=None,
    )
