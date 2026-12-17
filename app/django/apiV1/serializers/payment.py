from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.db.utils import DataError
from rest_framework import serializers
from rest_framework.serializers import as_serializer_error

from _utils.contract_price import get_contract_price
from contract.models import OrderGroup, Contract
from items.models import HouseUnit, KeyUnit
from ledger.models import ProjectBankTransaction, ProjectAccountingEntry, ProjectLedgerCalculation
from payment.models import (InstallmentPaymentOrder, SalesPriceByGT, DownPayment,
                            ContractPayment, OverDueRule, PaymentPerInstallment)
from .items import SimpleUnitTypeSerializer

_MAX_BIGINT = 9_223_372_036_854_775_807


def _validate_serializer_project_immutable(instance, attrs, field_name='project', label='프로젝트'):
    if instance is not None and field_name in attrs:
        new_obj = attrs.get(field_name)
        orig_id = getattr(instance, f'{field_name}_id', None)
        new_id = getattr(new_obj, 'pk', None)
        if orig_id is not None and new_id is not None and new_id != orig_id:
            raise serializers.ValidationError({field_name: f'기존 데이터의 {label}은(는) 변경할 수 없습니다.'})


def _parse_optional_fk_id(raw_val, field_name: str, label: str):
    if raw_val is None or raw_val == '':
        return None
    if isinstance(raw_val, bool):
        raise serializers.ValidationError({field_name: f'유효하지 않은 {label}입니다.'})
    try:
        parsed = int(raw_val)
    except (ValueError, TypeError):
        raise serializers.ValidationError({field_name: f'유효하지 않은 {label}입니다.'})
    if not (1 <= parsed <= _MAX_BIGINT):
        raise serializers.ValidationError({field_name: f'유효하지 않은 {label}입니다.'})
    return parsed


# Payment --------------------------------------------------------------------------


class PaymentSummaryComponentSerializer(serializers.Serializer):
    """PaymentSummary 컴포넌트용 시리얼라이저"""
    unit_type_id = serializers.IntegerField()
    unit_type_name = serializers.CharField()
    unit_type_color = serializers.CharField()
    total_budget = serializers.IntegerField()
    total_contract_amount = serializers.IntegerField()
    total_paid_amount = serializers.IntegerField()
    unpaid_amount = serializers.IntegerField()
    unsold_amount = serializers.IntegerField()


class InstallmentOrderSerializer(serializers.ModelSerializer):
    str_display = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = InstallmentPaymentOrder
        fields = ('pk', 'project', 'str_display', 'type_sort', 'pay_sort',
                  'is_except_price', 'pay_code', 'pay_time', 'pay_name', 'alias_name',
                  'pay_amt', 'pay_ratio', 'pay_due_date', 'days_since_prev',
                  'is_prep_discount', 'prep_discount_ratio', 'prep_ref_date',
                  'is_late_penalty', 'late_penalty_ratio', 'extra_due_date',
                  'excluded_order_groups', 'calculation_method')

    @staticmethod
    def get_str_display(obj):
        return str(obj)

    def validate(self, attrs):
        _validate_serializer_project_immutable(self.instance, attrs)
        project = attrs.get('project', getattr(self.instance, 'project', None))
        is_prep_discount = attrs.get('is_prep_discount', getattr(self.instance, 'is_prep_discount', False))
        prep_discount_ratio = attrs.get('prep_discount_ratio', getattr(self.instance, 'prep_discount_ratio', None))
        is_late_penalty = attrs.get('is_late_penalty', getattr(self.instance, 'is_late_penalty', False))
        late_penalty_ratio = attrs.get('late_penalty_ratio', getattr(self.instance, 'late_penalty_ratio', None))

        for field_name, label in (
            ('pay_ratio', '회당 납부비율'),
            ('prep_discount_ratio', '선납할인율'),
            ('late_penalty_ratio', '연체가산율'),
        ):
            val = attrs.get(field_name, getattr(self.instance, field_name, None))
            if val is not None and (val < Decimal('0') or val > Decimal('100')):
                raise serializers.ValidationError({field_name: f'{label}은(는) 0 이상 100 이하이어야 합니다.'})

        if is_prep_discount and prep_discount_ratio is None:
            raise serializers.ValidationError({'prep_discount_ratio': '선납할인율을 입력해야 합니다.'})
        if is_late_penalty and late_penalty_ratio is None:
            raise serializers.ValidationError({'late_penalty_ratio': '연체가산율을 입력해야 합니다.'})

        excluded_ogs = attrs.get('excluded_order_groups')
        if excluded_ogs is None and self.instance is not None and 'project' in attrs:
            excluded_ogs = list(self.instance.excluded_order_groups.all())
        if project and excluded_ogs:
            for og in excluded_ogs:
                if og.project_id != project.id:
                    raise serializers.ValidationError({
                        'excluded_order_groups': '제외 차수의 프로젝트와 납입회차의 프로젝트가 일치해야 합니다.'
                    })
        return attrs


class SalesPriceSerializer(serializers.ModelSerializer):
    price_setting = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = SalesPriceByGT
        fields = ('pk', 'project', 'order_group', 'unit_type', 'price_setting',
                  'unit_floor_type', 'price_build', 'price_land', 'price_tax', 'price')

    @staticmethod
    def get_price_setting(obj):
        return obj.unit_type.price_setting if obj.unit_type else None

    def validate(self, attrs):
        _validate_serializer_project_immutable(self.instance, attrs)
        project = attrs.get('project', getattr(self.instance, 'project', None))
        order_group = attrs.get('order_group', getattr(self.instance, 'order_group', None))
        unit_type = attrs.get('unit_type', getattr(self.instance, 'unit_type', None))
        unit_floor_type = attrs.get('unit_floor_type', getattr(self.instance, 'unit_floor_type', None))
        if project:
            if order_group and order_group.project_id != project.id:
                raise serializers.ValidationError({'order_group': '차수의 프로젝트와 기준 공급가격의 프로젝트가 일치해야 합니다.'})
            if unit_type and unit_type.project_id != project.id:
                raise serializers.ValidationError({'unit_type': '타입의 프로젝트와 기준 공급가격의 프로젝트가 일치해야 합니다.'})
            if unit_floor_type and unit_floor_type.project_id != project.id:
                raise serializers.ValidationError({'unit_floor_type': '층별타입의 프로젝트와 기준 공급가격의 프로젝트가 일치해야 합니다.'})
        return attrs


class PaymentPerInstallmentSerializer(serializers.ModelSerializer):
    sales_price_info = serializers.SerializerMethodField(read_only=True)
    pay_order_info = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = PaymentPerInstallment
        fields = ('pk', 'sales_price', 'sales_price_info', 'pay_order', 'pay_order_info', 'amount')

    @staticmethod
    def get_sales_price_info(obj):
        if obj.sales_price:
            return {
                'project': obj.sales_price.project.name if obj.sales_price.project else None,
                'order_group': obj.sales_price.order_group.name if obj.sales_price.order_group else None,
                'unit_type': obj.sales_price.unit_type.name if obj.sales_price.unit_type else None,
                'unit_floor_type': obj.sales_price.unit_floor_type.alias_name if obj.sales_price.unit_floor_type else None,
                'price': obj.sales_price.price
            }
        return None

    @staticmethod
    def get_pay_order_info(obj):
        if obj.pay_order:
            return {
                'pay_sort': obj.pay_order.get_pay_sort_display(),
                'pay_name': obj.pay_order.pay_name,
                'pay_code': obj.pay_order.pay_code,
                'pay_time': obj.pay_order.pay_time
            }
        return None

    def validate(self, attrs):
        sales_price = attrs.get('sales_price', getattr(self.instance, 'sales_price', None))
        pay_order = attrs.get('pay_order', getattr(self.instance, 'pay_order', None))
        if self.instance is not None and 'sales_price' in attrs:
            orig_sp = self.instance.sales_price
            if orig_sp and sales_price and orig_sp.project_id != sales_price.project_id:
                raise serializers.ValidationError({'sales_price': '기존 특별 약정금액의 프로젝트는 변경할 수 없습니다.'})
        if sales_price and pay_order:
            if sales_price.project_id != pay_order.project_id:
                raise serializers.ValidationError({'pay_order': '기준 공급가격과 납부 회차의 프로젝트가 일치해야 합니다.'})
        return attrs


class DownPaymentSerializer(serializers.ModelSerializer):
    class Meta:
        model = DownPayment
        fields = ('pk', 'project', 'order_group', 'unit_type', 'payment_amount')

    def validate(self, attrs):
        _validate_serializer_project_immutable(self.instance, attrs)
        project = attrs.get('project', getattr(self.instance, 'project', None))
        order_group = attrs.get('order_group', getattr(self.instance, 'order_group', None))
        unit_type = attrs.get('unit_type', getattr(self.instance, 'unit_type', None))
        if project:
            if order_group and order_group.project_id != project.id:
                raise serializers.ValidationError({'order_group': '차수의 프로젝트와 일괄 계약금의 프로젝트가 일치해야 합니다.'})
            if unit_type and unit_type.project_id != project.id:
                raise serializers.ValidationError({'unit_type': '타입의 프로젝트와 일괄 계약금의 프로젝트가 일치해야 합니다.'})
        return attrs


class OverDueRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = OverDueRule
        fields = ('pk', 'project', 'term_start', 'term_end', 'rate_year')

    def validate(self, attrs):
        _validate_serializer_project_immutable(self.instance, attrs)
        rate_year = attrs.get('rate_year', getattr(self.instance, 'rate_year', None))
        if rate_year is not None and (rate_year < Decimal('0') or rate_year > Decimal('99.99')):
            raise serializers.ValidationError({'rate_year': '연체(할인)이율은 0 이상 99.99 이하이어야 합니다.'})
        term_start = attrs.get('term_start', getattr(self.instance, 'term_start', None))
        term_end = attrs.get('term_end', getattr(self.instance, 'term_end', None))
        if term_start is not None and term_end is not None and term_start >= term_end:
            raise serializers.ValidationError('최소연체(선납)일은 최대연체(선납)일보다 작아야 합니다.')
        return attrs


class SimpleOrderGroupSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderGroup
        fields = ('pk', 'sort', 'name')


class SimpleHouseUnitSerializer(serializers.ModelSerializer):
    building_unit = serializers.CharField(source='building_unit.name', read_only=True)

    class Meta:
        model = HouseUnit
        fields = ('pk', '__str__', 'building_unit', 'name')


class SimpleKeyUnitSerializer(serializers.ModelSerializer):
    houseunit = SimpleHouseUnitSerializer(read_only=True)

    class Meta:
        model = KeyUnit
        fields = ('pk', 'unit_code', 'houseunit')


class SimpleContractSerializer(serializers.ModelSerializer):
    order_group = SimpleOrderGroupSerializer(read_only=True)
    unit_type = SimpleUnitTypeSerializer(read_only=True)
    contractor = serializers.SlugRelatedField(read_only=True, slug_field='name')
    key_unit = SimpleKeyUnitSerializer(read_only=True)

    class Meta:
        model = Contract
        fields = ('pk', 'order_group', 'unit_type', 'serial_number', 'contractor', 'key_unit')


class SimpleInstallmentOrderSerializer(serializers.ModelSerializer):
    str_display = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = InstallmentPaymentOrder
        fields = ('pk', 'pay_sort', 'pay_code', 'pay_time', 'pay_name', 'str_display')

    @staticmethod
    def get_str_display(obj):
        return str(obj)


class PayOrderCollectionSerializer(serializers.Serializer):
    collected_amount = serializers.IntegerField()
    discount_amount = serializers.IntegerField()
    overdue_fee = serializers.IntegerField()
    actual_collected = serializers.IntegerField()
    collection_rate = serializers.DecimalField(max_digits=5, decimal_places=2)


class PayOrderDuePeriodSerializer(serializers.Serializer):
    contract_amount = serializers.IntegerField()
    unpaid_amount = serializers.IntegerField()
    unpaid_rate = serializers.DecimalField(max_digits=5, decimal_places=2)
    overdue_fee = serializers.IntegerField()
    subtotal = serializers.IntegerField()


class OverallSummaryPayOrderSerializer(serializers.Serializer):
    pk = serializers.IntegerField(read_only=True)
    type_sort = serializers.CharField(read_only=True, required=False)
    pay_name = serializers.CharField(read_only=True)
    pay_due_date = serializers.DateField(read_only=True)
    pay_sort = serializers.CharField(read_only=True)
    pay_code = serializers.IntegerField(read_only=True)
    pay_time = serializers.IntegerField(read_only=True)
    contract_amount = serializers.IntegerField(read_only=True)
    non_contract_amount = serializers.IntegerField(read_only=True)
    contract_rate = serializers.DecimalField(max_digits=5, decimal_places=2, read_only=True)
    collection = PayOrderCollectionSerializer(read_only=True)
    due_period = PayOrderDuePeriodSerializer(read_only=True)
    not_due_unpaid = serializers.IntegerField(read_only=True)
    total_unpaid = serializers.IntegerField(read_only=True)
    total_unpaid_rate = serializers.DecimalField(max_digits=5, decimal_places=2, read_only=True)
    total_overall_unpaid = serializers.IntegerField(read_only=True, required=False)
    total_overall_unpaid_rate = serializers.DecimalField(max_digits=5, decimal_places=2, read_only=True, required=False)


class OverallSummaryAggregateSerializer(serializers.Serializer):
    conts_num = serializers.IntegerField()
    non_conts_num = serializers.IntegerField()
    total_units = serializers.IntegerField()
    contract_rate = serializers.DecimalField(max_digits=5, decimal_places=2)


class OverallSummarySerializer(serializers.Serializer):
    pay_orders = OverallSummaryPayOrderSerializer(many=True)
    aggregate = OverallSummaryAggregateSerializer()


class PaymentStatusByUnitTypeSerializer(serializers.Serializer):
    order_group_id = serializers.IntegerField()
    order_group_name = serializers.CharField()
    unit_type_id = serializers.IntegerField()
    unit_type_name = serializers.CharField()
    unit_type_color = serializers.CharField()
    total_sales_amount = serializers.IntegerField()
    planned_units = serializers.IntegerField()
    contract_units = serializers.IntegerField()
    non_contract_units = serializers.IntegerField()
    contract_amount = serializers.IntegerField()
    paid_amount = serializers.IntegerField()
    unpaid_amount = serializers.IntegerField()
    non_contract_amount = serializers.IntegerField()
    total_budget = serializers.IntegerField()


# --------------------------------------------------------------------
# ledger based new api
# --------------------------------------------------------------------

class SimpleLedgerBankTransactionSerializer(serializers.ModelSerializer):
    """ProjectBankTransaction 간단 직렬화"""

    class Meta:
        model = ProjectBankTransaction
        fields = ('pk', 'deal_date', 'amount', 'content', 'note')


class SimpleLedgerAccountingEntrySerializer(serializers.ModelSerializer):
    """ProjectAccountingEntry 간단 직렬화"""
    related_transaction = SimpleLedgerBankTransactionSerializer(read_only=True)

    class Meta:
        model = ProjectAccountingEntry
        fields = ('pk', 'transaction_id', 'amount', 'account', 'related_transaction')


class ContractPaymentSerializer(serializers.ModelSerializer):
    """
    ContractPayment 통합 직렬화 (기본 + 목록)

    기존 PaymentSerializer와 호환되는 응답 구조 제공
    retrieve, list, create, update, delete 모든 액션에서 사용
    """
    # 관계 필드
    contract = SimpleContractSerializer(read_only=True)
    installment_order = SimpleInstallmentOrderSerializer(read_only=True)
    accounting_entry = SimpleLedgerAccountingEntrySerializer(read_only=True)

    # 모델 프로퍼티 — @property이므로 명시적 선언 필요
    amount = serializers.IntegerField(read_only=True)

    # 거래처 — accounting_entry.trader 직접 매핑
    trader = serializers.CharField(source='accounting_entry.trader', read_only=True, allow_null=True)

    # 추가 필드 (목록용 - accounting_entry를 통해 조회)
    bank_account = serializers.SerializerMethodField(read_only=True)
    note = serializers.SerializerMethodField(read_only=True)
    bank_transaction_id = serializers.SerializerMethodField(read_only=True)

    # 폼 수정용 추가 필드
    bank_transaction_amount = serializers.SerializerMethodField(read_only=True)
    sibling_entries = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = ContractPayment
        fields = (
            # 기본 필드
            'pk', 'project', 'contract', 'installment_order',
            'accounting_entry', 'deal_date', 'amount', 'is_payment_mismatch',
            'created_at', 'updated_at', 'creator',
            # 목록용 추가 필드
            'bank_account', 'trader', 'note', 'bank_transaction_id',
            # 폼 수정용 추가 필드
            'bank_transaction_amount', 'sibling_entries'
        )
        read_only_fields = (
            'project', 'accounting_entry', 'deal_date',
            'is_payment_mismatch', 'created_at', 'updated_at', 'creator',
        )

    def validate(self, attrs):
        request = self.context.get('request')
        raw_data = getattr(request, 'data', None) if request else None
        if raw_data is not None and not isinstance(raw_data, dict):
            raise serializers.ValidationError('올바른 JSON 객체 형식이 아닙니다.')

        if isinstance(raw_data, dict) and self.instance:
            # 1. 회계 정산 마감일 검증 (슈퍼유저, work_manager, ledger.manage / payment.manage 권한자는 허용)
            effective_deal_date = self.instance.deal_date or getattr(
                self._get_related_transaction(self.instance), 'deal_date', None
            )
            if self.instance.project_id and effective_deal_date:
                calc = ProjectLedgerCalculation.objects.filter(project_id=self.instance.project_id).first()
                if calc and calc.calculated and effective_deal_date <= calc.calculated:
                    user = getattr(request, 'user', None)
                    has_manage_perm = bool(
                        user and user.is_authenticated and (
                            user.is_superuser or getattr(user, 'work_manager', False)
                        )
                    )
                    if not has_manage_perm and user and user.is_authenticated:
                        try:
                            from project.models import Project
                            prj = Project.objects.select_related('issue_project').get(pk=self.instance.project_id)
                            if getattr(prj, 'issue_project', None):
                                user_perms = set(prj.issue_project.get_user_permissions(user))
                                if 'ledger.manage' in user_perms or 'payment.manage' in user_perms:
                                    has_manage_perm = True
                        except Exception:
                            pass
                    if not has_manage_perm:
                        raise serializers.ValidationError(
                            f'해당 기간({calc.calculated} 이전)은 회계 정산이 완료되어 수납 정보를 수정할 수 없습니다.'
                        )

            # 2. 계약(contract) 유효성 및 프로젝트/비활성/초과납부 검증
            if 'contract' in raw_data:
                contract_pk = _parse_optional_fk_id(raw_data.get('contract'), 'contract', '계약')
                attrs['_parsed_contract_id'] = contract_pk
                if contract_pk is not None:
                    try:
                        contract_obj = Contract.objects.get(pk=contract_pk)
                    except (Contract.DoesNotExist, ValueError, TypeError, DataError, OverflowError):
                        raise serializers.ValidationError({'contract': '유효하지 않은 계약입니다.'})

                    if contract_obj.project_id != self.instance.project_id:
                        raise serializers.ValidationError({'contract': '계약의 프로젝트와 일치하지 않습니다.'})
                    if not contract_obj.is_active:
                        raise serializers.ValidationError({'contract': '해지 또는 비활성 상태의 계약에는 수납을 연결할 수 없습니다.'})

                    if contract_obj.pk != self.instance.contract_id and self.instance.accounting_entry:
                        entry_amount = self.instance.accounting_entry.amount or 0
                        if entry_amount > 0:
                            total_price = get_contract_price(contract_obj)[0]
                            if total_price and total_price > 0:
                                paid_qs = ContractPayment.objects.using('default').valid_payments().filter(
                                    contract=contract_obj
                                )
                                if self.instance.pk:
                                    paid_qs = paid_qs.exclude(pk=self.instance.pk)
                                already_paid = paid_qs.aggregate(total=Sum('accounting_entry__amount'))['total'] or 0
                                remaining = total_price - already_paid
                                if entry_amount > remaining:
                                    raise serializers.ValidationError({
                                        'contract': f'수납 금액({entry_amount:,}원)이 계약 잔여 분양대금({max(0, remaining):,}원)을 초과합니다.'
                                    })

            # 3. 납부회차(installment_order) 유효성 및 프로젝트 검증
            if 'installment_order' in raw_data:
                order_pk = _parse_optional_fk_id(raw_data.get('installment_order'), 'installment_order', '납부회차')
                attrs['_parsed_installment_order_id'] = order_pk
                if order_pk is not None:
                    try:
                        order_obj = InstallmentPaymentOrder.objects.get(pk=order_pk)
                    except (InstallmentPaymentOrder.DoesNotExist, ValueError, TypeError, DataError, OverflowError):
                        raise serializers.ValidationError({'installment_order': '유효하지 않은 납부회차입니다.'})

                    if order_obj.project_id != self.instance.project_id:
                        raise serializers.ValidationError({'installment_order': '납부회차의 프로젝트와 일치하지 않습니다.'})
        return attrs

    def update(self, instance, validated_data):
        has_contract_arg = '_parsed_contract_id' in validated_data
        has_order_arg = '_parsed_installment_order_id' in validated_data
        contract_val = validated_data.pop('_parsed_contract_id', None)
        order_val = validated_data.pop('_parsed_installment_order_id', None)

        try:
            with transaction.atomic(using='default'):
                instance = (
                    ContractPayment.objects.using('default')
                    .select_for_update(of=('self',))
                    .select_related('accounting_entry__contractor')
                    .get(pk=instance.pk)
                )
                update_fields = []

                if has_contract_arg and contract_val is not None and contract_val != instance.contract_id:
                    contract_obj = Contract.objects.using('default').select_for_update().get(pk=contract_val)
                    if not contract_obj.is_active:
                        raise serializers.ValidationError({'contract': '해지 또는 비활성 상태의 계약에는 수납을 연결할 수 없습니다.'})
                    if instance.accounting_entry:
                        entry_amount = instance.accounting_entry.amount or 0
                        if entry_amount > 0:
                            total_price = get_contract_price(contract_obj)[0]
                            if total_price and total_price > 0:
                                already_paid = (
                                    ContractPayment.objects.using('default')
                                    .valid_payments()
                                    .filter(contract=contract_obj)
                                    .exclude(pk=instance.pk)
                                    .aggregate(total=Sum('accounting_entry__amount'))['total']
                                    or 0
                                )
                                remaining = total_price - already_paid
                                if entry_amount > remaining:
                                    raise serializers.ValidationError({
                                        'contract': f'수납 금액({entry_amount:,}원)이 계약 잔여 분양대금({max(0, remaining):,}원)을 초과합니다.'
                                    })

                if has_contract_arg:
                    if instance.accounting_entry and instance.accounting_entry.contract_id != contract_val:
                        ae = instance.accounting_entry
                        ae.contract_id = contract_val
                        ae_fields = ['contract', 'updated_at']
                        if ae.contractor_id and ae.contractor:
                            ae_c_id = getattr(ae.contractor, 'contract_id', None)
                            if contract_val is None or ae_c_id != contract_val:
                                ae.contractor = None
                                ae_fields.append('contractor')
                        ae.save(update_fields=ae_fields)
                        instance.refresh_from_db(using='default')
                    elif instance.contract_id != contract_val:
                        instance.contract_id = contract_val
                        update_fields.append('contract')

                if has_order_arg:
                    instance.installment_order_id = order_val
                    update_fields.append('installment_order')

                for attr, value in validated_data.items():
                    setattr(instance, attr, value)
                    if attr not in update_fields:
                        update_fields.append(attr)

                if update_fields:
                    if 'updated_at' not in update_fields:
                        update_fields.append('updated_at')
                    instance.save(update_fields=update_fields)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(as_serializer_error(exc))
        except IntegrityError:
            raise serializers.ValidationError({'detail': '수납 정보 저장 중 데이터 무결성 오류가 발생했습니다.'})

        return instance

    def _get_related_transaction(self, obj):
        """related_transaction 캐시 조회 (동일 요청 내 중복 쿼리 방지)"""
        if not hasattr(obj, '_cached_related_transaction'):
            try:
                obj._cached_related_transaction = obj.accounting_entry.related_transaction
            except AttributeError:
                obj._cached_related_transaction = None
        return obj._cached_related_transaction

    def get_note(self, obj):
        """비고 조회"""
        transaction = self._get_related_transaction(obj)
        return transaction.note if transaction else None

    def get_bank_account(self, obj):
        """
        은행계좌 정보 조회

        ProjectBankTransaction에서 bank_account 정보 추출
        """
        transaction = self._get_related_transaction(obj)
        if transaction and hasattr(transaction, 'bank_account') and transaction.bank_account:
            return {
                'pk': transaction.bank_account.pk,
                'alias_name': transaction.bank_account.alias_name
            }
        return None

    def get_bank_transaction_id(self, obj):
        """
        은행 거래 ID 조회
        """
        transaction = self._get_related_transaction(obj)
        return transaction.pk if transaction else None

    def get_bank_transaction_amount(self, obj):
        """
        실제 은행 거래 금액 조회
        """
        transaction = self._get_related_transaction(obj)
        return transaction.amount if transaction else None

    def get_sibling_entries(self, obj):
        """
        같은 은행 거래에 속한 모든 형제 분개 조회

        account.is_payment 기준으로 편집 가능/읽기 전용 구분:
        - account.is_payment = True: 편집 가능 (ContractPayment)
        - account.is_payment = False: 읽기 전용 (기타 분개)
        """
        if hasattr(obj, '_cached_sibling_entries'):
            return obj._cached_sibling_entries

        try:
            transaction_id = obj.accounting_entry.transaction_id
            if not transaction_id:
                return []
        except AttributeError:
            return []

        sibling_entries = ProjectAccountingEntry.objects.filter(
            transaction_id=transaction_id
        ).select_related(
            'account',
            'contract',
            'contract__order_group',
            'contract__unit_type'
        ).order_by('pk')

        # N+1 쿼리 최적화: 한 번에 모든 ContractPayment 정보 조회
        cps = ContractPayment.objects.select_related('installment_order').filter(
            accounting_entry__in=sibling_entries
        )
        cp_map = {cp.accounting_entry_id: cp for cp in cps}

        result = []
        for entry in sibling_entries:
            is_payment_account = getattr(entry.account, 'is_payment', False) if entry.account else False
            contract_payment = cp_map.get(entry.pk) if is_payment_account else None

            entry_data = {
                'pk': entry.pk,
                'amount': entry.amount,
                'trader': entry.trader,
                'contract': entry.contract.pk if entry.contract else None,
                'account': {
                    'pk': entry.account.pk if entry.account else None,
                    'name': entry.account.name if entry.account else None,
                    'is_payment': is_payment_account
                },
                'is_contract_payment': is_payment_account
            }

            if is_payment_account:
                if contract_payment:
                    entry_data.update({
                        'contract_payment_pk': contract_payment.pk,
                        'installment_order': contract_payment.installment_order.pk if contract_payment.installment_order else None,
                        'installment_order_display': str(contract_payment.installment_order) if contract_payment.installment_order else None,
                    })
                else:
                    entry_data.update({
                        'contract_payment_pk': None,
                        'installment_order': None,
                        'installment_order_display': None,
                    })
            else:
                entry_data.update({
                    'contract_payment_pk': None,
                    'installment_order': None,
                    'installment_order_display': None,
                })

            result.append(entry_data)

        return result


class ContractPaymentListSerializer(ContractPaymentSerializer):
    """
    ContractPayment 목록 전용 경량 직렬화기

    목록 조회 시 불필요한 폼 수정용 sibling_entries, bank_transaction_amount를 제외하여
    대량 목록 조회 시 발생하는 N+1 쿼리를 원천 차단합니다.
    """
    class Meta(ContractPaymentSerializer.Meta):
        fields = (
            # 기본 필드
            'pk', 'project', 'contract', 'installment_order',
            'accounting_entry', 'deal_date', 'amount', 'is_payment_mismatch',
            'created_at', 'updated_at', 'creator',
            # 목록용 추가 필드
            'bank_account', 'trader', 'note', 'bank_transaction_id',
        )

