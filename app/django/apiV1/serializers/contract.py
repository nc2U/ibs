import logging

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import Sum
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from _utils.contract_price import get_contract_payment_plan
from _utils.rrn_crypto import get_client_ip
from apiV1.permissions._utils import get_project_ids_with_permission, is_project_closed, is_project_locked
from contract.models import (OrderGroup, DocumentType, RequiredDocument, Contract, ContractPrice,
                             Contractor, ContractFile, ContractDocument, ContractDocumentFile,
                             ContractorAddress, ContractorContact, ContractorConsultationLogs,
                             Succession, ContractorRelease,
                             ContractorSensitiveInfo, ContractorSensitiveAccessLog)
from contract.services import (ContractPriceUpdateService, ContractCreationService,
                               ContractUpdateService, ContractorReleaseService,
                               ContractorSensitiveService, clean_date_value)
from items.models import HouseUnit, KeyUnit, UnitType
from payment.models import InstallmentPaymentOrder
from .accounts import SimpleUserSerializer
from .items import SimpleUnitTypeSerializer
from .payment import SimpleInstallmentOrderSerializer, SimpleOrderGroupSerializer


def _ensure_contract_project_write_permission(request, project, perm_code: str):
    """요청 사용자가 대상 프로젝트에 쓰기 권한이 있고 잠금/닫힘 상태가 아닌지 검증합니다."""
    if not project:
        return
    issue_project = getattr(project, 'issue_project', None)
    if is_project_locked(issue_project):
        raise PermissionDenied('잠금보관 상태의 프로젝트 데이터는 변경할 수 없습니다.')
    if is_project_closed(issue_project):
        raise PermissionDenied('닫힘 상태의 프로젝트 데이터는 변경할 수 없습니다.')
    user = getattr(request, 'user', None) if request else None
    if user and user.is_authenticated and not (user.is_superuser or getattr(user, 'work_manager', False)):
        if project.pk not in get_project_ids_with_permission(user, perm_code):
            raise PermissionDenied('해당 프로젝트의 계약 데이터를 변경할 권한이 없습니다.')


# Payment Summary Serializers -------------------------------------------------------
class PaymentSummaryInstallmentSerializer(serializers.Serializer):
    installment_order = SimpleInstallmentOrderSerializer(read_only=True)
    total_amount = serializers.IntegerField(read_only=True)
    contract_count = serializers.IntegerField(read_only=True)
    average_amount = serializers.IntegerField(read_only=True)
    source_breakdown = serializers.DictField(read_only=True)


class PaymentSummarySerializer(serializers.Serializer):
    installment_summaries = PaymentSummaryInstallmentSerializer(many=True, read_only=True)
    grand_total = serializers.IntegerField(read_only=True)
    total_contracts = serializers.IntegerField(read_only=True)
    project = serializers.PrimaryKeyRelatedField(read_only=True, allow_null=True)
    order_group = serializers.PrimaryKeyRelatedField(read_only=True, allow_null=True)
    unit_type = serializers.PrimaryKeyRelatedField(read_only=True, allow_null=True)


class MultiProjectPaymentSummarySerializer(serializers.Serializer):
    installment_summaries = PaymentSummaryInstallmentSerializer(many=True, read_only=True)
    grand_total = serializers.IntegerField(read_only=True)
    total_contracts = serializers.IntegerField(read_only=True)
    projects = serializers.ListField(child=serializers.IntegerField(), read_only=True)
    order_group = serializers.PrimaryKeyRelatedField(read_only=True, allow_null=True)
    unit_type = serializers.PrimaryKeyRelatedField(read_only=True, allow_null=True)


# Contract --------------------------------------------------------------------------
class OrderGroupSerializer(serializers.ModelSerializer):
    sort_desc = serializers.CharField(source='get_sort_display', read_only=True)

    class Meta:
        model = OrderGroup
        fields = ('pk', 'project', 'order_number', 'sort', 'sort_desc',
                  'name', 'is_default_for_uncontracted')

    def validate(self, attrs):
        project = attrs.get('project', self.instance.project if self.instance else None)
        if self.instance and 'project' in attrs and attrs['project'].pk != self.instance.project_id:
            if (
                Contract.objects.filter(order_group=self.instance).exists()
                or ContractPrice.objects.filter(order_group=self.instance).exists()
            ):
                raise serializers.ValidationError({'project': '계약 또는 가격 정보가 연결된 차수의 프로젝트는 변경할 수 없습니다.'})

        is_default = attrs.get(
            'is_default_for_uncontracted',
            self.instance.is_default_for_uncontracted if self.instance else False,
        )
        if is_default and project:
            qs = OrderGroup.objects.filter(project=project, is_default_for_uncontracted=True)
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError({
                    'is_default_for_uncontracted': '해당 프로젝트에는 이미 미계약세대 기본설정 차수가 존재합니다.'
                })
        return attrs


class DocumentTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = DocumentType
        fields = ('pk', 'name')


class RequiredDocumentSerializer(serializers.ModelSerializer):
    document_name = serializers.CharField(source='document_type.name', read_only=True)
    required = serializers.CharField(source='get_require_type_display', read_only=True)

    class Meta:
        model = RequiredDocument
        fields = ('pk', 'project', 'sort', 'document_type', 'document_name', 'quantity',
                  'require_type', 'required', 'description', 'display_order')

    def validate(self, attrs):
        if self.instance and 'project' in attrs and attrs['project'].pk != self.instance.project_id:
            if self.instance.contractor_submissions.exists():
                raise serializers.ValidationError({'project': '이미 제출 내역이 연결된 구비 서류의 프로젝트는 변경할 수 없습니다.'})
        return attrs


class HouseUnitInKeyUnitSerializer(serializers.ModelSerializer):
    class Meta:
        model = HouseUnit
        fields = ('pk', '__str__', 'floor_type')


class KeyUnitInContractSerializer(serializers.ModelSerializer):
    houseunit = HouseUnitInKeyUnitSerializer()

    class Meta:
        model = KeyUnit
        fields = ('pk', 'unit_code', 'houseunit')


class AddressInContractorSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContractorAddress
        fields = ('pk', 'id_zipcode', 'id_address1', 'id_address2', 'id_address3',
                  'dm_zipcode', 'dm_address1', 'dm_address2', 'dm_address3')


class ContactInContractorSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContractorContact
        fields = ('pk', 'cell_phone', 'home_phone', 'other_phone', 'email')


class ContPriceInContractSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContractPrice
        fields = ('pk', 'price', 'price_build', 'price_land', 'price_tax')


class ContractPriceWithPaymentPlanSerializer(serializers.ModelSerializer):
    payment_plan = serializers.SerializerMethodField()

    class Meta:
        model = ContractPrice
        fields = ('pk', 'price', 'price_build', 'price_land', 'price_tax',
                  'payment_amounts', 'is_cache_valid', 'calculated', 'payment_plan')

    @staticmethod
    def get_payment_plan(obj):
        """get_contract_payment_plan 유틸리티를 사용하여 조정된 납부 계획 반환"""
        if not obj.contract:
            return []

        from _utils.contract_price import get_contract_payment_plan
        plan = get_contract_payment_plan(obj.contract)

        result = []
        for item in plan:
            installment = item['installment_order']
            result.append({
                'installment_order': {
                    'pk': installment.pk,
                    'pay_sort': installment.pay_sort,
                    'pay_code': installment.pay_code,
                    'pay_time': installment.pay_time,
                    'pay_name': installment.pay_name,
                    'alias_name': installment.alias_name,
                    'pay_due_date': installment.pay_due_date,
                    'extra_due_date': installment.extra_due_date,
                    'days_since_prev': installment.days_since_prev,
                },
                'amount': item['amount'],
                'due_date': item['due_date'],  # 비즈니스 로직에 의해 조정된 날짜
                'source': item['source']
            })

        return result


class ContractorSensitiveReadMixin(serializers.Serializer):
    """계약자 민감식별정보 존재 여부·마스킹 필드 공통 믹스인 (평문은 절대 직렬화하지 않음)"""
    has_rrn = serializers.SerializerMethodField(read_only=True)
    rrn_masked = serializers.SerializerMethodField(read_only=True)
    rrn_legal_basis = serializers.SerializerMethodField(read_only=True)

    @staticmethod
    def _get_sensitive_info(obj):
        try:
            return obj.sensitive_info
        except ObjectDoesNotExist:
            return None

    def get_has_rrn(self, obj) -> bool:
        return self._get_sensitive_info(obj) is not None

    def get_rrn_masked(self, obj) -> str:
        info = self._get_sensitive_info(obj)
        return info.rrn_masked if info else ''

    def get_rrn_legal_basis(self, obj) -> str:
        info = self._get_sensitive_info(obj)
        return info.legal_basis if info else ''


class ContractorInContractSerializer(ContractorSensitiveReadMixin, serializers.ModelSerializer):
    qualifi_display = serializers.CharField(source='get_qualification_display', read_only=True)
    contractoraddress = AddressInContractorSerializer(read_only=True)
    contractorcontact = ContactInContractorSerializer()

    class Meta:
        model = Contractor
        fields = ('pk', 'name', 'birth_date', 'gender', 'qualification', 'qualifi_display',
                  'contractoraddress', 'contractorcontact', 'status', 'change_type',
                  'reservation_date', 'contract_date', 'is_active', 'note',
                  'has_rrn', 'rrn_masked', 'rrn_legal_basis')


def get_installments(project):
    return InstallmentPaymentOrder.objects.filter(project=project)


class ContractSerializer(serializers.ModelSerializer):
    class Meta:
        model = Contract
        fields = ('pk', 'project', 'order_group', 'unit_type', 'serial_number', 'is_active', 'is_completed')
        read_only_fields = ('is_active',)

    def validate(self, attrs):
        project = attrs.get('project', self.instance.project if self.instance else None)
        order_group = attrs.get('order_group', self.instance.order_group if self.instance else None)
        unit_type = attrs.get('unit_type', self.instance.unit_type if self.instance else None)
        if project:
            if order_group and order_group.project_id != project.pk:
                raise serializers.ValidationError({'order_group': '차수의 프로젝트가 계약의 프로젝트와 일치하지 않습니다.'})
            if unit_type and unit_type.project_id != project.pk:
                raise serializers.ValidationError({'unit_type': '유닛 타입의 프로젝트가 계약의 프로젝트와 일치하지 않습니다.'})
        if self.instance and self.instance.key_unit_id and unit_type and self.instance.key_unit.unit_type_id != unit_type.pk:
            raise serializers.ValidationError({'unit_type': '계약의 타입과 배정된 유닛의 타입이 일치하지 않습니다.'})
        return attrs

    @transaction.atomic
    def update(self, instance, validated_data):
        """
        개별 계약 정보 업데이트

        Note: 프로젝트 전체 계약 가격 일괄 업데이트는 ContractPriceBulkUpdateService 사용
        """
        # 기본 계약 정보 업데이트
        instance = super().update(instance, validated_data)

        # 해당 계약의 가격 정보만 업데이트
        ContractPriceUpdateService.update_single_contract_price(instance)

        return instance


class ContractPaymentInContractSerializer(serializers.Serializer):
    """계약 납부 정보 Serializer (ContractPayment 기반)"""
    pk = serializers.IntegerField(read_only=True)
    installment_order = SimpleInstallmentOrderSerializer(read_only=True)
    amount = serializers.SerializerMethodField()
    deal_date = serializers.SerializerMethodField()
    bank_account = serializers.SerializerMethodField()
    trader = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField(read_only=True)

    @staticmethod
    def get_amount(obj):
        """금액 (accounting_entry.amount)"""
        return obj.accounting_entry.amount if obj.accounting_entry else None

    @staticmethod
    def get_deal_date(obj):
        """거래일자 (ContractPayment.deal_date 또는 related_transaction.deal_date)"""
        if obj.deal_date:
            return obj.deal_date
        if obj.accounting_entry:
            trans = obj.accounting_entry.related_transaction
            return trans.deal_date if trans else None
        return None

    @staticmethod
    def get_bank_account(obj):
        """은행 계좌 ID (related_transaction.bank_account_id)"""
        if obj.accounting_entry:
            trans = obj.accounting_entry.related_transaction
            return trans.bank_account_id if trans else None
        return None

    @staticmethod
    def get_trader(obj):
        """거래처 (accounting_entry.trader)"""
        return obj.accounting_entry.trader if obj.accounting_entry else None


class ContractFileInContractSetSerializer(serializers.ModelSerializer):
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = ContractFile
        fields = ('pk', 'file', 'file_name', 'file_size', 'created', 'creator')


class ContractSetSerializer(serializers.ModelSerializer):
    order_group_sort = serializers.SerializerMethodField(read_only=True)
    unit_type_desc = SimpleUnitTypeSerializer(source='unit_type', read_only=True)
    serial_number = serializers.CharField(required=False, allow_blank=True)
    unit_type = serializers.PrimaryKeyRelatedField(
        queryset=UnitType.objects.all(), required=False, allow_null=True,
    )
    key_unit = KeyUnitInContractSerializer(read_only=True)
    contractprice = ContPriceInContractSerializer(read_only=True)
    contractor = ContractorInContractSerializer(read_only=True)
    payments = serializers.SerializerMethodField(read_only=True)
    last_paid_order = serializers.SerializerMethodField(read_only=True)
    total_paid = serializers.SerializerMethodField(read_only=True)
    order_group_desc = SimpleOrderGroupSerializer(source='order_group', read_only=True)
    contract_files = ContractFileInContractSetSerializer(many=True, read_only=True)

    class Meta:
        model = Contract
        fields = ('pk', 'project', 'order_group_sort', 'order_group', 'unit_type', 'unit_type_desc',
                  'serial_number', 'is_active', 'is_completed', 'is_sup_cont', 'sup_cont_date', 'key_unit',
                  'contractprice',
                  'contractor', 'payments', 'last_paid_order', 'total_paid', 'order_group_desc', 'contract_files',
                  'updator')
        read_only_fields = ('updator',)

    @staticmethod
    def get_order_group_sort(obj):  # '1': 조합모집 or '2': 일반분양
        return obj.order_group.sort

    def get_payments(self, instance):  # 납부 분담금/분양대금 리스트
        """납부 내역 조회 (거래일자 기준 정렬)

        Note: ViewSet의 Prefetch에서 이미 deal_date, created_at으로 정렬된
        accounting_entry/installment_order 관계가 로딩되므로 .all()을 호출하여 추가 SQL 쿼리를 방지합니다.
        """
        payments = list(instance.payments.all())
        # 단건 조회 등 list 배치 주입이 수행되지 않은 경우에 대한 안전한 폴백
        tx_ids = [
            p.accounting_entry.transaction_id
            for p in payments
            if getattr(p, 'accounting_entry', None) and not hasattr(p.accounting_entry, '_related_transaction') and p.accounting_entry.transaction_id
        ]
        if tx_ids:
            from ledger.models import ProjectBankTransaction
            tx_map = {
                tx.transaction_id: tx
                for tx in ProjectBankTransaction.objects.filter(transaction_id__in=tx_ids).select_related('bank_account')
            }
            for p in payments:
                if getattr(p, 'accounting_entry', None) and not hasattr(p.accounting_entry, '_related_transaction'):
                    p.accounting_entry._related_transaction = tx_map.get(p.accounting_entry.transaction_id)

        return ContractPaymentInContractSerializer(payments, many=True, read_only=True).data

    def _get_total_paid(self, instance):
        """총 납부액 — prefetch된 payments 및 accounting_entry를 파이썬 메모리에서 합산하여 DB aggregate 쿼리를 방지합니다."""
        cache_attr = '_cached_total_paid'
        if not hasattr(instance, cache_attr):
            total = sum(
                (p.accounting_entry.amount for p in instance.payments.all() if getattr(p, 'accounting_entry', None) and p.accounting_entry.amount),
                0
            )
            setattr(instance, cache_attr, total)
        return getattr(instance, cache_attr)

    def get_total_paid(self, instance):
        """총 납부액 계산 - 메모리 내 합산으로 N+1 쿼리 방지"""
        return self._get_total_paid(instance)

    def get_last_paid_order(self, instance):  # 완납 회차 구하기
        """
        해당 계약자가 납부 완료한 마지막 회차를 반환.
        총 납부액은 get_total_paid와 공유되는 내부 캐시(_cached_total_paid)를 사용하여
        동일 직렬화 사이클 내 중복 aggregate 쿼리를 방지합니다.

        Returns:
            Serialized InstallmentPaymentOrder data or None
        """
        # 1. 해당 계약의 정확한 납부 계획 조회
        payment_plan = get_contract_payment_plan(instance)
        if not payment_plan:
            return None

        # 2. 캐시된 총 납부액 재사용 (get_total_paid와 aggregate 쿼리 공유)
        total_paid = self._get_total_paid(instance)
        if total_paid <= 0:
            return None

        # 3. 순차적으로 누적 약정 금액 계산하여 완납 회차 찾기
        # (get_contract_payment_plan에서 이미 pay_code, pay_time 순으로 정렬됨)
        cumulative_amount = 0
        last_paid_installment = None

        for plan_item in payment_plan:
            installment_order = plan_item['installment_order']
            amount = plan_item['amount']
            cumulative_amount += amount

            # 총 납부액이 누적 약정 금액 이상이면 해당 회차까지 완납
            if total_paid >= cumulative_amount:
                last_paid_installment = installment_order
            else:
                # 납부액이 부족하면 중단
                break

        # 4. 결과를 JSON 직렬화 가능한 형태로 반환
        if last_paid_installment:
            return SimpleInstallmentOrderSerializer(last_paid_installment).data
        return None

    def validate(self, attrs):
        # 신규 계약 등록 시 serial_number 중복 검증 및 교차 프로젝트 FK 검증
        project = attrs.get('project', self.instance.project if self.instance else None)
        order_group = attrs.get('order_group', self.instance.order_group if self.instance else None)
        unit_type = attrs.get('unit_type', self.instance.unit_type if self.instance else None)
        if project:
            if order_group and order_group.project_id != project.pk:
                raise serializers.ValidationError({'order_group': '차수의 프로젝트가 계약의 프로젝트와 일치하지 않습니다.'})
            if unit_type and unit_type.project_id != project.pk:
                raise serializers.ValidationError({'unit_type': '유닛 타입의 프로젝트가 계약의 프로젝트와 일치하지 않습니다.'})

        serial_number = self.initial_data.get('serial_number')
        if not self.instance and serial_number and not str(serial_number).startswith('TEMP-'):
            if Contract.objects.filter(serial_number=serial_number).exists():
                raise serializers.ValidationError({
                    'serial_number': f'이미 등록된 계약 일련번호({serial_number})입니다. 유닛 또는 차수 정보를 확인해 주세요.'
                })
        return super().validate(attrs)

    def create(self, validated_data):
        """간소화된 계약 생성 - 서비스 레이어 위임

        Note: @transaction.atomic은 ContractCreationService.create_contract에 선언되어
        있으므로 여기서 중복 선언하지 않습니다.
        """
        request = self.context['request']
        service = ContractCreationService()
        return service.create_contract(
            self.initial_data,
            request.user,
            ip_address=get_client_ip(request),
            request=request,
        )

    def update(self, instance, validated_data):
        """간소화된 계약 수정 - 서비스 레이어 위임

        Note: @transaction.atomic은 ContractUpdateService.update_contract에 선언되어
        있으므로 여기서 중복 선언하지 않습니다.
        """
        request = self.context['request']
        service = ContractUpdateService()
        return service.update_contract(
            instance,
            request.data,
            request.user,
            ip_address=get_client_ip(request),
            request=request,
        )


class SimpleContractSerializer(serializers.ModelSerializer):
    value = serializers.SerializerMethodField()
    label = serializers.SerializerMethodField()

    class Meta:
        model = Contract
        fields = ('value', 'label')

    def get_value(self, obj):
        return obj.pk

    @staticmethod
    def get_label(obj):
        return str(obj.contractor)


class ContractPriceSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContractPrice
        fields = ('pk', 'contract', 'price', 'price_build', 'price_land', 'price_tax')

    def validate(self, attrs):
        contract = attrs.get('contract', self.instance.contract if self.instance else None)
        if self.instance and 'contract' in attrs:
            old_proj_id = self.instance.contract.project_id if self.instance.contract_id else (
                self.instance.house_unit.unit_type.project_id if self.instance.house_unit_id else None
            )
            new_proj_id = contract.project_id if contract else None
            if old_proj_id and new_proj_id and old_proj_id != new_proj_id:
                raise serializers.ValidationError({'contract': '계약 가격의 소속 프로젝트는 변경할 수 없습니다.'})
        target_project = None
        if contract:
            target_project = contract.project
        elif self.instance and self.instance.house_unit_id:
            target_project = self.instance.house_unit.unit_type.project
        if target_project:
            perm = 'contract.update' if self.instance else 'contract.create'
            _ensure_contract_project_write_permission(self.context.get('request'), target_project, perm)
        return attrs


class SubsSummarySerializer(serializers.ModelSerializer):
    unit_type = serializers.IntegerField(allow_null=True)
    num_cont = serializers.IntegerField()

    class Meta:
        model = Contract
        fields = ('unit_type', 'num_cont')


class ContSummarySerializer(serializers.ModelSerializer):
    order_group = serializers.IntegerField()
    unit_type = serializers.IntegerField()
    conts_num = serializers.IntegerField()
    price_sum = serializers.IntegerField()

    class Meta:
        model = Contract
        fields = ('order_group', 'unit_type', 'conts_num', 'price_sum')


class ContractAggregateSerializer(serializers.Serializer):
    total_units = serializers.IntegerField()
    subs_num = serializers.IntegerField()
    conts_num = serializers.IntegerField()
    non_conts_num = serializers.IntegerField(required=False, default=0)


class ContractInContractorSerializer(serializers.ModelSerializer):
    key_unit = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = Contract
        fields = ('pk', 'serial_number', 'key_unit')


class SuccessionInContractorSerializer(serializers.ModelSerializer):
    class Meta:
        model = Succession
        fields = ('pk', 'status')


class ContractorSerializer(ContractorSensitiveReadMixin, serializers.ModelSerializer):
    qualifi_display = serializers.CharField(source='get_qualification_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    change_type_display = serializers.CharField(source='get_change_type_display', read_only=True)
    succession = serializers.SerializerMethodField()
    contractorrelease = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = Contractor
        fields = ('pk', 'contract', 'name', '__str__', 'birth_date', 'gender', 'qualification',
                  'qualifi_display', 'status', 'status_display', 'change_type', 'change_type_display',
                  'reservation_date', 'contract_date', 'is_active', 'note', 'succession', 'contractorrelease',
                  'has_rrn', 'rrn_masked', 'rrn_legal_basis')

    @staticmethod
    def get_succession(obj):
        # 진행 중인 양도(prev_contractor) > 진행 중인 양수(curr_contractor) > 기존 승계 이력 순으로 반환
        prev_suc = getattr(obj, 'prev_contractor', None)
        curr_suc = getattr(obj, 'curr_contractor', None)
        if prev_suc and prev_suc.status in ('1', '2'):
            suc = prev_suc
        elif curr_suc and curr_suc.status in ('1', '2'):
            suc = curr_suc
        else:
            suc = curr_suc or prev_suc
        return SuccessionInContractorSerializer(suc).data if suc else None

    def validate(self, attrs):
        instance = self.instance
        contract = attrs.get('contract', instance.contract if instance else None)
        if instance and 'contract' in attrs:
            old_rel = instance.contract or instance.prev_contract
            old_proj_id = getattr(old_rel, 'project_id', None)
            new_proj_id = getattr(contract, 'project_id', None)
            if old_proj_id and new_proj_id != old_proj_id:
                raise serializers.ValidationError({'contract': '계약자의 소속 프로젝트는 변경할 수 없습니다.'})

        target_rel = contract or (instance.prev_contract if instance else None)
        target_project = getattr(target_rel, 'project', None)
        if target_project:
            perm = 'contract.update' if instance else 'contract.create'
            _ensure_contract_project_write_permission(self.context.get('request'), target_project, perm)

        status = attrs.get('status', instance.status if instance else '1')

        # 만약 'status'가 '1' 또는 '2'로 변경되는 상태라면 change_type을 null(None)로 명시하거나 비워두어야 함.
        change_type = attrs.get('change_type', instance.change_type if instance else None)

        if status in ['3', '4']:
            if not change_type:
                status_display = "변경처리중" if status == '3' else "계약종결"
                raise serializers.ValidationError({
                    'change_type': f"상태가 '{status_display}'인 경우 변경유형(change_type)을 필수로 입력해야 합니다."
                })
        else:
            if change_type is not None:
                raise serializers.ValidationError({
                    'change_type': f"상태가 '{'청약' if status == '1' else '계약'}'으로 복원될 때 변경유형(change_type)은 반드시 null(없음)이어야 합니다."
                })

        return attrs


class SimpleContractorSerializer(serializers.ModelSerializer):
    value = serializers.SerializerMethodField()
    label = serializers.SerializerMethodField()

    class Meta:
        model = Contractor
        fields = ('value', 'label', 'contract')

    def get_value(self, obj):
        return obj.pk

    @staticmethod
    def get_label(obj):
        try:
            return str(obj)
        except Exception:
            return f'{obj.name}(미계약)'


MAX_CONTRACT_FILE_SIZE = 50 * 1024 * 1024  # 50MB


class ContractFileSerializer(serializers.ModelSerializer):
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = ContractFile
        fields = ('pk', 'contractor', 'file', 'file_name', 'file_type', 'file_size', 'created', 'creator')
        read_only_fields = ('file_name', 'file_type', 'file_size', 'created', 'creator')
        extra_kwargs = {'contractor': {'required': False}}

    @staticmethod
    def validate_file(file):
        if file and getattr(file, 'size', 0) > MAX_CONTRACT_FILE_SIZE:
            raise serializers.ValidationError('첨부파일 크기는 최대 50MB를 초과할 수 없습니다.')
        return file


class ContractDocumentFileSerializer(serializers.ModelSerializer):
    """계약자 제출 서류 첨부 파일 Serializer"""
    uploader = SimpleUserSerializer(read_only=True)

    class Meta:
        model = ContractDocumentFile
        fields = ('pk', 'contract_document', 'file', 'file_name', 'file_type', 'file_size',
                  'uploaded_date', 'uploader')
        read_only_fields = ('file_name', 'file_type', 'file_size', 'uploaded_date', 'uploader')
        extra_kwargs = {'contract_document': {'required': False}}

    @staticmethod
    def validate_file(file):
        if file and getattr(file, 'size', 0) > MAX_CONTRACT_FILE_SIZE:
            raise serializers.ValidationError('첨부파일 크기는 최대 50MB를 초과할 수 없습니다.')
        return file


class ContractDocumentSerializer(serializers.ModelSerializer):
    """계약자 제출 서류 Serializer"""
    sort = serializers.CharField(source='required_document.sort', read_only=True)
    document_name = serializers.CharField(source='document_type.name', read_only=True)
    required_quantity = serializers.IntegerField(source='required_document.quantity', read_only=True)
    require_type = serializers.CharField(source='required_document.require_type', read_only=True)
    is_complete = serializers.BooleanField(read_only=True)
    files = ContractDocumentFileSerializer(many=True, read_only=True)

    class Meta:
        model = ContractDocument
        fields = ('pk', 'contractor', 'sort', 'required_document', 'submitted_quantity',
                  'document_name', 'required_quantity', 'require_type', 'is_complete', 'files')


class ContractorAddressSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContractorAddress
        fields = ('pk', 'contractor', 'id_zipcode', 'id_address1', 'id_address2', 'id_address3',
                  'dm_zipcode', 'dm_address1', 'dm_address2', 'dm_address3', 'is_current', 'created')

    @transaction.atomic
    def create(self, validated_data):
        contractor = validated_data.get('contractor')
        is_current = validated_data.get('is_current', True)

        # [M-1] 현주소(is_current=True) 등록 시에만 기존 현주소 강등
        if contractor and is_current:
            Contractor.objects.select_for_update().get(pk=contractor.pk)
            ContractorAddress.objects.filter(
                contractor=contractor,
                is_current=True
            ).update(is_current=False)

        # 새 주소 인스턴스 생성
        instance = ContractorAddress.objects.create(**validated_data)
        return instance

    @transaction.atomic
    def update(self, instance, validated_data):
        if 'contractor' in validated_data and validated_data['contractor'].pk != instance.contractor_id:
            raise serializers.ValidationError({'contractor': '주소의 소속 계약자는 변경할 수 없습니다.'})

        # [M-1] is_current 값이 True로 변경되는 경우 처리 시 row-level lock으로 동시성 보호
        if validated_data.get('is_current', False) and not instance.is_current:
            Contractor.objects.select_for_update().get(pk=instance.contractor_id)
            # 동일 contractor의 다른 모든 주소를 is_current=False로 변경
            ContractorAddress.objects.filter(
                contractor=instance.contractor,
                is_current=True
            ).exclude(pk=instance.pk).update(is_current=False)

        # 인스턴스 업데이트
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        return instance


class ContractorContactSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContractorContact
        fields = ('pk', 'contractor', 'cell_phone', 'home_phone', 'other_phone', 'email')


class ContractorConsultationLogsSerializer(serializers.ModelSerializer):
    """계약자 상담 내역 Serializer"""
    consultant = SimpleUserSerializer(read_only=True)
    channel_display = serializers.CharField(source='get_channel_display', read_only=True)
    category_display = serializers.CharField(source='get_category_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    priority_display = serializers.CharField(source='get_priority_display', read_only=True)

    class Meta:
        model = ContractorConsultationLogs
        fields = ('pk', 'contractor', 'consultation_date', 'channel', 'channel_display',
                  'category', 'category_display', 'title', 'content', 'status', 'status_display',
                  'priority', 'priority_display', 'consultant', 'follow_up_required', 'follow_up_note',
                  'completion_date', 'is_important', 'created', 'updated')
        read_only_fields = ('created', 'updated')


class ContractInSuccessionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Contract
        fields = ('pk', 'serial_number')


class SellerInSuccessionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Contractor
        fields = ('pk', 'name')


class BuyerAddressSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContractorAddress
        fields = ('pk', 'id_zipcode', 'id_address1', 'id_address2', 'id_address3',
                  'dm_zipcode', 'dm_address1', 'dm_address2', 'dm_address3')
        extra_kwargs = {
            'id_zipcode': {'required': False, 'allow_blank': True},
            'id_address1': {'required': False, 'allow_blank': True},
            'dm_zipcode': {'required': False, 'allow_blank': True},
            'dm_address1': {'required': False, 'allow_blank': True},
        }


class BuyerContactSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContractorContact
        fields = ('pk', 'cell_phone', 'home_phone', 'other_phone', 'email')
        extra_kwargs = {
            'cell_phone': {'required': False, 'allow_blank': True},
        }


class BuyerInSuccessionSerializer(ContractorSensitiveReadMixin, serializers.ModelSerializer):
    contractoraddress = BuyerAddressSerializer(read_only=True)
    contractorcontact = BuyerContactSerializer(read_only=True)

    class Meta:
        model = Contractor
        fields = ('pk', 'name', 'birth_date', 'gender', 'contractoraddress', 'contractorcontact',
                  'has_rrn', 'rrn_masked', 'rrn_legal_basis')


class SuccessionSerializer(serializers.ModelSerializer):
    contract = ContractInSuccessionSerializer(read_only=True)
    seller = SellerInSuccessionSerializer(read_only=True)
    buyer = BuyerInSuccessionSerializer(read_only=True)

    class Meta:
        model = Succession
        fields = ('pk', 'contract', 'seller', 'buyer', 'apply_date',
                  'trading_date', 'status', 'approval_date', 'note', 'updator')
        read_only_fields = ('updator',)

    def validate(self, attrs):
        if not self.instance:
            req_status = attrs.get('status', '1')
            if req_status in ('3', '9'):
                raise serializers.ValidationError({
                    'status': '신규 승계 신청은 신청접수(1) 또는 변경인가대기(2) 상태로만 등록할 수 있습니다.'
                })
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        # 1. contract 데이터 추출 및 유효성 검증
        raw_contract_id = self.initial_data.get('contract')
        try:
            validated_data['contract_id'] = int(raw_contract_id)
            # [H-4] 행 락을 통해 동일 계약에 대한 동시 승계 생성 차단
            contract = Contract.objects.select_for_update().get(pk=validated_data['contract_id'])
        except (Contract.DoesNotExist, TypeError, ValueError) as exc:
            raise serializers.ValidationError({'contract': '유효한 계약 정보를 선택해 주십시오.'}) from exc

        # [M-3] 이미 진행 중인 승계(신청접수 1, 변경인가대기 2)가 있는 경우 중복 신청 차단
        if Succession.objects.filter(contract=contract, status__in=['1', '2']).exists():
            raise serializers.ValidationError('해당 계약에 대해 이미 처리 중인 권리의무승계 신청이 존재합니다.')

        # 2. 기존 계약자(양도인) 처리 (해지 신청 중인 경우 신청 취소 처리)
        # 접수 시점에는 매도인이 그대로 계약을 유지하되 상태만 '변경처리중(3)'/'승계신청(3)'으로 전환
        try:
            seller = contract.contractor
        except ObjectDoesNotExist:
            seller = None
        if not seller:
            raise serializers.ValidationError({'contract': '해당 계약에 연결된 계약자(양도인) 정보가 없습니다.'})

        if Succession.objects.filter(seller=seller).exists():
            raise serializers.ValidationError({'contract': '해당 계약자에게 기존 승계 이력이 존재하여 중복 신청할 수 없습니다.'})

        seller.status = '3'
        seller.change_type = '3'
        seller.save()

        # 해지신청 계약자인지 확인 (진행 중인 해지 건은 신청취소 '9' 처리)
        try:
            release = seller.contractorrelease
            if release and release.status in ('1', '2', '3'):
                release.status = '9'
                release.save()
        except ObjectDoesNotExist:
            pass

        # 3. 양수계약자 데이터 생성 (접수 시점에는 contract와 연결 안함)
        qualification = '1' if contract.order_group.sort == '2' else '2'  # 일반분양이면 일반('1') 조합이면 미인가('2')
        raw_rrn = str(self.initial_data.get('rrn') or '').strip()
        raw_birth_date = clean_date_value(self.initial_data.get('birth_date'))
        raw_gender = self.initial_data.get('gender')
        if raw_rrn and not raw_birth_date:
            # 주민등록번호만 입력되고 생년월일이 비어 있는 경우 기본값 'M' 강제 주입으로 인한 성별 충돌 방지
            initial_gender = ''
        else:
            initial_gender = raw_gender or ('' if raw_rrn else 'M')

        buyer_name = str(self.initial_data.get('name') or '').strip()
        if not buyer_name:
            raise serializers.ValidationError({'name': '양수계약자 성명을 입력해 주십시오.'})

        buyer = Contractor(contract=None,
                           prev_contract=None,
                           name=buyer_name[:20],
                           birth_date=raw_birth_date,
                           gender=initial_gender,
                           qualification=qualification,
                           status='3',
                           change_type='3',
                           is_active=False,
                           contract_date=validated_data.get('apply_date'),  # 승계신청일을 계약일자로 기록
                           note=validated_data.get('note') or '')
        buyer.save()

        # 4. 양수계약자 주소정보 입력 (Serializer 검증 경유)
        addr_serializer = BuyerAddressSerializer(data={
            'id_zipcode': self.initial_data.get('id_zipcode') or '',
            'id_address1': self.initial_data.get('id_address1') or '',
            'id_address2': self.initial_data.get('id_address2') or '',
            'id_address3': self.initial_data.get('id_address3') or '',
            'dm_zipcode': self.initial_data.get('dm_zipcode') or '',
            'dm_address1': self.initial_data.get('dm_address1') or '',
            'dm_address2': self.initial_data.get('dm_address2') or '',
            'dm_address3': self.initial_data.get('dm_address3') or '',
        })
        if addr_serializer.is_valid():
            ContractorAddress.objects.create(contractor=buyer, **addr_serializer.validated_data)
        else:
            raise serializers.ValidationError(addr_serializer.errors)

        # 5. 양수계약자 연락처정보 입력 (Serializer 검증 경유)
        contact_serializer = BuyerContactSerializer(data={
            'cell_phone': self.initial_data.get('cell_phone') or '',
            'home_phone': self.initial_data.get('home_phone') or '',
            'other_phone': self.initial_data.get('other_phone') or '',
            'email': self.initial_data.get('email') or '',
        })
        if contact_serializer.is_valid():
            ContractorContact.objects.create(contractor=buyer, **contact_serializer.validated_data)
        else:
            raise serializers.ValidationError(contact_serializer.errors)

        # 6. 양수계약자 주민등록번호 선택 등록
        if raw_rrn:
            request = self.context.get('request')
            ContractorSensitiveService.upsert_rrn(
                contractor=buyer,
                raw_rrn=raw_rrn,
                legal_basis=str(self.initial_data.get('rrn_legal_basis') or '1'),
                actor=getattr(request, 'user', None),
                purpose='권리의무승계 등록 시 양수인 식별정보 등록',
                ip_address=get_client_ip(request),
            )

        # 7. 권리 의무 승계 정보 입력
        validated_data['seller'] = seller
        validated_data['buyer'] = buyer
        succession = Succession.objects.create(**validated_data)

        return succession

    @transaction.atomic
    def update(self, instance, validated_data):
        # [H-4] 계약 및 관련 계약자 레코드에 대해 행 락(select_for_update)을 획득하여 OneToOne 상태 전이 동시성 보호
        contract = Contract.objects.select_for_update().get(pk=instance.contract_id)
        list(Contractor.objects.select_for_update().filter(pk__in=[instance.seller_id, instance.buyer_id]))

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        # updator 설정
        instance.updator = self.context['request'].user
        instance.save()

        # 2. 양수계약자 데이터 저장 (PATCH 부분 수정 시 미전달 필드 보존)
        buyer = instance.buyer  # 양수계약자 정보
        if 'name' in self.initial_data and self.initial_data.get('name'):
            buyer.name = str(self.initial_data.get('name'))[:20]
        if 'birth_date' in self.initial_data:
            buyer.birth_date = clean_date_value(self.initial_data.get('birth_date'))
        if 'gender' in self.initial_data:
            buyer.gender = self.initial_data.get('gender') or ''
        if 'apply_date' in validated_data:
            buyer.contract_date = validated_data.get('apply_date')  # 승계신청일을 계약일자로 기록
        note = validated_data.get('note')
        if note and note not in (buyer.note or ''):
            buyer.note = f"{buyer.note + '\n' if buyer.note else ''}{note}"

        # 주소 정보 업데이트 (현재 주소 우선 조회 후 전달된 필드만 갱신)
        buyer_addr = (
            ContractorAddress.objects.filter(contractor=buyer, is_current=True).first()
            or ContractorAddress.objects.filter(contractor=buyer).order_by('-id').first()
            or ContractorAddress(contractor=buyer)
        )
        addr_fields = (
            'id_zipcode', 'id_address1', 'id_address2', 'id_address3',
            'dm_zipcode', 'dm_address1', 'dm_address2', 'dm_address3',
        )
        addr_changed = not buyer_addr.pk
        for field in addr_fields:
            if field in self.initial_data:
                setattr(buyer_addr, field, self.initial_data.get(field) or '')
                addr_changed = True
            elif not buyer_addr.pk:
                setattr(buyer_addr, field, '')
        if addr_changed:
            buyer_addr.save()

        # 연락처 정보 업데이트 (없으면 생성, 전달된 필드만 갱신)
        buyer_contact, contact_created = ContractorContact.objects.get_or_create(contractor=buyer)
        contact_fields = ('cell_phone', 'home_phone', 'other_phone', 'email')
        contact_changed = contact_created
        for field in contact_fields:
            if field in self.initial_data:
                setattr(buyer_contact, field, self.initial_data.get(field) or '')
                contact_changed = True
            elif contact_created:
                setattr(buyer_contact, field, '')
        if contact_changed:
            buyer_contact.save()

        # 3. 변경인가완료 처리 여부 확인 (승계 완료 처리)
        qua_true = '1' if contract.order_group.sort == '2' else '3'  # 일반분양이면 일반('1') 조합이면 인가('3')
        qua_false = '1' if contract.order_group.sort == '2' else '2'  # 일반분양이면 일반('1') 조합이면 미인가('2')

        seller = instance.seller
        if instance.status == '3':  # 변경인가 완료 / 승계 완료 확정 시
            # 매도인 확정 처리
            seller.contract = None
            seller.prev_contract = contract
            seller.status = '4'  # 계약종결
            seller.change_type = '3'  # 승계신청
            seller.is_active = False
            seller.qualification = qua_false

            # 매수인 확정 처리
            buyer.contract = contract
            buyer.status = '2'  # 계약
            buyer.change_type = None
            buyer.is_active = True
            buyer.qualification = qua_true
        elif instance.status == '9':  # 승계 취소 처리
            # 매도인 상태 복원 (일반적인 정상 계약 상태)
            seller.contract = contract
            seller.prev_contract = None
            seller.status = '2'  # 계약
            seller.change_type = None
            seller.is_active = True
            seller.qualification = qua_true

            # 매수인 상태 복원 (비활성화 계약종결 - clean() 불변성 준수)
            buyer.contract = None
            buyer.status = '4'  # 계약종결
            buyer.change_type = '3'  # 승계신청 취소/종결
            buyer.is_active = False
            buyer.qualification = qua_false
        else:  # 신청접수(1) 또는 변경인가대기(2) 상태 (대기 상태)
            # 매도인 대기 상태
            seller.contract = contract
            seller.prev_contract = None
            seller.status = '3'  # 변경처리중
            seller.change_type = '3'  # 승계신청
            seller.is_active = True
            seller.qualification = qua_true

            # 매수인 대기 상태
            buyer.contract = None
            buyer.status = '3'  # 변경처리중
            buyer.change_type = '3'  # 승계신청
            buyer.is_active = False
            buyer.qualification = qua_false

        # OneToOneField unique 제약조건 충돌 방지를 위해 contract를 None으로 설정하는 모델을 먼저 저장
        if seller.contract is None:
            seller.save()
            buyer.save()
        else:
            buyer.save()
            seller.save()

        request = self.context.get('request')
        actor = getattr(request, 'user', None)
        ip_addr = get_client_ip(request)
        if instance.status == '9':
            ContractorSensitiveService.purge_rrn(
                contractor=buyer,
                actor=actor,
                purpose='권리의무승계 취소로 인한 양수인 식별정보 파기',
                ip_address=ip_addr,
            )
        else:
            raw_rrn = str(self.initial_data.get('rrn') or '').strip()
            if raw_rrn:
                ContractorSensitiveService.upsert_rrn(
                    contractor=buyer,
                    raw_rrn=raw_rrn,
                    legal_basis=str(self.initial_data.get('rrn_legal_basis') or '1'),
                    actor=actor,
                    purpose='권리의무승계 정보 수정 시 양수인 식별정보 등록/갱신',
                    ip_address=ip_addr,
                )
            if instance.status == '3':
                # 승계 완료 시 종전 계약자(양도인)는 계약종결 상태가 되므로 법정 보존기한 만료일 설정
                ContractorSensitiveService.schedule_retention(
                    seller,
                    base_date=instance.approval_date or instance.apply_date,
                )
                ContractorSensitiveService.clear_retention(buyer)

        return instance


class ContractorReleaseSerializer(serializers.ModelSerializer):
    """
    계약자 해지 정보 Serializer

    비즈니스 로직은 ContractorReleaseService로 분리되어 있습니다.
    """

    class Meta:
        model = ContractorRelease
        fields = ('pk', 'project', 'contractor', 'request_date', '__str__', 'release_type', 'status',
                  'refund_amount', 'refund_account_bank', 'refund_account_number', 'refund_account_depositor',
                  'refund_completion_date', 'completion_date', 'note', 'updator')
        read_only_fields = ('updator',)

    def validate(self, attrs):
        project = attrs.get('project') or getattr(self.instance, 'project', None)
        contractor = attrs.get('contractor') or getattr(self.instance, 'contractor', None)
        if project and contractor:
            c_rel = contractor.contract or contractor.prev_contract
            c_proj_id = getattr(c_rel, 'project_id', None)
            if not c_proj_id or c_proj_id != project.pk:
                raise serializers.ValidationError({
                    'contractor': '해지 대상 계약자의 소속 프로젝트와 해지 요청 프로젝트가 일치하지 않습니다.'
                })
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        """
        계약자 해지 정보 생성

        생성 시 바로 해지 최종 완결 처리(status == '4')되는 경우 ContractorReleaseService에 위임
        """
        instance = super().create(validated_data)

        # 생성과 동시에 해지확정(status == '4')으로 등록되는 경우
        if instance.status == '4':
            completion_date = (
                validated_data.get('completion_date')
                or instance.completion_date
                or self.initial_data.get('completion_date')
            )

            # Service로 해지 처리 위임
            result = ContractorReleaseService.process_release_completion(
                contractor_release=instance,
                completion_date=completion_date
            )

            # 처리 결과 로깅
            if not all(result.values()):
                logger = logging.getLogger(__name__)
                logger.warning(f"ContractorRelease {instance.pk} 생성 시 해지 절차 일부 실패: {result}")

        return instance

    @transaction.atomic
    def update(self, instance, validated_data):
        """
        계약자 해지 정보 업데이트

        해지 최종 완결 처리(status == '4')는 ContractorReleaseService에 위임
        """
        locked_instance = ContractorRelease.objects.select_for_update().get(pk=instance.pk)
        released_done = locked_instance.status == '4'  # 이미 해지 완결 여부
        new_status = validated_data.get('status', locked_instance.status)

        # 해지정보 테이블 먼저 업데이트 (release_type / completion_date / refund_completion_date 반영 후 완결 서비스 실행)
        validated_data['updator'] = self.context['request'].user
        instance = super().update(locked_instance, validated_data)

        # 미완료 → 최종 완결 (해지확정:4)로 변경
        if not released_done and new_status == '4':
            completion_date = (
                instance.completion_date
                or instance.refund_completion_date
                or self.initial_data.get('completion_date')
            )

            result = ContractorReleaseService.process_release_completion(
                contractor_release=instance,
                completion_date=completion_date
            )

            if not all(result.values()):
                logger = logging.getLogger(__name__)
                logger.warning(f"ContractorRelease {instance.pk} 일부 처리 실패: {result}")

        return instance


class SimpleContractLogSerializer(serializers.ModelSerializer):
    project_name = serializers.CharField(source='project.name', read_only=True)
    contractor_id = serializers.IntegerField(source='contractor.id', read_only=True)
    contractor_name = serializers.CharField(source='contractor.name', read_only=True)
    contractor_status = serializers.CharField(source='contractor.status', read_only=True)
    unit_type_name = serializers.CharField(source='unit_type.name', read_only=True)
    house_unit_name = serializers.SerializerMethodField(read_only=True)
    price = serializers.IntegerField(source='contractprice.price', read_only=True)

    class Meta:
        model = Contract
        fields = ('pk', 'project_name', 'contractor_id', 'contractor_name', 'contractor_status',
                  'unit_type_name', 'house_unit_name', 'serial_number', 'price', 'created')

    @staticmethod
    def get_house_unit_name(obj):
        key_unit = getattr(obj, 'key_unit', None)
        if not key_unit:
            return None
        try:
            house_unit = key_unit.houseunit
            return str(house_unit) if house_unit else None
        except ObjectDoesNotExist:
            return None


class ContractorSensitiveUpsertSerializer(serializers.Serializer):
    """계약자 주민등록번호 등록/갱신 요청 Serializer (Write-Only)"""
    rrn = serializers.CharField(write_only=True, max_length=20)
    legal_basis = serializers.ChoiceField(
        choices=ContractorSensitiveInfo.LEGAL_BASIS_CHOICES,
        default='1',
        required=False,
    )
    purpose = serializers.CharField(max_length=150, required=False, allow_blank=True, default='계약자 식별정보 등록/갱신')


class ContractorSensitiveRevealSerializer(serializers.Serializer):
    """계약자 주민등록번호 평문 열람 요청 Serializer"""
    purpose = serializers.CharField(max_length=150, required=True, allow_blank=False)


class ContractorSensitiveAccessLogSerializer(serializers.ModelSerializer):
    actor_name = serializers.SerializerMethodField(read_only=True)
    action_display = serializers.CharField(source='get_action_display', read_only=True)

    class Meta:
        model = ContractorSensitiveAccessLog
        fields = (
            'pk', 'contractor', 'project_id_snapshot', 'contractor_name_snapshot',
            'contract_serial_snapshot', 'actor', 'actor_name', 'action', 'action_display',
            'purpose', 'ip_address', 'accessed_at'
        )

    @staticmethod
    def get_actor_name(obj):
        if not obj.actor:
            return 'SYSTEM'
        profile = getattr(obj.actor, 'profile', None)
        return (profile.name if profile and profile.name else None) or obj.actor.username
