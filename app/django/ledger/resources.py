import uuid
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from import_export import resources, fields, widgets
from import_export.results import Result
from tablib import Dataset

from apiV1.permissions._utils import (
    get_company_ids_with_permission,
    get_locked_hq_company_ids,
    get_project_ids_with_permission,
    has_company_ledger_manage_perm,
)
from company.models import Company
from ibs.models import AccountSort
from ledger.services.sync_payment_contract import (
    _sync_contract_payment_for_entry,
    bulk_import_context,
    set_bulk_import_active,
)
from payment.models import InstallmentPaymentOrder
from .models import (
    CompanyAccount, ProjectAccount,
    CompanyBankTransaction, ProjectBankTransaction,
    CompanyAccountingEntry, ProjectAccountingEntry, CompanyBankAccount,
    CompanyLedgerCalculation, ProjectLedgerCalculation,
)

User = get_user_model()


class CompanyAccountResource(resources.ModelResource):
    class Meta:
        model = CompanyAccount


class ProjectAccountResource(resources.ModelResource):
    class Meta:
        model = ProjectAccount


class BaseTransactionResource(resources.ModelResource):
    """
    Base resource class for transaction models with optimized bulk operations and RLS enforcement
    """

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        self._cached_instances = {}

    def before_import(self, dataset, **kwargs):
        """Set bulk import flag only for non-dry-run imports"""
        if not kwargs.get('dry_run', False):
            set_bulk_import_active(True)
        return super().before_import(dataset, **kwargs)

    def after_import(self, dataset, result, **kwargs):
        """Clear bulk import flag after import"""
        set_bulk_import_active(False)
        return super().after_import(dataset, result, **kwargs)

    def import_data(self, dataset, dry_run=False, raise_errors=False, use_transactions=None, collect_failed_rows=False,
                    **kwargs):
        """
        Entry point for import.
        Ensures bulk import state is always safely restored even on error.
        """
        if use_transactions is None:
            use_transactions = getattr(self.Meta, 'use_transactions', True)

        batch_size = getattr(self.Meta, 'batch_size', 1000)

        if dry_run:
            return super().import_data(dataset, dry_run=dry_run, raise_errors=raise_errors,
                                       use_transactions=use_transactions,
                                       collect_failed_rows=collect_failed_rows, **kwargs)

        with bulk_import_context():
            if len(dataset) > batch_size:
                return self._batch_import_data(dataset, raise_errors, use_transactions, collect_failed_rows, **kwargs)
            return super().import_data(dataset, dry_run=dry_run, raise_errors=raise_errors,
                                       use_transactions=use_transactions, collect_failed_rows=collect_failed_rows,
                                       **kwargs)

    def _validate_company_access_and_lock(self, model_cls, instance, deal_date=None):
        company_id = getattr(instance, 'company_id', None)
        if not company_id:
            raise ValidationError({'company': '회사 정보가 필수입니다.'})
        if company_id in set(get_locked_hq_company_ids()):
            raise ValidationError({'company': '잠금 보관된 본사 워크스페이스에는 가져오기할 수 없습니다.'})

        existing_obj = None
        if instance.pk:
            existing_obj = model_cls.objects.using('default').filter(pk=instance.pk).first()
            if existing_obj and existing_obj.company_id != company_id:
                raise ValidationError({'id': '다른 회사의 기존 레코드 ID를 덮어쓸 수 없습니다.'})

        if self.user is not None:
            perm = 'hq.ledger.update' if existing_obj else 'hq.ledger.create'
            if company_id not in get_company_ids_with_permission(self.user, perm):
                raise ValidationError({'company': '해당 회사의 원장 데이터를 가져오기할 권한이 없습니다.'})

        # 정산 마감일 검증
        cal = CompanyLedgerCalculation.objects.filter(company_id=company_id).first()
        if cal and cal.calculated:
            has_manage = has_company_ledger_manage_perm(self.user, company_id) if self.user is not None else False
            if not has_manage:
                dates_to_check = [d for d in (deal_date, getattr(existing_obj, 'deal_date', None)) if d]
                if any(d <= cal.calculated for d in dates_to_check):
                    raise ValidationError({'deal_date': f'정산 마감일({cal.calculated}) 이전 데이터는 가져오기할 수 없습니다.'})
        return existing_obj

    def _validate_project_access_and_lock(self, model_cls, instance, deal_date=None):
        project_id = getattr(instance, 'project_id', None)
        if not project_id:
            raise ValidationError({'project': '프로젝트 정보가 필수입니다.'})
        from project.models import Project
        prj = Project.objects.select_related('issue_project').filter(pk=project_id).first()
        if prj and getattr(getattr(prj, 'issue_project', None), 'status', None) == '9':
            raise ValidationError({'project': '잠금 보관된 프로젝트에는 가져오기할 수 없습니다.'})

        existing_obj = None
        if instance.pk:
            existing_obj = model_cls.objects.using('default').filter(pk=instance.pk).first()
            if existing_obj and existing_obj.project_id != project_id:
                raise ValidationError({'id': '다른 프로젝트의 기존 레코드 ID를 덮어쓸 수 없습니다.'})

        if self.user is not None and not (self.user.is_superuser or getattr(self.user, 'work_manager', False)):
            perm = 'ledger.update' if existing_obj else 'ledger.create'
            if project_id not in get_project_ids_with_permission(self.user, perm):
                raise ValidationError({'project': '해당 프로젝트의 원장 데이터를 가져오기할 권한이 없습니다.'})

        # 정산 마감일 검증
        cal = ProjectLedgerCalculation.objects.filter(project_id=project_id).first()
        if cal and cal.calculated:
            has_manage = False
            if self.user is not None:
                if self.user.is_superuser or getattr(self.user, 'work_manager', False):
                    has_manage = True
                elif prj and getattr(prj, 'issue_project', None):
                    has_manage = 'ledger.manage' in set(prj.issue_project.get_user_permissions(self.user))
            if not has_manage:
                dates_to_check = [d for d in (deal_date, getattr(existing_obj, 'deal_date', None)) if d]
                if any(d <= cal.calculated for d in dates_to_check):
                    raise ValidationError({'deal_date': f'정산 마감일({cal.calculated}) 이전 데이터는 가져오기할 수 없습니다.'})
        return existing_obj

    def _batch_import_data(self, dataset, raise_errors, use_transactions, collect_failed_rows, **kwargs):
        """Process large datasets in batches for better performance"""
        batch_size = getattr(self.Meta, 'batch_size', 1000)
        total_result = Result()

        for i in range(0, len(dataset), batch_size):
            # Create a new Dataset object for batch to preserve headers
            batch_data = Dataset()
            batch_data.headers = dataset.headers
            for row in dataset[i:i + batch_size]:
                batch_data.append(row)

            if use_transactions:
                with transaction.atomic():
                    batch_result = super().import_data(
                        batch_data, dry_run=False, raise_errors=raise_errors,
                        use_transactions=False, collect_failed_rows=collect_failed_rows, **kwargs
                    )
            else:
                batch_result = super().import_data(
                    batch_data, dry_run=False, raise_errors=raise_errors,
                    use_transactions=False, collect_failed_rows=collect_failed_rows, **kwargs
                )

            # Merge results
            total_result.totals['new'] += batch_result.totals.get('new', 0)
            total_result.totals['update'] += batch_result.totals.get('update', 0)
            total_result.totals['delete'] += batch_result.totals.get('delete', 0)
            total_result.totals['skip'] += batch_result.totals.get('skip', 0)
            total_result.totals['error'] += batch_result.totals.get('error', 0)

            if batch_result.base_errors:
                total_result.base_errors.extend(batch_result.base_errors)

            if batch_result.has_errors():
                total_result.error_rows.extend(batch_result.error_rows)

            if batch_result.has_validation_errors():
                total_result.invalid_rows.extend(batch_result.invalid_rows)

        return total_result

    def before_import_row(self, row, **kwargs):
        """Pre-process row data before import"""
        # Robust ID handling
        if 'id' in row:
            id_value = str(row['id']).strip() if row['id'] is not None else ''
            if (not id_value or
                    id_value == '0' or
                    id_value.lower() in ['none', 'null', 'nan'] or
                    id_value == '-' or
                    all(c in ' \t\n\r\xa0' for c in id_value)):
                row['id'] = None

        if 'transaction_id' in row:
            tx_val = str(row['transaction_id']).strip() if row['transaction_id'] is not None else ''
            if not tx_val or tx_val.lower() in ['none', 'null', 'nan'] or tx_val == '-':
                row['transaction_id'] = None

        return super().before_import_row(row, **kwargs)


class CompanyBankTransactionResource(BaseTransactionResource):
    """Resource for CompanyBankTransaction with bulk operations"""

    def before_import_row(self, row, **kwargs):
        super().before_import_row(row, **kwargs)
        if not row.get('id') and not row.get('transaction_id'):
            row['transaction_id'] = str(uuid.uuid4())

    # 외래키 필드 정의 - ID로 매핑
    company = fields.Field(
        column_name='company',
        attribute='company',
        widget=widgets.ForeignKeyWidget(model=Company, field='id')
    )
    bank_account = fields.Field(
        column_name='bank_account',
        attribute='bank_account',
        widget=widgets.ForeignKeyWidget(model=CompanyBankAccount, field='id')
    )
    sort = fields.Field(
        column_name='sort',
        attribute='sort',
        widget=widgets.ForeignKeyWidget(model=AccountSort, field='id')
    )
    creator = fields.Field(
        column_name='creator',
        attribute='creator',
        widget=widgets.ForeignKeyWidget(model=User, field='id')
    )

    class Meta:
        model = CompanyBankTransaction
        batch_size = 1000
        use_transactions = True
        chunk_size = 1000
        import_id_fields = ('id',)
        skip_unchanged = True
        report_skipped = True
        fields = (
            'id', 'transaction_id', 'company', 'bank_account', 'deal_date',
            'sort', 'amount', 'content', 'note', 'creator'
        )
        export_order = (
            'id', 'transaction_id', 'company', 'bank_account', 'deal_date',
            'sort', 'amount', 'content', 'note', 'creator'
        )

    def before_save_instance(self, instance, row, **kwargs):
        existing_obj = self._validate_company_access_and_lock(
            CompanyBankTransaction, instance, deal_date=instance.deal_date
        )
        if existing_obj:
            instance.creator = existing_obj.creator
            if self.user is not None:
                instance.updator = self.user
        elif self.user is not None:
            instance.creator = self.user
        return super().before_save_instance(instance, row, **kwargs)

    def skip_row(self, instance, original, row, import_validation_errors=None):
        """Skip rows with validation errors"""
        # Skip if required fields are missing
        if not instance.transaction_id or not instance.deal_date:
            return True
        return super().skip_row(instance, original, row, import_validation_errors)


class ProjectBankTransactionResource(BaseTransactionResource):
    """Resource for ProjectBankTransaction with bulk operations"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._touched_tx_ids = set()

    def before_import_row(self, row, **kwargs):
        super().before_import_row(row, **kwargs)
        if not row.get('id') and not row.get('transaction_id'):
            row['transaction_id'] = str(uuid.uuid4())

    def before_save_instance(self, instance, row, **kwargs):
        existing_obj = self._validate_project_access_and_lock(
            ProjectBankTransaction, instance, deal_date=instance.deal_date
        )
        if existing_obj:
            instance.creator = existing_obj.creator
            if self.user is not None:
                instance.updator = self.user
            if not kwargs.get('dry_run', False):
                self._touched_tx_ids.add(instance.transaction_id)
        elif self.user is not None:
            instance.creator = self.user
        return super().before_save_instance(instance, row, **kwargs)

    def after_import(self, dataset, result, **kwargs):
        dry_run = kwargs.get('dry_run', False)
        set_bulk_import_active(False)
        if not dry_run and self._touched_tx_ids:
            touched_entries = ProjectAccountingEntry.objects.using('default').filter(
                transaction_id__in=list(self._touched_tx_ids)
            ).select_related('account', 'contract', 'project')
            for entry in touched_entries:
                _sync_contract_payment_for_entry(entry)
            self._touched_tx_ids.clear()
        return super().after_import(dataset, result, **kwargs)

    class Meta:
        model = ProjectBankTransaction
        batch_size = 1000
        use_transactions = True
        chunk_size = 1000
        import_id_fields = ('id',)
        fields = (
            'id', 'transaction_id', 'project', 'bank_account', 'deal_date',
            'sort', 'amount', 'content', 'note', 'creator'
        )
        export_order = (
            'id', 'transaction_id', 'project', 'bank_account', 'deal_date',
            'sort', 'amount', 'content', 'note', 'creator'
        )

    def skip_row(self, instance, original, row, import_validation_errors=None):
        """Skip rows with validation errors"""
        # Skip if required fields are missing
        if not instance.transaction_id or not instance.deal_date:
            return True
        return super().skip_row(instance, original, row, import_validation_errors)


class CompanyAccountingEntryResource(BaseTransactionResource):
    """Resource for CompanyAccountingEntry with bulk operations"""

    sort = fields.Field(column_name='sort', attribute='sort', readonly=True)

    class Meta:
        model = CompanyAccountingEntry
        batch_size = 1000
        use_transactions = True
        chunk_size = 1000
        import_id_fields = ('id',)
        fields = (
            'id', 'transaction_id', 'company', 'sort', 'account', 'affiliate',
            'amount', 'trader', 'evidence_type'
        )
        export_order = (
            'id', 'transaction_id', 'company', 'sort', 'account', 'affiliate',
            'amount', 'trader', 'evidence_type'
        )

    def before_save_instance(self, instance, row, **kwargs):
        tx = CompanyBankTransaction.objects.using('default').filter(
            transaction_id=instance.transaction_id
        ).first()
        if tx is None:
            raise ValidationError({'transaction_id': '존재하지 않는 본사 은행 거래 ID입니다.'})
        if tx.company_id != instance.company_id:
            raise ValidationError({'transaction_id': '은행 거래의 소속 회사와 분개 회사가 일치하지 않습니다.'})
        self._validate_company_access_and_lock(
            CompanyAccountingEntry, instance, deal_date=tx.deal_date
        )
        return super().before_save_instance(instance, row, **kwargs)

    def skip_row(self, instance, original, row, import_validation_errors=None):
        """
        Skip required fields are missing or rows that cannot produce accounting integrity.
        Skipped rows will NOT be synchronized to ContractPayment.
        """
        if not instance.transaction_id or not instance.account_id:
            return True
        return super().skip_row(instance, original, row, import_validation_errors)


class ProjectAccountingEntryResource(BaseTransactionResource):
    """Resource for ProjectAccountingEntry with bulk operations and ContractPayment sync"""

    sort = fields.Field(column_name='sort', attribute='sort', readonly=True)
    installment_order = fields.Field(column_name='installment_order', attribute=None)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._imported_payment_entries = []
        self._imported_installment_map = {}  # pk -> installment_order_id 매핑

    def before_import_row(self, row, **kwargs):
        """Pre-process row data before import"""
        row = super().before_import_row(row, **kwargs)
        return row

    def before_save_instance(self, instance, row, **kwargs):
        tx = ProjectBankTransaction.objects.using('default').filter(
            transaction_id=instance.transaction_id
        ).first()
        if tx is None:
            raise ValidationError({'transaction_id': '존재하지 않는 프로젝트 은행 거래 ID입니다.'})
        if tx.project_id != instance.project_id:
            raise ValidationError({'transaction_id': '은행 거래의 소속 프로젝트와 분개 프로젝트가 일치하지 않습니다.'})
        inst_order = row.get('installment_order')
        if inst_order not in (None, ''):
            try:
                io_id = int(float(inst_order))
            except (ValueError, TypeError):
                raise ValidationError({'installment_order': '유효하지 않은 납부 회차 ID입니다.'})
            io_obj = InstallmentPaymentOrder.objects.filter(pk=io_id).first()
            if io_obj is None or io_obj.project_id != instance.project_id:
                raise ValidationError({'installment_order': '해당 프로젝트에 속하지 않는 납부 회차입니다.'})
        self._validate_project_access_and_lock(
            ProjectAccountingEntry, instance, deal_date=tx.deal_date
        )
        return super().before_save_instance(instance, row, **kwargs)

    def after_save_instance(self, instance, row, **kwargs):
        """
        django-import-export 4.x 시그니처 준수: Track saved entry PKs & installment_order.
        """
        if kwargs.get('dry_run', False):
            return

        if instance.pk:
            self._imported_payment_entries.append(instance.pk)
            inst_order = row.get('installment_order')
            if inst_order not in (None, ''):
                try:
                    self._imported_installment_map[instance.pk] = int(float(inst_order))
                except (ValueError, TypeError):
                    pass

    def after_import(self, dataset, result, **kwargs):
        """
        Import 완료 후 모든 payment entries에 대해 ContractPayment를 일괄 생성.
        """
        set_bulk_import_active(False)

        dry_run = kwargs.get('dry_run', False)
        if dry_run:
            return super().after_import(dataset, result, **kwargs)

        if self._imported_payment_entries:
            with transaction.atomic(using='default'):
                entries = ProjectAccountingEntry.objects.using('default').filter(
                    pk__in=self._imported_payment_entries
                ).select_related('account', 'contract', 'project')

                for entry in entries:
                    inst_order_id = self._imported_installment_map.get(entry.pk)
                    _sync_contract_payment_for_entry(entry, installment_order_id=inst_order_id)

            self._imported_payment_entries = []
            self._imported_installment_map = {}

        return super().after_import(dataset, result, **kwargs)

    class Meta:
        model = ProjectAccountingEntry
        batch_size = 1000
        use_transactions = True
        chunk_size = 1000
        import_id_fields = ('id',)
        fields = (
            'id', 'transaction_id', 'project', 'sort', 'account', 'contract',
            'installment_order', 'amount', 'trader', 'evidence_type'
        )
        export_order = (
            'id', 'transaction_id', 'project', 'sort', 'account', 'contract',
            'installment_order', 'amount', 'trader', 'evidence_type'
        )

    def skip_row(self, instance, original, row, import_validation_errors=None):
        """Skip rows with validation errors"""
        if not instance.transaction_id or not instance.account_id:
            return True
        return super().skip_row(instance, original, row, import_validation_errors)
