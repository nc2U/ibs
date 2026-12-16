from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import serializers

from apiV1.permissions._utils import has_company_ledger_manage_perm
from ledger.models import (
    BankCode,
    CompanyAccount, ProjectAccount, Affiliate,
    CompanyBankAccount, ProjectBankAccount,
    CompanyBankTransaction, ProjectBankTransaction,
    CompanyAccountingEntry, ProjectAccountingEntry,
    CompanyLedgerCalculation, ProjectLedgerCalculation,
    get_bank_sort_direction,
)
from payment.models import ContractPayment, InstallmentPaymentOrder


def _validate_account_parent_cycle(instance, parent):
    """계정과목 상위 계정 순환 참조 검증"""
    if not parent:
        return
    visited = {instance.pk} if instance and instance.pk else set()
    curr = parent
    while curr is not None:
        if (curr.pk and curr.pk in visited) or (instance and curr == instance):
            raise serializers.ValidationError({'parent': '순환 참조가 발생했습니다.'})
        if curr.pk:
            visited.add(curr.pk)
        curr = curr.parent


# ============================================
# Bank Account Serializers
# ============================================

class LedgerBankCodeSerializer(serializers.ModelSerializer):
    """은행 코드 시리얼라이저"""

    class Meta:
        model = BankCode
        fields = ('pk', 'code', 'name')


class LedgerCompanyBankAccountSerializer(serializers.ModelSerializer):
    """본사 은행 계좌 시리얼라이저"""
    bankcode_name = serializers.CharField(source='bankcode.name', read_only=True)
    depart_name = serializers.CharField(source='depart.name', read_only=True)

    class Meta:
        model = CompanyBankAccount
        fields = ('pk', 'company', 'depart', 'depart_name', 'bankcode', 'bankcode_name',
                  'order', 'alias_name', 'number', 'holder', 'open_date', 'note',
                  'is_hide', 'inactive')

    def validate(self, attrs):
        company = attrs.get('company') or (self.instance.company if self.instance else None)
        depart = attrs.get('depart', self.instance.depart if self.instance else None)
        number = attrs.get('number', getattr(self.instance, 'number', ''))
        alias_name = attrs.get('alias_name', getattr(self.instance, 'alias_name', ''))

        if company and depart and depart.company_id != company.pk:
            raise serializers.ValidationError({'depart': '관리부서의 회사와 계좌 회사가 일치하지 않습니다.'})

        if company:
            if number:
                qs = CompanyBankAccount.objects.filter(company=company, number=number)
                if self.instance:
                    qs = qs.exclude(pk=self.instance.pk)
                if qs.exists():
                    raise serializers.ValidationError({'number': f'해당 회사에 이미 동일한 계좌번호({number})가 등록되어 있습니다.'})
            if alias_name:
                qs_alias = CompanyBankAccount.objects.filter(company=company, alias_name=alias_name)
                if self.instance:
                    qs_alias = qs_alias.exclude(pk=self.instance.pk)
                if qs_alias.exists():
                    raise serializers.ValidationError({'alias_name': f'해당 회사에 이미 동일한 계좌별칭({alias_name})이 등록되어 있습니다.'})
        return attrs


class LedgerProjectBankAccountSerializer(serializers.ModelSerializer):
    """프로젝트 은행 계좌 시리얼라이저"""
    bankcode_name = serializers.CharField(source='bankcode.name', read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True)

    class Meta:
        model = ProjectBankAccount
        fields = ('pk', 'project', 'project_name', 'bankcode', 'bankcode_name',
                  'order', 'alias_name', 'number', 'holder', 'open_date', 'note',
                  'is_hide', 'inactive', 'directpay', 'is_imprest')

    def validate(self, attrs):
        project = attrs.get('project') or (self.instance.project if self.instance else None)
        number = attrs.get('number', getattr(self.instance, 'number', ''))
        alias_name = attrs.get('alias_name', getattr(self.instance, 'alias_name', ''))

        if project:
            if number:
                qs = ProjectBankAccount.objects.filter(project=project, number=number)
                if self.instance:
                    qs = qs.exclude(pk=self.instance.pk)
                if qs.exists():
                    raise serializers.ValidationError({'number': f'해당 프로젝트에 이미 동일한 계좌번호({number})가 등록되어 있습니다.'})
            if alias_name:
                qs_alias = ProjectBankAccount.objects.filter(project=project, alias_name=alias_name)
                if self.instance:
                    qs_alias = qs_alias.exclude(pk=self.instance.pk)
                if qs_alias.exists():
                    raise serializers.ValidationError({'alias_name': f'해당 프로젝트에 이미 동일한 계좌별칭({alias_name})이 등록되어 있습니다.'})
        return attrs


# ============================================
# Account Serializers
# ============================================

class CompanyAccountSerializer(serializers.ModelSerializer):
    """본사 계정 과목 시리얼라이저"""
    parent_name = serializers.CharField(source='parent.name', read_only=True)
    category_display = serializers.CharField(source='get_category_display', read_only=True)
    direction_display = serializers.CharField(source='get_direction_display', read_only=True)
    computed_direction = serializers.SerializerMethodField(read_only=True)
    computed_direction_display = serializers.SerializerMethodField(read_only=True)
    full_path = serializers.CharField(source='get_full_path', read_only=True)
    children_count = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = CompanyAccount
        fields = ('pk', 'code', 'name', 'description', 'parent', 'parent_name', 'depth', 'category',
                  'category_display', 'direction', 'direction_display', 'computed_direction',
                  'computed_direction_display', 'is_category_only', 'is_transfer_fee', 'is_active',
                  'requires_affiliate', 'order', 'full_path', 'children_count')
        read_only_fields = ('depth',)

    def validate(self, attrs):
        parent = attrs.get('parent', getattr(self.instance, 'parent', None))
        _validate_account_parent_cycle(self.instance, parent)
        return attrs

    @staticmethod
    def get_computed_direction(obj):
        """동적으로 계산된 거래 방향"""
        return obj.get_computed_direction()

    @staticmethod
    def get_computed_direction_display(obj):
        """동적으로 계산된 거래 방향의 표시 텍스트"""
        return obj.get_direction_display_computed()

    @staticmethod
    def get_children_count(obj):
        """하위 계정 수"""
        if hasattr(obj, 'children_count_annotated'):
            return obj.children_count_annotated
        return obj.children.filter(is_active=True).count()


class ProjectAccountSerializer(serializers.ModelSerializer):
    """프로젝트 계정 과목 시리얼라이저"""
    parent_name = serializers.CharField(source='parent.name', read_only=True)
    category_display = serializers.CharField(source='get_category_display', read_only=True)
    direction_display = serializers.CharField(source='get_direction_display', read_only=True)
    computed_direction = serializers.SerializerMethodField(read_only=True)
    computed_direction_display = serializers.SerializerMethodField(read_only=True)
    full_path = serializers.CharField(source='get_full_path', read_only=True)
    children_count = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = ProjectAccount
        fields = ('pk', 'code', 'name', 'description', 'parent', 'parent_name', 'depth', 'category', 'category_display',
                  'direction', 'direction_display', 'computed_direction', 'computed_direction_display',
                  'is_category_only', 'is_transfer_fee', 'is_active', 'order', 'is_payment',
                  'requires_contract', 'is_related_contractor', 'full_path', 'children_count')
        read_only_fields = ('depth',)

    def validate(self, attrs):
        parent = attrs.get('parent', getattr(self.instance, 'parent', None))
        _validate_account_parent_cycle(self.instance, parent)
        return attrs

    @staticmethod
    def get_computed_direction(obj):
        """동적으로 계산된 거래 방향"""
        return obj.get_computed_direction()

    @staticmethod
    def get_computed_direction_display(obj):
        """동적으로 계산된 거래 방향의 표시 텍스트"""
        return obj.get_direction_display_computed()

    @staticmethod
    def get_children_count(obj):
        """하위 계정 수"""
        if hasattr(obj, 'children_count_annotated'):
            return obj.children_count_annotated
        return obj.children.filter(is_active=True).count()


class AccountSearchResultSerializer(serializers.Serializer):
    """계정 검색 결과 시리얼라이저"""
    pk = serializers.IntegerField()
    code = serializers.CharField()
    name = serializers.CharField()
    full_path = serializers.CharField()
    computed_direction = serializers.CharField()
    computed_direction_display = serializers.CharField()
    is_category_only = serializers.BooleanField()
    is_parent_of_matches = serializers.BooleanField(default=False)
    match_reason = serializers.CharField(default='직접 매치')

    # ProjectAccount 전용 필드
    is_payment = serializers.BooleanField(required=False)
    requires_contract = serializers.BooleanField(required=False)
    is_related_contractor = serializers.BooleanField(required=False)


# ============================================
# Affiliate Serializers
# ============================================

class AffiliateSerializer(serializers.ModelSerializer):
    """관계회사/프로젝트 시리얼라이저"""
    sort_display = serializers.CharField(source='get_sort_display', read_only=True)
    company_name = serializers.CharField(source='company.name', read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True)

    class Meta:
        model = Affiliate
        fields = ('pk', 'sort', 'sort_display',
                  'company', 'company_name',
                  'project', 'project_name',
                  'description',
                  'created_at', 'updated_at')
        read_only_fields = ('created_at', 'updated_at')

    def validate(self, attrs):
        sort = attrs.get('sort', getattr(self.instance, 'sort', None))
        company = attrs.get('company', getattr(self.instance, 'company', None))
        project = attrs.get('project', getattr(self.instance, 'project', None))

        if sort == 'company':
            if not company:
                raise serializers.ValidationError({'company': '관계 회사 구분일 경우 회사를 선택해야 합니다.'})
            if project:
                raise serializers.ValidationError({'project': '관계 회사 구분일 경우 프로젝트를 선택할 수 없습니다.'})
        elif sort == 'project':
            if not project:
                raise serializers.ValidationError({'project': '관련 프로젝트 구분일 경우 프로젝트를 선택해야 합니다.'})
            if company:
                raise serializers.ValidationError({'company': '관련 프로젝트 구분일 경우 회사를 선택할 수 없습니다.'})
        return attrs


# ============================================
# Accounting Entry Serializers
# ============================================

class CompanyAccountingEntrySerializer(serializers.ModelSerializer):
    """본사 회계 분개 시리얼라이저"""
    sort = serializers.SerializerMethodField(read_only=True)
    sort_name = serializers.CharField(source='sort.name', read_only=True)
    account_name = serializers.CharField(source='account.name', read_only=True)
    account_code = serializers.CharField(source='account.code', read_only=True)
    account_full_path = serializers.CharField(source='account.get_full_path', read_only=True)
    affiliate_display = serializers.SerializerMethodField(read_only=True)
    evidence_type_display = serializers.CharField(source='get_evidence_type_display', read_only=True)

    class Meta:
        model = CompanyAccountingEntry
        fields = ('pk', 'transaction_id', 'company',
                  'sort', 'sort_name',
                  'account', 'account_name', 'account_code', 'account_full_path',
                  'affiliate', 'affiliate_display',
                  'amount', 'trader', 'evidence_type', 'evidence_type_display',
                  'created_at', 'updated_at')
        read_only_fields = ('created_at', 'updated_at')

    def validate(self, attrs):
        if self.instance is not None:
            if 'company' in attrs and attrs['company'] != self.instance.company:
                raise serializers.ValidationError({'company': '기존 회계 분개의 회사는 변경할 수 없습니다.'})
            if 'transaction_id' in attrs and attrs['transaction_id'] != self.instance.transaction_id:
                raise serializers.ValidationError({'transaction_id': '기존 회계 분개의 거래 ID는 변경할 수 없습니다.'})
        return attrs

    @staticmethod
    def get_sort(obj):
        """BankTransaction의 sort ID 반환"""
        transaction = obj.related_transaction
        return transaction.sort_id if transaction else None

    @staticmethod
    def get_affiliate_display(obj):
        """관계회사/프로젝트 표시"""
        if obj.affiliate:
            return str(obj.affiliate)
        return None


class ProjectAccountingEntrySerializer(serializers.ModelSerializer):
    """프로젝트 회계 분개 시리얼라이저"""
    sort = serializers.SerializerMethodField(read_only=True)
    sort_name = serializers.CharField(source='sort.name', read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True)
    account_name = serializers.CharField(source='account.name', read_only=True)
    account_code = serializers.CharField(source='account.code', read_only=True)
    account_full_path = serializers.CharField(source='account.get_full_path', read_only=True)
    contract_display = serializers.SerializerMethodField(read_only=True)
    contractor_display = serializers.SerializerMethodField(read_only=True)
    evidence_type_display = serializers.CharField(source='get_evidence_type_display', read_only=True)
    contract_payment = serializers.SerializerMethodField(read_only=True)
    is_payment = serializers.BooleanField(source='account.is_payment', read_only=True)

    class Meta:
        model = ProjectAccountingEntry
        fields = ('pk', 'transaction_id', 'project', 'project_name', 'sort', 'sort_name',
                  'account', 'account_name', 'account_code', 'account_full_path', 'is_payment', 'contract',
                  'contract_display', 'contractor', 'contractor_display', 'amount', 'trader',
                  'evidence_type', 'evidence_type_display', 'contract_payment', 'created_at', 'updated_at')
        read_only_fields = ('created_at', 'updated_at')

    def validate(self, attrs):
        instance = self.instance
        if instance is not None:
            if 'project' in attrs and attrs['project'] != instance.project:
                raise serializers.ValidationError({'project': '기존 회계 분개의 프로젝트는 변경할 수 없습니다.'})
            if 'transaction_id' in attrs and attrs['transaction_id'] != instance.transaction_id:
                raise serializers.ValidationError({'transaction_id': '기존 회계 분개의 거래 ID는 변경할 수 없습니다.'})

        project = attrs.get('project', instance.project if instance else None)
        tx_id = attrs.get('transaction_id', instance.transaction_id if instance else None)
        account = attrs.get('account', instance.account if instance else None)
        contract = attrs.get('contract', instance.contract if instance else None)
        contractor = attrs.get('contractor', instance.contractor if instance else None)
        amount = attrs.get('amount', instance.amount if instance else None)

        if contract and project and contract.project_id != project.pk:
            raise serializers.ValidationError({'contract': '분개의 프로젝트와 계약의 프로젝트가 일치하지 않습니다.'})
        if contractor and contract and contractor.contract_id != contract.pk:
            raise serializers.ValidationError({'contractor': '계약자와 계약 정보가 일치하지 않습니다.'})
        elif contractor and not contract and project:
            if contractor.contract_id and contractor.contract.project_id != project.pk:
                raise serializers.ValidationError({'contractor': '계약자의 프로젝트와 분개 프로젝트가 일치하지 않습니다.'})

        tx = None
        sort_dir = None
        if tx_id:
            tx = ProjectBankTransaction.objects.select_related('sort').filter(transaction_id=tx_id).first()
            sort_dir = get_bank_sort_direction(tx.sort) if (tx and tx.sort_id) else None
            if account and account.is_payment and sort_dir == 'withdraw':
                raise serializers.ValidationError({'account': '출금 거래에는 공급대금 계정을 사용할 수 없습니다.'})

        if contract and account and account.is_payment and amount and (tx is None or sort_dir != 'withdraw'):
            contract_price = getattr(contract, 'contractprice', None)
            if contract_price and contract_price.price:
                paid_qs = ContractPayment.objects.valid_payments().filter(contract_id=contract.pk)
                if instance is not None:
                    paid_qs = paid_qs.exclude(pk=getattr(getattr(instance, 'contract_payment', None), 'pk', None))
                already_paid = paid_qs.aggregate(total=Sum('accounting_entry__amount'))['total'] or 0
                remaining = contract_price.price - already_paid
                if amount > remaining:
                    raise serializers.ValidationError({
                        'amount': (
                            f'수납 금액({amount:,}원)이 해당 계약의 잔여 미납액({remaining:,}원)을 초과합니다.'
                        )
                    })

        return attrs

    @staticmethod
    def get_sort(obj):
        """BankTransaction의 sort ID 반환"""
        transaction = obj.related_transaction
        return transaction.sort_id if transaction else None

    @staticmethod
    def get_contract_display(obj):
        """계약건 표시"""
        if obj.contract and hasattr(obj.contract, 'contractor'):
            return str(obj.contract.contractor)
        return None

    @staticmethod
    def get_contractor_display(obj):
        """계약자 표시"""
        if obj.contractor:
            return str(obj.contractor)
        return None

    @staticmethod
    def get_contract_payment(obj):
        """연관된 계약 결제 정보 (있는 경우)"""
        if hasattr(obj, 'contract_payment'):
            cp = obj.contract_payment
            return {
                'pk': cp.pk,
                'contract': cp.contract_id,
                'contract_serial': cp.contract.serial_number if cp.contract else None,
                'installment_order': cp.installment_order_id,
            }
        return None


# ============================================
# Bank Transaction Serializers
# ============================================

class CompanyBankTransactionSerializer(serializers.ModelSerializer):
    """본사 은행 거래 시리얼라이저"""
    bank_account_name = serializers.CharField(source='bank_account.alias_name', read_only=True)
    sort_name = serializers.CharField(source='sort.name', read_only=True)
    creator_name = serializers.CharField(source='creator.username', read_only=True)
    is_balanced = serializers.ReadOnlyField()
    accounting_entries = serializers.SerializerMethodField()

    class Meta:
        model = CompanyBankTransaction
        fields = ('pk', 'transaction_id', 'company', 'bank_account', 'bank_account_name',
                  'deal_date', 'amount', 'sort', 'sort_name',
                  'content', 'note', 'creator', 'creator_name', 'created_at', 'updated_at',
                  'is_balanced', 'accounting_entries')
        read_only_fields = ('transaction_id', 'creator', 'created_at', 'updated_at')

    def validate(self, attrs):
        if self.instance is not None and 'company' in attrs and attrs['company'] != self.instance.company:
            raise serializers.ValidationError({'company': '기존 거래의 회사는 변경할 수 없습니다.'})
        return attrs

    @staticmethod
    def get_accounting_entries(obj):
        """prefetched_accounting_entries가 있으면 캐시를 사용하여 N+1 방지"""
        if hasattr(obj, 'prefetched_accounting_entries'):
            entries = obj.prefetched_accounting_entries
        else:
            entries = obj.accounting_entries
        return CompanyAccountingEntrySerializer(entries, many=True).data


class ProjectBankTransactionSerializer(serializers.ModelSerializer):
    """프로젝트 은행 거래 시리얼라이저"""
    bank_account_name = serializers.CharField(source='bank_account.alias_name', read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True)
    sort_name = serializers.CharField(source='sort.name', read_only=True)
    creator_name = serializers.CharField(source='creator.username', read_only=True)
    is_balanced = serializers.ReadOnlyField()
    accounting_entries = serializers.SerializerMethodField()

    class Meta:
        model = ProjectBankTransaction
        fields = ('pk', 'transaction_id', 'project', 'project_name', 'bank_account',
                  'bank_account_name', 'deal_date', 'amount', 'sort', 'sort_name',
                  'content', 'note',
                  'creator', 'creator_name', 'created_at', 'updated_at',
                  'is_balanced', 'accounting_entries')
        read_only_fields = ('transaction_id', 'creator', 'created_at', 'updated_at')

    def validate(self, attrs):
        if self.instance is not None and 'project' in attrs and attrs['project'] != self.instance.project:
            raise serializers.ValidationError({'project': '기존 거래의 프로젝트는 변경할 수 없습니다.'})
        return attrs

    @staticmethod
    def get_accounting_entries(obj):
        """prefetched_accounting_entries가 있으면 캐시를 사용하여 N+1 방지"""
        if hasattr(obj, 'prefetched_accounting_entries'):
            entries = obj.prefetched_accounting_entries
        else:
            entries = obj.accounting_entries
        return ProjectAccountingEntrySerializer(entries, many=True).data


# ============================================
# Composite Serializers for Transaction Creation
# ============================================

class CompanyAccountingEntryInputSerializer(serializers.Serializer):
    """본사 회계분개 입력 시리얼라이저 (PATCH 지원을 위해 모든 필드를 optional로 변경)"""
    pk = serializers.IntegerField(required=False, allow_null=True)
    account = serializers.IntegerField(required=False)
    amount = serializers.IntegerField(required=False)
    trader = serializers.CharField(max_length=50, required=False, allow_blank=True)
    evidence_type = serializers.ChoiceField(choices=['0', '1', '2', '3', '4', '5', '6'], required=False,
                                            allow_null=True, allow_blank=True)
    affiliate = serializers.IntegerField(required=False, allow_null=True)


class CompanyCompositeTransactionSerializer(serializers.Serializer):
    """
    본사 복합 거래 시리얼라이저

    은행 거래와 여러 회계 분개를 한 번에 생성/수정합니다.
    프론트엔드 거래 관리 UI에서 사용합니다.
    """
    # Bank Transaction 필드
    company = serializers.IntegerField()
    bank_account = serializers.IntegerField()
    deal_date = serializers.DateField()
    sort = serializers.IntegerField(help_text='거래구분 ID (1=입금, 2=출금)')
    amount = serializers.IntegerField()
    content = serializers.CharField(max_length=100)
    note = serializers.CharField(required=False, allow_blank=True, default='')

    # Accounting Entries 필드 (배열)
    accounting_entries = CompanyAccountingEntryInputSerializer(many=True)

    def validate(self, attrs):
        """
        회계 분개 금액 합계 및 본사 마감/테넌트 무결성 검증.
        """
        instance = self.instance
        is_update = instance is not None

        if is_update and 'company' in attrs and attrs['company'] != instance.company_id:
            raise serializers.ValidationError({'company': '기존 거래의 회사는 변경할 수 없습니다.'})

        company_id = instance.company_id if is_update else attrs.get('company')
        entries_data = attrs.get('accounting_entries')
        incoming_entries = entries_data or []

        if 'bank_account' in attrs:
            ba_id = attrs['bank_account']
            ba = CompanyBankAccount.objects.filter(pk=ba_id).first()
            if ba is None:
                raise serializers.ValidationError({'bank_account': f'존재하지 않는 계좌(#{ba_id})입니다.'})
            if company_id and ba.company_id != company_id:
                raise serializers.ValidationError({'bank_account': '거래 계좌의 회사와 거래 회사가 일치하지 않습니다.'})
            if ba.inactive and (not is_update or ba_id != instance.bank_account_id):
                raise serializers.ValidationError({'bank_account': '비활성 계좌는 신규 거래에 사용할 수 없습니다.'})

        existing_entries_by_pk = {}
        if is_update:
            existing_entries_by_pk = {
                e.pk: e for e in CompanyAccountingEntry.objects.filter(
                    company_id=instance.company_id,
                    transaction_id=instance.transaction_id,
                ).select_related('account')
            }

        # 분개 PK/필수 필드/금액 양수 검증
        seen_pks = set()
        for entry_data in incoming_entries:
            pk = entry_data.get('pk')
            if pk is not None:
                if not is_update:
                    raise serializers.ValidationError({
                        'accounting_entries': '신규 거래 생성 시에는 분개 pk를 지정할 수 없습니다.'
                    })
                if pk in seen_pks:
                    raise serializers.ValidationError({
                        'accounting_entries': f'중복된 분개 pk(#{pk})가 포함되어 있습니다.'
                    })
                if pk not in existing_entries_by_pk:
                    raise serializers.ValidationError({
                        'accounting_entries': f'이 거래에 속하지 않거나 존재하지 않는 분개 pk(#{pk})입니다.'
                    })
                seen_pks.add(pk)
            else:
                if entry_data.get('account') is None:
                    raise serializers.ValidationError({
                        'accounting_entries': '신규 회계 분개에는 계정 과목(account)이 필수입니다.'
                    })
                if entry_data.get('amount') is None:
                    raise serializers.ValidationError({
                        'accounting_entries': '신규 회계 분개에는 금액(amount)이 필수입니다.'
                    })

            entry_amt = entry_data.get('amount')
            if entry_amt is not None and entry_amt <= 0:
                raise serializers.ValidationError({
                    'accounting_entries': '회계 분개 금액은 0보다 커야 합니다.'
                })

        # 정산 마감일 검증 (본사 보안 격리: work_manager 우회 금지, 대상 회사 스코프 hq.ledger.manage만 허용)
        try:
            if company_id:
                cal = CompanyLedgerCalculation.objects.get(company_id=company_id)
                if cal.calculated:
                    request = self.context.get('request')
                    user = request.user if request else None
                    has_manage_perm = has_company_ledger_manage_perm(user, company_id)

                    if not has_manage_perm:
                        is_only_account_changed = False
                        if is_update:
                            tx_changed = (
                                ('deal_date' in attrs and attrs['deal_date'] != instance.deal_date) or
                                ('amount' in attrs and attrs['amount'] != instance.amount) or
                                ('sort' in attrs and attrs['sort'] != instance.sort_id) or
                                ('bank_account' in attrs and attrs['bank_account'] != instance.bank_account_id) or
                                ('content' in attrs and attrs['content'] != instance.content) or
                                ('note' in attrs and attrs['note'] != instance.note)
                            )

                            entry_important_changed = False
                            entry_account_changed = False

                            for entry_data in incoming_entries:
                                pk = entry_data.get('pk')
                                existing_entry = existing_entries_by_pk.get(pk)
                                if existing_entry is None:
                                    entry_important_changed = True
                                    break
                                if (
                                    ('amount' in entry_data and entry_data['amount'] != existing_entry.amount) or
                                    ('trader' in entry_data and entry_data['trader'] != existing_entry.trader) or
                                    ('evidence_type' in entry_data and entry_data['evidence_type'] != existing_entry.evidence_type) or
                                    ('affiliate' in entry_data and entry_data['affiliate'] != existing_entry.affiliate_id)
                                ):
                                    entry_important_changed = True
                                if 'account' in entry_data and entry_data['account'] != existing_entry.account_id:
                                    entry_account_changed = True

                            if not self.partial and entries_data is not None:
                                if set(existing_entries_by_pk.keys()) - seen_pks:
                                    entry_important_changed = True

                            if not tx_changed and not entry_important_changed and entry_account_changed:
                                is_only_account_changed = True

                        if not is_only_account_changed:
                            deal_date = attrs.get('deal_date', instance.deal_date if instance else None)
                            if deal_date and deal_date <= cal.calculated:
                                raise serializers.ValidationError({
                                    'deal_date': f'정산 마감일({cal.calculated}) 이전 날짜로 거래를 생성하거나 수정할 수 없습니다.'
                                })
                            if instance and instance.deal_date <= cal.calculated:
                                raise serializers.ValidationError({
                                    'deal_date': f'정산 마감일({cal.calculated}) 이전의 기존 거래는 수정할 수 없습니다.'
                                })
        except CompanyLedgerCalculation.DoesNotExist:
            pass

        # 수정 요청일 경우, amount 관련 필드 변경 또는 PUT 분개 교체 시에만 합계 검증 수행
        should_check_balance = True
        if is_update:
            is_bank_amount_in_data = 'amount' in attrs
            is_entry_amount_in_data = bool(entries_data and any('amount' in entry for entry in entries_data))
            is_put_with_entries = (not self.partial) and (entries_data is not None)
            should_check_balance = is_bank_amount_in_data or is_entry_amount_in_data or is_put_with_entries

        # --- 합계 검증 로직 ---
        bank_amount = attrs.get('amount', instance.amount if is_update else None)
        if should_check_balance and bank_amount is not None:
            existing_amounts_map = {pk: e.amount for pk, e in existing_entries_by_pk.items()}
            final_entry_amounts = (
                dict(existing_amounts_map)
                if (is_update and (self.partial or entries_data is None))
                else {}
            )

            new_entry_total = 0
            for entry_data in incoming_entries:
                pk = entry_data.get('pk')
                amount = entry_data.get('amount')

                if pk is not None:
                    if amount is not None:
                        final_entry_amounts[pk] = amount
                    elif not self.partial and pk in existing_amounts_map:
                        final_entry_amounts[pk] = existing_amounts_map[pk]
                else:
                    if amount is not None:
                        new_entry_total += amount

            entries_total = sum(final_entry_amounts.values()) + new_entry_total

            if bank_amount != entries_total:
                raise serializers.ValidationError({
                    'accounting_entries': f'회계 분개 금액 총합({entries_total:,}원)이 은행 거래 금액({bank_amount:,}원)과 일치하지 않습니다.'
                })

        # 계정 및 관계회사 일괄 조회 (N+1 방지)
        account_ids_to_fetch = set()
        affiliate_ids_to_fetch = set()
        for entry_data in incoming_entries:
            pk = entry_data.get('pk')
            existing_entry = existing_entries_by_pk.get(pk) if pk else None
            acc_id = entry_data.get('account', existing_entry.account_id if existing_entry else None)
            aff_id = (
                entry_data.get('affiliate')
                if 'affiliate' in entry_data
                else (existing_entry.affiliate_id if existing_entry else None)
            )
            if acc_id:
                account_ids_to_fetch.add(acc_id)
            if aff_id:
                affiliate_ids_to_fetch.add(aff_id)

        accounts_by_id = CompanyAccount.objects.in_bulk(account_ids_to_fetch) if account_ids_to_fetch else {}
        affiliates_by_id = Affiliate.objects.in_bulk(affiliate_ids_to_fetch) if affiliate_ids_to_fetch else {}
        sort_value = attrs.get('sort', instance.sort_id if is_update else None)
        sort_dir = get_bank_sort_direction(
            instance.sort if (is_update and 'sort' not in attrs and instance.sort_id) else sort_value
        )

        for entry_data in incoming_entries:
            pk = entry_data.get('pk')
            existing_entry = existing_entries_by_pk.get(pk) if pk else None
            account_id = entry_data.get('account', existing_entry.account_id if existing_entry else None)
            affiliate_id = (
                entry_data.get('affiliate')
                if 'affiliate' in entry_data
                else (existing_entry.affiliate_id if existing_entry else None)
            )
            if affiliate_id and affiliate_id not in affiliates_by_id:
                raise serializers.ValidationError({
                    'accounting_entries': f'존재하지 않는 관계회사/프로젝트(#{affiliate_id})입니다.'
                })
            if account_id:
                account_obj = accounts_by_id.get(account_id)
                if account_obj is None:
                    raise serializers.ValidationError({
                        'accounting_entries': f'존재하지 않는 계정 과목(#{account_id})입니다.'
                    })
                if account_obj.is_category_only:
                    raise serializers.ValidationError({
                        'accounting_entries': f'"{account_obj.name}"는 분류 전용 계정이므로 거래에 사용할 수 없습니다.'
                    })
                account_changed = existing_entry is None or existing_entry.account_id != account_id
                if not account_obj.is_active and account_changed:
                    raise serializers.ValidationError({
                        'accounting_entries': f'"{account_obj.name}"는 비활성 계정이므로 사용할 수 없습니다.'
                    })
                if account_obj.direction and sort_dir and account_changed and account_obj.direction != sort_dir:
                    raise serializers.ValidationError({
                        'accounting_entries': f'"{account_obj.name}" 계정의 거래방향과 은행 거래 구분이 일치하지 않습니다.'
                    })
                if getattr(account_obj, 'requires_affiliate', False) and not affiliate_id:
                    raise serializers.ValidationError({
                        'accounting_entries': f'"{account_obj.name}" 계정은 관계회사/프로젝트 선택이 필수입니다.'
                    })

        return attrs

    @transaction.atomic(using='default')
    def create(self, validated_data, **kwargs):
        entries_data = validated_data.pop('accounting_entries')

        bank_tx = CompanyBankTransaction.objects.using('default').create(
            company_id=validated_data['company'],
            bank_account_id=validated_data['bank_account'],
            deal_date=validated_data['deal_date'],
            sort_id=validated_data['sort'],
            amount=validated_data['amount'],
            content=validated_data['content'],
            note=validated_data.get('note', ''),
            creator=validated_data.get('creator') or kwargs.get('creator'),
        )

        accounting_entries = []
        for entry_data in entries_data:
            accounting_entry = CompanyAccountingEntry.objects.using('default').create(
                transaction_id=bank_tx.transaction_id,
                company_id=validated_data['company'],
                account_id=entry_data['account'],
                trader=entry_data.get('trader', ''),
                amount=entry_data['amount'],
                evidence_type=entry_data.get('evidence_type'),
                affiliate_id=entry_data.get('affiliate'),
            )
            accounting_entry._related_transaction = bank_tx
            accounting_entries.append(accounting_entry)

        bank_tx.prefetched_accounting_entries = accounting_entries
        return {
            'bank_transaction': bank_tx,
            'accounting_entries': accounting_entries,
        }

    @transaction.atomic(using='default')
    def update(self, instance, validated_data):
        """기존 본사 거래 업데이트 (PUT/PATCH 구분, Master DB 강제 사용)"""
        entries_data = validated_data.pop('accounting_entries', None)

        request = self.context.get('request')
        if request and getattr(request, 'user', None) and request.user.is_authenticated:
            instance.updator = request.user
        instance.bank_account_id = validated_data.get('bank_account', instance.bank_account_id)
        instance.deal_date = validated_data.get('deal_date', instance.deal_date)
        instance.sort_id = validated_data.get('sort', instance.sort_id)
        instance.amount = validated_data.get('amount', instance.amount)
        instance.content = validated_data.get('content', instance.content)
        instance.note = validated_data.get('note', instance.note)
        instance.save(using='default')

        if entries_data is not None:
            existing_qs = CompanyAccountingEntry.objects.using('default').filter(
                company_id=instance.company_id,
                transaction_id=instance.transaction_id,
            )
            existing_pks = list(existing_qs.values_list('pk', flat=True))
            incoming_pks = {entry_data.get('pk') for entry_data in entries_data if entry_data.get('pk') is not None}

            if not self.partial:
                pks_to_delete = set(existing_pks) - incoming_pks
                if pks_to_delete:
                    CompanyAccountingEntry.objects.using('default').filter(pk__in=pks_to_delete).delete()

            for entry_data in entries_data:
                entry_pk = entry_data.get('pk')

                if entry_pk is not None:
                    try:
                        accounting_entry = CompanyAccountingEntry.objects.using('default').get(
                            pk=entry_pk,
                            company_id=instance.company_id,
                            transaction_id=instance.transaction_id,
                        )
                    except CompanyAccountingEntry.DoesNotExist:
                        raise serializers.ValidationError({
                            'accounting_entries': f'이 거래에 속하지 않는 분개(#{entry_pk})입니다.'
                        })
                    if 'account' in entry_data:
                        accounting_entry.account_id = entry_data['account']
                    if 'trader' in entry_data:
                        accounting_entry.trader = entry_data['trader']
                    if 'amount' in entry_data:
                        accounting_entry.amount = entry_data['amount']
                    if 'evidence_type' in entry_data:
                        accounting_entry.evidence_type = entry_data['evidence_type']
                    if 'affiliate' in entry_data:
                        accounting_entry.affiliate_id = entry_data['affiliate']

                    accounting_entry.save(using='default')
                else:
                    self._create_accounting_entry(instance, entry_data)

        accounting_entries = list(
            CompanyAccountingEntry.objects.using('default').filter(
                company_id=instance.company_id,
                transaction_id=instance.transaction_id,
            ).select_related(
                'company', 'account', 'account__parent', 'affiliate', 'affiliate__company', 'affiliate__project'
            )
        )
        for entry in accounting_entries:
            entry._related_transaction = instance
        instance.prefetched_accounting_entries = accounting_entries

        return {
            'bank_transaction': instance,
            'accounting_entries': accounting_entries,
        }

    @staticmethod
    def _create_accounting_entry(instance, entry_data):
        """회계분개 생성 헬퍼 메서드 (sort는 BankTransaction과 동기화)"""
        return CompanyAccountingEntry.objects.using('default').create(
            transaction_id=instance.transaction_id,
            company_id=instance.company_id,
            account_id=entry_data['account'],
            trader=entry_data.get('trader', ''),
            amount=entry_data['amount'],
            evidence_type=entry_data.get('evidence_type'),
            affiliate_id=entry_data.get('affiliate'),
        )


class ProjectAccountingEntryInputSerializer(serializers.Serializer):
    """프로젝트 회계분개 입력 시리얼라이저"""
    pk = serializers.IntegerField(required=False, allow_null=True)
    account = serializers.IntegerField(required=False, allow_null=True)
    amount = serializers.IntegerField(required=False, allow_null=True)
    trader = serializers.CharField(max_length=50, required=False, allow_blank=True)
    evidence_type = serializers.ChoiceField(choices=['0', '1', '2', '3', '4', '5', '6'], required=False,
                                            allow_null=True)

    # Contract Payment 필드 (선택적 - 이 회계분개가 계약 결제와 연결되는 경우)
    contract = serializers.IntegerField(required=False, allow_null=True)
    contractor = serializers.IntegerField(required=False, allow_null=True)
    installment_order = serializers.IntegerField(required=False, allow_null=True)


class ProjectCompositeTransactionSerializer(serializers.Serializer):
    """
    프로젝트 복합 거래 시리얼라이저

    은행 거래, 여러 회계 분개, 계약 결제를 한 번에 생성/수정합니다.
    프론트엔드 거래 관리 UI에서 사용합니다.
    """
    # Bank Transaction 필드
    project = serializers.IntegerField()
    bank_account = serializers.IntegerField()
    deal_date = serializers.DateField()
    amount = serializers.IntegerField()
    sort = serializers.IntegerField(help_text='거래구분 ID (1=입금, 2=출금)')
    content = serializers.CharField(max_length=100)
    note = serializers.CharField(required=False, allow_blank=True, default='')

    # Accounting Entries 필드 (배열)
    accounting_entries = ProjectAccountingEntryInputSerializer(many=True)

    @staticmethod
    def _validate_contract_overpayments(contract_payment_totals, contract_objs_by_id=None, exclude_tx_id=None, lock_contracts=False):
        """수납 금액 총합이 계약 잔여 미납액을 초과하지 않는지 검증 (atomic 내에서는 select_for_update 적용)"""
        if not contract_payment_totals:
            return
        from contract.models import Contract
        contract_ids = list(contract_payment_totals.keys())
        if lock_contracts:
            list(
                Contract.objects.using('default')
                .select_for_update()
                .filter(pk__in=contract_ids)
                .values_list('pk', flat=True)
            )
        fetched = Contract.objects.using('default').select_related('contractprice').in_bulk(contract_ids)

        for contract_id, tx_contract_amount in contract_payment_totals.items():
            contract_obj = fetched.get(contract_id) or (contract_objs_by_id or {}).get(contract_id)
            if contract_obj is None:
                continue
            contract_price = getattr(contract_obj, 'contractprice', None)
            if contract_price and contract_price.price:
                total_price = contract_price.price
                paid_qs = ContractPayment.objects.using('default').valid_payments().filter(
                    contract_id=contract_id
                )
                if exclude_tx_id:
                    paid_qs = paid_qs.exclude(accounting_entry__transaction_id=exclude_tx_id)
                already_paid = paid_qs.aggregate(total=Sum('accounting_entry__amount'))['total'] or 0
                remaining = total_price - already_paid
                if tx_contract_amount > remaining:
                    raise serializers.ValidationError({
                        'accounting_entries': (
                            f'수납 금액({tx_contract_amount:,}원)이 해당 계약의 잔여 미납액'
                            f'({remaining:,}원)을 초과합니다. '
                            f'(계약 총액: {total_price:,}원, 기수납: {already_paid:,}원)'
                        )
                    })

    def validate(self, attrs):
        """
        회계 분개 금액 합계, 프로젝트 마감/테넌트 무결성, 계약/계약자/수납차수 및 초과납부 검증.
        """
        instance = self.instance
        is_update = instance is not None

        if is_update and 'project' in attrs and attrs['project'] != instance.project_id:
            raise serializers.ValidationError({'project': '기존 거래의 프로젝트는 변경할 수 없습니다.'})

        project_id = instance.project_id if is_update else attrs.get('project')
        sort_value = attrs.get('sort', instance.sort_id if is_update else None)
        sort_dir = get_bank_sort_direction(
            instance.sort if (is_update and 'sort' not in attrs and instance.sort_id) else sort_value
        )
        entries_data = attrs.get('accounting_entries')
        incoming_entries = entries_data or []

        if 'bank_account' in attrs:
            ba_id = attrs['bank_account']
            ba = ProjectBankAccount.objects.filter(pk=ba_id).first()
            if ba is None:
                raise serializers.ValidationError({'bank_account': f'존재하지 않는 계좌(#{ba_id})입니다.'})
            if project_id and ba.project_id != project_id:
                raise serializers.ValidationError({'bank_account': '거래 계좌의 프로젝트와 거래 프로젝트가 일치하지 않습니다.'})
            if ba.inactive and (not is_update or ba_id != instance.bank_account_id):
                raise serializers.ValidationError({'bank_account': '비활성 계좌는 신규 거래에 사용할 수 없습니다.'})

        existing_entries_by_pk = {}
        if is_update:
            existing_entries_by_pk = {
                e.pk: e for e in ProjectAccountingEntry.objects.filter(
                    project_id=instance.project_id,
                    transaction_id=instance.transaction_id,
                ).select_related('account', 'contract_payment')
            }

        # 분개 PK/필수 필드/금액 양수 검증
        seen_pks = set()
        for entry_data in incoming_entries:
            pk = entry_data.get('pk')
            if pk is not None:
                if not is_update:
                    raise serializers.ValidationError({
                        'accounting_entries': '신규 거래 생성 시에는 분개 pk를 지정할 수 없습니다.'
                    })
                if pk in seen_pks:
                    raise serializers.ValidationError({
                        'accounting_entries': f'중복된 분개 pk(#{pk})가 포함되어 있습니다.'
                    })
                if pk not in existing_entries_by_pk:
                    raise serializers.ValidationError({
                        'accounting_entries': f'이 거래에 속하지 않거나 존재하지 않는 분개 pk(#{pk})입니다.'
                    })
                seen_pks.add(pk)
            else:
                if entry_data.get('account') is None:
                    raise serializers.ValidationError({
                        'accounting_entries': '신규 회계 분개에는 계정 과목(account)이 필수입니다.'
                    })
                if entry_data.get('amount') is None:
                    raise serializers.ValidationError({
                        'accounting_entries': '신규 회계 분개에는 금액(amount)이 필수입니다.'
                    })

            entry_amt = entry_data.get('amount')
            if entry_amt is not None and entry_amt <= 0:
                raise serializers.ValidationError({
                    'accounting_entries': '회계 분개 금액은 0보다 커야 합니다.'
                })

        # 계정/계약/계약자/수납차수 일괄 조회 (N+1 방지)
        account_ids_to_fetch = set()
        contract_ids_to_fetch = set()
        contractor_ids_to_fetch = set()
        inst_order_ids_to_fetch = set()
        for entry_data in incoming_entries:
            pk = entry_data.get('pk')
            existing_entry = existing_entries_by_pk.get(pk) if pk else None
            acc_id = entry_data.get('account', existing_entry.account_id if existing_entry else None)
            c_id = (
                entry_data.get('contract')
                if 'contract' in entry_data
                else (existing_entry.contract_id if existing_entry else None)
            )
            cr_id = (
                entry_data.get('contractor')
                if 'contractor' in entry_data
                else (existing_entry.contractor_id if existing_entry else None)
            )
            io_id = entry_data.get('installment_order')
            if acc_id:
                account_ids_to_fetch.add(acc_id)
            if c_id:
                contract_ids_to_fetch.add(c_id)
            if cr_id:
                contractor_ids_to_fetch.add(cr_id)
            if io_id:
                inst_order_ids_to_fetch.add(io_id)

        from contract.models import Contract, Contractor
        accounts_by_id = ProjectAccount.objects.in_bulk(account_ids_to_fetch) if account_ids_to_fetch else {}
        contract_objs_by_id = (
            Contract.objects.select_related('contractprice').in_bulk(contract_ids_to_fetch)
            if contract_ids_to_fetch else {}
        )
        contractors_by_id = (
            Contractor.objects.select_related('contract').in_bulk(contractor_ids_to_fetch)
            if contractor_ids_to_fetch else {}
        )
        inst_orders_by_id = (
            InstallmentPaymentOrder.objects.in_bulk(inst_order_ids_to_fetch)
            if inst_order_ids_to_fetch else {}
        )

        # 정산 마감일 검증
        try:
            if project_id:
                cal = ProjectLedgerCalculation.objects.get(project_id=project_id)
                if cal.calculated:
                    request = self.context.get('request')
                    user = request.user if request else None
                    has_manage_perm = False
                    if user and user.is_authenticated:
                        if user.is_superuser or getattr(user, 'work_manager', False):
                            has_manage_perm = True
                        else:
                            try:
                                from project.models import Project
                                prj = Project.objects.select_related('issue_project').get(pk=project_id)
                                if hasattr(prj, 'issue_project') and prj.issue_project:
                                    user_perms = set(prj.issue_project.get_user_permissions(user))
                                    if 'ledger.manage' in user_perms:
                                        has_manage_perm = True
                            except Exception:
                                pass

                    if not has_manage_perm:
                        is_only_account_changed = False
                        if is_update:
                            tx_changed = (
                                ('deal_date' in attrs and attrs['deal_date'] != instance.deal_date) or
                                ('amount' in attrs and attrs['amount'] != instance.amount) or
                                ('sort' in attrs and attrs['sort'] != instance.sort_id) or
                                ('bank_account' in attrs and attrs['bank_account'] != instance.bank_account_id) or
                                ('content' in attrs and attrs['content'] != instance.content) or
                                ('note' in attrs and attrs['note'] != instance.note)
                            )

                            entry_important_changed = False
                            entry_account_changed = False

                            for entry_data in incoming_entries:
                                pk = entry_data.get('pk')
                                existing_entry = existing_entries_by_pk.get(pk)
                                if existing_entry is None:
                                    entry_important_changed = True
                                    break
                                if (
                                    ('amount' in entry_data and entry_data['amount'] != existing_entry.amount) or
                                    ('trader' in entry_data and entry_data['trader'] != existing_entry.trader) or
                                    ('evidence_type' in entry_data and entry_data['evidence_type'] != existing_entry.evidence_type) or
                                    ('contract' in entry_data and entry_data['contract'] != existing_entry.contract_id) or
                                    ('contractor' in entry_data and entry_data['contractor'] != existing_entry.contractor_id) or
                                    ('installment_order' in entry_data and entry_data['installment_order'] != (
                                        existing_entry.contract_payment.installment_order_id if hasattr(
                                            existing_entry, 'contract_payment') else None))
                                ):
                                    entry_important_changed = True
                                if 'account' in entry_data and entry_data['account'] != existing_entry.account_id:
                                    # 마감 기간 내 일반<->공급대금 계정 전환으로 수납 실적이 바뀌는 행위 차단
                                    new_acc_obj = accounts_by_id.get(entry_data['account'])
                                    if new_acc_obj and existing_entry.account and new_acc_obj.is_payment != existing_entry.account.is_payment:
                                        entry_important_changed = True
                                    else:
                                        entry_account_changed = True

                            if not self.partial and entries_data is not None:
                                if set(existing_entries_by_pk.keys()) - seen_pks:
                                    entry_important_changed = True

                            if not tx_changed and not entry_important_changed and entry_account_changed:
                                is_only_account_changed = True

                        if not is_only_account_changed:
                            deal_date = attrs.get('deal_date', instance.deal_date if instance else None)
                            if deal_date and deal_date <= cal.calculated:
                                raise serializers.ValidationError({
                                    'deal_date': f'정산 마감일({cal.calculated}) 이전 날짜로 거래를 생성하거나 수정할 수 없습니다.'
                                })
                            if instance and instance.deal_date <= cal.calculated:
                                raise serializers.ValidationError({
                                    'deal_date': f'정산 마감일({cal.calculated}) 이전의 기존 거래는 수정할 수 없습니다.'
                                })
        except ProjectLedgerCalculation.DoesNotExist:
            pass

        # 수정 요청일 경우, amount 관련 필드 변경 또는 PUT 분개 교체 시에만 합계 검증 수행
        should_check_balance = True
        if is_update:
            is_bank_amount_in_data = 'amount' in attrs
            is_entry_amount_in_data = bool(entries_data and any('amount' in entry for entry in entries_data))
            is_put_with_entries = (not self.partial) and (entries_data is not None)
            should_check_balance = is_bank_amount_in_data or is_entry_amount_in_data or is_put_with_entries

        # --- 합계 검증 로직 ---
        bank_amount = attrs.get('amount', instance.amount if is_update else None)
        if should_check_balance and bank_amount is not None:
            existing_amounts_map = {pk: e.amount for pk, e in existing_entries_by_pk.items()}
            final_entry_amounts = (
                dict(existing_amounts_map)
                if (is_update and (self.partial or entries_data is None))
                else {}
            )

            new_entry_total = 0
            for entry_data in incoming_entries:
                pk = entry_data.get('pk')
                amount = entry_data.get('amount')

                if pk is not None:
                    if amount is not None:
                        final_entry_amounts[pk] = amount
                    elif not self.partial and pk in existing_amounts_map:
                        final_entry_amounts[pk] = existing_amounts_map[pk]
                else:
                    if amount is not None:
                        new_entry_total += amount

            entries_total = sum(final_entry_amounts.values()) + new_entry_total

            if bank_amount != entries_total:
                raise serializers.ValidationError({
                    'accounting_entries': f'회계 분개 금액 총합({entries_total:,}원)이 은행 거래 금액({bank_amount:,}원)과 일치하지 않습니다.'
                })

        # 개별 분개 정합성 + 초과납부 총합 계산
        contract_payment_totals = {}
        for entry_data in incoming_entries:
            pk = entry_data.get('pk')
            existing_entry = existing_entries_by_pk.get(pk) if pk else None
            account_id = entry_data.get('account', existing_entry.account_id if existing_entry else None)
            account_obj = accounts_by_id.get(account_id) if account_id else None
            if account_id:
                if account_obj is None:
                    raise serializers.ValidationError({
                        'accounting_entries': f'존재하지 않는 계정 과목(#{account_id})입니다.'
                    })
                if account_obj.is_category_only:
                    raise serializers.ValidationError({
                        'accounting_entries': f'"{account_obj.name}"는 분류 전용 계정이므로 거래에 사용할 수 없습니다.'
                    })
                account_changed = existing_entry is None or existing_entry.account_id != account_id
                if not account_obj.is_active and account_changed:
                    raise serializers.ValidationError({
                        'accounting_entries': f'"{account_obj.name}"는 비활성 계정이므로 사용할 수 없습니다.'
                    })
                if account_obj.is_payment and sort_dir == 'withdraw':
                    raise serializers.ValidationError({
                        'accounting_entries': '출금 거래에는 공급대금 계정을 사용할 수 없습니다.'
                    })
                if account_obj.direction and sort_dir and account_changed and account_obj.direction != sort_dir:
                    raise serializers.ValidationError({
                        'accounting_entries': f'"{account_obj.name}" 계정의 거래방향과 은행 거래 구분이 일치하지 않습니다.'
                    })

            contract_id = (
                entry_data.get('contract')
                if 'contract' in entry_data
                else (existing_entry.contract_id if existing_entry else None)
            )
            contractor_id = (
                entry_data.get('contractor')
                if 'contractor' in entry_data
                else (existing_entry.contractor_id if existing_entry else None)
            )
            inst_order_id = entry_data.get('installment_order')

            if inst_order_id:
                inst_order = inst_orders_by_id.get(inst_order_id)
                if inst_order is None:
                    raise serializers.ValidationError({
                        'accounting_entries': f'존재하지 않는 납부 회차(#{inst_order_id})입니다.'
                    })
                if project_id and inst_order.project_id != project_id:
                    raise serializers.ValidationError({
                        'accounting_entries': f'지정된 납부 회차(#{inst_order_id})의 프로젝트가 일치하지 않습니다.'
                    })

            if contract_id:
                contract_obj = contract_objs_by_id.get(contract_id)
                if contract_obj is None:
                    raise serializers.ValidationError({
                        'accounting_entries': f'존재하지 않는 공급계약(#{contract_id})입니다.'
                    })
                if project_id and contract_obj.project_id != project_id:
                    raise serializers.ValidationError({
                        'accounting_entries': f'지정된 계약(#{contract_id})의 프로젝트가 현재 거래의 프로젝트(#{project_id})와 일치하지 않습니다.'
                    })

            if contractor_id:
                contractor_obj = contractors_by_id.get(contractor_id)
                if contractor_obj is None:
                    raise serializers.ValidationError({
                        'accounting_entries': f'존재하지 않는 계약자(#{contractor_id})입니다.'
                    })
                if contract_id and contractor_obj.contract_id and contractor_obj.contract_id != contract_id:
                    raise serializers.ValidationError({
                        'accounting_entries': '계약자와 계약 정보가 일치하지 않습니다.'
                    })
                if not contract_id and project_id and contractor_obj.contract_id:
                    if contractor_obj.contract.project_id != project_id:
                        raise serializers.ValidationError({
                            'accounting_entries': '계약자의 프로젝트와 거래 프로젝트가 일치하지 않습니다.'
                        })

            if contract_id:
                entry_amount = entry_data.get('amount', existing_entry.amount if existing_entry else 0) or 0
                is_payment_account = bool(account_obj and account_obj.is_payment)
                if sort_dir != 'withdraw' and is_payment_account and entry_amount > 0:
                    contract_payment_totals[contract_id] = contract_payment_totals.get(contract_id, 0) + entry_amount

        # PATCH 등에서 기존 유지되는 수납 분개 중 sort=2 변경 또는 합산 포함 검사
        if is_update and (self.partial or entries_data is None):
            for existing_pk, existing_entry in existing_entries_by_pk.items():
                if entries_data is not None and existing_pk in seen_pks:
                    continue
                if sort_dir == 'withdraw' and existing_entry.account and existing_entry.account.is_payment:
                    raise serializers.ValidationError({
                        'accounting_entries': '공급대금 분개가 포함된 거래는 출금으로 변경할 수 없습니다.'
                    })
                c_id = existing_entry.contract_id
                if (
                    c_id and c_id in contract_payment_totals
                    and sort_dir != 'withdraw'
                    and existing_entry.account
                    and existing_entry.account.is_payment
                    and (existing_entry.amount or 0) > 0
                ):
                    contract_payment_totals[c_id] += existing_entry.amount

        self._validate_contract_overpayments(
            contract_payment_totals,
            contract_objs_by_id=contract_objs_by_id,
            exclude_tx_id=instance.transaction_id if is_update else None,
            lock_contracts=False,
        )

        return attrs

    @transaction.atomic(using='default')
    def create(self, validated_data, **kwargs):
        entries_data = validated_data.pop('accounting_entries')

        # 동시 초과납부 방지를 위해 atomic 내에서 Contract 행 락(select_for_update) 후 재검증
        contract_totals = {}
        acc_ids = {e['account'] for e in entries_data if e.get('account')}
        accounts_map = ProjectAccount.objects.using('default').in_bulk(acc_ids) if acc_ids else {}
        if get_bank_sort_direction(validated_data['sort']) != 'withdraw':
            for e in entries_data:
                c_id = e.get('contract')
                acc = accounts_map.get(e.get('account'))
                if c_id and acc and acc.is_payment and (e.get('amount') or 0) > 0:
                    contract_totals[c_id] = contract_totals.get(c_id, 0) + e['amount']
        if contract_totals:
            self._validate_contract_overpayments(contract_totals, lock_contracts=True)

        bank_tx = ProjectBankTransaction.objects.using('default').create(
            project_id=validated_data['project'],
            bank_account_id=validated_data['bank_account'],
            deal_date=validated_data['deal_date'],
            amount=validated_data['amount'],
            sort_id=validated_data['sort'],
            content=validated_data['content'],
            note=validated_data.get('note', ''),
            creator=validated_data.get('creator') or kwargs.get('creator'),
        )

        accounting_entries = []
        for entry_data in entries_data:
            accounting_entry = ProjectAccountingEntry.objects.using('default').create(
                transaction_id=bank_tx.transaction_id,
                project_id=validated_data['project'],
                account_id=entry_data['account'],
                contract_id=entry_data.get('contract'),
                contractor_id=entry_data.get('contractor'),
                amount=entry_data['amount'],
                trader=entry_data.get('trader', ''),
                evidence_type=entry_data.get('evidence_type'),
            )

            if 'installment_order' in entry_data:
                self._update_contract_payment_installment(
                    accounting_entry, entry_data['installment_order'], bank_tx.deal_date
                )

            accounting_entry._related_transaction = bank_tx
            accounting_entries.append(accounting_entry)

        bank_tx.prefetched_accounting_entries = accounting_entries
        return {
            'bank_transaction': bank_tx,
            'accounting_entries': accounting_entries,
        }

    @transaction.atomic(using='default')
    def update(self, instance, validated_data):
        """기존 프로젝트 거래 업데이트 (PUT/PATCH 구분, Master DB + Contract 락 강제)"""
        entries_data = validated_data.pop('accounting_entries', None)

        request = self.context.get('request')
        if request and getattr(request, 'user', None) and request.user.is_authenticated:
            instance.updator = request.user
        instance.bank_account_id = validated_data.get('bank_account', instance.bank_account_id)
        instance.deal_date = validated_data.get('deal_date', instance.deal_date)
        instance.sort_id = validated_data.get('sort', instance.sort_id)
        instance.amount = validated_data.get('amount', instance.amount)
        instance.content = validated_data.get('content', instance.content)
        instance.note = validated_data.get('note', instance.note)
        instance.save(using='default')

        if entries_data is not None:
            existing_entries = ProjectAccountingEntry.objects.using('default').filter(
                project_id=instance.project_id,
                transaction_id=instance.transaction_id,
            ).select_related('account')

            update_entry_pks = [entry_data.get('pk') for entry_data in entries_data if entry_data.get('pk') is not None]

            if not self.partial:
                entries_to_delete = existing_entries.exclude(id__in=update_entry_pks)
                for entry in entries_to_delete:
                    entry.delete(using='default')

            for entry_data in entries_data:
                entry_pk = entry_data.get('pk')

                if entry_pk is not None:
                    try:
                        accounting_entry = ProjectAccountingEntry.objects.using('default').get(
                            pk=entry_pk,
                            project_id=instance.project_id,
                            transaction_id=instance.transaction_id,
                        )
                    except ProjectAccountingEntry.DoesNotExist:
                        raise serializers.ValidationError({
                            'accounting_entries': f'이 거래에 속하지 않는 분개(#{entry_pk})입니다.'
                        })

                    if 'account' in entry_data:
                        accounting_entry.account_id = entry_data['account']
                    if 'amount' in entry_data:
                        accounting_entry.amount = entry_data['amount']
                    if 'trader' in entry_data:
                        accounting_entry.trader = entry_data['trader']
                    if 'evidence_type' in entry_data:
                        accounting_entry.evidence_type = entry_data['evidence_type']
                    if 'contract' in entry_data:
                        accounting_entry.contract_id = entry_data['contract']
                    if 'contractor' in entry_data:
                        accounting_entry.contractor_id = entry_data['contractor']

                    accounting_entry.save(using='default')

                    if 'installment_order' in entry_data:
                        self._update_contract_payment_installment(
                            accounting_entry, entry_data['installment_order'], instance.deal_date
                        )
                else:
                    accounting_entry = self._create_accounting_entry(instance, entry_data)
                    if 'installment_order' in entry_data:
                        self._update_contract_payment_installment(
                            accounting_entry, entry_data['installment_order'], instance.deal_date
                        )

        accounting_entries = list(
            ProjectAccountingEntry.objects.using('default').filter(
                project_id=instance.project_id,
                transaction_id=instance.transaction_id,
            ).select_related(
                'project', 'account', 'account__parent', 'contract',
                'contract__contractor', 'contractor', 'contract_payment', 'contract_payment__contract',
            )
        )
        for entry in accounting_entries:
            entry._related_transaction = instance

        # atomic 내에서 최종 상태 기준 초과납부 락 검증 (동시성 TOCTOU 원천 차단)
        if get_bank_sort_direction(instance.sort_id) != 'withdraw':
            final_contract_totals = {}
            for entry in accounting_entries:
                if entry.contract_id and entry.account and entry.account.is_payment and (entry.amount or 0) > 0:
                    final_contract_totals[entry.contract_id] = (
                        final_contract_totals.get(entry.contract_id, 0) + entry.amount
                    )
            if final_contract_totals:
                self._validate_contract_overpayments(
                    final_contract_totals,
                    exclude_tx_id=instance.transaction_id,
                    lock_contracts=True,
                )

        instance.prefetched_accounting_entries = accounting_entries
        return {
            'bank_transaction': instance,
            'accounting_entries': accounting_entries,
        }

    @staticmethod
    def _create_accounting_entry(instance, entry_data):
        """회계분개 생성 헬퍼 메서드"""
        return ProjectAccountingEntry.objects.using('default').create(
            transaction_id=instance.transaction_id,
            project_id=instance.project_id,
            account_id=entry_data['account'],
            contract_id=entry_data.get('contract'),
            contractor_id=entry_data.get('contractor'),
            amount=entry_data['amount'],
            trader=entry_data.get('trader', ''),
            evidence_type=entry_data.get('evidence_type'),
        )

    @staticmethod
    def _update_contract_payment_installment(accounting_entry, installment_order_id, bank_transaction_deal_date):
        # Only create/update ContractPayment if the associated account is a payment account
        if not accounting_entry.account or not getattr(accounting_entry.account, 'is_payment', False):
            return

        # ✅ 복제 지연 방지를 위해 Master DB('default') 명시적 사용
        if installment_order_id:
            contract_payment, created = ContractPayment.objects.using('default').get_or_create(
                accounting_entry=accounting_entry,
                defaults={
                    'project': accounting_entry.project,
                    'contract': accounting_entry.contract,
                    'installment_order_id': installment_order_id,
                    'deal_date': bank_transaction_deal_date,
                }
            )

            if not created:
                update_fields = []
                if contract_payment.installment_order_id != installment_order_id:
                    contract_payment.installment_order_id = installment_order_id
                    update_fields.append('installment_order')

                if contract_payment.deal_date != bank_transaction_deal_date:
                    contract_payment.deal_date = bank_transaction_deal_date
                    update_fields.append('deal_date')

                if contract_payment.contract_id != accounting_entry.contract_id:
                    contract_payment.contract = accounting_entry.contract
                    update_fields.append('contract')

                if contract_payment.project_id != accounting_entry.project_id:
                    contract_payment.project = accounting_entry.project
                    update_fields.append('project')

                if update_fields:
                    contract_payment.save(update_fields=update_fields + ['updated_at'])
        else:
            # installment_order_id가 None 또는 0일 때: 회차 미지정으로 변경(해제)
            try:
                contract_payment = ContractPayment.objects.using('default').get(accounting_entry=accounting_entry)
                update_fields = []
                if contract_payment.installment_order_id is not None:
                    contract_payment.installment_order_id = None
                    update_fields.append('installment_order')
                if contract_payment.contract_id != accounting_entry.contract_id:
                    contract_payment.contract = accounting_entry.contract
                    update_fields.append('contract')
                if update_fields:
                    contract_payment.save(update_fields=update_fields + ['updated_at'])
            except ContractPayment.DoesNotExist:
                pass


# ============================================
# Calculation Serializers
# ============================================

class CompanyLedgerCalculationSerializer(serializers.ModelSerializer):
    """본사 원장 정산 시리얼라이저"""
    creator_name = serializers.CharField(source='creator.username', read_only=True)

    class Meta:
        model = CompanyLedgerCalculation
        fields = ('pk', 'company', 'calculated', 'creator', 'creator_name',
                  'created_at', 'updated_at')
        read_only_fields = ('creator', 'created_at', 'updated_at')

    def validate_calculated(self, value):
        if value and value > timezone.localdate():
            raise serializers.ValidationError('미래 날짜로 정산일을 설정할 수 없습니다.')
        return value


class CompanyLedgerLastDealDateSerializer(serializers.ModelSerializer):
    class Meta:
        model = CompanyBankTransaction
        fields = ('deal_date',)


class ProjectLedgerCalculationSerializer(serializers.ModelSerializer):
    """프로젝트 원장 정산 시리얼라이저"""
    creator_name = serializers.CharField(source='creator.username', read_only=True)

    class Meta:
        model = ProjectLedgerCalculation
        fields = ('pk', 'project', 'calculated', 'creator', 'creator_name',
                  'created_at', 'updated_at')
        read_only_fields = ('creator', 'created_at', 'updated_at')

    def validate_calculated(self, value):
        if value and value > timezone.localdate():
            raise serializers.ValidationError('미래 날짜로 정산일을 설정할 수 없습니다.')
        return value


class ProjectLedgerLastDealDateSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectBankTransaction
        fields = ('deal_date',)


