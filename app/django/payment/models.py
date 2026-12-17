import logging
from decimal import Decimal, InvalidOperation

from django.apps import apps
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q

from items.models import UNIT_SORT_CHOICES

logger = logging.getLogger(__name__)


def _to_decimal(value, field_name: str, label: str) -> Decimal:
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError({field_name: f'{label}은(는) 올바른 숫자여야 합니다.'})


def _validate_project_immutable(instance):
    """기존 레코드의 project 변경을 방지합니다."""
    if instance.pk is not None and instance.project_id is not None:
        orig_project_id = (
            type(instance).objects.using('default')
            .filter(pk=instance.pk)
            .values_list('project_id', flat=True)
            .first()
        )
        if orig_project_id is not None and orig_project_id != instance.project_id:
            raise ValidationError({'project': '기존 데이터의 프로젝트는 변경할 수 없습니다.'})


class InstallmentPaymentOrder(models.Model):  # 분할 납부 차수 등록
    project = models.ForeignKey('project.Project', on_delete=models.CASCADE, verbose_name='프로젝트')
    type_sort = models.CharField('타입종류', max_length=1, choices=UNIT_SORT_CHOICES, default='1')
    PAY_SORT_CHOICES = (('1', '계약금'), ('2', '중도금'), ('3', '잔금'), ('4', '계약금 정산'), ('5', '미납 연체료'),
                        ('6', '기타 부담금'), ('7', '제세 공과금'), ('8', '후불 이자'), ('9', '업무 대행비'))
    pay_sort = models.CharField('종류', max_length=1, choices=PAY_SORT_CHOICES, default='1')
    is_except_price = models.BooleanField('공급가 불포함 여부', default=False, help_text='취등록세, 후불 이자 등 공급가 불포함 항목인지 여부')
    pay_code = models.PositiveSmallIntegerField('납입회차 코드', help_text='프로젝트 내 납부회차별 코드번호 - 동일 회차 중복(분리) 등록 가능')
    pay_time = models.PositiveSmallIntegerField('납부순서',
                                                help_text='''동일 납부회차에 2가지 항목을 분리해서 납부하여야 하는 경우(ex: 분담금 + 업무대행료)
                                                하나의 납입회차 코드(ex: 1)에 2개의 납부순서(ex: 1, 2)를 등록한다.''')
    pay_name = models.CharField('납부회차 명', max_length=20, db_index=True)
    alias_name = models.CharField('회차 별칭', max_length=20, blank=True, db_index=True)
    pay_amt = models.PositiveBigIntegerField('납부 약정금액', null=True, blank=True,
                                             help_text='약정금이 차수, 타입/층수에 관계 없이 정액인 경우 설정 (예: 세대별 업무대행비)')
    pay_ratio = models.DecimalField('회당 납부비율(%)', max_digits=5, decimal_places=2, null=True, blank=True,
                                    validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('100.00'))],
                                    help_text='''분양가 대비 납부비율, 계약금 항목인 경우 Downpayment 
                                    테이블 데이터 우선, 잔금 항목인 경우 분양가와 비교 차액 데이터 우선''')
    pay_due_date = models.DateField('납부 약정일', null=True, blank=True, help_text="특정일자를 납부기한으로 지정할 경우")
    days_since_prev = models.PositiveSmallIntegerField('전회 기준 경과일수', null=True, blank=True,
                                                       help_text="전 회차(예: 계약일)로부터 __일 이내 형식으로 납부기한을 지정할 경우 해당 일수")
    is_prep_discount = models.BooleanField('선납할인 적용 여부', default=False)
    prep_discount_ratio = models.DecimalField(
        '선납할인율(%)', max_digits=5, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('100.00'))],
    )
    prep_ref_date = models.DateField('선납 기준일', null=True, blank=True,
                                     help_text='선납 할인 기준은 납부 약정일이 원칙이나 이 값이 있는 경우 선납 기준일로 우선 적용한다.')
    is_late_penalty = models.BooleanField('연체가산 적용 여부', default=False)
    late_penalty_ratio = models.DecimalField(
        '연체가산율(%)', max_digits=5, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('100.00'))],
    )
    extra_due_date = models.DateField('연체 기준일', null=True, blank=True,
                                      help_text='연체료 계산 기준은 납부 약정일이 원칙이나 이 값이 있는 경우 연체 기준일로 우선 적용한다.')

    # 이 회차를 적용하지 않을 차수들 (잔금 이월 등)
    excluded_order_groups = models.ManyToManyField('contract.OrderGroup', blank=True, related_name='excluded_payments',
                                                   verbose_name='제외 차수',
                                                   help_text='특정 차수에서 이 회차를 건너뛸 경우(잔금 이월 등) 해당 차수를 선택하세요.')

    # 계약금 계산 방식 선택 (계약금에만 적용)
    CALCULATION_METHOD_CHOICES = (
        ('auto', '자동 (기존 우선순위)'),  # 기본값: PaymentPerInstallment → DownPayment → pay_ratio
        ('ratio', '분양가 × 납부비율'),  # pay_ratio 강제 사용
        ('downpayment', 'DownPayment 우선'),  # DownPayment 강제 사용 (없으면 pay_ratio)
    )
    calculation_method = models.CharField(
        '계약금 계산 방식',
        max_length=20,
        choices=CALCULATION_METHOD_CHOICES,
        default='auto',
        help_text='계약금(pay_sort=1) 항목의 계산 방식 선택. 다른 납부 항목에는 적용되지 않음'
    )

    def __str__(self):
        return f'[{self.get_pay_sort_display()}] - {self.pay_name}'

    def clean(self):
        super().clean()
        _validate_project_immutable(self)
        for field_name, label in (
            ('pay_ratio', '회당 납부비율'),
            ('prep_discount_ratio', '선납할인율'),
            ('late_penalty_ratio', '연체가산율'),
        ):
            val = getattr(self, field_name)
            if val is not None:
                dec_val = _to_decimal(val, field_name, label)
                if dec_val < Decimal('0') or dec_val > Decimal('100'):
                    raise ValidationError({field_name: f'{label}은(는) 0 이상 100 이하이어야 합니다.'})
        if self.is_prep_discount and self.prep_discount_ratio is None:
            raise ValidationError({'prep_discount_ratio': '선납할인율을 입력해야 합니다.'})
        if self.is_late_penalty and self.late_penalty_ratio is None:
            raise ValidationError({'late_penalty_ratio': '연체가산율을 입력해야 합니다.'})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['project', 'pay_code', 'pay_time']
        verbose_name = '01. 납입회차 관리'
        verbose_name_plural = '01. 납입회차 관리'
        indexes = [
            models.Index(fields=['project', 'type_sort', 'pay_code', 'pay_time']),
            models.Index(fields=['project', 'type_sort', 'pay_sort', 'pay_due_date']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'type_sort', 'pay_time'],
                name='uniq_installment_order_proj_type_pay_time',
            ),
            models.CheckConstraint(
                condition=Q(pay_ratio__isnull=True) | (Q(pay_ratio__gte=0) & Q(pay_ratio__lte=100)),
                name='payment_ipo_pay_ratio_0_100',
            ),
            models.CheckConstraint(
                condition=Q(prep_discount_ratio__isnull=True) | (
                    Q(prep_discount_ratio__gte=0) & Q(prep_discount_ratio__lte=100)
                ),
                name='payment_ipo_prep_ratio_0_100',
            ),
            models.CheckConstraint(
                condition=Q(late_penalty_ratio__isnull=True) | (
                    Q(late_penalty_ratio__gte=0) & Q(late_penalty_ratio__lte=100)
                ),
                name='payment_ipo_late_ratio_0_100',
            ),
        ]


class SalesPriceByGT(models.Model):  # 차수별 타입별 분양가격
    project = models.ForeignKey('project.Project', on_delete=models.CASCADE, verbose_name='프로젝트')
    order_group = models.ForeignKey('contract.OrderGroup', on_delete=models.PROTECT, verbose_name='차수')
    unit_type = models.ForeignKey('items.UnitType', on_delete=models.PROTECT, verbose_name='타입')
    unit_floor_type = models.ForeignKey('items.UnitFloorType', on_delete=models.PROTECT, verbose_name='층별타입')
    price_build = models.PositiveBigIntegerField('건물가', null=True, blank=True)
    price_land = models.PositiveBigIntegerField('대지가', null=True, blank=True)
    price_tax = models.PositiveBigIntegerField('부가세', null=True, blank=True)
    price = models.PositiveBigIntegerField('기준공급가')

    def __str__(self):
        return f'{self.order_group} / {self.unit_type} / {self.unit_floor_type} - {self.price:,}원'

    def clean(self):
        super().clean()
        _validate_project_immutable(self)
        if hasattr(self, 'order_group') and self.order_group_id and self.project_id:
            if self.order_group.project_id != self.project_id:
                raise ValidationError({'order_group': '차수의 프로젝트와 기준 공급가격의 프로젝트가 일치해야 합니다.'})
        if hasattr(self, 'unit_type') and self.unit_type_id and self.project_id:
            if self.unit_type.project_id != self.project_id:
                raise ValidationError({'unit_type': '타입의 프로젝트와 기준 공급가격의 프로젝트가 일치해야 합니다.'})
        if hasattr(self, 'unit_floor_type') and self.unit_floor_type_id and self.project_id:
            if self.unit_floor_type.project_id != self.project_id:
                raise ValidationError({'unit_floor_type': '층별타입의 프로젝트와 기준 공급가격의 프로젝트가 일치해야 합니다.'})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ('order_group', 'unit_type', 'unit_floor_type', 'project')
        verbose_name = '02. 기준 공급가격'
        verbose_name_plural = '02. 기준 공급가격'
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'order_group', 'unit_type', 'unit_floor_type'],
                name='uniq_sales_price_proj_og_ut_ft',
            ),
        ]


class PaymentPerInstallment(models.Model):
    sales_price = models.ForeignKey(SalesPriceByGT, on_delete=models.CASCADE, verbose_name='기준 공급가격')
    pay_order = models.ForeignKey(InstallmentPaymentOrder, on_delete=models.CASCADE, verbose_name='납부 회차',
                                  related_name='payment_installments')
    amount = models.PositiveBigIntegerField('납부 약정금액', help_text='''일반 납부회차의 경우 기준 공급가 * 회당 납부비율을 적용 하나,
                                         이 데이터 등록 시 예외적으로 이 데이터를 우선 적용함''')

    def __str__(self):
        return f'{self.sales_price.project}-{self.sales_price.order_group}-{self.sales_price.unit_type}-[{self.sales_price.unit_floor_type}]'

    def clean(self):
        super().clean()
        if hasattr(self, 'sales_price') and hasattr(self, 'pay_order') and self.sales_price and self.pay_order:
            if self.sales_price.project_id != self.pay_order.project_id:
                raise ValidationError({'pay_order': '기준 공급가격과 납부 회차의 프로젝트가 일치해야 합니다.'})
        if self.pk is not None and self.sales_price_id:
            orig_proj = (
                PaymentPerInstallment.objects.using('default')
                .filter(pk=self.pk)
                .values_list('sales_price__project_id', flat=True)
                .first()
            )
            if orig_proj is not None and self.sales_price and orig_proj != self.sales_price.project_id:
                raise ValidationError({'sales_price': '기존 특별 약정금액의 프로젝트는 변경할 수 없습니다.'})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ('sales_price__order_group', 'pay_order', 'sales_price__unit_type')
        verbose_name = '03. 특별 약정금액'
        verbose_name_plural = '03. 특별 약정금액'
        constraints = [
            models.UniqueConstraint(
                fields=['sales_price', 'pay_order'],
                name='uniq_ppi_sales_price_pay_order',
            ),
        ]


class DownPayment(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.CASCADE, verbose_name='프로젝트')
    order_group = models.ForeignKey('contract.OrderGroup', on_delete=models.CASCADE, verbose_name='차수정보')
    unit_type = models.ForeignKey('items.UnitType', on_delete=models.CASCADE, verbose_name='타입정보')
    payment_amount = models.PositiveBigIntegerField('회차별 계약금액',
                                                    help_text='동호 미지정 계약 등 차수 및 타입별 각 계약금 회차 고정 납부 계약금. 미지정 시 공급가격 * 회차별 납부비율 적용')

    def __str__(self):
        return f'{self.order_group} / {self.unit_type} - {self.payment_amount:,}원'

    def clean(self):
        super().clean()
        _validate_project_immutable(self)
        if hasattr(self, 'order_group') and self.order_group_id and self.project_id:
            if self.order_group.project_id != self.project_id:
                raise ValidationError({'order_group': '차수의 프로젝트와 일괄 계약금의 프로젝트가 일치해야 합니다.'})
        if hasattr(self, 'unit_type') and self.unit_type_id and self.project_id:
            if self.unit_type.project_id != self.project_id:
                raise ValidationError({'unit_type': '타입의 프로젝트와 일괄 계약금의 프로젝트가 일치해야 합니다.'})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ('id',)
        verbose_name = '04. 타입별 일괄 계약금'
        verbose_name_plural = '04. 타입별 일괄 계약금'
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'order_group', 'unit_type'],
                name='uniq_down_payment_proj_og_ut',
            ),
        ]


# ============================================
# Contract Payment - 계약 결제
# ============================================

class ContractPaymentQuerySet(models.QuerySet):
    """ContractPayment 전용 QuerySet - 계약별/회차별 필터링"""

    def valid_payments(self):
        """
        유효한 납부 내역만 조회 (기본 사용 권장)

        is_payment_mismatch=False인 레코드만 반환
        - 정상 납부 계정 (111 분담금, 811 분양매출금 등)
        - 환불, 해지, 조정 계정 제외
        """
        return self.filter(is_payment_mismatch=False)

    def mismatched_payments(self):
        """
        계정 불일치 납부 내역 조회 (감사/모니터링용)

        is_payment_mismatch=True인 레코드만 반환
        - 환불, 해지, 조정 계정으로 변경된 케이스
        - 데이터 정합성 검증용
        """
        return self.filter(is_payment_mismatch=True)

    def for_contract(self, contract):
        """특정 계약의 납부 내역"""
        return self.filter(contract=contract)

    def for_installment(self, installment_order):
        """특정 회차의 납부 내역"""
        return self.filter(installment_order=installment_order)

    def with_discount_eligible(self):
        """선납 할인 대상 필터"""
        return self.filter(
            installment_order__is_prep_discount=True
        )

    def with_penalty_eligible(self):
        """연체 가산 대상 필터"""
        return self.filter(
            installment_order__is_late_penalty=True
        )


class ContractPayment(models.Model):
    """
    계약 결제

    프로젝트의 분양 계약에 대한 결제 정보를 관리합니다.
    ledger.ProjectAccountingEntry와 1:1로 연결되어 계약자의 납부, 환불, 조정 등을 추적합니다.

    생성 조건:
        - ProjectAccount.is_payment=True인 회계 분개에 대해서만 생성

    금액 조회:
        - accounting_entry.amount를 통해 조회 (별도 amount 필드 불필요)

    집계 전략:
        - 전체/프로젝트 집계: ProjectAccountingEntry에서 직접 집계 (JOIN 없음)
        - 계약별 상세 조회: ContractPayment.select_related('accounting_entry')

    데이터 흐름:
        ProjectBankTransaction (은행 거래 1건)
            → ProjectAccountingEntry (회계 분개 N건, 회차별 분리)
                → ContractPayment (계약 납부 정보, 1:1 연결)

    ⚠️ 자동 동기화 필드 (editable=False):
        - project: accounting_entry.project에서 동기화
        - contract: accounting_entry.contract에서 동기화
        - deal_date: accounting_entry.related_transaction.deal_date에서 동기화
        → 이 필드들은 직접 수정할 수 없으며, 상위 모델을 수정해야 합니다.
    """
    # Accounting Domain 연결 (1:1)
    accounting_entry = models.OneToOneField(
        'ledger.ProjectAccountingEntry',
        on_delete=models.CASCADE,
        related_name='contract_payment',
        verbose_name='회계 분개',
        help_text='ProjectAccountingEntry와 1:1 연결 (is_payment=True인 분개)'
    )

    # 계약 정보 (베이스 인스턴스에서는 선택사항)
    # ⚠️ 주의: project, contract는 accounting_entry에서 자동 동기화됩니다. 직접 수정 불가.
    project = models.ForeignKey(
        'project.Project',
        on_delete=models.PROTECT,
        verbose_name='프로젝트',
        editable=False,  # 직접 수정 불가 - accounting_entry.project와 자동 동기화
        help_text='⚠️ accounting_entry.project에서 자동 동기화 (직접 수정 불가)'
    )
    contract = models.ForeignKey(
        'contract.Contract',
        on_delete=models.PROTECT,
        verbose_name='계약',
        null=True,
        blank=True,
        related_name='payments',
        editable=False,  # 직접 수정 불가 - accounting_entry.contract와 자동 동기화
        help_text='⚠️ accounting_entry.contract에서 자동 동기화 (직접 수정 불가)'
    )
    installment_order = models.ForeignKey(
        InstallmentPaymentOrder,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='납부회차',
        help_text='분할 납부 회차 정보'
    )

    # 거래일자 (비정규화 - 정렬 최적화)
    deal_date = models.DateField(
        db_index=True,
        null=True,
        blank=True,
        verbose_name='거래일자',
        editable=False,  # 직접 수정 불가 - related_transaction.deal_date와 자동 동기화
        help_text='⚠️ related_transaction.deal_date에서 자동 동기화 (직접 수정 불가)'
    )

    # 계정 불일치 플래그
    is_payment_mismatch = models.BooleanField(default=False, verbose_name='결제계정 불일치',
                                               help_text='연결된 회계분개의 is_payment=False인 경우 True로 표시')

    # 감사 필드
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='생성일시')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='수정일시')
    creator = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, verbose_name='생성자')

    # Custom Manager 설정
    objects = ContractPaymentQuerySet.as_manager()

    class Meta:
        verbose_name = '05. 분양 대금 납부'
        verbose_name_plural = '05. 분양 대금 납부'
        ordering = ['-deal_date', '-created_at']
        indexes = [
            models.Index(fields=['project', 'deal_date']),
            models.Index(fields=['contract', 'deal_date']),
            models.Index(fields=['project', 'is_payment_mismatch', 'deal_date']),
            models.Index(fields=['contract', 'is_payment_mismatch', 'deal_date']),
            models.Index(fields=['deal_date', 'installment_order']),
            models.Index(fields=['installment_order', 'created_at']),
        ]

    def clean_fields(self, exclude=None):
        exclude = list(exclude) if exclude else []
        if self.pk is None and self.accounting_entry_id is not None and 'accounting_entry' not in exclude:
            exclude.append('accounting_entry')
        super().clean_fields(exclude=exclude)

    def clean(self):
        """
        유효성 검증

        1. accounting_entry와의 데이터 일관성 확인
        2. contract/installment_order의 project 일치 확인

        ⚠️ 주의: project, contract, deal_date는 자동 동기화되므로 직접 수정할 수 없습니다.
        - project, contract: accounting_entry에서 동기화 (editable=False)
        - deal_date: related_transaction.deal_date에서 동기화 (editable=False)
        """
        super().clean()

        # 1. accounting_entry와 일치 여부 확인 (마스터 DB 기준으로 복제 지연 방지)
        if self.accounting_entry_id:
            ProjectAccountingEntry = apps.get_model('ledger', 'ProjectAccountingEntry')
            try:
                entry = ProjectAccountingEntry.objects.using('default').get(pk=self.accounting_entry_id)
            except ProjectAccountingEntry.DoesNotExist:
                raise ValidationError({'accounting_entry': '연결된 회계 분개가 존재하지 않습니다.'})

            if self.project_id != entry.project_id:
                raise ValidationError({
                    'project': f'project는 accounting_entry.project와 자동 동기화됩니다. '
                               f'직접 수정할 수 없습니다. ProjectAccountingEntry를 수정하세요. '
                               f'(accounting_entry.project_id={entry.project_id})'
                })

            if self.contract_id != entry.contract_id:
                raise ValidationError({
                    'contract': f'contract는 accounting_entry.contract와 자동 동기화됩니다. '
                                f'직접 수정할 수 없습니다. ProjectAccountingEntry를 수정하세요. '
                                f'(accounting_entry.contract_id={entry.contract_id})'
                })

            # deal_date 일치 검증 (Master DB에서 명시적으로 재조회)
            ProjectBankTransaction = apps.get_model('ledger', 'ProjectBankTransaction')
            bank_transaction = None
            if entry.transaction_id:
                try:
                    bank_transaction = ProjectBankTransaction.objects.using('default').get(
                        transaction_id=entry.transaction_id
                    )
                except ProjectBankTransaction.DoesNotExist:
                    logger.warning(
                        f"ProjectBankTransaction(transaction_id={entry.transaction_id}) not found in master DB. "
                        f"Cannot validate ContractPayment deal_date."
                    )

            if bank_transaction and self.deal_date != bank_transaction.deal_date:
                raise ValidationError({
                    'deal_date': f'deal_date는 related_transaction.deal_date와 자동 동기화됩니다. '
                                 f'직접 수정할 수 없습니다. ProjectBankTransaction을 수정하세요. '
                                 f'(related_transaction.deal_date={bank_transaction.deal_date})'
                })

        # 2. contract의 project 일치 확인
        if self.contract and self.contract.project_id != self.project_id:
            raise ValidationError({
                'contract': '계약의 프로젝트와 일치하지 않습니다.'
            })

        # 3. installment_order의 project 일치 확인
        if self.installment_order and self.installment_order.project_id != self.project_id:
            raise ValidationError({
                'installment_order': '납부회차의 프로젝트와 일치하지 않습니다.'
            })

    def save(self, *args, **kwargs):
        is_update = self.pk is not None

        if is_update:
            update_fields = kwargs.get('update_fields')
            if not update_fields:
                logger.warning(
                    f"⚠️ ContractPayment(pk={self.pk}) 직접 수정 감지! "
                    f"일반적으로 ProjectAccountingEntry를 통해 수정해야 합니다. "
                    f"데이터 불일치가 발생할 수 있습니다."
                )

        self.full_clean()
        super().save(*args, **kwargs)

    @property
    def amount(self):
        """결제 금액 (accounting_entry.amount 참조)"""
        if not self.accounting_entry_id:
            return None
        try:
            return self.accounting_entry.amount
        except ObjectDoesNotExist:
            return None

    @property
    def related_transaction(self):
        """연관된 ProjectBankTransaction 조회"""
        if not self.accounting_entry_id:
            return None
        return self.accounting_entry.related_transaction

    def get_payment_amount(self):
        """결제 금액 조회 (하위 호환용)"""
        return self.amount

    def __str__(self):
        amt = self.amount
        amt_str = f'{amt:,}원' if amt is not None else '-'
        return f"{self.contract} - 납부 ({amt_str})"


class OverDueRule(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.CASCADE, verbose_name='프로젝트')
    term_start = models.IntegerField('최소연체(선납)일', null=True, blank=True, help_text='비어 있을 경우 최대 음수')
    term_end = models.IntegerField('최대연체(선납)일', null=True, blank=True, help_text='비어 있을 경우 최대 양수')
    rate_year = models.DecimalField(
        '연체(할인)이율', max_digits=4, decimal_places=2,
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('99.99'))],
        help_text='연체일이 0 또는 음수 구간인 경우 할인 적용',
    )

    def __str__(self):
        ts = str(self.term_start) + '일' if self.term_start is not None else 'Min'
        te = str(self.term_end) + '일' if self.term_end is not None else 'Max'
        return f'{ts} - {te}'

    def clean(self):
        super().clean()
        _validate_project_immutable(self)
        if self.rate_year is not None:
            dec_rate = _to_decimal(self.rate_year, 'rate_year', '연체(할인)이율')
            if dec_rate < Decimal('0'):
                raise ValidationError({'rate_year': '연체(할인)이율은 0 이상이어야 합니다.'})
        if self.term_start is not None and self.term_end is not None:
            if self.term_start >= self.term_end:
                raise ValidationError('최소연체(선납)일은 최대연체(선납)일보다 작아야 합니다.')

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ('project', 'term_start', 'term_end')
        verbose_name = '06. 선납할인/연체이율 관리'
        verbose_name_plural = '06. 선납할인/연체이율 관리'
        constraints = [
            models.CheckConstraint(condition=Q(rate_year__gte=0), name='payment_overduerule_rate_gte_0'),
            models.CheckConstraint(
                condition=Q(term_start__isnull=True) | Q(term_end__isnull=True) | Q(term_start__lt=F('term_end')),
                name='payment_overduerule_term_start_lt_end',
            ),
        ]


# 동춘프로젝트 공급계약 체결전 가산금 등 처리 로직 ---------------------------------------------------------------------------------
class SpecialPaymentOrder(models.Model):  # 가산금 / 할인액 계산을 위한 별도 테이블
    project = models.ForeignKey('project.Project', on_delete=models.CASCADE, verbose_name='프로젝트')
    pay_sort = models.CharField('종류', max_length=1, choices=InstallmentPaymentOrder.PAY_SORT_CHOICES, default='1')
    pay_code = models.PositiveSmallIntegerField('납입회차 코드', help_text='프로젝트 내에서 모든 납부회차를 고유 순서대로 숫자로 부여한다.')
    pay_time = models.PositiveSmallIntegerField('납부순서',
                                                help_text='''동일 납부회차에 2가지 항목을 별도로 납부하여야 하는 경우(ex: 분담금 + 업무대행료)
                                                하나의 납입회차 코드(ex: 1)에 2개의 납부순서(ex: 1, 2)를 등록한다.''')
    pay_name = models.CharField('납부회차 명', max_length=20)
    alias_name = models.CharField('회차 별칭', max_length=20, blank=True)
    days_since_prev = models.PositiveSmallIntegerField('전회 기준 경과일수', null=True, blank=True,
                                                       help_text="전 회차(예: 계약일)로부터 __일 이내 형식으로 납부기한을 지정할 경우 해당 일수")
    is_prep_discount = models.BooleanField('선납할인 적용 여부', default=False)
    is_late_penalty = models.BooleanField('연체가산 적용 여부', default=False)
    pay_due_date = models.DateField('지정 납부기한', null=True, blank=True, help_text="특정일자를 납부기한으로 지정할 경우")
    extra_due_date = models.DateField('납부유예일', null=True, blank=True,
                                      help_text='연체료 계산 기준은 지정 납부기한이 원칙이나 이 값이 있는 경우 납부유예일을 연체료 계산 기준으로 한다.')

    def __str__(self):
        return f'[{self.get_pay_sort_display()}] - {self.pay_name}'

    def clean(self):
        super().clean()
        _validate_project_immutable(self)

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['-project', 'pay_code']
        verbose_name = '07. 특별 납입회차'
        verbose_name_plural = '07. 특별 납입회차'


class SpecialDownPay(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.CASCADE, verbose_name='프로젝트')
    order_group = models.ForeignKey('contract.OrderGroup', on_delete=models.CASCADE, verbose_name='차수정보')
    unit_type = models.ForeignKey('items.UnitType', on_delete=models.CASCADE, verbose_name='타입정보')
    payment_amount = models.PositiveBigIntegerField('회차별 계약금액',
                                                    help_text='차수 및 타입별 고정 납부 계약금액, 납부 회수는 납부 회차 모델에서 별도 등록/설정')
    payment_remain = models.BigIntegerField('나머지 계약금액', default=0)

    def __str__(self):
        return f'{self.payment_amount}'

    def clean(self):
        super().clean()
        _validate_project_immutable(self)
        if hasattr(self, 'order_group') and self.order_group_id and self.project_id:
            if self.order_group.project_id != self.project_id:
                raise ValidationError({'order_group': '차수의 프로젝트와 특별 회차 납입금의 프로젝트가 일치해야 합니다.'})
        if hasattr(self, 'unit_type') and self.unit_type_id and self.project_id:
            if self.unit_type.project_id != self.project_id:
                raise ValidationError({'unit_type': '타입의 프로젝트와 특별 회차 납입금의 프로젝트가 일치해야 합니다.'})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ('id',)
        verbose_name = '08. 특별 회차별 납입금'
        verbose_name_plural = '08. 특별 회차별 납입금'
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'order_group', 'unit_type'],
                name='uniq_special_down_pay_proj_og_ut',
            ),
        ]


class SpecialOverDueRule(models.Model):  # 가산금 / 할인액 계산을 위한 별도 테이블
    project = models.ForeignKey('project.Project', on_delete=models.CASCADE, verbose_name='프로젝트')
    term_start = models.IntegerField('최소연체(선납)일', null=True, blank=True, help_text='비어 있을 경우 최대 음수')
    term_end = models.IntegerField('최대연체(선납)일', null=True, blank=True, help_text='비어 있을 경우 최대 양수')
    rate_year = models.DecimalField(
        '연체(할인)이율', max_digits=4, decimal_places=2,
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('99.99'))],
        help_text='연체일이 0 또는 음수 구간인 경우 할인 적용',
    )

    def __str__(self):
        ts = str(self.term_start) + '일' if self.term_start is not None else 'Min'
        te = str(self.term_end) + '일' if self.term_end is not None else 'Max'
        return f'{ts} - {te}'

    def clean(self):
        super().clean()
        _validate_project_immutable(self)
        if self.rate_year is not None:
            dec_rate = _to_decimal(self.rate_year, 'rate_year', '연체(할인)이율')
            if dec_rate < Decimal('0'):
                raise ValidationError({'rate_year': '연체(할인)이율은 0 이상이어야 합니다.'})
        if self.term_start is not None and self.term_end is not None:
            if self.term_start >= self.term_end:
                raise ValidationError('최소연체(선납)일은 최대연체(선납)일보다 작아야 합니다.')

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ('-project', 'term_start', 'term_end')
        verbose_name = '09. 특별 선납할인/연체이율'
        verbose_name_plural = '09. 특별 선납할인/연체이율'
        constraints = [
            models.CheckConstraint(condition=Q(rate_year__gte=0), name='payment_specialoverduerule_rate_gte_0'),
            models.CheckConstraint(
                condition=Q(term_start__isnull=True) | Q(term_end__isnull=True) | Q(term_start__lt=F('term_end')),
                name='payment_specialoverduerule_term_start_lt_end',
            ),
        ]
