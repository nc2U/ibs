from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import serializers

from _utils.rrn_crypto import normalize_and_parse_rrn
from sales.models import (
    SalesAgency, SalesTeam, SalesPerson, SalesPersonDocument, CommissionPolicy,
    ContractSalesAgent, SettlementPeriod, CommissionPayout,
    PayoutContractDetail, CommissionClawback, AgencyPayout, AgencyPayoutContractDetail,
    validate_sales_document_file,
)


class SalesAgencySerializer(serializers.ModelSerializer):
    class Meta:
        model = SalesAgency
        fields = (
            'id', 'project', 'name', 'is_direct_managed',
            'business_number', 'ceo_name', 'phone', 'order',
            'is_active', 'created_at', 'updated_at'
        )

    def validate(self, attrs):
        if self.instance and 'project' in attrs and attrs['project'].pk != self.instance.project_id:
            raise serializers.ValidationError({'project': '대행사의 소속 프로젝트는 변경할 수 없습니다.'})
        return attrs


class SalesTeamSerializer(serializers.ModelSerializer):
    agency_name = serializers.ReadOnlyField(source='agency.name')
    parent_name = serializers.ReadOnlyField(source='parent.name')
    members_count = serializers.SerializerMethodField()

    class Meta:
        model = SalesTeam
        fields = (
            'id', 'agency', 'agency_name', 'parent', 'parent_name',
            'name', 'order', 'is_active', 'members_count', 'created_at'
        )

    def validate(self, attrs):
        agency = attrs.get('agency') or (self.instance.agency if self.instance else None)
        parent = attrs.get('parent') if 'parent' in attrs else (self.instance.parent if self.instance else None)
        if self.instance and 'agency' in attrs and attrs['agency'].pk != self.instance.agency_id:
            if attrs['agency'].project_id != self.instance.agency.project_id:
                raise serializers.ValidationError({'agency': '조직을 다른 프로젝트의 대행사로 이동할 수 없습니다.'})
            if self.instance.members.exists() or self.instance.contract_mappings.exists():
                raise serializers.ValidationError({'agency': '소속 인력 또는 계약 매핑이 존재하는 조직은 대행사를 변경할 수 없습니다.'})
        if agency and parent:
            if parent.agency_id != agency.pk:
                raise serializers.ValidationError({'parent': '상위 조직은 동일한 대행사 소속이어야 합니다.'})
            if self.instance:
                if parent.pk == self.instance.pk:
                    raise serializers.ValidationError({'parent': '자기 자신을 상위 조직으로 지정할 수 없습니다.'})
                curr = parent
                visited = {self.instance.pk}
                while curr is not None:
                    if curr.pk in visited:
                        raise serializers.ValidationError({'parent': '상위 조직 구조에 순환 참조(Cycle)가 발생할 수 없습니다.'})
                    visited.add(curr.pk)
                    curr = curr.parent
        return attrs

    def get_members_count(self, obj):
        if hasattr(obj, 'annotate_members_count'):
            return obj.annotate_members_count
        return obj.members.filter(status='1').count()


class SalesPersonDocumentSerializer(serializers.ModelSerializer):
    sales_person_name = serializers.ReadOnlyField(source='sales_person.name')
    doc_type_display = serializers.CharField(source='get_doc_type_display', read_only=True)
    verified_by_name = serializers.ReadOnlyField(source='verified_by.username')
    uploader_name = serializers.ReadOnlyField(source='uploader.username')

    class Meta:
        model = SalesPersonDocument
        fields = (
            'id', 'sales_person', 'sales_person_name', 'doc_type', 'doc_type_display',
            'title', 'file', 'file_name', 'file_type', 'file_size',
            'is_verified', 'verified_at', 'verified_by', 'verified_by_name',
            'uploader', 'uploader_name', 'created_at', 'updated_at'
        )
        read_only_fields = (
            'file_name', 'file_type', 'file_size',
            'is_verified', 'verified_at', 'verified_by',
            'uploader', 'created_at', 'updated_at'
        )

    def validate_file(self, value):
        try:
            validate_sales_document_file(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages)
        return value

    def validate(self, attrs):
        if self.instance and 'sales_person' in attrs and attrs['sales_person'].pk != self.instance.sales_person_id:
            raise serializers.ValidationError({'sales_person': '서류의 소속 영업 인력은 변경할 수 없습니다.'})
        return attrs


class SalesPersonSerializer(serializers.ModelSerializer):
    team_name = serializers.ReadOnlyField(source='team.name')
    agency_name = serializers.ReadOnlyField(source='team.agency.name')
    duty_display = serializers.CharField(source='get_duty_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    tax_type_display = serializers.CharField(source='get_tax_type_display', read_only=True)
    has_id_number = serializers.BooleanField(read_only=True)
    documents_count = serializers.SerializerMethodField()
    documents = SalesPersonDocumentSerializer(many=True, read_only=True)

    class Meta:
        model = SalesPerson
        fields = (
            'id', 'team', 'team_name', 'agency_name', 'user',
            'name', 'duty', 'duty_display', 'status', 'status_display',
            'phone', 'id_number', 'has_id_number', 'tax_type', 'tax_type_display',
            'bank_name', 'account_number', 'account_holder',
            'join_date', 'quit_date', 'notes', 'documents_count', 'documents',
            'created_at', 'updated_at'
        )

    def validate_id_number(self, value):
        """원천세 신고용 주민등록번호 형식 검증 (마스킹 값 재전송 시 보존 허용)"""
        if not value:
            return ''
        raw = str(value).strip()
        if not raw:
            return ''
        if '*' in raw:
            if self.instance and raw == self.instance.id_number:
                return raw
            raise serializers.ValidationError('유효한 주민등록번호 13자리를 입력하세요.')
        try:
            normalize_and_parse_rrn(raw)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages)
        return raw

    def validate(self, attrs):
        if 'id_number' in attrs and attrs['id_number'] and '*' in str(attrs['id_number']):
            attrs.pop('id_number')
        if self.instance and 'team' in attrs and attrs['team'].pk != self.instance.team_id:
            if attrs['team'].agency.project_id != self.instance.team.agency.project_id:
                raise serializers.ValidationError({'team': '영업인력을 다른 프로젝트 소속 팀으로 이동할 수 없습니다.'})
        join_date = attrs.get('join_date') if 'join_date' in attrs else (self.instance.join_date if self.instance else None)
        quit_date = attrs.get('quit_date') if 'quit_date' in attrs else (self.instance.quit_date if self.instance else None)
        if join_date and quit_date and join_date > quit_date:
            raise serializers.ValidationError({'quit_date': '해촉/퇴사일은 위촉/입사일보다 이전일 수 없습니다.'})
        return attrs

    def get_documents_count(self, obj):
        # annotated 값(annotate_documents_count)이 있으면 우선 사용 (N+1 방지)
        if hasattr(obj, 'annotate_documents_count'):
            return obj.annotate_documents_count
        return obj.documents.count()



class CommissionPolicySerializer(serializers.ModelSerializer):
    unit_type_name = serializers.ReadOnlyField(source='unit_type.name')
    order_group_name = serializers.ReadOnlyField(source='order_group.name')
    pay_condition_display = serializers.CharField(source='get_pay_condition_display', read_only=True)

    class Meta:
        model = CommissionPolicy
        fields = (
            'id', 'project', 'order_group', 'order_group_name',
            'unit_type', 'unit_type_name', 'name',
            'agent_fee', 'leader_fee', 'director_fee', 'agency_fee',
            'pay_condition', 'pay_condition_display',
            'start_date', 'end_date', 'is_active',
            'created_at', 'updated_at'
        )

    def validate(self, attrs):
        if self.instance and 'project' in attrs and attrs['project'].pk != self.instance.project_id:
            raise serializers.ValidationError({'project': '수수료 정책의 소속 프로젝트는 변경할 수 없습니다.'})
        project = attrs.get('project') or (self.instance.project if self.instance else None)
        order_group = attrs.get('order_group') if 'order_group' in attrs else (self.instance.order_group if self.instance else None)
        unit_type = attrs.get('unit_type') if 'unit_type' in attrs else (self.instance.unit_type if self.instance else None)
        start_date = attrs.get('start_date') if 'start_date' in attrs else (self.instance.start_date if self.instance else None)
        end_date = attrs.get('end_date') if 'end_date' in attrs else (self.instance.end_date if self.instance else None)

        if project:
            if order_group and order_group.project_id != project.pk:
                raise serializers.ValidationError({'order_group': '차수 그룹의 프로젝트와 수수료 정책의 프로젝트가 일치해야 합니다.'})
            if unit_type and unit_type.project_id != project.pk:
                raise serializers.ValidationError({'unit_type': '유니트 타입의 프로젝트와 수수료 정책의 프로젝트가 일치해야 합니다.'})
        if start_date and end_date and start_date > end_date:
            raise serializers.ValidationError({'end_date': '적용 종료일은 적용 시작일보다 이전일 수 없습니다.'})
        return attrs


class ContractSalesAgentSerializer(serializers.ModelSerializer):
    contract_serial = serializers.ReadOnlyField(source='contract.serial_number')
    contractor_name = serializers.ReadOnlyField(source='contract.contractor.name')
    order_group_name = serializers.ReadOnlyField(source='contract.order_group.name')
    unit_type_name = serializers.ReadOnlyField(source='contract.unit_type.name')
    unit_info = serializers.SerializerMethodField()
    agency_name = serializers.ReadOnlyField(source='agency.name')
    is_direct_managed = serializers.ReadOnlyField(source='agency.is_direct_managed')
    sales_person_name = serializers.ReadOnlyField(source='sales_person.name')
    team_name = serializers.ReadOnlyField(source='team.name')
    policy_name = serializers.ReadOnlyField(source='policy.name')
    approved_by_name = serializers.ReadOnlyField(source='approved_by.username')
    is_settled = serializers.SerializerMethodField()
    settled_period_title = serializers.SerializerMethodField()

    class Meta:
        model = ContractSalesAgent
        fields = (
            'id', 'contract', 'contract_serial', 'contractor_name',
            'order_group_name', 'unit_type_name', 'unit_info',
            'agency', 'agency_name', 'is_direct_managed',
            'sales_person', 'sales_person_name', 'team', 'team_name',
            'policy', 'policy_name', 'contract_date',
            'mgm_name', 'mgm_phone', 'mgm_fee', 'note',
            'is_settlement_approved', 'approval_note',
            'approved_by', 'approved_by_name', 'approved_at',
            'is_settled', 'settled_period_title',
            'created_at', 'updated_at'
        )
        read_only_fields = ('approved_by', 'approved_at', 'created_at', 'updated_at')

    def validate(self, attrs):
        if self.instance and 'contract' in attrs and attrs['contract'].pk != self.instance.contract_id:
            raise serializers.ValidationError({'contract': '계약 영업 매핑의 대상 계약은 변경할 수 없습니다.'})
        contract = attrs['contract'] if 'contract' in attrs else (self.instance.contract if self.instance else None)
        agency = attrs['agency'] if 'agency' in attrs else (self.instance.agency if self.instance else None)
        sales_person = attrs['sales_person'] if 'sales_person' in attrs else (self.instance.sales_person if self.instance else None)
        team = attrs['team'] if 'team' in attrs else (self.instance.team if self.instance else None)
        policy = attrs['policy'] if 'policy' in attrs else (self.instance.policy if self.instance else None)

        if not agency and not sales_person:
            raise serializers.ValidationError('외주 대행사 또는 담당 영업직원(상담사) 중 하나는 필수 입력해야 합니다.')

        if contract:
            if agency and agency.project_id != contract.project_id:
                raise serializers.ValidationError({'agency': '대행사의 프로젝트와 계약의 프로젝트가 일치해야 합니다.'})
            if sales_person and hasattr(sales_person, 'team') and hasattr(sales_person.team, 'agency'):
                if sales_person.team.agency.project_id != contract.project_id:
                    raise serializers.ValidationError({'sales_person': '영업직원 소속 대행사의 프로젝트와 계약의 프로젝트가 일치해야 합니다.'})
            if team and hasattr(team, 'agency'):
                if team.agency.project_id != contract.project_id:
                    raise serializers.ValidationError({'team': '소속 팀 대행사의 프로젝트와 계약의 프로젝트가 일치해야 합니다.'})
            if policy and policy.project_id != contract.project_id:
                raise serializers.ValidationError({'policy': '수수료 정책의 프로젝트와 계약의 프로젝트가 일치해야 합니다.'})
        return attrs

    def create(self, validated_data):
        request = self.context.get('request')
        user = request.user if (request and request.user and request.user.is_authenticated) else None
        if validated_data.get('is_settlement_approved', True):
            validated_data['approved_by'] = user
            validated_data['approved_at'] = timezone.now()
        else:
            validated_data['approved_by'] = None
            validated_data['approved_at'] = None
        return super().create(validated_data)

    def update(self, instance, validated_data):
        if 'is_settlement_approved' in validated_data:
            new_state = validated_data['is_settlement_approved']
            if new_state != instance.is_settlement_approved:
                request = self.context.get('request')
                user = request.user if (request and request.user and request.user.is_authenticated) else None
                if new_state:
                    validated_data['approved_by'] = user
                    validated_data['approved_at'] = timezone.now()
                else:
                    validated_data['approved_by'] = None
                    validated_data['approved_at'] = None
        return super().update(instance, validated_data)

    def get_unit_info(self, obj):
        if obj.contract and obj.contract.key_unit and hasattr(obj.contract.key_unit, 'houseunit'):
            hu = obj.contract.key_unit.houseunit
            return f'{hu.building_unit.name}동 {hu.name}호'
        return ''

    def get_is_settled(self, obj):
        # 직영 또는 외주 PayoutContractDetail 존재 여부 (prefetch 캐시 활용)
        if obj.contract and hasattr(obj.contract, '_prefetched_objects_cache'):
            has_direct = bool(obj.contract.sales_payout_details.all())
            has_agency = bool(obj.contract.agency_payout_details.all())
            return has_direct or has_agency
        return (
            PayoutContractDetail.objects.filter(contract=obj.contract).exists() or
            AgencyPayoutContractDetail.objects.filter(contract=obj.contract).exists()
        )

    def get_settled_period_title(self, obj):
        if obj.contract and hasattr(obj.contract, '_prefetched_objects_cache'):
            direct_details = list(obj.contract.sales_payout_details.all())
            if direct_details:
                return direct_details[0].payout.period.title
            agency_details = list(obj.contract.agency_payout_details.all())
            if agency_details:
                return agency_details[0].payout.period.title
            return None
        pcd = PayoutContractDetail.objects.filter(contract=obj.contract).select_related('payout__period').first()
        if pcd:
            return pcd.payout.period.title
        apcd = AgencyPayoutContractDetail.objects.filter(contract=obj.contract).select_related('payout__period').first()
        if apcd:
            return apcd.payout.period.title
        return None


class PayoutContractDetailSerializer(serializers.ModelSerializer):
    contract_serial = serializers.ReadOnlyField(source='contract.serial_number')
    contractor_name = serializers.ReadOnlyField(source='contract.contractor.name')
    role_type_display = serializers.CharField(source='get_role_type_display', read_only=True)

    class Meta:
        model = PayoutContractDetail
        fields = (
            'id', 'payout', 'contract', 'contract_serial',
            'contractor_name', 'role_type', 'role_type_display', 'unit_fee'
        )


class CommissionPayoutSerializer(serializers.ModelSerializer):
    period_title = serializers.ReadOnlyField(source='period.title')
    sales_person_name = serializers.ReadOnlyField(source='sales_person.name')
    duty_display = serializers.CharField(source='sales_person.get_duty_display', read_only=True)
    team_name = serializers.ReadOnlyField(source='sales_person.team.name')
    pay_status_display = serializers.CharField(source='get_pay_status_display', read_only=True)
    contract_details = PayoutContractDetailSerializer(many=True, read_only=True)

    class Meta:
        model = CommissionPayout
        fields = (
            'id', 'period', 'period_title', 'sales_person', 'sales_person_name', 'duty_display', 'team_name',
            'base_pay', 'contract_count', 'commission_amount', 'bonus_amount',
            'deduction_amount', 'gross_amount', 'income_tax', 'local_income_tax',
            'total_tax', 'net_amount', 'pay_status', 'pay_status_display',
            'paid_date', 'bank_name', 'account_number', 'account_holder',
            'note', 'contract_details', 'created_at', 'updated_at'
        )
        read_only_fields = (
            'gross_amount', 'income_tax', 'local_income_tax', 'total_tax',
            'net_amount', 'pay_status', 'paid_date', 'created_at', 'updated_at'
        )

    def validate(self, attrs):
        if self.instance:
            if 'period' in attrs and attrs['period'].pk != self.instance.period_id:
                raise serializers.ValidationError({'period': '지급 명세의 정산 회차는 변경할 수 없습니다.'})
            if 'sales_person' in attrs and attrs['sales_person'].pk != self.instance.sales_person_id:
                raise serializers.ValidationError({'sales_person': '지급 명세의 대상 영업인력은 변경할 수 없습니다.'})
        period = attrs.get('period') or (self.instance.period if self.instance else None)
        sales_person = attrs.get('sales_person') or (self.instance.sales_person if self.instance else None)
        if period and sales_person and hasattr(sales_person, 'team') and hasattr(sales_person.team, 'agency'):
            if sales_person.team.agency.project_id != period.project_id:
                raise serializers.ValidationError(
                    {'sales_person': '영업인력의 소속 프로젝트와 정산 회차의 프로젝트가 일치해야 합니다.'}
                )
        return attrs


class SettlementPeriodSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    payout_count = serializers.SerializerMethodField()
    agency_payout_count = serializers.SerializerMethodField()

    class Meta:
        model = SettlementPeriod
        fields = (
            'id', 'project', 'title', 'start_date', 'end_date', 'payout_date',
            'status', 'status_display', 'total_contracts',
            'total_gross_amount', 'total_tax_amount', 'total_net_amount',
            'agency_fee_total', 'mgm_fee_total', 'billing_supply_price', 'billing_vat', 'billing_total_amount',
            'payout_count', 'agency_payout_count', 'created_by', 'created_at', 'updated_at'
        )
        read_only_fields = (
            'status', 'total_contracts', 'total_gross_amount', 'total_tax_amount',
            'total_net_amount', 'agency_fee_total', 'mgm_fee_total', 'billing_supply_price',
            'billing_vat', 'billing_total_amount', 'created_by', 'created_at', 'updated_at'
        )

    def validate(self, attrs):
        if self.instance and 'project' in attrs and attrs['project'].pk != self.instance.project_id:
            raise serializers.ValidationError({'project': '정산 회차의 소속 프로젝트는 변경할 수 없습니다.'})
        start_date = attrs.get('start_date') if 'start_date' in attrs else (self.instance.start_date if self.instance else None)
        end_date = attrs.get('end_date') if 'end_date' in attrs else (self.instance.end_date if self.instance else None)
        if start_date and end_date and start_date > end_date:
            raise serializers.ValidationError({'end_date': '정산 대상 종료일은 시작일보다 이전일 수 없습니다.'})
        return attrs

    def get_payout_count(self, obj):
        if hasattr(obj, 'annotate_payout_count'):
            return obj.annotate_payout_count
        return obj.payouts.count()

    def get_agency_payout_count(self, obj):
        if hasattr(obj, 'annotate_agency_payout_count'):
            return obj.annotate_agency_payout_count
        return obj.agency_payouts.count()


class CommissionClawbackSerializer(serializers.ModelSerializer):
    contract_serial = serializers.ReadOnlyField(source='contract.serial_number')
    sales_person_name = serializers.ReadOnlyField(source='sales_person.name')

    class Meta:
        model = CommissionClawback
        fields = (
            'id', 'contract', 'contract_serial', 'sales_person', 'sales_person_name',
            'amount', 'reason', 'is_settled', 'settled_amount', 'settled_payout',
            'parent_clawback', 'origin_payout', 'created_at'
        )
        read_only_fields = (
            'is_settled', 'settled_amount', 'settled_payout',
            'parent_clawback', 'origin_payout', 'created_at'
        )

    def validate_amount(self, value):
        if value is None or value <= 0:
            raise serializers.ValidationError('환수 금액은 0보다 커야 합니다.')
        return value

    def validate(self, attrs):
        if self.instance:
            if 'contract' in attrs and attrs['contract'].pk != self.instance.contract_id:
                raise serializers.ValidationError({'contract': '환수 내역의 대상 계약은 변경할 수 없습니다.'})
            if 'sales_person' in attrs and attrs['sales_person'].pk != self.instance.sales_person_id:
                raise serializers.ValidationError({'sales_person': '환수 내역의 대상 영업인력은 변경할 수 없습니다.'})
        contract = attrs.get('contract') or (self.instance.contract if self.instance else None)
        sales_person = attrs.get('sales_person') or (self.instance.sales_person if self.instance else None)
        if contract and sales_person and hasattr(sales_person, 'team') and hasattr(sales_person.team, 'agency'):
            if sales_person.team.agency.project_id != contract.project_id:
                raise serializers.ValidationError(
                    {'sales_person': '환수 대상자의 프로젝트와 계약의 프로젝트가 일치해야 합니다.'}
                )
        return attrs


class AgencyPayoutContractDetailSerializer(serializers.ModelSerializer):
    contract_serial = serializers.ReadOnlyField(source='contract.serial_number')
    contractor_name = serializers.ReadOnlyField(source='contract.contractor.name')

    class Meta:
        model = AgencyPayoutContractDetail
        fields = (
            'id', 'payout', 'contract', 'contract_serial', 'contractor_name', 'unit_fee'
        )


class AgencyPayoutSerializer(serializers.ModelSerializer):
    agency_name = serializers.ReadOnlyField(source='agency.name')
    is_direct_managed = serializers.ReadOnlyField(source='agency.is_direct_managed')
    pay_status_display = serializers.CharField(source='get_pay_status_display', read_only=True)
    contract_details = AgencyPayoutContractDetailSerializer(many=True, read_only=True)

    class Meta:
        model = AgencyPayout
        fields = (
            'id', 'period', 'agency', 'agency_name', 'is_direct_managed',
            'contract_count', 'agency_fee_sum', 'unallocated_fee',
            'vat_amount', 'total_amount',
            'pay_status', 'pay_status_display', 'paid_date',
            'business_number', 'bank_name', 'account_number', 'account_holder',
            'note', 'contract_details', 'created_at', 'updated_at'
        )
        read_only_fields = ('vat_amount', 'total_amount', 'pay_status', 'paid_date', 'created_at', 'updated_at')

    def validate(self, attrs):
        if self.instance:
            if 'period' in attrs and attrs['period'].pk != self.instance.period_id:
                raise serializers.ValidationError({'period': '대행사 지급 명세의 정산 회차는 변경할 수 없습니다.'})
            if 'agency' in attrs and attrs['agency'].pk != self.instance.agency_id:
                raise serializers.ValidationError({'agency': '대행사 지급 명세의 대상 대행사는 변경할 수 없습니다.'})
        period = attrs.get('period') or (self.instance.period if self.instance else None)
        agency = attrs.get('agency') or (self.instance.agency if self.instance else None)
        if period and agency and agency.project_id != period.project_id:
            raise serializers.ValidationError(
                {'agency': '대행사의 프로젝트와 정산 회차의 프로젝트가 일치해야 합니다.'}
            )
        return attrs
