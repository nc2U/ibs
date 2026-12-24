import uuid
from datetime import date
from types import SimpleNamespace
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.contrib.auth import get_user_model
from rest_framework import status as http_status
from rest_framework.test import APITestCase

from company.models import Company
from contract.models import OrderGroup, Contract, ContractPrice, Contractor
from ibs.models import AccountSort
from items.models import UnitType, KeyUnit, HouseUnit, BuildingUnit
from payment.models import InstallmentPaymentOrder, ContractPayment
from project.models import Project
from work.models.project import IssueProject, Member, Role, Permission
from ledger.models import (
    BankCode, CompanyBankAccount, ProjectBankAccount,
    CompanyAccount, ProjectAccount,
    CompanyBankTransaction, ProjectBankTransaction,
    CompanyAccountingEntry, ProjectAccountingEntry,
    CompanyLedgerCalculation, ProjectLedgerCalculation,
    Affiliate,
)
from ledger.services.project_transaction import get_project_transactions

User = get_user_model()


class LedgerTestBase(APITestCase):
    """원장(Ledger) 테스트 공통 픽스처 베이스 클래스"""

    def setUp(self):
        # 1. 사용자 생성
        self.admin_user = User.objects.create_superuser(
            username='admin_user', email='admin@test.com', password='password123'
        )
        self.work_manager_user = User.objects.create_user(
            username='wm_user', email='wm@test.com', password='password123', work_manager=True
        )
        self.user_a = User.objects.create_user(
            username='user_a', email='usera@test.com', password='password123'
        )
        self.user_b = User.objects.create_user(
            username='user_b', email='userb@test.com', password='password123'
        )

        # 2. 기초 마스터 데이터 생성
        self.bank_code, _ = BankCode.objects.get_or_create(
            code='004', defaults={'name': '국민은행'}
        )
        self.sort_deposit, _ = AccountSort.objects.get_or_create(
            pk=1, defaults={'name': '입금'}
        )
        self.sort_withdraw, _ = AccountSort.objects.get_or_create(
            pk=2, defaults={'name': '출금'}
        )

        # 3. 본사 및 본사 워크스페이스 생성
        self.company = Company.objects.create(name='(주)테스트건설')
        self.hq_issue_project = IssueProject.objects.create(
            company=self.company,
            name='본사 업무 공간',
            slug='hq-workspace',
            type='1',  # 1 = 본사
            creator=self.admin_user,
        )

        # 4. 프로젝트 A & B 워크스페이스 및 프로젝트 생성
        self.issue_project_a = IssueProject.objects.create(
            company=self.company,
            name='프로젝트 A 워크스페이스',
            slug='project-a-workspace',
            type='2',  # 2 = 프로젝트
            creator=self.admin_user,
        )
        self.project_a = Project.objects.create(
            issue_project=self.issue_project_a,
            name='프로젝트 A',
            order=1,
            kind='1',
            start_year='2026',
            monthly_aggr_start_date='2026-01-01',
            construction_start_date='2026-06-01',
            construction_period_months=24,
        )

        self.issue_project_b = IssueProject.objects.create(
            company=self.company,
            name='프로젝트 B 워크스페이스',
            slug='project-b-workspace',
            type='2',
            creator=self.admin_user,
        )
        self.project_b = Project.objects.create(
            issue_project=self.issue_project_b,
            name='프로젝트 B',
            order=2,
            kind='1',
            start_year='2026',
            monthly_aggr_start_date='2026-01-01',
            construction_start_date='2026-06-01',
            construction_period_months=24,
        )

        # 5. 권한 코드 준비
        self.perm_ledger_read, _ = Permission.objects.get_or_create(
            code='ledger.read', defaults={'name': '원장 조회', 'module': 'ledger', 'is_for_project': True}
        )
        self.perm_ledger_create, _ = Permission.objects.get_or_create(
            code='ledger.create', defaults={'name': '원장 등록', 'module': 'ledger', 'is_for_project': True}
        )
        self.perm_ledger_update, _ = Permission.objects.get_or_create(
            code='ledger.update', defaults={'name': '원장 수정', 'module': 'ledger', 'is_for_project': True}
        )
        self.perm_ledger_delete, _ = Permission.objects.get_or_create(
            code='ledger.delete', defaults={'name': '원장 삭제', 'module': 'ledger', 'is_for_project': True}
        )
        self.perm_ledger_manage, _ = Permission.objects.get_or_create(
            code='ledger.manage', defaults={'name': '원장 관리', 'module': 'ledger', 'is_for_project': True}
        )

        self.perm_hq_read, _ = Permission.objects.get_or_create(
            code='hq.ledger.read', defaults={'name': '본사 원장 조회', 'module': 'ledger', 'is_for_hq': True}
        )
        self.perm_hq_manage, _ = Permission.objects.get_or_create(
            code='hq.ledger.manage', defaults={'name': '본사 원장 관리', 'module': 'ledger', 'is_for_hq': True}
        )

        # 6. 역할 및 멤버십 할당
        # 역할 A (일반 CUD 권한, manage 권한 없음)
        self.role_a = Role.objects.create(
            name='프로젝트A 담당자', creator=self.admin_user, category='ibs_pr_manage'
        )
        self.role_a.permissions.add(
            self.perm_ledger_read, self.perm_ledger_create,
            self.perm_ledger_update, self.perm_ledger_delete
        )
        self.member_a = Member.objects.create(
            project=self.issue_project_a,
            user=self.user_a,
        )
        self.member_a.roles.add(self.role_a)

        # 역할 B (프로젝트 B 권한)
        self.role_b = Role.objects.create(
            name='프로젝트B 담당자', creator=self.admin_user, category='ibs_pr_manage'
        )
        self.role_b.permissions.add(
            self.perm_ledger_read, self.perm_ledger_create,
            self.perm_ledger_update, self.perm_ledger_delete, self.perm_ledger_manage
        )
        self.member_b = Member.objects.create(
            project=self.issue_project_b,
            user=self.user_b,
        )
        self.member_b.roles.add(self.role_b)

        # 7. 프로젝트 계정과목 마스터 데이터
        self.account_deposit = ProjectAccount.objects.create(
            code='1110', name='보통예금', category='asset', direction='deposit',
            is_active=True, is_category_only=False
        )
        self.account_sales = ProjectAccount.objects.create(
            code='4110', name='분양수입금', category='revenue', direction='deposit',
            is_active=True, is_category_only=False, is_payment=True, requires_contract=True
        )
        self.account_expense = ProjectAccount.objects.create(
            code='5110', name='공사비', category='expense', direction='withdraw',
            is_active=True, is_category_only=False
        )

        # 8. 프로젝트 A 계좌 및 프로젝트 B 계좌
        self.bank_acc_a = ProjectBankAccount.objects.create(
            project=self.project_a,
            bankcode=self.bank_code,
            alias_name='A프로젝트 입출금',
            number='111-222-333333',
            holder='(주)테스트건설',
        )
        self.bank_acc_b = ProjectBankAccount.objects.create(
            project=self.project_b,
            bankcode=self.bank_code,
            alias_name='B프로젝트 입출금',
            number='999-888-777777',
            holder='(주)테스트건설',
        )

        # 9. 프로젝트 A 계약 및 수납 관련 모델
        self.order_group_a = OrderGroup.objects.create(
            project=self.project_a,
            order_number=1,
            sort='2',
            name='1차 일반분양',
            is_default_for_uncontracted=True
        )
        self.unit_type_a = UnitType.objects.create(
            project=self.project_a,
            name='84A',
            sort='1',
            color='#FF0000',
            average_price=500000000,
            num_unit=10
        )
        self.key_unit_a = KeyUnit.objects.create(
            project=self.project_a,
            unit_type=self.unit_type_a,
            unit_code='A101'
        )
        self.bldg_a = BuildingUnit.objects.create(
            project=self.project_a,
            name='101동'
        )
        self.house_unit_a = HouseUnit.objects.create(
            unit_type=self.unit_type_a,
            building_unit=self.bldg_a,
            key_unit=self.key_unit_a,
            name='101호',
            bldg_line=1,
            floor_no=1
        )
        self.pay_order_down = InstallmentPaymentOrder.objects.create(
            project=self.project_a,
            type_sort='1',
            pay_sort='1',
            pay_code=1,
            pay_time=1,
            pay_name='계약금',
            pay_ratio=10.0
        )
        self.contract_a = Contract.objects.create(
            project=self.project_a,
            order_group=self.order_group_a,
            unit_type=self.unit_type_a,
            key_unit=self.key_unit_a,
            serial_number='CONT-A-001',
            creator=self.admin_user,
        )
        self.contract_price_a = ContractPrice.objects.create(
            contract=self.contract_a,
            price=500000000,
        )
        self.contractor_a = Contractor.objects.create(
            contract=self.contract_a,
            name='홍길동',
            status='2'
        )


class LedgerAuthenticationTests(LedgerTestBase):
    """원장 API 미인증 접근 차단 테스트"""

    def test_unauthenticated_requests_blocked(self):
        """인증되지 않은 모든 원장 API 요청은 401 Unauthorized로 거부됨"""
        endpoints = [
            '/api/v1/ledger/bank-code/',
            '/api/v1/ledger/company-bank-account/',
            '/api/v1/ledger/project-bank-account/',
            '/api/v1/ledger/company-transaction/',
            '/api/v1/ledger/project-transaction/',
            '/api/v1/ledger/company-accounting-entry/',
            '/api/v1/ledger/project-accounting-entry/',
            f'/api/v1/ledger/project-bank-account/{self.bank_acc_a.pk}/',
            f'/api/v1/ledger/project-transaction/balance_by_account/?project={self.project_a.pk}',
            '/api/v1/ledger/company-calculation/',
            '/api/v1/ledger/project-calculation/',
        ]
        for ep in endpoints:
            res = self.client.get(ep)
            self.assertEqual(
                res.status_code, http_status.HTTP_401_UNAUTHORIZED,
                f'Unauthenticated access to {ep} must return 401'
            )


class LedgerRowLevelSecurityAndIsolationTests(LedgerTestBase):
    """프로젝트 간 원장 데이터 격리(Row-Level Security) 및 권한 검증"""

    def setUp(self):
        super().setUp()
        # 프로젝트 A의 은행 거래 및 분개 생성
        self.tx_a = ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=self.bank_acc_a,
            deal_date=date(2026, 7, 10),
            amount=10000000,
            sort=self.sort_deposit,
            content='A프로젝트 입금 거래',
            creator=self.user_a,
        )
        self.entry_a = ProjectAccountingEntry.objects.create(
            transaction_id=self.tx_a.transaction_id,
            project=self.project_a,
            account=self.account_deposit,
            amount=10000000,
            trader='A거래처',
        )

        # 프로젝트 B의 은행 거래 및 분개 생성
        self.tx_b = ProjectBankTransaction.objects.create(
            project=self.project_b,
            bank_account=self.bank_acc_b,
            deal_date=date(2026, 7, 15),
            amount=20000000,
            sort=self.sort_deposit,
            content='B프로젝트 입금 거래',
            creator=self.user_b,
        )
        self.entry_b = ProjectAccountingEntry.objects.create(
            transaction_id=self.tx_b.transaction_id,
            project=self.project_b,
            account=self.account_deposit,
            amount=20000000,
            trader='B거래처',
        )

    def test_project_bank_account_isolation(self):
        """프로젝트 A 멤버는 프로젝트 A 은행 계좌만 열람 가능하며 타 프로젝트 계좌는 차단됨"""
        self.client.force_authenticate(user=self.user_a)

        # 1. 목록 조회 시 본인 프로젝트 계좌만 포함
        res = self.client.get('/api/v1/ledger/project-bank-account/')
        self.assertEqual(res.status_code, http_status.HTTP_200_OK)
        acc_ids = [item['pk'] for item in res.data['results']]
        self.assertIn(self.bank_acc_a.pk, acc_ids)
        self.assertNotIn(self.bank_acc_b.pk, acc_ids)

        # 2. 본인 프로젝트 계좌 상세 조회 성공
        res_a = self.client.get(f'/api/v1/ledger/project-bank-account/{self.bank_acc_a.pk}/')
        self.assertEqual(res_a.status_code, http_status.HTTP_200_OK)

        # 3. 타 프로젝트 계좌 상세 조회 404 차단
        res_b = self.client.get(f'/api/v1/ledger/project-bank-account/{self.bank_acc_b.pk}/')
        self.assertEqual(res_b.status_code, http_status.HTTP_404_NOT_FOUND)

        # 4. 타 프로젝트 ID로 필터링 시도 시 403 차단 (IbsModulePermission)
        res_filter_b = self.client.get(f'/api/v1/ledger/project-bank-account/?project={self.project_b.pk}')
        self.assertEqual(res_filter_b.status_code, http_status.HTTP_403_FORBIDDEN)

    def test_project_bank_transaction_isolation(self):
        """프로젝트 A 멤버는 프로젝트 A 은행 거래만 열람 가능하며 타 프로젝트 거래는 격리됨"""
        self.client.force_authenticate(user=self.user_a)

        # 1. 목록 조회 시 본인 프로젝트 거래만 포함
        res = self.client.get('/api/v1/ledger/project-transaction/')
        self.assertEqual(res.status_code, http_status.HTTP_200_OK)
        tx_ids = [item['pk'] for item in res.data['results']]
        self.assertIn(self.tx_a.pk, tx_ids)
        self.assertNotIn(self.tx_b.pk, tx_ids)

        # 2. 본인 프로젝트 거래 상세 조회 성공
        res_a = self.client.get(f'/api/v1/ledger/project-transaction/{self.tx_a.pk}/')
        self.assertEqual(res_a.status_code, http_status.HTTP_200_OK)

        # 3. 타 프로젝트 거래 상세 조회 404 차단
        res_b = self.client.get(f'/api/v1/ledger/project-transaction/{self.tx_b.pk}/')
        self.assertEqual(res_b.status_code, http_status.HTTP_404_NOT_FOUND)

        # 4. balance_by_account에서 타 프로젝트 조회 시 403 Forbidden 차단
        res_bal_b = self.client.get(
            f'/api/v1/ledger/project-transaction/balance_by_account/?project={self.project_b.pk}'
        )
        self.assertEqual(res_bal_b.status_code, http_status.HTTP_403_FORBIDDEN)

    def test_project_accounting_entry_isolation(self):
        """프로젝트 A 멤버는 프로젝트 A 분개만 열람 가능하며 타 프로젝트 분개는 은닉됨"""
        self.client.force_authenticate(user=self.user_a)

        # 1. 목록 조회
        res = self.client.get('/api/v1/ledger/project-accounting-entry/')
        self.assertEqual(res.status_code, http_status.HTTP_200_OK)
        entry_ids = [item['pk'] for item in res.data['results']]
        self.assertIn(self.entry_a.pk, entry_ids)
        self.assertNotIn(self.entry_b.pk, entry_ids)

        # 2. 타 프로젝트 분개 상세 조회 404 차단
        res_b = self.client.get(f'/api/v1/ledger/project-accounting-entry/{self.entry_b.pk}/')
        self.assertEqual(res_b.status_code, http_status.HTTP_404_NOT_FOUND)

    def test_composite_transaction_cross_project_blocked(self):
        """복합 거래 엔드포인트에서 타 프로젝트 데이터의 수정, 삭제 및 타 프로젝트 거래 생성이 차단됨"""
        self.client.force_authenticate(user=self.user_a)

        # 1. 타 프로젝트로 복합 거래 신규 생성 시도 -> 403 Forbidden 차단
        payload_create_b = {
            'project': self.project_b.pk,
            'bank_account': self.bank_acc_b.pk,
            'deal_date': '2026-07-20',
            'amount': 5000000,
            'sort': 1,
            'content': '부정 거래 생성 시도',
            'accounting_entries': [
                {
                    'account': self.account_deposit.pk,
                    'amount': 5000000,
                    'trader': '부정거래처',
                }
            ]
        }
        res_create = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            data=payload_create_b,
            format='json'
        )
        self.assertEqual(res_create.status_code, http_status.HTTP_403_FORBIDDEN)

        # 2. 타 프로젝트 거래 수정 시도 -> 404 Not Found 차단
        payload_update_b = {
            'content': '부정 거래 수정 시도',
            'accounting_entries': []
        }
        res_update = self.client.patch(
            f'/api/v1/ledger/project-composite-transaction/{self.tx_b.pk}/',
            data=payload_update_b,
            format='json'
        )
        self.assertEqual(res_update.status_code, http_status.HTTP_404_NOT_FOUND)

        # 3. 타 프로젝트 거래 삭제 시도 -> 404 Not Found 차단
        res_delete = self.client.delete(
            f'/api/v1/ledger/project-composite-transaction/{self.tx_b.pk}/'
        )
        self.assertEqual(res_delete.status_code, http_status.HTTP_404_NOT_FOUND)
        # 삭제되지 않고 DB에 보존되었는지 검증
        self.assertTrue(ProjectBankTransaction.objects.filter(pk=self.tx_b.pk).exists())


class ProjectCompositeTransactionIntegrityTests(LedgerTestBase):
    """복합 거래(Composite Transaction) 금액 균형 및 분양대금 연동 무결성 테스트"""

    def test_composite_transaction_amount_mismatch_validation(self):
        """은행 거래 금액과 분개 합계가 불일치할 때 400 Bad Request 에러 반환"""
        self.client.force_authenticate(user=self.user_a)

        payload_unbalanced = {
            'project': self.project_a.pk,
            'bank_account': self.bank_acc_a.pk,
            'deal_date': '2026-07-20',
            'amount': 10000000,  # 1,000만원
            'sort': 1,
            'content': '금액 불일치 테스트',
            'accounting_entries': [
                {
                    'account': self.account_deposit.pk,
                    'amount': 9000000,  # 900만원 (100만원 차이)
                    'trader': '불일치거래처',
                }
            ]
        }
        res = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            data=payload_unbalanced,
            format='json'
        )
        self.assertEqual(res.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn('accounting_entries', res.data)

    def test_composite_transaction_create_and_sync_contract_payment(self):
        """복합 거래 생성 시 은행거래, 분개가 생성되고 분양금 분개는 ContractPayment로 자동 동기화됨"""
        self.client.force_authenticate(user=self.user_a)

        deal_amount = 50000000  # 계약금 5,000만원
        payload_balanced = {
            'project': self.project_a.pk,
            'bank_account': self.bank_acc_a.pk,
            'deal_date': '2026-07-20',
            'amount': deal_amount,
            'sort': 1,  # 입금
            'content': '홍길동 계약금 납부',
            'accounting_entries': [
                {
                    'account': self.account_sales.pk,
                    'amount': deal_amount,
                    'contract': self.contract_a.pk,
                    'contractor': self.contractor_a.pk,
                    'installment_order': self.pay_order_down.pk,
                    'trader': '홍길동',
                }
            ]
        }
        res = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            data=payload_balanced,
            format='json'
        )
        self.assertEqual(res.status_code, http_status.HTTP_201_CREATED)
        self.assertIn('bank_transaction', res.data)
        self.assertIn('accounting_entries', res.data)

        created_tx_pk = res.data['bank_transaction']['pk']
        tx_obj = ProjectBankTransaction.objects.get(pk=created_tx_pk)
        self.assertEqual(tx_obj.amount, deal_amount)

        # 회계 분개 생성 확인
        entries = ProjectAccountingEntry.objects.filter(transaction_id=tx_obj.transaction_id)
        self.assertEqual(entries.count(), 1)
        entry_obj = entries.first()
        self.assertEqual(entry_obj.amount, deal_amount)
        self.assertEqual(entry_obj.contract, self.contract_a)

        # ContractPayment 자동 생성 및 동기화 확인
        payment_record = ContractPayment.objects.filter(contract=self.contract_a).first()
        self.assertIsNotNone(payment_record)
        self.assertEqual(payment_record.accounting_entry.amount, deal_amount)
        self.assertEqual(payment_record.deal_date, date(2026, 7, 20))
        self.assertEqual(payment_record.installment_order, self.pay_order_down)

        # 복합 거래 삭제 시 은행거래, 분개, ContractPayment가 원자적으로 연쇄 삭제되는지 검증
        res_del = self.client.delete(f'/api/v1/ledger/project-composite-transaction/{created_tx_pk}/')
        self.assertEqual(res_del.status_code, http_status.HTTP_204_NO_CONTENT)

        self.assertFalse(ProjectBankTransaction.objects.filter(pk=created_tx_pk).exists())
        self.assertFalse(ProjectAccountingEntry.objects.filter(transaction_id=tx_obj.transaction_id).exists())
        self.assertFalse(ContractPayment.objects.filter(pk=payment_record.pk).exists())

    def test_composite_transaction_overpayment_blocked(self):
        """[T-3 / M-6] 잔여 미납액을 초과하는 납부 분개 등록 시 400 ValidationError 차단 검증"""
        self.client.force_authenticate(user=self.user_a)

        # self.contract_a의 총 공급가는 500,000,000원(5억)
        # 잔여 미납액(5억)을 초과하는 600,000,000원(6억) 납부 분개 생성 시도
        overpay_amount = 600000000
        payload_overpay = {
            'project': self.project_a.pk,
            'bank_account': self.bank_acc_a.pk,
            'deal_date': '2026-07-20',
            'amount': overpay_amount,
            'sort': 1,
            'content': '초과 납부 시도',
            'accounting_entries': [
                {
                    'account': self.account_sales.pk,
                    'amount': overpay_amount,
                    'contract': self.contract_a.pk,
                    'contractor': self.contractor_a.pk,
                    'installment_order': self.pay_order_down.pk,
                    'trader': '홍길동',
                }
            ]
        }
        res = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            data=payload_overpay,
            format='json'
        )
        self.assertEqual(res.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn('잔여 미납액', str(res.data))
        self.assertIn('초과합니다', str(res.data))




class ProjectLedgerSettlementLockTests(LedgerTestBase):
    """원장 정산 마감일(ProjectLedgerCalculation) 방어벽 및 권한 테스트"""

    def setUp(self):
        super().setUp()
        # 프로젝트 A의 정산 마감일을 2026-06-30으로 설정
        self.calc_a = ProjectLedgerCalculation.objects.create(
            project=self.project_a,
            calculated=date(2026, 6, 30),
            creator=self.admin_user,
        )

        # 마감일 이전 거래 (2026-06-15)
        self.tx_locked = ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=self.bank_acc_a,
            deal_date=date(2026, 6, 15),
            amount=3000000,
            sort=self.sort_deposit,
            content='마감일 이전 거래',
            creator=self.user_a,
        )
        self.entry_locked = ProjectAccountingEntry.objects.create(
            transaction_id=self.tx_locked.transaction_id,
            project=self.project_a,
            account=self.account_deposit,
            amount=3000000,
            trader='마감거래처',
        )

    def test_ordinary_user_cannot_create_or_delete_before_settlement_date(self):
        """일반 담당자는 정산 마감일 이전 날짜로 거래를 생성하거나 삭제할 수 없음"""
        self.client.force_authenticate(user=self.user_a)

        # 1. 마감일 이전 날짜(2026-06-10)로 거래 생성 시도 -> 400 차단
        payload_before = {
            'project': self.project_a.pk,
            'bank_account': self.bank_acc_a.pk,
            'deal_date': '2026-06-10',
            'amount': 2000000,
            'sort': 1,
            'content': '마감일 이전 신규 거래 시도',
            'accounting_entries': [
                {
                    'account': self.account_deposit.pk,
                    'amount': 2000000,
                    'trader': '마감거래처',
                }
            ]
        }
        res_create = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            data=payload_before,
            format='json'
        )
        self.assertEqual(res_create.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn('deal_date', res_create.data)

        # 2. 마감일 이전 기존 거래 삭제 시도 -> 400 차단
        res_del = self.client.delete(
            f'/api/v1/ledger/project-composite-transaction/{self.tx_locked.pk}/'
        )
        self.assertEqual(res_del.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn('정산 마감일', res_del.data['detail'])
        # DB에서 삭제되지 않았는지 확인
        self.assertTrue(ProjectBankTransaction.objects.filter(pk=self.tx_locked.pk).exists())

    def test_ordinary_user_can_create_and_delete_after_settlement_date(self):
        """일반 담당자는 정산 마감일 이후 날짜의 거래는 정상적으로 생성 및 삭제 가능"""
        self.client.force_authenticate(user=self.user_a)

        # 마감일 이후 날짜(2026-07-05)로 거래 생성
        payload_after = {
            'project': self.project_a.pk,
            'bank_account': self.bank_acc_a.pk,
            'deal_date': '2026-07-05',
            'amount': 1500000,
            'sort': 1,
            'content': '마감일 이후 정상 거래',
            'accounting_entries': [
                {
                    'account': self.account_deposit.pk,
                    'amount': 1500000,
                    'trader': '정상거래처',
                }
            ]
        }
        res_create = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            data=payload_after,
            format='json'
        )
        self.assertEqual(res_create.status_code, http_status.HTTP_201_CREATED)
        new_pk = res_create.data['bank_transaction']['pk']

        # 삭제 정상 동작
        res_del = self.client.delete(f'/api/v1/ledger/project-composite-transaction/{new_pk}/')
        self.assertEqual(res_del.status_code, http_status.HTTP_204_NO_CONTENT)

    def test_manager_or_superuser_can_override_settlement_lock(self):
        """슈퍼유저 또는 ledger.manage 권한 보유자는 마감일 이전 거래도 삭제 가능"""
        # 슈퍼유저로 로그인
        self.client.force_authenticate(user=self.admin_user)

        res_del = self.client.delete(
            f'/api/v1/ledger/project-composite-transaction/{self.tx_locked.pk}/'
        )
        self.assertEqual(res_del.status_code, http_status.HTTP_204_NO_CONTENT)
        self.assertFalse(ProjectBankTransaction.objects.filter(pk=self.tx_locked.pk).exists())


class HqLedgerAndGlobalVisibilityTests(LedgerTestBase):
    """본사 회계 격리(HqProjectModulePermission) 및 글로벌 관리자 열람 검증"""

    def setUp(self):
        super().setUp()
        # 본사 은행 계좌 및 거래
        self.hq_bank_acc = CompanyBankAccount.objects.create(
            company=self.company,
            bankcode=self.bank_code,
            alias_name='본사 운영계좌',
            number='100-200-300000',
            holder='(주)테스트건설',
        )
        self.hq_tx = CompanyBankTransaction.objects.create(
            company=self.company,
            bank_account=self.hq_bank_acc,
            deal_date=date(2026, 7, 1),
            amount=50000000,
            sort=self.sort_deposit,
            content='본사 자본금 입금',
            creator=self.admin_user,
        )

    def test_ordinary_project_user_blocked_from_hq_ledger(self):
        """본사 권한이 없는 일반 프로젝트 사용자는 본사 회계 API 접근 시 403 Forbidden으로 차단됨"""
        self.client.force_authenticate(user=self.user_a)

        endpoints = [
            '/api/v1/ledger/company-bank-account/',
            f'/api/v1/ledger/company-bank-account/{self.hq_bank_acc.pk}/',
            '/api/v1/ledger/company-transaction/',
            f'/api/v1/ledger/company-transaction/{self.hq_tx.pk}/',
            '/api/v1/ledger/company-accounting-entry/',
            '/api/v1/ledger/company-calculation/',
        ]
        for ep in endpoints:
            res = self.client.get(ep)
            self.assertEqual(
                res.status_code, http_status.HTTP_403_FORBIDDEN,
                f'User without HQ permission must be forbidden from {ep}'
            )

    def test_global_managers_can_view_all_ledgers(self):
        """슈퍼유저는 본사 및 전사 프로젝트를 열람하고, work_manager는 본사 보안격리 및 전사 프로젝트를 열람 가능"""
        # 프로젝트 A 거래 생성
        tx_a = ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=self.bank_acc_a,
            deal_date=date(2026, 7, 2),
            amount=1000000,
            sort=self.sort_deposit,
            content='A 거래',
            creator=self.user_a,
        )
        # 프로젝트 B 거래 생성
        tx_b = ProjectBankTransaction.objects.create(
            project=self.project_b,
            bank_account=self.bank_acc_b,
            deal_date=date(2026, 7, 3),
            amount=2000000,
            sort=self.sort_deposit,
            content='B 거래',
            creator=self.user_b,
        )

        # 1. 슈퍼유저(admin_user): 본사 계좌/거래 및 전사 프로젝트 거래 통합 열람 가능
        self.client.force_authenticate(user=self.admin_user)
        res_hq_acc = self.client.get('/api/v1/ledger/company-bank-account/')
        self.assertEqual(res_hq_acc.status_code, http_status.HTTP_200_OK)

        res_hq_tx = self.client.get('/api/v1/ledger/company-transaction/')
        self.assertEqual(res_hq_tx.status_code, http_status.HTTP_200_OK)

        res_pr_tx = self.client.get('/api/v1/ledger/project-transaction/')
        self.assertEqual(res_pr_tx.status_code, http_status.HTTP_200_OK)
        tx_ids = [item['pk'] for item in res_pr_tx.data['results']]
        self.assertIn(tx_a.pk, tx_ids)
        self.assertIn(tx_b.pk, tx_ids)

        # 2. work_manager: 본사 권한이 없으므로 본사 원장은 403 차단(보안 격리), 전사 프로젝트 거래는 통합 열람 가능
        self.client.force_authenticate(user=self.work_manager_user)
        res_wm_hq = self.client.get('/api/v1/ledger/company-bank-account/')
        self.assertEqual(res_wm_hq.status_code, http_status.HTTP_403_FORBIDDEN)

        res_wm_pr = self.client.get('/api/v1/ledger/project-transaction/')
        self.assertEqual(res_wm_pr.status_code, http_status.HTTP_200_OK)
        wm_tx_ids = [item['pk'] for item in res_wm_pr.data['results']]
        self.assertIn(tx_a.pk, wm_tx_ids)
        self.assertIn(tx_b.pk, wm_tx_ids)

    def test_company_transaction_is_balanced_filtering(self):
        """본사 거래 is_balanced=true / false 필터링이 500 FieldError 없이 정상 작동하는지 검증"""
        self.client.force_authenticate(user=self.admin_user)

        com_account = CompanyAccount.objects.create(
            code='1100', name='본사 보통예금', category='asset', direction='deposit',
            is_active=True, is_category_only=False
        )

        # 1. 균형 거래: 10,000,000원 거래 + 10,000,000원 분개
        tx_balanced = CompanyBankTransaction.objects.create(
            company=self.company, bank_account=self.hq_bank_acc, deal_date=date(2026, 7, 5),
            amount=10000000, sort=self.sort_deposit, content='균형 거래', creator=self.admin_user
        )
        CompanyAccountingEntry.objects.create(
            transaction_id=tx_balanced.transaction_id, company=self.company,
            account=com_account, amount=10000000, trader='균형처'
        )

        # 2. 불균형 거래: 20,000,000원 거래 + 5,000,000원 분개
        tx_unbalanced = CompanyBankTransaction.objects.create(
            company=self.company, bank_account=self.hq_bank_acc, deal_date=date(2026, 7, 6),
            amount=20000000, sort=self.sort_deposit, content='불균형 거래', creator=self.admin_user
        )
        CompanyAccountingEntry.objects.create(
            transaction_id=tx_unbalanced.transaction_id, company=self.company,
            account=com_account, amount=5000000, trader='불균형처'
        )

        # is_balanced=true 필터링
        res_true = self.client.get(
            f'/api/v1/ledger/company-transaction/?company={self.company.pk}&is_balanced=true'
        )
        self.assertEqual(res_true.status_code, http_status.HTTP_200_OK)
        pks_true = [item['pk'] for item in res_true.data['results']]
        self.assertIn(tx_balanced.pk, pks_true)
        self.assertNotIn(tx_unbalanced.pk, pks_true)

        # is_balanced=false 필터링
        res_false = self.client.get(
            f'/api/v1/ledger/company-transaction/?company={self.company.pk}&is_balanced=false'
        )
        self.assertEqual(res_false.status_code, http_status.HTTP_200_OK)
        pks_false = [item['pk'] for item in res_false.data['results']]
        self.assertNotIn(tx_balanced.pk, pks_false)
        self.assertIn(tx_unbalanced.pk, pks_false)

    def test_company_monthly_summary_classification_and_permission(self):
        """월별 자금 집계: category+입출금 기준 분류, 대체 제외, 미분류 분리, 잔고 검산, 권한 격리"""
        acc_rev = CompanyAccount.objects.create(
            code='4101', name='용역수익', category='revenue', direction='deposit',
            is_active=True, is_category_only=False)
        acc_borrow = CompanyAccount.objects.create(
            code='2111', name='차입금', category='liability', direction='deposit',
            is_active=True, is_category_only=False)
        acc_repay = CompanyAccount.objects.create(
            code='2121', name='차입금 상환', category='liability', direction='withdraw',
            is_active=True, is_category_only=False)
        acc_exp = CompanyAccount.objects.create(
            code='5101', name='지급수수료', category='expense', direction='withdraw',
            is_active=True, is_category_only=False)
        acc_trf = CompanyAccount.objects.create(
            code='6012', name='대체(입금)', category='transfer', direction='deposit',
            is_active=True, is_category_only=False)

        def make_tx(deal_date, amount, sort, account):
            tx = CompanyBankTransaction.objects.create(
                company=self.company, bank_account=self.hq_bank_acc, deal_date=deal_date,
                amount=amount, sort=sort, content='집계 테스트', creator=self.admin_user)
            CompanyAccountingEntry.objects.create(
                transaction_id=tx.transaction_id, company=self.company,
                account=account, amount=amount, trader='테스트')
            return tx

        make_tx(date(2026, 6, 15), 1000000, self.sort_deposit, acc_rev)  # 전월 수익
        make_tx(date(2026, 7, 7), 3000000, self.sort_deposit, acc_rev)  # 당월 수익
        make_tx(date(2026, 7, 8), 10000000, self.sort_deposit, acc_borrow)  # 기타 수입(부채 증가)
        make_tx(date(2026, 7, 9), 500000, self.sort_withdraw, acc_exp)  # 비용
        make_tx(date(2026, 7, 10), 2000000, self.sort_withdraw, acc_repay)  # 기타 지출(부채 상환)
        make_tx(date(2026, 7, 11), 1000000, self.sort_deposit, acc_trf)  # 내부 대체
        # setUp 의 hq_tx(7/1, 50,000,000 입금)는 분개가 없으므로 미분류 입금

        url = (f'/api/v1/ledger/company-transaction/monthly_summary/'
               f'?company={self.company.pk}&from_date=2026-07-01&to_date=2026-07-31')

        # 권한 없는 사용자 차단
        self.client.force_authenticate(user=self.user_a)
        self.assertEqual(self.client.get(url).status_code, http_status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.admin_user)
        res = self.client.get(url)
        self.assertEqual(res.status_code, http_status.HTTP_200_OK)
        data = res.data

        self.assertEqual(data['income']['revenue']['total']['cur'], 3000000)
        self.assertEqual(data['income']['revenue']['total']['prev'], 1000000)
        self.assertEqual(data['income']['revenue']['total']['ytd'], 4000000)
        self.assertEqual(data['income']['other']['total']['cur'], 10000000)
        self.assertEqual(data['income']['total']['cur'], 13000000)
        self.assertEqual(data['expense']['cost']['total']['cur'], 500000)
        self.assertEqual(data['expense']['other']['total']['cur'], 2000000)
        self.assertEqual(data['expense']['total']['cur'], 2500000)
        self.assertEqual(data['operating_net']['cur'], 2500000)
        self.assertEqual(data['net']['cur'], 10500000)
        self.assertEqual(data['transfer']['in']['cur'], 1000000)
        self.assertEqual(data['unclassified']['in']['cur'], 50000000)

        # 기초 + 은행 입금 - 은행 출금 == 기말 (1번 탭 잔고와 일치)
        self.assertEqual(data['opening_balance'], 1000000)
        self.assertEqual(
            data['closing_balance'],
            data['opening_balance'] + data['bank_flow']['in']['cur'] - data['bank_flow']['out']['cur'])
        self.assertEqual(data['closing_balance'], 62500000)

        # 잘못된 파라미터는 400
        bad = self.client.get('/api/v1/ledger/company-transaction/monthly_summary/?company=abc')
        self.assertEqual(bad.status_code, http_status.HTTP_400_BAD_REQUEST)

    def test_company_transaction_search_and_category_filter_combined(self):
        """본사 거래에서 search와 account_category 필터가 결합될 때 AND로 결합되어 카테고리 필터가 유지되는지 검증"""
        self.client.force_authenticate(user=self.admin_user)

        acc_rev = CompanyAccount.objects.create(
            code='4100', name='용역수수료수익', category='revenue', direction='deposit',
            is_active=True, is_category_only=False
        )
        acc_exp = CompanyAccount.objects.create(
            code='5100', name='지급수수료비용', category='expense', direction='withdraw',
            is_active=True, is_category_only=False
        )

        tx_rev = CompanyBankTransaction.objects.create(
            company=self.company, bank_account=self.hq_bank_acc, deal_date=date(2026, 7, 7),
            amount=3000000, sort=self.sort_deposit, content='수익 거래', creator=self.admin_user
        )
        CompanyAccountingEntry.objects.create(
            transaction_id=tx_rev.transaction_id, company=self.company,
            account=acc_rev, amount=3000000, trader='고객사'
        )

        tx_exp = CompanyBankTransaction.objects.create(
            company=self.company, bank_account=self.hq_bank_acc, deal_date=date(2026, 7, 8),
            amount=500000, sort=self.sort_withdraw, content='비용 거래', creator=self.admin_user
        )
        CompanyAccountingEntry.objects.create(
            transaction_id=tx_exp.transaction_id, company=self.company,
            account=acc_exp, amount=500000, trader='협력사'
        )

        # 검색어 '수수료' + category='revenue' -> tx_rev만 나와야 하고 tx_exp는 제외되어야 함
        res = self.client.get(
            f'/api/v1/ledger/company-transaction/?company={self.company.pk}&account_category=revenue&search=수수료'
        )
        self.assertEqual(res.status_code, http_status.HTTP_200_OK)
        pks = [item['pk'] for item in res.data['results']]
        self.assertIn(tx_rev.pk, pks)
        self.assertNotIn(tx_exp.pk, pks)

    def test_company_composite_transaction_hq_manage_perm_support(self):
        """hq.ledger.manage 권한을 가진 사용자는 본사 정산 마감일 이전의 거래도 수정/삭제 가능"""
        # 본사 정산일 설정 (2026-07-10)
        CompanyLedgerCalculation.objects.create(
            company=self.company, calculated=date(2026, 7, 10), creator=self.admin_user
        )

        # HQ 담당자 유저 생성 및 hq.ledger.manage 권한 부여
        hq_user = User.objects.create_user(
            username='hq_manager_user', email='hqm@test.com', password='password123'
        )
        perm_hq_delete, _ = Permission.objects.get_or_create(
            code='hq.ledger.delete', defaults={'name': '본사 원장 삭제', 'module': 'ledger', 'is_for_hq': True}
        )
        role_hq_manage = Role.objects.create(
            name='본사 경영관리자', creator=self.admin_user, category='ibs_hq_manage'
        )
        role_hq_manage.permissions.add(self.perm_hq_read, perm_hq_delete, self.perm_hq_manage)
        member_hq = Member.objects.create(project=self.hq_issue_project, user=hq_user)
        member_hq.roles.add(role_hq_manage)

        # 마감일 이전의 거래 (2026-07-05)
        com_acc = CompanyAccount.objects.create(
            code='1101', name='본사 보통예금2', category='asset', direction='deposit',
            is_active=True, is_category_only=False
        )
        tx_locked = CompanyBankTransaction.objects.create(
            company=self.company, bank_account=self.hq_bank_acc, deal_date=date(2026, 7, 5),
            amount=5000000, sort=self.sort_deposit, content='마감일 이전 거래', creator=self.admin_user
        )
        entry_locked = CompanyAccountingEntry.objects.create(
            transaction_id=tx_locked.transaction_id, company=self.company,
            account=com_acc, amount=5000000, trader='거래처'
        )

        # hq.ledger.manage 권한자로 로그인하여 거래 삭제 시도 -> 204 No Content 성공해야 함
        self.client.force_authenticate(user=hq_user)
        res_del = self.client.delete(
            f'/api/v1/ledger/company-composite-transaction/{tx_locked.pk}/'
        )
        self.assertEqual(res_del.status_code, http_status.HTTP_204_NO_CONTENT)
        self.assertFalse(CompanyBankTransaction.objects.filter(pk=tx_locked.pk).exists())


class LedgerRlsSecurityIsolationTests(LedgerTestBase):
    """원장 RLS(행 단위 보안) 격리 및 IDOR 방어 정밀 검증 테스트"""

    def setUp(self):
        super().setUp()
        # 제2의 회사 생성 (타사 데이터 격리 검증용)
        self.other_company = Company.objects.create(name='(주)타사건설')
        self.other_issue_project = IssueProject.objects.create(
            company=self.other_company,
            name='타사 본사 워크스페이스',
            slug='other-hq-workspace',
            type='1',
            creator=self.admin_user,
        )

        # 본사 은행 계좌 (회사 1 vs 회사 2)
        self.bank_acc_hq1 = CompanyBankAccount.objects.create(
            company=self.company,
            bankcode=self.bank_code,
            alias_name='회사1 본사계좌',
            number='111-000-111111',
            holder='(주)테스트건설',
        )
        self.bank_acc_hq2 = CompanyBankAccount.objects.create(
            company=self.other_company,
            bankcode=self.bank_code,
            alias_name='회사2 본사계좌',
            number='222-000-222222',
            holder='(주)타사건설',
        )

        # 거래 생성 (회사 1 vs 회사 2)
        self.tx_hq1 = CompanyBankTransaction.objects.create(
            company=self.company,
            bank_account=self.bank_acc_hq1,
            deal_date=date(2026, 7, 20),
            amount=15000000,
            sort=self.sort_deposit,
            content='회사1 입금',
            creator=self.admin_user,
        )
        self.tx_hq2 = CompanyBankTransaction.objects.create(
            company=self.other_company,
            bank_account=self.bank_acc_hq2,
            deal_date=date(2026, 7, 25),
            amount=25000000,
            sort=self.sort_deposit,
            content='회사2 입금',
            creator=self.admin_user,
        )

        # 프로젝트 거래 생성 (프로젝트 A vs 프로젝트 B)
        self.tx_pr_a = ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=self.bank_acc_a,
            deal_date=date(2026, 7, 10),
            amount=5000000,
            sort=self.sort_deposit,
            content='프로젝트A 거래',
            creator=self.user_a,
        )
        self.tx_pr_b = ProjectBankTransaction.objects.create(
            project=self.project_b,
            bank_account=self.bank_acc_b,
            deal_date=date(2026, 7, 18),
            amount=8000000,
            sort=self.sort_deposit,
            content='프로젝트B 거래',
            creator=self.user_b,
        )

        # 회사1 본사 관리자 유저 (회사2에는 소속되지 않음)
        self.hq1_user = User.objects.create_user(
            username='hq1_manager', email='hq1@test.com', password='password123'
        )
        role_hq1 = Role.objects.create(
            name='회사1 본사 관리자', creator=self.admin_user, category='ibs_hq_manage'
        )
        role_hq1.permissions.add(self.perm_hq_read)
        member_hq1 = Member.objects.create(project=self.hq_issue_project, user=self.hq1_user)
        member_hq1.roles.add(role_hq1)

    def test_company_balance_by_account_rls_isolation(self):
        """본사 balance_by_account: 타 회사 계좌 잔액 노출 차단 RLS 및 권한 격리 검증"""
        self.client.force_authenticate(user=self.hq1_user)

        # 1. 권한 없는 타 회사 ID로 직접 조회 시 HqProjectModulePermission에 의해 403 Forbidden으로 원천 차단됨
        res_other = self.client.get(
            f'/api/v1/ledger/company-transaction/balance_by_account/?company={self.other_company.pk}&date=2026-12-31'
        )
        self.assertEqual(res_other.status_code, http_status.HTTP_403_FORBIDDEN)

        # 2. company 파라미터 미지정 시에도 본인이 접근 가능한 회사1의 계좌만 포함되고 타사 계좌는 제외되어야 함
        res_all = self.client.get(
            '/api/v1/ledger/company-transaction/balance_by_account/?date=2026-12-31'
        )
        self.assertEqual(res_all.status_code, http_status.HTTP_200_OK)
        account_names = [item['bank_acc'] for item in res_all.data]
        self.assertIn(self.bank_acc_hq1.alias_name, account_names)
        self.assertNotIn(self.bank_acc_hq2.alias_name, account_names)

    def test_last_deal_idor_isolation(self):
        """본사 및 프로젝트 last_deal 엔드포인트 IDOR 방어 검증"""
        # 1. 본사 last_deal: 권한 없는 타사 조회 시 403 Forbidden 차단
        self.client.force_authenticate(user=self.hq1_user)
        res_hq_other = self.client.get(
            f'/api/v1/ledger/company-transaction/last_deal/?company={self.other_company.pk}'
        )
        self.assertEqual(res_hq_other.status_code, http_status.HTTP_403_FORBIDDEN)

        # 자신의 회사 조회 시 정상 날짜 반환
        res_hq_own = self.client.get(
            f'/api/v1/ledger/company-transaction/last_deal/?company={self.company.pk}'
        )
        self.assertEqual(res_hq_own.status_code, http_status.HTTP_200_OK)
        self.assertEqual(len(res_hq_own.data['results']), 1)
        self.assertEqual(res_hq_own.data['results'][0]['deal_date'], date(2026, 7, 20))

        # 2. 프로젝트 last_deal: 프로젝트 A 권한자(user_a)가 타 프로젝트 B 조회 시 403 Forbidden 차단
        self.client.force_authenticate(user=self.user_a)
        res_pr_other = self.client.get(
            f'/api/v1/ledger/project-transaction/last_deal/?project={self.project_b.pk}'
        )
        self.assertEqual(res_pr_other.status_code, http_status.HTTP_403_FORBIDDEN)

        # 자신의 프로젝트 A 조회 시 정상 날짜 반환
        res_pr_own = self.client.get(
            f'/api/v1/ledger/project-transaction/last_deal/?project={self.project_a.pk}'
        )
        self.assertEqual(res_pr_own.status_code, http_status.HTTP_200_OK)
        self.assertEqual(len(res_pr_own.data['results']), 1)
        self.assertEqual(res_pr_own.data['results'][0]['deal_date'], date(2026, 7, 10))

    def test_affiliate_rls_isolation(self):
        """Affiliate 모델 조회 시 소속 회사 및 소속 프로젝트만 필터링되는 RLS 검증"""
        # Affiliate 데이터 생성
        aff_c1 = Affiliate.objects.create(sort='company', company=self.company)
        aff_c2 = Affiliate.objects.create(sort='company', company=self.other_company)
        aff_pa = Affiliate.objects.create(sort='project', project=self.project_a)
        aff_pb = Affiliate.objects.create(sort='project', project=self.project_b)

        # 1. 회사 1 권한만 있는 본사 관리자(hq1_user): 회사 1의 Affiliate만 열람 가능
        self.client.force_authenticate(user=self.hq1_user)
        res = self.client.get('/api/v1/ledger/affiliate/')
        self.assertEqual(res.status_code, http_status.HTTP_200_OK)
        pks = [item['pk'] for item in res.data['results']]
        self.assertIn(aff_c1.pk, pks)
        self.assertNotIn(aff_c2.pk, pks)
        self.assertNotIn(aff_pa.pk, pks)
        self.assertNotIn(aff_pb.pk, pks)

        # 2. 슈퍼유저: 전체 Affiliate 열람 가능
        self.client.force_authenticate(user=self.admin_user)
        res_admin = self.client.get('/api/v1/ledger/affiliate/')
        self.assertEqual(res_admin.status_code, http_status.HTTP_200_OK)
        admin_pks = [item['pk'] for item in res_admin.data['results']]
        self.assertIn(aff_c1.pk, admin_pks)
        self.assertIn(aff_c2.pk, admin_pks)
        self.assertIn(aff_pa.pk, admin_pks)
        self.assertIn(aff_pb.pk, admin_pks)

    def test_project_transactions_service_permission_filtering(self):
        """get_project_transactions 서비스가 사용자의 ledger.read 권한에 따라 프로젝트 거래를 정확히 필터링하는지 검증"""
        # 1. 프로젝트 A 권한자: 프로젝트 A 거래만 반환
        qs_a = get_project_transactions({}, user=self.user_a)
        pks_a = list(qs_a.values_list('pk', flat=True))
        self.assertIn(self.tx_pr_a.pk, pks_a)
        self.assertNotIn(self.tx_pr_b.pk, pks_a)

        # 2. 권한 없는 일반 유저: 0건
        no_perm_user = User.objects.create_user(
            username='noperm_user', email='noperm@test.com', password='password123'
        )
        qs_none = get_project_transactions({}, user=no_perm_user)
        self.assertEqual(qs_none.count(), 0)

        # 3. 슈퍼유저: 전체 프로젝트 거래 반환
        qs_admin = get_project_transactions({}, user=self.admin_user)
        pks_admin = list(qs_admin.values_list('pk', flat=True))
        self.assertIn(self.tx_pr_a.pk, pks_admin)
        self.assertIn(self.tx_pr_b.pk, pks_admin)


class LedgerAuditEnhancementsTests(LedgerTestBase):
    """정밀 검사 감사 지적사항 및 비즈니스 무결성 강화 검증 테스트"""

    def setUp(self):
        super().setUp()
        self.com_bank_acc = CompanyBankAccount.objects.create(
            company=self.company,
            bankcode=self.bank_code,
            alias_name='본사 계좌',
            number='100-200-3000',
        )

    def test_bank_transaction_cross_company_and_project_clean(self):
        """은행계좌와 거래 간 회사 및 프로젝트 불일치 시 ValidationError 발생 검증"""
        company2 = Company.objects.create(name='(주)타회사')
        tx_com = CompanyBankTransaction(
            company=company2,
            bank_account=self.com_bank_acc,  # self.com_bank_acc는 self.company 소속
            deal_date=date(2026, 7, 1),
            amount=100000,
            sort=self.sort_deposit,
        )
        with self.assertRaises(ValidationError) as cm:
            tx_com.clean()
        self.assertIn('bank_account', cm.exception.message_dict)

        tx_proj = ProjectBankTransaction(
            project=self.project_b,
            bank_account=self.bank_acc_a,  # self.bank_acc_a는 project_a 소속
            deal_date=date(2026, 7, 1),
            amount=100000,
            sort=self.sort_deposit,
        )
        with self.assertRaises(ValidationError) as cm:
            tx_proj.clean()
        self.assertIn('bank_account', cm.exception.message_dict)

    def test_project_accounting_entry_contract_cross_project_clean(self):
        """ProjectAccountingEntry의 계약/계약자 프로젝트 일치 및 requires_contract clean 검증"""
        # 1. 계약의 프로젝트 불일치 검증
        entry_wrong_project = ProjectAccountingEntry(
            project=self.project_b,
            account=self.account_deposit,
            amount=10000,
            contract=self.contract_a,  # self.contract_a는 project_a 소속
            transaction_id=uuid.uuid4(),
        )
        with self.assertRaises(ValidationError) as cm:
            entry_wrong_project.clean()
        self.assertIn('contract', cm.exception.message_dict)

        # 2. 계약자의 계약 불일치 검증
        other_contract = Contract.objects.create(
            project=self.project_a,
            order_group=self.order_group_a,
            unit_type=self.unit_type_a,
            key_unit=KeyUnit.objects.create(project=self.project_a, unit_type=self.unit_type_a, unit_code='A102'),
            serial_number='CONT-A-002',
            creator=self.admin_user,
        )
        other_contractor = Contractor.objects.create(
            contract=other_contract,
            name='이몽룡',
            status='2',
        )
        entry_mismatch_contractor = ProjectAccountingEntry(
            project=self.project_a,
            account=self.account_deposit,
            amount=10000,
            contract=self.contract_a,
            contractor=other_contractor,  # contractor는 other_contract 소속
            transaction_id=uuid.uuid4(),
        )
        with self.assertRaises(ValidationError) as cm:
            entry_mismatch_contractor.clean()
        self.assertIn('contractor', cm.exception.message_dict)

        # 3. requires_contract=True 계정이라도 회계 거래 입력 시 contract=None 허용 (미매칭 수납건 지원)
        entry_missing_contract = ProjectAccountingEntry(
            project=self.project_a,
            account=self.account_sales,  # requires_contract=True
            amount=10000,
            contract=None,
            transaction_id=uuid.uuid4(),
        )
        try:
            entry_missing_contract.clean()
        except ValidationError:
            self.fail("ProjectAccountingEntry with contract=None should not raise ValidationError")

    def test_cascade_delete_bank_transaction_deletes_accounting_entries(self):
        """BankTransaction.delete() 호출 시 연결된 AccountingEntry 및 ContractPayment CASCADE 삭제 검증"""
        # 1. CompanyBankTransaction 삭제 시 CompanyAccountingEntry 함께 삭제
        com_acc = CompanyAccount.objects.create(name='본사보통예금', code='1110', category='asset', depth=2)
        tx_com = CompanyBankTransaction.objects.create(
            company=self.company,
            bank_account=self.com_bank_acc,
            deal_date=date(2026, 8, 1),
            sort=self.sort_deposit,
            amount=50000,
            content='본사 입금 테스트',
        )
        entry_com = CompanyAccountingEntry.objects.create(
            company=self.company,
            transaction_id=tx_com.transaction_id,
            account=com_acc,
            amount=50000,
        )
        self.assertEqual(CompanyAccountingEntry.objects.filter(transaction_id=tx_com.transaction_id).count(), 1)
        tx_com.delete()
        self.assertEqual(CompanyAccountingEntry.objects.filter(transaction_id=tx_com.transaction_id).count(), 0)

        # 2. ProjectBankTransaction 삭제 시 ProjectAccountingEntry 및 ContractPayment 함께 삭제
        tx_proj = ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=self.bank_acc_a,
            deal_date=date(2026, 8, 1),
            sort=self.sort_deposit,
            amount=100000,
            content='프로젝트 입금 테스트',
        )
        entry_proj = ProjectAccountingEntry.objects.create(
            project=self.project_a,
            transaction_id=tx_proj.transaction_id,
            account=self.account_sales,
            amount=100000,
            contract=self.contract_a,
        )
        # entry_proj 생성 시 is_payment=True로 인해 ContractPayment가 자동 생성됨
        payment = ContractPayment.objects.get(accounting_entry=entry_proj)
        self.assertEqual(ProjectAccountingEntry.objects.filter(transaction_id=tx_proj.transaction_id).count(), 1)
        self.assertEqual(ContractPayment.objects.filter(pk=payment.pk).count(), 1)

        tx_proj.delete()
        self.assertEqual(ProjectAccountingEntry.objects.filter(transaction_id=tx_proj.transaction_id).count(), 0)
        self.assertEqual(ContractPayment.objects.filter(pk=payment.pk).count(), 0)

    def test_settlement_lock_on_direct_transaction_and_entry_destroy(self):
        """정산 마감일 이전의 은행 거래 및 분개 직접 삭제 시 차단 검증"""
        from ledger.models import ProjectLedgerCalculation
        ProjectLedgerCalculation.objects.create(
            project=self.project_a,
            calculated=date(2026, 7, 15),
            creator=self.admin_user,
        )

        # 마감일(7/15) 이전 거래 생성
        tx_proj = ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=self.bank_acc_a,
            deal_date=date(2026, 7, 10),
            sort=self.sort_deposit,
            amount=10000,
        )
        entry_proj = ProjectAccountingEntry.objects.create(
            project=self.project_a,
            transaction_id=tx_proj.transaction_id,
            account=self.account_deposit,
            amount=10000,
        )

        # 일반 담당자(self.user_a: ledger.delete 있으나 ledger.manage 없음)로 시도
        self.client.force_authenticate(user=self.user_a)
        res_del_tx = self.client.delete(f'/api/v1/ledger/project-transaction/{tx_proj.pk}/')
        self.assertEqual(res_del_tx.status_code, http_status.HTTP_400_BAD_REQUEST)

        res_del_entry = self.client.delete(f'/api/v1/ledger/project-accounting-entry/{entry_proj.pk}/')
        self.assertEqual(res_del_entry.status_code, http_status.HTTP_400_BAD_REQUEST)

    def test_account_generate_code_collision_avoidance(self):
        """Account._generate_code()가 기존 코드와 충돌 시 자동으로 다음 코드를 발급하는지 검증"""
        parent = CompanyAccount.objects.create(name='테스트대분류', category='asset', code='1000', depth=1)
        child1 = CompanyAccount.objects.create(name='테스트중분류1', parent=parent, category='asset', code='1100', depth=2)
        child2 = CompanyAccount(name='테스트중분류2', parent=parent, category='asset', depth=2)
        generated_code = child2._generate_code()
        self.assertNotEqual(generated_code, '1100')
        self.assertTrue(int(generated_code) > 1000)

    def test_protected_error_on_bank_account_destroy(self):
        """참조 중인 거래가 있는 계좌 삭제 시 400 Bad Request 반환 검증 (500 ProtectedError 방어)"""
        self.client.force_authenticate(user=self.admin_user)
        CompanyBankTransaction.objects.create(
            company=self.company,
            bank_account=self.com_bank_acc,
            deal_date=date(2026, 8, 2),
            sort=self.sort_deposit,
            amount=10000,
        )
        res = self.client.delete(f'/api/v1/ledger/company-bank-account/{self.com_bank_acc.pk}/')
        self.assertEqual(res.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn('삭제할 수 없습니다', str(res.data))

    def test_project_composite_transaction_cross_project_contract_validation(self):
        """ProjectCompositeTransaction 생성 시 타 프로젝트 계약 지정 차단 검증"""
        self.client.force_authenticate(user=self.admin_user)

        payload = {
            'project': self.project_b.pk,
            'bank_account': self.bank_acc_b.pk,
            'deal_date': '2026-07-22',
            'sort': 1,
            'amount': 10000000,
            'content': '타 프로젝트 계약 수납 시도',
            'accounting_entries': [
                {
                    'account': self.account_sales.pk,
                    'amount': 10000000,
                    'trader': '홍길동',
                    'contract': self.contract_a.pk,  # contract_a는 project_a 소속!
                }
            ],
        }

        res = self.client.post('/api/v1/ledger/project-composite-transaction/', payload, format='json')
        self.assertEqual(res.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn('accounting_entries', res.data)
        self.assertIn('일치하지 않습니다', str(res.data['accounting_entries']))

    def test_ledger_admin_query_optimization(self):
        """Admin prefetch 및 preload 동작 및 N+1 방지 메모리 검증 테스트"""
        from ledger.services.company_transaction import prefetch_company_transactions
        from ledger.services.project_transaction import prefetch_project_transactions
        from ledger.admin import preload_bank_transactions

        # 1. CompanyBankTransaction prefetch 검증
        tx_com = CompanyBankTransaction.objects.create(
            company=self.company,
            bank_account=self.com_bank_acc,
            deal_date=date(2026, 7, 23),
            sort=self.sort_deposit,
            amount=150000,
            content='본사 입금 테스트',
        )
        CompanyAccountingEntry.objects.create(
            company=self.company,
            transaction_id=tx_com.transaction_id,
            account=CompanyAccount.objects.create(code='4110', name='매출', category='revenue', depth=2),
            amount=150000,
            trader='매출처',
        )

        prefetch_company_transactions([tx_com])
        self.assertTrue(hasattr(tx_com, 'prefetched_accounting_entries'))
        self.assertEqual(len(tx_com.prefetched_accounting_entries), 1)
        self.assertTrue(tx_com.is_balanced)

        # 2. ProjectAccountingEntry preload 검증
        tx_proj = ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=self.bank_acc_a,
            deal_date=date(2026, 7, 24),
            sort=self.sort_withdraw,
            amount=50000,
            content='프로젝트 출금 테스트',
        )
        entry_proj = ProjectAccountingEntry.objects.create(
            project=self.project_a,
            transaction_id=tx_proj.transaction_id,
            account=self.account_expense,
            amount=50000,
            trader='출금처',
        )

        preload_bank_transactions([entry_proj], ProjectBankTransaction)
        self.assertTrue(hasattr(entry_proj, '_related_transaction'))
        self.assertEqual(entry_proj._related_transaction.pk, tx_proj.pk)
        self.assertEqual(entry_proj.sort, self.sort_withdraw)

    def test_account_hierarchy_filter_and_search_and_combination(self):
        """상위 계정(code='1000' -> 하위 '1010') 트리 탐색 필터링 및 카테고리+검색어 AND 결합 검증"""
        from ledger.services.company_transaction import get_company_transactions

        # 4자리 코드 체계: 부모 '1000' -> 자식 '1010' (code__startswith로는 매칭 불가했던 케이스)
        parent_acc = ProjectAccount.objects.create(
            code='1000', name='프로젝트자산대분류', category='asset', direction='deposit',
            depth=1, is_category_only=True, is_active=True
        )
        child_acc = ProjectAccount.objects.create(
            code='1010', name='프로젝트단기예금', parent=parent_acc, category='asset', direction='deposit',
            depth=2, is_category_only=False, is_active=True
        )

        tx_asset = ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=self.bank_acc_a,
            deal_date=date(2026, 8, 10),
            sort=self.sort_deposit,
            amount=200000,
            content='공통검색키워드 자산입금',
        )
        ProjectAccountingEntry.objects.create(
            project=self.project_a,
            transaction_id=tx_asset.transaction_id,
            account=child_acc,
            amount=200000,
            trader='자산거래처',
        )

        tx_expense = ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=self.bank_acc_a,
            deal_date=date(2026, 8, 11),
            sort=self.sort_withdraw,
            amount=300000,
            content='공통검색키워드 비용출금',
        )
        ProjectAccountingEntry.objects.create(
            project=self.project_a,
            transaction_id=tx_expense.transaction_id,
            account=self.account_expense,  # category='expense'
            amount=300000,
            trader='비용거래처',
        )

        # 1. 상위 분류 계정(parent_acc, code='1000')으로 필터링 시 하위 계정('1010') 거래가 조회되어야 함
        qs_by_parent = get_project_transactions({'account': parent_acc.pk}, user=self.admin_user)
        pks_by_parent = list(qs_by_parent.values_list('pk', flat=True))
        self.assertIn(tx_asset.pk, pks_by_parent)
        self.assertNotIn(tx_expense.pk, pks_by_parent)

        # 2. 상위 계정 이름(account_name='프로젝트자산대분류') 검색 시에도 하위 계정 거래 조회
        qs_by_name = get_project_transactions({'account_name': '프로젝트자산대분류'}, user=self.admin_user)
        self.assertIn(tx_asset.pk, list(qs_by_name.values_list('pk', flat=True)))

        # 3. account_category='asset' 과 search='공통검색키워드' 동시 지정 시 AND 조건으로 동작해야 함
        qs_combined = get_project_transactions(
            {'account_category': 'asset', 'search': '공통검색키워드'},
            user=self.admin_user
        )
        combined_pks = list(qs_combined.values_list('pk', flat=True))
        self.assertIn(tx_asset.pk, combined_pks)
        self.assertNotIn(tx_expense.pk, combined_pks)

        # 4. 본사(Company) 상위 계정('2000' -> '2010') 트리 필터링 및 AND 검색 검증
        com_parent = CompanyAccount.objects.create(
            code='2000', name='본사부채대분류', category='liability', direction='deposit',
            depth=1, is_category_only=True, is_active=True
        )
        com_child = CompanyAccount.objects.create(
            code='2010', name='본사단기차입금', parent=com_parent, category='liability', direction='deposit',
            depth=2, is_category_only=False, is_active=True
        )
        tx_com = CompanyBankTransaction.objects.create(
            company=self.company,
            bank_account=self.com_bank_acc,
            deal_date=date(2026, 8, 12),
            sort=self.sort_deposit,
            amount=500000,
            content='본사차입금입금',
        )
        CompanyAccountingEntry.objects.create(
            company=self.company,
            transaction_id=tx_com.transaction_id,
            account=com_child,
            amount=500000,
            trader='차입거래처',
        )
        qs_com = get_company_transactions({'account': com_parent.pk})
        self.assertIn(tx_com.pk, list(qs_com.values_list('pk', flat=True)))

    def test_prefetch_project_transactions_eliminates_n_plus_1_queries(self):
        """prefetch_project_transactions 적용 후 ProjectBankTransactionSerializer 직렬화 시 추가 쿼리 0건 검증"""
        from ledger.services.project_transaction import prefetch_project_transactions
        from apiV1.serializers.ledger import ProjectBankTransactionSerializer

        txs = []
        for idx in range(5):
            tx = ProjectBankTransaction.objects.create(
                project=self.project_a,
                bank_account=self.bank_acc_a,
                deal_date=date(2026, 8, 15),
                sort=self.sort_deposit,
                amount=100000 * (idx + 1),
                content=f'대량직렬화테스트-{idx}',
                creator=self.admin_user,
            )
            ProjectAccountingEntry.objects.create(
                project=self.project_a,
                transaction_id=tx.transaction_id,
                account=self.account_sales,
                amount=100000 * (idx + 1),
                contract=self.contract_a,
                contractor=self.contractor_a,
                trader=f'거래처-{idx}',
            )
            txs.append(tx)

        loaded_txs = list(
            ProjectBankTransaction.objects.filter(pk__in=[t.pk for t in txs]).select_related(
                'project', 'bank_account', 'sort', 'creator'
            )
        )
        prefetch_project_transactions(loaded_txs)

        with self.assertNumQueries(0):
            serialized = ProjectBankTransactionSerializer(loaded_txs, many=True).data
            self.assertEqual(len(serialized), 5)

    def test_put_composite_transaction_balance_and_split_overpayment_validation(self):
        """PUT 전체 교체 시 삭제된 분개 제외 합계 검증 및 동일 계약 분할 분개 합산 초과 수납 차단 검증"""
        self.client.force_authenticate(user=self.user_a)

        # 1. 동일 계약(잔여 5억)에 대해 3억 + 3억 = 6억으로 분할 수납 시도 시 합산 금액으로 차단되어야 함
        split_overpay_payload = {
            'project': self.project_a.pk,
            'bank_account': self.bank_acc_a.pk,
            'deal_date': '2026-08-20',
            'amount': 600000000,
            'sort': 1,
            'content': '분할 수납 초과 시도',
            'accounting_entries': [
                {
                    'account': self.account_sales.pk,
                    'amount': 300000000,
                    'contract': self.contract_a.pk,
                    'contractor': self.contractor_a.pk,
                    'trader': '홍길동',
                },
                {
                    'account': self.account_sales.pk,
                    'amount': 300000000,
                    'contract': self.contract_a.pk,
                    'contractor': self.contractor_a.pk,
                    'trader': '홍길동',
                },
            ],
        }
        res_overpay = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            data=split_overpay_payload,
            format='json',
        )
        self.assertEqual(res_overpay.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn('잔여 미납액', str(res_overpay.data))

        # 2. 정상 분할 거래(50,000 + 50,000 = 100,000) 생성 후 PUT으로 분개 1개만 남기고 거래금액을 100,000으로 유지하면 불일치 차단
        create_res = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            data={
                'project': self.project_a.pk,
                'bank_account': self.bank_acc_a.pk,
                'deal_date': '2026-08-21',
                'amount': 100000,
                'sort': 1,
                'content': '분할 입금',
                'accounting_entries': [
                    {'account': self.account_deposit.pk, 'amount': 50000, 'trader': 'A'},
                    {'account': self.account_deposit.pk, 'amount': 50000, 'trader': 'B'},
                ],
            },
            format='json',
        )
        self.assertEqual(create_res.status_code, http_status.HTTP_201_CREATED)
        tx_pk = create_res.data['bank_transaction']['pk']
        first_entry_pk = create_res.data['accounting_entries'][0]['pk']

        # PUT 요청으로 분개 1건(50,000원)만 전달하면서 은행 거래금액은 100,000원인 경우 400 에러 발생해야 함
        put_unbalanced_res = self.client.put(
            f'/api/v1/ledger/project-composite-transaction/{tx_pk}/',
            data={
                'project': self.project_a.pk,
                'bank_account': self.bank_acc_a.pk,
                'deal_date': '2026-08-21',
                'amount': 100000,
                'sort': 1,
                'content': '분할 입금 수정',
                'accounting_entries': [
                    {'pk': first_entry_pk, 'account': self.account_deposit.pk, 'amount': 50000, 'trader': 'A'},
                ],
            },
            format='json',
        )
        self.assertEqual(put_unbalanced_res.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn('accounting_entries', put_unbalanced_res.data)

        # PUT 요청으로 은행 거래금액도 50,000원으로 맞추면 정상 업데이트 및 updator 기록
        put_balanced_res = self.client.put(
            f'/api/v1/ledger/project-composite-transaction/{tx_pk}/',
            data={
                'project': self.project_a.pk,
                'bank_account': self.bank_acc_a.pk,
                'deal_date': '2026-08-21',
                'amount': 50000,
                'sort': 1,
                'content': '분할 입금 정상 축소',
                'accounting_entries': [
                    {'pk': first_entry_pk, 'account': self.account_deposit.pk, 'amount': 50000, 'trader': 'A'},
                ],
            },
            format='json',
        )
        self.assertEqual(put_balanced_res.status_code, http_status.HTTP_200_OK)
        updated_tx = ProjectBankTransaction.objects.get(pk=tx_pk)
        self.assertEqual(updated_tx.updator, self.user_a)

    def test_settlement_lock_on_entry_update_and_readonly_master_endpoints(self):
        """정산 마감일 이전 분개 수정 차단, 마스터 엔드포인트 쓰기 권한 방어 및 엑셀 내보내기 RLS 검증"""
        ProjectLedgerCalculation.objects.create(
            project=self.project_a,
            calculated=date(2026, 7, 15),
            creator=self.admin_user,
        )
        tx_locked = ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=self.bank_acc_a,
            deal_date=date(2026, 7, 10),
            sort=self.sort_deposit,
            amount=100000,
            content='마감 거래',
        )
        entry_locked = ProjectAccountingEntry.objects.create(
            project=self.project_a,
            transaction_id=tx_locked.transaction_id,
            account=self.account_deposit,
            amount=100000,
            trader='기존거래처',
        )

        # 1. 일반 담당자(user_a, ledger.manage 없음)가 마감된 분개의 거래처(중요 필드) 수정 시도 -> 400 차단
        self.client.force_authenticate(user=self.user_a)
        res_patch_trader = self.client.patch(
            f'/api/v1/ledger/project-accounting-entry/{entry_locked.pk}/',
            data={'trader': '변경거래처'},
            format='json',
        )
        self.assertEqual(res_patch_trader.status_code, http_status.HTTP_400_BAD_REQUEST)

        # 단, 계정과목(account)만 단독 변경하는 것은 허용됨
        other_acc = ProjectAccount.objects.create(
            code='1120', name='별단예금', category='asset', direction='deposit', is_active=True
        )
        res_patch_acc = self.client.patch(
            f'/api/v1/ledger/project-accounting-entry/{entry_locked.pk}/',
            data={'account': other_acc.pk},
            format='json',
        )
        self.assertEqual(res_patch_acc.status_code, http_status.HTTP_200_OK)

        # 2. 일반 담당자(user_a)가 BankCode 또는 ProjectAccount 마스터 생성 시도 -> 403 Forbidden
        res_bank_code = self.client.post(
            '/api/v1/ledger/bank-code/',
            data={'code': '999', 'name': '불법은행'},
            format='json',
        )
        self.assertEqual(res_bank_code.status_code, http_status.HTTP_403_FORBIDDEN)

        res_proj_acc = self.client.post(
            '/api/v1/ledger/project-account/',
            data={'code': '9999', 'name': '불법계정', 'category': 'expense', 'direction': 'withdraw'},
            format='json',
        )
        self.assertEqual(res_proj_acc.status_code, http_status.HTTP_403_FORBIDDEN)

        # 3. LastDealDate 엔드포인트는 ReadOnly이므로 슈퍼유저라도 POST/DELETE 시 405 Method Not Allowed 반환
        self.client.force_authenticate(user=self.admin_user)
        res_last_deal_post = self.client.post('/api/v1/ledger/project-last-deal-date/', data={}, format='json')
        self.assertEqual(res_last_deal_post.status_code, http_status.HTTP_405_METHOD_NOT_ALLOWED)
        res_com_last_deal_post = self.client.post('/api/v1/ledger/company-last-deal-date/', data={}, format='json')
        self.assertEqual(res_com_last_deal_post.status_code, http_status.HTTP_405_METHOD_NOT_ALLOWED)

        # 4. 엑셀 내보내기 엔드포인트 RLS: user_a(프로젝트 A 권한만 보유)가 프로젝트 B 엑셀 다운로드 시도 -> 403 차단
        self.client.force_login(self.user_a)
        res_excel_b = self.client.get(f'/excel/pro-balance/?project={self.project_b.pk}')
        self.assertEqual(res_excel_b.status_code, http_status.HTTP_403_FORBIDDEN)

        res_excel_tx_b = self.client.get(f'/excel/pro-trans/?project={self.project_b.pk}')
        self.assertEqual(res_excel_tx_b.status_code, http_status.HTTP_403_FORBIDDEN)

        # 반면 권한이 있는 프로젝트 A 엑셀 다운로드는 200 OK
        res_excel_a = self.client.get(f'/excel/pro-balance/?project={self.project_a.pk}')
        self.assertEqual(res_excel_a.status_code, http_status.HTTP_200_OK)


class AdminHtmlRenderingTests(LedgerTestBase):
    """Django Admin HTML 헬퍼가 구조적 HTML을 유지하면서 XSS 문자열을 이스케이프하는지 검증"""

    def test_related_accounting_entries_escapes_html_and_preserves_links(self):
        from ledger.admin import _render_related_accounting_entries

        xss_account = ProjectAccount.objects.create(
            code='9910',
            name='<script>alert("xss")</script>',
            category='asset',
            direction='deposit',
            is_active=True,
            is_category_only=False,
        )
        tx = ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=self.bank_acc_a,
            deal_date=date(2026, 8, 1),
            amount=1000000,
            sort=self.sort_deposit,
            content='관리자 HTML 테스트',
            creator=self.admin_user,
        )
        entry = ProjectAccountingEntry.objects.create(
            transaction_id=tx.transaction_id,
            project=self.project_a,
            account=xss_account,
            amount=1000000,
            trader='테스트거래처',
        )

        rendered = str(
            _render_related_accounting_entries(tx, ProjectAccountingEntry, 'projectaccountingentry')
        )
        self.assertIn(f'/admin/ledger/projectaccountingentry/{entry.pk}/change/', rendered)
        self.assertIn('+ 추가', rendered)
        self.assertNotIn('<script>', rendered)
        self.assertIn('&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;', rendered)

        tx_empty = ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=self.bank_acc_a,
            deal_date=date(2026, 8, 2),
            amount=500000,
            sort=self.sort_deposit,
            content='분개 없는 거래',
            creator=self.admin_user,
        )
        empty_rendered = str(
            _render_related_accounting_entries(
                tx_empty, ProjectAccountingEntry, 'projectaccountingentry'
            )
        )
        self.assertIn(f'/admin/ledger/projectaccountingentry/add/?transaction_id={tx_empty.transaction_id}', empty_rendered)
        self.assertIn('+ 회계분개 추가', empty_rendered)

    def test_payment_admin_html_escapes_account_name_and_preserves_badges(self):
        from ledger.admin import ProjectAccountAdmin
        from payment.admin import ContractPaymentAdmin

        parent_acc = ProjectAccount.objects.create(
            code='9900',
            name='상위계정',
            category='asset',
            direction='deposit',
            is_active=True,
            is_category_only=True,
        )
        ProjectAccount.objects.create(
            code='9901',
            name='<b>XSS</b>',
            parent=parent_acc,
            category='asset',
            direction='deposit',
            is_active=True,
            is_category_only=False,
        )
        children_html = str(ProjectAccountAdmin(ProjectAccount, admin.site).children_display(parent_acc))
        self.assertIn('+ 하위 계정 추가', children_html)
        self.assertNotIn('<b>XSS</b>', children_html)
        self.assertIn('&lt;b&gt;XSS&lt;/b&gt;', children_html)

        payment_admin = ContractPaymentAdmin(ContractPayment, admin.site)
        xss_stub = SimpleNamespace(
            is_payment_mismatch=True,
            contract=self.contract_a,
            accounting_entry=SimpleNamespace(
                account=SimpleNamespace(name='<img src=x onerror=alert(1)>', is_payment=False)
            ),
        )

        badge_html = str(payment_admin.payment_status_display(xss_stub))
        self.assertIn('<span style="color: red; font-weight: bold;">❌ 계정 불일치</span>', badge_html)

        detail_html = str(payment_admin.payment_mismatch_info(xss_stub))
        self.assertIn('<div style="color: red;">', detail_html)
        self.assertNotIn('<img ', detail_html)
        self.assertIn('&lt;img src=x onerror=alert(1)&gt;', detail_html)

    def test_account_ordering_and_non_numeric_parent_code_generation(self):
        """계정 과목 정렬 파라미터(?ordering=created_at 등) 500 에러 방어 및 비숫자 상위 계정 코드 폴백 검증"""
        self.client.force_authenticate(user=self.admin_user)

        res_com = self.client.get('/api/v1/ledger/company-account/?ordering=created_at')
        self.assertEqual(res_com.status_code, http_status.HTTP_200_OK)

        res_proj = self.client.get('/api/v1/ledger/project-account/?ordering=-depth')
        self.assertEqual(res_proj.status_code, http_status.HTTP_200_OK)

        manual_parent = CompanyAccount.objects.create(
            code='A100', name='수동코드대분류', category='asset', direction='deposit', is_category_only=True
        )
        child1 = CompanyAccount.objects.create(
            name='자동하위1', parent=manual_parent, category='asset', direction='deposit'
        )
        child2 = CompanyAccount.objects.create(
            name='자동하위2', parent=manual_parent, category='asset', direction='deposit'
        )
        self.assertEqual(child1.code, 'A100-01')
        self.assertEqual(child2.code, 'A100-02')

    def test_accounting_entry_rls_and_cross_entity_validation(self):
        """회계 분개 생성/수정 시 타 프로젝트·타 회사 거래 연결 및 권한 외 접근 차단 검증"""
        tx_b = ProjectBankTransaction.objects.create(
            project=self.project_b,
            bank_account=self.bank_acc_b,
            deal_date=date(2026, 8, 5),
            sort=self.sort_deposit,
            amount=100000,
            content='프로젝트B 입금',
        )

        # 1. user_a(프로젝트 A 권한만 보유)가 프로젝트 B 소속 분개 생성 시도 -> 403 차단
        self.client.force_authenticate(user=self.user_a)
        res_forbidden = self.client.post(
            '/api/v1/ledger/project-accounting-entry/',
            data={
                'project': self.project_b.pk,
                'transaction_id': str(tx_b.transaction_id),
                'account': self.account_deposit.pk,
                'amount': 100000,
            },
            format='json',
        )
        self.assertEqual(res_forbidden.status_code, http_status.HTTP_403_FORBIDDEN)

        # 2. 프로젝트 A 분개를 생성하면서 프로젝트 B의 transaction_id 연결 시도 -> 400 차단
        res_cross_tx = self.client.post(
            '/api/v1/ledger/project-accounting-entry/',
            data={
                'project': self.project_a.pk,
                'transaction_id': str(tx_b.transaction_id),
                'account': self.account_deposit.pk,
                'amount': 100000,
            },
            format='json',
        )
        self.assertEqual(res_cross_tx.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn('transaction_id', res_cross_tx.data)

    def test_composite_patch_split_overpayment_and_requires_affiliate_validation(self):
        """복합 거래 PATCH 시 분할 수납 합산 초과 차단 및 본사 계정 requires_affiliate 부분 수정 검증"""
        self.client.force_authenticate(user=self.user_a)

        # 1. 계약 총액 5억인 contract_a에 대해 3억 + 2억 = 5억 분할 수납 생성
        create_res = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            data={
                'project': self.project_a.pk,
                'bank_account': self.bank_acc_a.pk,
                'deal_date': '2026-08-25',
                'amount': 500000000,
                'sort': 1,
                'content': '분할 완납 거래',
                'accounting_entries': [
                    {
                        'account': self.account_sales.pk,
                        'amount': 300000000,
                        'contract': self.contract_a.pk,
                        'contractor': self.contractor_a.pk,
                        'trader': '홍길동',
                    },
                    {
                        'account': self.account_sales.pk,
                        'amount': 200000000,
                        'contract': self.contract_a.pk,
                        'contractor': self.contractor_a.pk,
                        'trader': '홍길동',
                    },
                ],
            },
            format='json',
        )
        self.assertEqual(create_res.status_code, http_status.HTTP_201_CREATED)
        tx_pk = create_res.data['bank_transaction']['pk']
        second_entry_pk = create_res.data['accounting_entries'][1]['pk']

        # PATCH로 두 번째 분개만 2억 -> 3억으로 증액 시도 (첫 번째 분개 3억은 payload 미포함, 합계 6억 > 5억) -> 400 차단
        patch_overpay_res = self.client.patch(
            f'/api/v1/ledger/project-composite-transaction/{tx_pk}/',
            data={
                'amount': 600000000,
                'accounting_entries': [
                    {'pk': second_entry_pk, 'amount': 300000000},
                ],
            },
            format='json',
        )
        self.assertEqual(patch_overpay_res.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn('잔여 미납액', str(patch_overpay_res.data))

        # 2. 본사 requires_affiliate=True 계정의 PATCH 시 affiliate 누락/해제 차단 검증
        self.client.force_authenticate(user=self.admin_user)
        aff_acc = CompanyAccount.objects.create(
            code='1350',
            name='관계사대여금',
            category='asset',
            direction='withdraw',
            requires_affiliate=True,
            is_active=True,
        )
        aff = Affiliate.objects.create(sort='project', project=self.project_a)
        com_bank = CompanyBankAccount.objects.create(
            company=self.company, bankcode=self.bank_code, alias_name='본사주계좌', number='900-100-200'
        )
        com_create_res = self.client.post(
            '/api/v1/ledger/company-composite-transaction/',
            data={
                'company': self.company.pk,
                'bank_account': com_bank.pk,
                'deal_date': '2026-08-26',
                'sort': 2,
                'amount': 1000000,
                'content': '관계사 대여',
                'accounting_entries': [
                    {'account': aff_acc.pk, 'amount': 1000000, 'affiliate': aff.pk, 'trader': '관계사'},
                ],
            },
            format='json',
        )
        self.assertEqual(com_create_res.status_code, http_status.HTTP_201_CREATED)
        com_tx_pk = com_create_res.data['bank_transaction']['pk']
        com_entry_pk = com_create_res.data['accounting_entries'][0]['pk']

        # PATCH로 affiliate만 None으로 해제 시도 -> 400 차단
        com_patch_res = self.client.patch(
            f'/api/v1/ledger/company-composite-transaction/{com_tx_pk}/',
            data={
                'accounting_entries': [
                    {'pk': com_entry_pk, 'affiliate': None},
                ],
            },
            format='json',
        )
        self.assertEqual(com_patch_res.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn('관계회사/프로젝트 선택이 필수', str(com_patch_res.data))

    def test_import_job_display_and_bank_transaction_resource_uuid_generation(self):
        """ImportJob 리소스 표시명 및 BankTransactionResource 빈 id/transaction_id 행 UUID 자동 생성 검증"""
        from ledger.models import ImportJob
        from ledger.resources import CompanyBankTransactionResource, ProjectBankTransactionResource

        job = ImportJob(
            job_type='import',
            resource_type='company_bank_transaction',
            status=ImportJob.COMPLETED,
        )
        self.assertIn('CompanyBankTransaction', str(job))

        com_res = CompanyBankTransactionResource()
        row_com = {'id': '', 'transaction_id': ''}
        com_res.before_import_row(row_com)
        self.assertIsNone(row_com['id'])
        self.assertTrue(bool(row_com['transaction_id']))

        proj_res = ProjectBankTransactionResource()
        row_proj = {'id': '   ', 'transaction_id': None}
        proj_res.before_import_row(row_proj)
        self.assertIsNone(row_proj['id'])
        self.assertTrue(bool(row_proj['transaction_id']))

    def test_company_transaction_find_page_and_rls(self):
        """본사 은행 거래 find_page 액션의 페이지 계산, 필터 조합, RLS 차단, 예외 처리 검증"""
        other_company = Company.objects.create(name='(주)타사찾기')
        com_bank_a = CompanyBankAccount.objects.create(
            company=self.company, bankcode=self.bank_code, alias_name='본사계좌A', number='100-200-300'
        )
        com_bank_other = CompanyBankAccount.objects.create(
            company=other_company, bankcode=self.bank_code, alias_name='타사계좌', number='999-888-777'
        )
        acc_rev = CompanyAccount.objects.create(
            code='4105', name='기타수수료수익', category='revenue', direction='deposit',
            is_active=True, is_category_only=False
        )
        acc_exp = CompanyAccount.objects.create(
            code='5105', name='기타지급비용', category='expense', direction='withdraw',
            is_active=True, is_category_only=False
        )

        # 20건 생성 (최신순 -deal_date, -created_at -> day 20이 1페이지 첫 번째, day 03이 2페이지)
        txs = []
        for idx in range(1, 21):
            tx = CompanyBankTransaction.objects.create(
                company=self.company,
                bank_account=com_bank_a,
                deal_date=date(2026, 8, idx),
                amount=100000 * idx,
                sort=self.sort_deposit if idx % 2 == 0 else self.sort_withdraw,
                content=f'거래 {idx:02d}',
                creator=self.admin_user,
            )
            CompanyAccountingEntry.objects.create(
                transaction_id=tx.transaction_id,
                company=self.company,
                account=acc_rev if idx % 2 == 0 else acc_exp,
                amount=100000 * idx,
                trader=f'거래처{idx}',
            )
            txs.append(tx)

        other_tx = CompanyBankTransaction.objects.create(
            company=other_company,
            bank_account=com_bank_other,
            deal_date=date(2026, 8, 25),
            amount=500000,
            sort=self.sort_deposit,
            content='타사 거래',
            creator=self.admin_user,
        )

        # hq.ledger.read 권한 사용자 구성
        hq_reader = User.objects.create_user(
            username='hq_find_page_reader', email='hqfp@test.com', password='password123'
        )
        role_hq_read = Role.objects.create(
            name='본사 원장 열람자(FP)', creator=self.admin_user, category='ibs_hq_manage'
        )
        role_hq_read.permissions.add(self.perm_hq_read)
        member_hq = Member.objects.create(project=self.hq_issue_project, user=hq_reader)
        member_hq.roles.add(role_hq_read)

        self.client.force_authenticate(user=hq_reader)

        # 1. 최신 거래(day 20, index 19) -> 1페이지
        res_p1 = self.client.get(
            f'/api/v1/ledger/company-transaction/find_page/?company={self.company.pk}&highlight_id={txs[19].pk}'
        )
        self.assertEqual(res_p1.status_code, http_status.HTTP_200_OK)
        self.assertEqual(res_p1.data['page'], 1)

        # 2. 18번째(day 03, index 2) -> 앞에 17개(day 20..04) -> 2페이지
        res_p2 = self.client.get(
            f'/api/v1/ledger/company-transaction/find_page/?company={self.company.pk}&highlight_id={txs[2].pk}'
        )
        self.assertEqual(res_p2.status_code, http_status.HTTP_200_OK)
        self.assertEqual(res_p2.data['page'], 2)

        # 3. 필터 적용 (account_category=revenue 는 10건만 남음 -> day 04(index 3)는 revenue 중 9번째 -> 1페이지)
        res_filtered = self.client.get(
            f'/api/v1/ledger/company-transaction/find_page/?company={self.company.pk}&account_category=revenue&highlight_id={txs[3].pk}'
        )
        self.assertEqual(res_filtered.status_code, http_status.HTTP_200_OK)
        self.assertEqual(res_filtered.data['page'], 1)

        # 4. 타사 거래 조회 시 RLS 필터링으로 404 반환
        res_rls = self.client.get(
            f'/api/v1/ledger/company-transaction/find_page/?highlight_id={other_tx.pk}'
        )
        self.assertEqual(res_rls.status_code, http_status.HTTP_404_NOT_FOUND)

        # 5. 잘못된/누락된 파라미터 -> 400 반환
        res_missing = self.client.get('/api/v1/ledger/company-transaction/find_page/')
        self.assertEqual(res_missing.status_code, http_status.HTTP_400_BAD_REQUEST)
        res_invalid = self.client.get('/api/v1/ledger/company-transaction/find_page/?highlight_id=abc')
        self.assertEqual(res_invalid.status_code, http_status.HTTP_400_BAD_REQUEST)

    def test_project_find_page_filters_and_rls(self):
        """프로젝트 find_page가 project/is_imprest/account_category/limit 필터와 RLS를 준수하는지 검증"""
        imprest_bank = ProjectBankAccount.objects.create(
            project=self.project_a,
            bankcode=self.bank_code,
            alias_name='운영비계좌A',
            number='111-222-333',
            is_imprest=True,
        )
        txs = []
        for idx in range(1, 21):
            tx = ProjectBankTransaction.objects.create(
                project=self.project_a,
                bank_account=imprest_bank if idx % 5 == 0 else self.bank_acc_a,
                deal_date=date(2026, 8, idx),
                amount=100000 * idx,
                sort=self.sort_deposit if idx % 2 == 0 else self.sort_withdraw,
                content=f'프로젝트 거래 {idx:02d}',
                creator=self.admin_user,
            )
            ProjectAccountingEntry.objects.create(
                transaction_id=tx.transaction_id,
                project=self.project_a,
                account=self.account_deposit if idx % 2 == 0 else self.account_expense,
                amount=100000 * idx,
                trader=f'거래처{idx}',
            )
            txs.append(tx)

        other_tx = ProjectBankTransaction.objects.create(
            project=self.project_b,
            bank_account=self.bank_acc_b,
            deal_date=date(2026, 8, 25),
            amount=500000,
            sort=self.sort_deposit,
            content='타 프로젝트 거래',
            creator=self.admin_user,
        )

        self.client.force_authenticate(user=self.user_a)

        # 1. 최신 거래(day 20, index 19) -> 1페이지
        res_p1 = self.client.get(
            f'/api/v1/ledger/project-transaction/find_page/?project={self.project_a.pk}&highlight_id={txs[19].pk}'
        )
        self.assertEqual(res_p1.status_code, http_status.HTTP_200_OK)
        self.assertEqual(res_p1.data['page'], 1)

        # 2. 전체 project_a 기준 day 03(index 2) -> 앞에 17건 -> 2페이지
        res_p2 = self.client.get(
            f'/api/v1/ledger/project-transaction/find_page/?project={self.project_a.pk}&highlight_id={txs[2].pk}'
        )
        self.assertEqual(res_p2.status_code, http_status.HTTP_200_OK)
        self.assertEqual(res_p2.data['page'], 2)

        # 3. is_imprest=true 필터 (day 5,10,15,20 4건만 남음 -> day 05(index 4)도 1페이지)
        res_imprest = self.client.get(
            f'/api/v1/ledger/project-transaction/find_page/?project={self.project_a.pk}&is_imprest=true&highlight_id={txs[4].pk}'
        )
        self.assertEqual(res_imprest.status_code, http_status.HTTP_200_OK)
        self.assertEqual(res_imprest.data['page'], 1)

        # 4. account_category 필터 적용 (자산 입금 10건만 남음 -> day 02(index 1)도 1페이지)
        res_filtered = self.client.get(
            f'/api/v1/ledger/project-transaction/find_page/?project={self.project_a.pk}&account_category=asset&highlight_id={txs[1].pk}'
        )
        self.assertEqual(res_filtered.status_code, http_status.HTTP_200_OK)
        self.assertEqual(res_filtered.data['page'], 1)

        # 5. 타 프로젝트 거래 조회 시 RLS 차단 (404)
        res_rls = self.client.get(
            f'/api/v1/ledger/project-transaction/find_page/?highlight_id={other_tx.pk}'
        )
        self.assertEqual(res_rls.status_code, http_status.HTTP_404_NOT_FOUND)

        # 6. 잘못된/누락된 파라미터 -> 400
        res_missing = self.client.get('/api/v1/ledger/project-transaction/find_page/')
        self.assertEqual(res_missing.status_code, http_status.HTTP_400_BAD_REQUEST)
        res_invalid = self.client.get('/api/v1/ledger/project-transaction/find_page/?highlight_id=abc')
        self.assertEqual(res_invalid.status_code, http_status.HTTP_400_BAD_REQUEST)

    def test_project_balance_by_account_directpay_filter(self):
        """프로젝트 balance_by_account가 직불(direct/bank_account__directpay) 및 잔액 필터를 정확히 반영하는지 검증"""
        directpay_bank = ProjectBankAccount.objects.create(
            project=self.project_a,
            bankcode=self.bank_code,
            alias_name='직불계좌A',
            number='555-666-777',
            directpay=True,
        )
        zero_bank = ProjectBankAccount.objects.create(
            project=self.project_a,
            bankcode=self.bank_code,
            alias_name='잔고영계좌A',
            number='888-999-000',
            directpay=False,
        )
        ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=self.bank_acc_a,
            deal_date=date(2026, 8, 10),
            amount=300000,
            sort=self.sort_deposit,
            content='일반 계좌 입금',
            creator=self.admin_user,
        )
        ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=directpay_bank,
            deal_date=date(2026, 8, 10),
            amount=500000,
            sort=self.sort_deposit,
            content='직불 계좌 입금',
            creator=self.admin_user,
        )
        ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=zero_bank,
            deal_date=date(2026, 8, 9),
            amount=100000,
            sort=self.sort_deposit,
            content='잔고영 입금',
            creator=self.admin_user,
        )
        ProjectBankTransaction.objects.create(
            project=self.project_a,
            bank_account=zero_bank,
            deal_date=date(2026, 8, 10),
            amount=100000,
            sort=self.sort_withdraw,
            content='잔고영 출금',
            creator=self.admin_user,
        )

        self.client.force_authenticate(user=self.user_a)

        # 1. 기본/direct=0 + is_balance=true: 직불계좌와 잔액 0 계좌 모두 제외
        res_default = self.client.get(
            f'/api/v1/ledger/project-transaction/balance_by_account/?project={self.project_a.pk}&date=2026-08-10&direct=0&is_balance=true'
        )
        self.assertEqual(res_default.status_code, http_status.HTTP_200_OK)
        names_default = [row['bank_acc'] for row in res_default.data]
        self.assertIn(self.bank_acc_a.alias_name, names_default)
        self.assertNotIn('직불계좌A', names_default)
        self.assertNotIn('잔고영계좌A', names_default)

        # 2. direct=i: 직불계좌 포함
        res_direct = self.client.get(
            f'/api/v1/ledger/project-transaction/balance_by_account/?project={self.project_a.pk}&date=2026-08-10&direct=i&is_balance=true'
        )
        self.assertEqual(res_direct.status_code, http_status.HTTP_200_OK)
        names_direct = [row['bank_acc'] for row in res_direct.data]
        self.assertIn(self.bank_acc_a.alias_name, names_direct)
        self.assertIn('직불계좌A', names_direct)
        self.assertNotIn('잔고영계좌A', names_direct)

        # 3. is_balance 빈 문자열 + bank_account__directpay=i: 잔액 0 계좌 및 직불계좌 모두 포함
        res_all = self.client.get(
            f'/api/v1/ledger/project-transaction/balance_by_account/?project={self.project_a.pk}&date=2026-08-10&bank_account__directpay=i&is_balance='
        )
        self.assertEqual(res_all.status_code, http_status.HTTP_200_OK)
        names_all = [row['bank_acc'] for row in res_all.data]
        self.assertIn('직불계좌A', names_all)
        self.assertIn('잔고영계좌A', names_all)


class LedgerAuditHardeningRegressionTests(LedgerTestBase):
    """원장 앱 감사 조치 전반에 대한 회귀 테스트"""

    def setUp(self):
        super().setUp()
        self.sort_withdraw, _ = AccountSort.objects.get_or_create(pk=2, defaults={'name': '출금'})
        self.perm_hq_create, _ = Permission.objects.get_or_create(
            code='hq.ledger.create', defaults={'name': '본사 원장 등록', 'module': 'ledger', 'is_for_hq': True}
        )
        self.hq_role_read = Role.objects.create(
            name='본사 읽기 전용', creator=self.admin_user, category='ibs_hq_manage'
        )
        self.hq_role_read.permissions.add(self.perm_hq_read, self.perm_hq_create)

        self.hq_role_manage = Role.objects.create(
            name='본사 원장 관리자', creator=self.admin_user, category='ibs_hq_manage'
        )
        self.hq_role_manage.permissions.add(self.perm_hq_read, self.perm_hq_create, self.perm_hq_manage)

        self.com_acc_rev = CompanyAccount.objects.create(
            code='4100', name='수수료수입', category='revenue', direction='deposit',
            is_active=True, is_category_only=False,
        )
        self.com_acc_exp = CompanyAccount.objects.create(
            code='5100', name='지급임차료', category='expense', direction='withdraw',
            is_active=True, is_category_only=False,
        )
        self.com_bank_a = CompanyBankAccount.objects.create(
            company=self.company, bankcode=self.bank_code,
            alias_name='본사A주계좌', number='100-200-300', holder='테스트건설',
        )

    def test_hq_work_manager_closing_date_bypass_and_cross_company_manage_blocked(self):
        """work_manager 및 타사 hq.ledger.manage 보유자의 본사 마감일 우회 차단 검증"""
        from company.models import Company, Staff
        from apiV1.permissions._utils import has_company_ledger_manage_perm

        CompanyLedgerCalculation.objects.create(
            company=self.company, calculated=date(2026, 6, 30), creator=self.admin_user
        )

        # 1. work_manager라도 해당 본사에 hq.ledger.manage가 없으면 마감일 우회 불가
        wm_hq_member = Member.objects.create(project=self.hq_issue_project, user=self.work_manager_user)
        wm_hq_member.roles.add(self.hq_role_read)
        self.assertFalse(has_company_ledger_manage_perm(self.work_manager_user, self.company.pk))

        # 2. 회사 A에서 hq.ledger.manage 보유자는 회사 B에서 권한 없음 (크로스-테넌트 권한 상승 차단)
        company_b = Company.objects.create(
            name='타사B', tax_number='222-81-22222', ceo='이대표', org_number='222222-2222222'
        )
        hq_ws_b = IssueProject.objects.create(
            company=company_b, name='타사B 본사', slug='hq-b-ws', type='1', creator=self.admin_user
        )
        CompanyLedgerCalculation.objects.create(
            company=company_b, calculated=date(2026, 6, 30), creator=self.admin_user
        )
        com_bank_b = CompanyBankAccount.objects.create(
            company=company_b, bankcode=self.bank_code,
            alias_name='본사B계좌', number='900-800-700', holder='타사B',
        )

        hq_mgr_a = User.objects.create_user(username='hq_mgr_a', email='hqmgra@test.com', password='pw')
        Staff.objects.create(
            company=self.company, user=hq_mgr_a, name='김본사', id_number='900101-1234567',
            personal_phone='010-1111-2222', date_join=date(2025, 1, 1), status='1',
        )
        m_a = Member.objects.create(project=self.hq_issue_project, user=hq_mgr_a)
        m_a.roles.add(self.hq_role_manage)
        m_b = Member.objects.create(project=hq_ws_b, user=hq_mgr_a)
        m_b.roles.add(self.hq_role_read)

        self.assertTrue(has_company_ledger_manage_perm(hq_mgr_a, self.company.pk))
        self.assertFalse(has_company_ledger_manage_perm(hq_mgr_a, company_b.pk))

        # 회사 B에 마감기간 거래 생성 시(타사 manage 권한 미보유) 마감일 차단(400)
        self.client.force_authenticate(user=hq_mgr_a)
        res_b = self.client.post(
            '/api/v1/ledger/company-composite-transaction/',
            {
                'company': company_b.pk,
                'bank_account': com_bank_b.pk,
                'deal_date': '2026-06-15',
                'amount': 100000,
                'sort': self.sort_deposit.pk,
                'content': '타사 마감 우회 시도',
                'accounting_entries': [{'account': self.com_acc_rev.pk, 'amount': 100000}],
            },
            format='json',
        )
        self.assertEqual(res_b.status_code, http_status.HTTP_400_BAD_REQUEST)

        # 본사 A에서는 hq.ledger.manage 보유자이므로 마감일 거래 생성 허용
        res_a = self.client.post(
            '/api/v1/ledger/company-composite-transaction/',
            {
                'company': self.company.pk,
                'bank_account': self.com_bank_a.pk,
                'deal_date': '2026-06-15',
                'amount': 100000,
                'sort': self.sort_deposit.pk,
                'content': '자사 마감 관리자 등록',
                'accounting_entries': [{'account': self.com_acc_rev.pk, 'amount': 100000}],
            },
            format='json',
        )
        self.assertEqual(res_a.status_code, http_status.HTTP_201_CREATED)

    def test_multi_company_idor_retired_staff_and_locked_workspace_blocked(self):
        """다중 회사 IDOR, 퇴직 직원 차단 및 잠금 워크스페이스(status=9) 슈퍼유저 포함 전면 차단 검증"""
        from company.models import Company, Staff
        from rest_framework_simplejwt.tokens import AccessToken

        company_b = Company.objects.create(
            name='관계사C', tax_number='333-81-33333', ceo='박대표', org_number='333333-3333333'
        )
        hq_ws_c = IssueProject.objects.create(
            company=company_b, name='관계사C 본사', slug='hq-c-ws', type='1', creator=self.admin_user
        )
        com_bank_c = CompanyBankAccount.objects.create(
            company=company_b, bankcode=self.bank_code,
            alias_name='관계사C계좌', number='333-444-555', holder='관계사C',
        )
        tx_c = CompanyBankTransaction.objects.create(
            company=company_b, bank_account=com_bank_c, deal_date=date(2026, 8, 1),
            sort=self.sort_deposit, amount=50000, content='C사 입금', creator=self.admin_user,
        )
        tx_a = CompanyBankTransaction.objects.create(
            company=self.company, bank_account=self.com_bank_a, deal_date=date(2026, 8, 1),
            sort=self.sort_deposit, amount=60000, content='A사 입금', creator=self.admin_user,
        )
        aff_a = Affiliate.objects.create(sort='company', company=self.company)
        aff_c = Affiliate.objects.create(sort='company', company=company_b)
        aff_proj_b = Affiliate.objects.create(sort='project', project=self.project_b)

        # 1. A사 본사 권한만 있는 직원은 C사 조회/잔고/최근거래/엑셀 IDOR 차단
        user_hq_a = User.objects.create_user(username='hq_reader_a', email='hqra@test.com', password='pw')
        Staff.objects.create(
            company=self.company, user=user_hq_a, name='박재직', id_number='910101-1234567',
            personal_phone='010-2222-3333', date_join=date(2025, 1, 1), status='1',
        )
        m_hq_a = Member.objects.create(project=self.hq_issue_project, user=user_hq_a)
        m_hq_a.roles.add(self.hq_role_read)

        self.client.force_authenticate(user=user_hq_a)
        self.assertEqual(
            self.client.get(f'/api/v1/ledger/company-transaction/{tx_c.pk}/').status_code,
            http_status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.get(f'/api/v1/ledger/company-transaction/?company={company_b.pk}').status_code,
            http_status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.get(f'/api/v1/ledger/company-transaction/balance_by_account/?company={company_b.pk}&date=2026-08-31').status_code,
            http_status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.get(f'/api/v1/ledger/company-transaction/last_deal/?company={company_b.pk}').status_code,
            http_status.HTTP_403_FORBIDDEN,
        )
        token_a = str(AccessToken.for_user(user_hq_a))
        self.client.cookies['accessToken'] = token_a
        self.assertEqual(
            self.client.get(f'/excel/com-trans/?company={company_b.pk}').status_code,
            http_status.HTTP_403_FORBIDDEN,
        )
        self.client.cookies.clear()

        # 2. 퇴직(status='4') 직원은 회사 본사 원장 접근 불가
        retired_user = User.objects.create_user(username='retired_staff', email='ret@test.com', password='pw')
        Staff.objects.create(
            company=self.company, user=retired_user, name='최퇴직', id_number='880101-1234567',
            personal_phone='010-3333-4444', date_join=date(2020, 1, 1),
            date_leave=date(2026, 1, 1), status='4',
        )
        self.client.force_authenticate(user=retired_user)
        res_ret = self.client.get('/api/v1/ledger/company-transaction/')
        self.assertIn(res_ret.status_code, (http_status.HTTP_200_OK, http_status.HTTP_403_FORBIDDEN))
        if res_ret.status_code == http_status.HTTP_200_OK:
            self.assertEqual(len(res_ret.data['results']), 0)

        # 3. 잠금보관(status='9') HQ/프로젝트 워크스페이스는 슈퍼유저/work_manager도 전면 차단
        self.hq_issue_project.status = '9'
        self.hq_issue_project.save()
        self.issue_project_b.status = '9'
        self.issue_project_b.save()

        ProjectBankTransaction.objects.create(
            project=self.project_b, bank_account=self.bank_acc_b, deal_date=date(2026, 8, 2),
            sort=self.sort_deposit, amount=70000, content='B잠금거래', creator=self.admin_user,
        )

        for privileged in (self.admin_user, self.work_manager_user):
            self.client.force_authenticate(user=privileged)
            self.assertIn(
                self.client.get(f'/api/v1/ledger/company-transaction/{tx_a.pk}/').status_code,
                (http_status.HTTP_403_FORBIDDEN, http_status.HTTP_404_NOT_FOUND),
            )
            self.assertEqual(
                self.client.get(f'/api/v1/ledger/company-transaction/balance_by_account/?company={self.company.pk}&date=2026-08-31').status_code,
                http_status.HTTP_403_FORBIDDEN,
            )
            self.assertEqual(
                self.client.get(f'/api/v1/ledger/company-transaction/last_deal/?company={self.company.pk}').status_code,
                http_status.HTTP_403_FORBIDDEN,
            )
            self.assertEqual(
                self.client.get(f'/api/v1/ledger/project-transaction/balance_by_account/?project={self.project_b.pk}&date=2026-08-31').status_code,
                http_status.HTTP_403_FORBIDDEN,
            )
            self.assertEqual(
                self.client.get(f'/api/v1/ledger/project-transaction/last_deal/?project={self.project_b.pk}').status_code,
                http_status.HTTP_403_FORBIDDEN,
            )
            aff_res = self.client.get('/api/v1/ledger/affiliate/')
            if privileged.is_superuser:
                self.assertEqual(aff_res.status_code, http_status.HTTP_200_OK)
                aff_ids = {row['pk'] for row in aff_res.data['results']}
                self.assertNotIn(aff_a.pk, aff_ids)
                self.assertNotIn(aff_proj_b.pk, aff_ids)
                self.assertIn(aff_c.pk, aff_ids)
            else:
                self.assertEqual(aff_res.status_code, http_status.HTTP_403_FORBIDDEN)

            self.client.force_login(privileged)
            self.assertEqual(
                self.client.get(f'/excel/com-trans/?company={self.company.pk}').status_code,
                http_status.HTTP_403_FORBIDDEN,
            )
            self.assertEqual(
                self.client.get(f'/excel/pro-trans/?project={self.project_b.pk}').status_code,
                http_status.HTTP_403_FORBIDDEN,
            )
            self.client.logout()

    def test_transaction_tenant_immutability_and_composite_entry_pk_validation(self):
        """기존 거래의 company/project 변경 차단 및 잘못된/중복/타거래 분개 pk·누락 필드 400 방어"""
        from company.models import Company

        company_b = Company.objects.create(
            name='타사D', tax_number='444-81-44444', ceo='최대표', org_number='444444-4444444'
        )
        IssueProject.objects.create(
            company=company_b, name='타사D 본사', slug='hq-d-ws', type='1', creator=self.admin_user
        )

        self.client.force_authenticate(user=self.admin_user)

        # 1. 회사/프로젝트 불변성 검사 (400)
        com_res = self.client.post(
            '/api/v1/ledger/company-composite-transaction/',
            {
                'company': self.company.pk,
                'bank_account': self.com_bank_a.pk,
                'deal_date': '2026-08-10',
                'amount': 100000,
                'sort': self.sort_deposit.pk,
                'content': '본사 원거래',
                'accounting_entries': [{'account': self.com_acc_rev.pk, 'amount': 100000}],
            },
            format='json',
        )
        self.assertEqual(com_res.status_code, http_status.HTTP_201_CREATED)
        com_tx_pk = com_res.data['bank_transaction']['pk']

        res_com_move = self.client.patch(
            f'/api/v1/ledger/company-composite-transaction/{com_tx_pk}/',
            {'company': company_b.pk},
            format='json',
        )
        self.assertEqual(res_com_move.status_code, http_status.HTTP_400_BAD_REQUEST)

        # 가짜 pk로 생성 시도 (400)
        res_fake_pk_create = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            {
                'project': self.project_a.pk,
                'bank_account': self.bank_acc_a.pk,
                'deal_date': '2026-08-10',
                'amount': 100000,
                'sort': self.sort_deposit.pk,
                'content': '가짜 PK 생성',
                'accounting_entries': [{'pk': 999999, 'account': self.account_deposit.pk, 'amount': 100000}],
            },
            format='json',
        )
        self.assertEqual(res_fake_pk_create.status_code, http_status.HTTP_400_BAD_REQUEST)

        # 정상 프로젝트 거래 2건 생성
        tx1 = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            {
                'project': self.project_a.pk,
                'bank_account': self.bank_acc_a.pk,
                'deal_date': '2026-08-11',
                'amount': 100000,
                'sort': self.sort_deposit.pk,
                'content': '거래1',
                'accounting_entries': [{'account': self.account_deposit.pk, 'amount': 100000}],
            },
            format='json',
        )
        self.assertEqual(tx1.status_code, http_status.HTTP_201_CREATED)
        tx1_pk = tx1.data['bank_transaction']['pk']
        tx1_entry_pk = tx1.data['accounting_entries'][0]['pk']

        tx2 = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            {
                'project': self.project_a.pk,
                'bank_account': self.bank_acc_a.pk,
                'deal_date': '2026-08-11',
                'amount': 200000,
                'sort': self.sort_deposit.pk,
                'content': '거래2',
                'accounting_entries': [{'account': self.account_deposit.pk, 'amount': 200000}],
            },
            format='json',
        )
        self.assertEqual(tx2.status_code, http_status.HTTP_201_CREATED)
        tx2_entry_pk = tx2.data['accounting_entries'][0]['pk']

        # project 변경 차단 (400)
        res_proj_move = self.client.patch(
            f'/api/v1/ledger/project-composite-transaction/{tx1_pk}/',
            {'project': self.project_b.pk},
            format='json',
        )
        self.assertEqual(res_proj_move.status_code, http_status.HTTP_400_BAD_REQUEST)

        # 타 거래 분개 pk 포함 PATCH 차단 (400)
        res_foreign_pk = self.client.patch(
            f'/api/v1/ledger/project-composite-transaction/{tx1_pk}/',
            {'accounting_entries': [{'pk': tx2_entry_pk, 'amount': 100000}]},
            format='json',
        )
        self.assertEqual(res_foreign_pk.status_code, http_status.HTTP_400_BAD_REQUEST)

        # 중복 pk 포함 PATCH 차단 (400)
        res_dup_pk = self.client.patch(
            f'/api/v1/ledger/project-composite-transaction/{tx1_pk}/',
            {'accounting_entries': [{'pk': tx1_entry_pk, 'amount': 50000}, {'pk': tx1_entry_pk, 'amount': 50000}]},
            format='json',
        )
        self.assertEqual(res_dup_pk.status_code, http_status.HTTP_400_BAD_REQUEST)

        # 신규 분개(pk 없음) account/amount 누락 차단 (400)
        res_missing_fields = self.client.patch(
            f'/api/v1/ledger/project-composite-transaction/{tx1_pk}/',
            {'accounting_entries': [{'trader': '무계정'}]},
            format='json',
        )
        self.assertEqual(res_missing_fields.status_code, http_status.HTTP_400_BAD_REQUEST)

    def test_withdrawal_is_payment_blocked_sync_mismatch_and_closing_switch_blocked(self):
        """출금 거래의 공급대금(is_payment) 차단, 불일치 동기화 및 마감기간 계정 전환 차단 검증"""
        from django.core.exceptions import ValidationError
        from ledger.services.sync_payment_contract import _sync_contract_payment_for_entry
        from payment.models import ContractPayment

        self.client.force_authenticate(user=self.admin_user)

        # 1. API: 출금 거래에 is_payment=True 계정 생성 차단 (400)
        res_out_pay = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            {
                'project': self.project_a.pk,
                'bank_account': self.bank_acc_a.pk,
                'deal_date': '2026-08-12',
                'amount': 50000,
                'sort': self.sort_withdraw.pk,
                'content': '출금 수납 시도',
                'accounting_entries': [{'account': self.account_sales.pk, 'amount': 50000, 'contract': self.contract_a.pk}],
            },
            format='json',
        )
        self.assertEqual(res_out_pay.status_code, http_status.HTTP_400_BAD_REQUEST)

        # 2. 모델 레벨에서도 출금 거래에 is_payment=True 분개 생성 차단
        tx_out = ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=self.bank_acc_a, deal_date=date(2026, 8, 12),
            sort=self.sort_withdraw, amount=50000, content='출금 원장', creator=self.admin_user,
        )
        with self.assertRaises(ValidationError):
            ProjectAccountingEntry.objects.create(
                project=self.project_a, transaction_id=tx_out.transaction_id,
                account=self.account_sales, amount=50000, contract=self.contract_a,
            )

        # 3. 입금 거래로 정상 수납 후 DB가 출금으로 변경된 경우 _sync_contract_payment_for_entry가 mismatch 표시
        tx_in = ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=self.bank_acc_a, deal_date=date(2026, 8, 12),
            sort=self.sort_deposit, amount=50000, content='입금 수납', creator=self.admin_user,
        )
        entry_in = ProjectAccountingEntry.objects.create(
            project=self.project_a, transaction_id=tx_in.transaction_id,
            account=self.account_sales, amount=50000, contract=self.contract_a,
        )
        cp = ContractPayment.objects.get(accounting_entry=entry_in)
        self.assertFalse(cp.is_payment_mismatch)

        ProjectBankTransaction.objects.filter(pk=tx_in.pk).update(sort=self.sort_withdraw)
        _sync_contract_payment_for_entry(entry_in)
        cp.refresh_from_db()
        self.assertTrue(cp.is_payment_mismatch)

        # 4. 마감기간 거래의 일반계정 -> 수납계정 전환(비관리자) 차단
        ProjectLedgerCalculation.objects.create(
            project=self.project_a, calculated=date(2026, 8, 31), creator=self.admin_user
        )
        tx_closed = ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=self.bank_acc_a, deal_date=date(2026, 8, 15),
            sort=self.sort_deposit, amount=40000, content='마감전 일반입금', creator=self.admin_user,
        )
        entry_closed = ProjectAccountingEntry.objects.create(
            project=self.project_a, transaction_id=tx_closed.transaction_id,
            account=self.account_deposit, amount=40000,
        )
        self.client.force_authenticate(user=self.user_a)
        res_switch = self.client.patch(
            f'/api/v1/ledger/project-composite-transaction/{tx_closed.pk}/',
            {'accounting_entries': [{'pk': entry_closed.pk, 'account': self.account_sales.pk, 'contract': self.contract_a.pk}]},
            format='json',
        )
        self.assertIn(res_switch.status_code, (http_status.HTTP_400_BAD_REQUEST, http_status.HTTP_403_FORBIDDEN))

    def test_account_cycle_detection_depth_recalculation_and_traversal_guards(self):
        """계정과목 상위 순환 참조 차단, 하위 depth 자동 재계산 및 순환 방어 탐색 검증"""
        from django.core.exceptions import ValidationError

        root = CompanyAccount.objects.create(
            code='9100', name='테스트대분류', category='asset', is_category_only=True,
        )
        child = CompanyAccount.objects.create(
            code='9110', name='테스트중분류', category='asset', parent=root, is_category_only=True,
        )
        grandchild = CompanyAccount.objects.create(
            code='9111', name='테스트세목', category='asset', parent=child, direction='deposit',
        )
        other_root = CompanyAccount.objects.create(
            code='9200', name='다른대분류', category='asset', is_category_only=True,
        )
        other_mid = CompanyAccount.objects.create(
            code='9210', name='다른중분류', category='asset', parent=other_root, is_category_only=True,
        )

        # 1. API 순환 참조 거부 (400)
        self.client.force_authenticate(user=self.admin_user)
        res_cycle = self.client.patch(
            f'/api/v1/ledger/company-account/{root.pk}/',
            {'parent': grandchild.pk},
            format='json',
        )
        self.assertEqual(res_cycle.status_code, http_status.HTTP_400_BAD_REQUEST)

        # 2. 모델 save() 순환 참조 거부
        root.parent = grandchild
        with self.assertRaises(ValidationError):
            root.save()
        root.parent = None

        # 3. 상위 이동 시 본인 및 자손 depth 재계산 검증
        child.parent = other_mid  # other_mid depth=2 -> child depth=3 -> grandchild depth=4
        child.save()
        child.refresh_from_db()
        grandchild.refresh_from_db()
        self.assertEqual(child.depth, 3)
        self.assertEqual(grandchild.depth, 4)

        # 4. DB 오염으로 순환 참조가 생겨도 무한 재귀 없이 안전 반환
        CompanyAccount.objects.filter(pk=other_root.pk).update(parent=grandchild)
        other_root.refresh_from_db()
        self.assertTrue(isinstance(other_root.get_full_path(), str))
        other_root.get_computed_direction()
        CompanyAccount.objects.filter(pk=other_root.pk).update(parent=None)

    def test_bulk_queryset_delete_bigint_balance_and_monthly_summary_limits(self):
        """대량 QuerySet.delete() 분개 정리, 21억 초과 BigInt 잔액 합산 및 월별요약 기간/과다분개 검증"""
        from payment.models import ContractPayment

        # 1. QuerySet.delete() 시 연관 분개 및 ContractPayment 연쇄 삭제
        tx_proj = ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=self.bank_acc_a, deal_date=date(2026, 8, 20),
            sort=self.sort_deposit, amount=50000, content='대량삭제 프로젝트', creator=self.admin_user,
        )
        entry_proj = ProjectAccountingEntry.objects.create(
            project=self.project_a, transaction_id=tx_proj.transaction_id,
            account=self.account_sales, amount=50000, contract=self.contract_a,
        )
        self.assertTrue(ContractPayment.objects.filter(accounting_entry=entry_proj).exists())
        ProjectBankTransaction.objects.filter(pk=tx_proj.pk).delete()
        self.assertFalse(ProjectAccountingEntry.objects.filter(pk=entry_proj.pk).exists())
        self.assertFalse(ContractPayment.objects.filter(accounting_entry_id=entry_proj.pk).exists())

        tx_com = CompanyBankTransaction.objects.create(
            company=self.company, bank_account=self.com_bank_a, deal_date=date(2026, 8, 20),
            sort=self.sort_deposit, amount=50000, content='대량삭제 본사', creator=self.admin_user,
        )
        entry_com = CompanyAccountingEntry.objects.create(
            company=self.company, transaction_id=tx_com.transaction_id,
            account=self.com_acc_rev, amount=50000,
        )
        CompanyBankTransaction.objects.filter(pk=tx_com.pk).delete()
        self.assertFalse(CompanyAccountingEntry.objects.filter(pk=entry_com.pk).exists())

        # 2. 21억 초과 금액(30억) 분개 합산 시 IntegerField 오버플로우 없이 is_balanced=true 동작
        tx_big = CompanyBankTransaction.objects.create(
            company=self.company, bank_account=self.com_bank_a, deal_date=date(2026, 8, 21),
            sort=self.sort_deposit, amount=3000000000, content='30억 거액 입금', creator=self.admin_user,
        )
        CompanyAccountingEntry.objects.create(
            company=self.company, transaction_id=tx_big.transaction_id,
            account=self.com_acc_rev, amount=3000000000,
        )
        self.client.force_authenticate(user=self.admin_user)
        res_big = self.client.get(
            f'/api/v1/ledger/company-transaction/?company={self.company.pk}&is_balanced=true'
        )
        self.assertEqual(res_big.status_code, http_status.HTTP_200_OK)
        self.assertIn(tx_big.pk, [r['pk'] for r in res_big.data['results']])

        # 3. monthly_summary 366일 초과 차단 (400) & 초과 분배(over_allocated) 추적
        res_span = self.client.get(
            f'/api/v1/ledger/company-transaction/monthly_summary/?company={self.company.pk}&from_date=2025-01-01&to_date=2026-12-31'
        )
        self.assertEqual(res_span.status_code, http_status.HTTP_400_BAD_REQUEST)

        tx_over = CompanyBankTransaction.objects.create(
            company=self.company, bank_account=self.com_bank_a, deal_date=date(2026, 8, 22),
            sort=self.sort_deposit, amount=100000, content='과다분배 원장', creator=self.admin_user,
        )
        CompanyAccountingEntry.objects.create(
            company=self.company, transaction_id=tx_over.transaction_id,
            account=self.com_acc_rev, amount=150000,
        )
        res_summary = self.client.get(
            f'/api/v1/ledger/company-transaction/monthly_summary/?company={self.company.pk}&from_date=2026-08-01&to_date=2026-08-31'
        )
        self.assertEqual(res_summary.status_code, http_status.HTTP_200_OK)
        self.assertIn('over_allocated', res_summary.data)
        self.assertTrue(any(v >= 50000 for v in res_summary.data['over_allocated']['in'].values()))

    def test_input_validation_protected_delete_and_mass_assignment_defense(self):
        """잘못된 파라미터 400 방어, BankCode ProtectedError, 타사 부서/회차 검증 및 creator 변조 차단"""
        from company.models import Company, Department

        self.client.force_authenticate(user=self.admin_user)

        # LastDealDateViewSet 페이지네이션(results) 및 잘못된 파라미터 방어
        ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=self.bank_acc_a, deal_date=date(2026, 9, 15),
            sort=self.sort_deposit, amount=10000, content='최종거래 프로젝트', creator=self.admin_user,
        )
        CompanyBankTransaction.objects.create(
            company=self.company, bank_account=self.com_bank_a, deal_date=date(2026, 9, 15),
            sort=self.sort_deposit, amount=10000, content='최종거래 본사', creator=self.admin_user,
        )
        res_com_last = self.client.get(f'/api/v1/ledger/company-last-deal-date/?company={self.company.pk}')
        self.assertEqual(res_com_last.status_code, http_status.HTTP_200_OK)
        self.assertIn('results', res_com_last.data)
        self.assertEqual(res_com_last.data['results'][0]['deal_date'], '2026-09-15')

        res_proj_last = self.client.get(f'/api/v1/ledger/project-last-deal-date/?project={self.project_a.pk}')
        self.assertEqual(res_proj_last.status_code, http_status.HTTP_200_OK)
        self.assertIn('results', res_proj_last.data)
        self.assertEqual(res_proj_last.data['results'][0]['deal_date'], '2026-09-15')
        self.assertEqual(
            self.client.get('/api/v1/ledger/project-account/?parent=abc').status_code,
            http_status.HTTP_400_BAD_REQUEST,
        )
        res_bad_uuid = self.client.get('/api/v1/ledger/project-accounting-entry/?transaction_id=not-a-uuid')
        self.assertEqual(res_bad_uuid.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            self.client.get(f'/api/v1/ledger/company-transaction/balance_by_account/?company={self.company.pk}&date=invalid-date').status_code,
            http_status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.get(f'/api/v1/ledger/company-transaction/monthly_summary/?company={self.company.pk}&from_date=bad&to_date=2026-08-31').status_code,
            http_status.HTTP_400_BAD_REQUEST,
        )
        self.assertIn(
            self.client.patch('/api/v1/ledger/project-composite-transaction/abc/', {}, format='json').status_code,
            (http_status.HTTP_400_BAD_REQUEST, http_status.HTTP_404_NOT_FOUND),
        )
        self.client.force_login(self.admin_user)
        self.assertEqual(
            self.client.get(f'/excel/com-balance/?company={self.company.pk}&date=invalid-date').status_code,
            http_status.HTTP_400_BAD_REQUEST,
        )
        self.client.logout()

        # BankCode ProtectedError -> 400
        self.client.force_authenticate(user=self.admin_user)
        res_del_bank = self.client.delete(f'/api/v1/ledger/bank-code/{self.bank_code.pk}/')
        self.assertEqual(res_del_bank.status_code, http_status.HTTP_400_BAD_REQUEST)

        # 타사 Department를 본사 계좌 depart에 지정 시 400
        company_b = Company.objects.create(
            name='타사E', tax_number='555-81-55555', ceo='정대표', org_number='555555-5555555'
        )
        dept_b = Department.objects.create(company=company_b, name='타사부서')
        res_cross_dept = self.client.post(
            '/api/v1/ledger/company-bank-account/',
            {
                'company': self.company.pk,
                'depart': dept_b.pk,
                'bankcode': self.bank_code.pk,
                'alias_name': '타사부서계좌',
                'number': '555-666-777',
                'holder': '테스트건설',
            },
            format='json',
        )
        self.assertEqual(res_cross_dept.status_code, http_status.HTTP_400_BAD_REQUEST)

        # 존재하지 않는 installment_order -> 400
        res_bad_order = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            {
                'project': self.project_a.pk,
                'bank_account': self.bank_acc_a.pk,
                'deal_date': '2026-08-23',
                'amount': 100000,
                'sort': self.sort_deposit.pk,
                'content': '잘못된 회차',
                'accounting_entries': [{
                    'account': self.account_sales.pk,
                    'amount': 100000,
                    'contract': self.contract_a.pk,
                    'installment_order': 999999,
                }],
            },
            format='json',
        )
        self.assertEqual(res_bad_order.status_code, http_status.HTTP_400_BAD_REQUEST)

        # creator mass assignment 무시 (request.user로 저장됨)
        res_creator = self.client.post(
            '/api/v1/ledger/project-composite-transaction/',
            {
                'project': self.project_a.pk,
                'bank_account': self.bank_acc_a.pk,
                'deal_date': '2026-08-23',
                'amount': 100000,
                'sort': self.sort_deposit.pk,
                'content': '작성자 변조 시도',
                'creator': self.user_b.pk,
                'accounting_entries': [{'account': self.account_deposit.pk, 'amount': 100000}],
            },
            format='json',
        )
        self.assertEqual(res_creator.status_code, http_status.HTTP_201_CREATED)
        tx_created = ProjectBankTransaction.objects.get(pk=res_creator.data['bank_transaction']['pk'])
        self.assertEqual(tx_created.creator_id, self.admin_user.pk)

    def test_resource_bulk_import_context_and_admin_async_export_security(self):
        """Resource bulk_import_context 예외 안전, 4.4.1 after_save_instance, 크로스-테넌트 덮어쓰기 차단 및 Admin 비동기 내보내기 POST/RLS"""
        import tablib
        from django.contrib.admin.sites import AdminSite
        from django.urls import reverse
        from ledger.admin import CompanyBankTransactionAdmin
        from ledger.resources import ProjectAccountingEntryResource
        from ledger.services.sync_payment_contract import bulk_import_context, is_bulk_import_active

        # 1. bulk_import_context 예외 발생 시에도 플래그 원복
        self.assertFalse(is_bulk_import_active())
        with self.assertRaises(RuntimeError):
            with bulk_import_context():
                self.assertTrue(is_bulk_import_active())
                raise RuntimeError('import aborted')
        self.assertFalse(is_bulk_import_active())

        # 2. django-import-export 4.4.1 after_save_instance 및 크로스-테넌트 덮어쓰기 차단
        tx_b = ProjectBankTransaction.objects.create(
            project=self.project_b, bank_account=self.bank_acc_b, deal_date=date(2026, 8, 25),
            sort=self.sort_deposit, amount=90000, content='B프로젝트 거래', creator=self.admin_user,
        )
        entry_b = ProjectAccountingEntry.objects.create(
            project=self.project_b, transaction_id=tx_b.transaction_id,
            account=self.account_deposit, amount=90000,
        )

        resource = ProjectAccountingEntryResource(user=self.user_a)
        dataset = tablib.Dataset(
            [entry_b.pk, self.project_a.pk, str(tx_b.transaction_id), self.account_deposit.pk, 90000, '위조'],
            headers=['id', 'project', 'transaction_id', 'account', 'amount', 'trader'],
        )
        result = resource.import_data(dataset, dry_run=True)
        self.assertTrue(result.has_errors() or result.has_validation_errors())

        # 정상 row import_data 시 4.4.1 after_save_instance 시그니처 TypeError 미발생 검증
        tx_a = ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=self.bank_acc_a, deal_date=date(2026, 8, 25),
            sort=self.sort_deposit, amount=80000, content='A프로젝트 거래', creator=self.admin_user,
        )
        ok_dataset = tablib.Dataset(
            ['', self.project_a.pk, str(tx_a.transaction_id), self.account_sales.pk, self.contract_a.pk, 80000, '홍길동'],
            headers=['id', 'project', 'transaction_id', 'account', 'contract', 'amount', 'trader'],
        )
        ok_res = ProjectAccountingEntryResource(user=self.user_a).import_data(ok_dataset, dry_run=False)
        self.assertFalse(ok_res.has_errors(), ok_res.row_errors())
        self.assertFalse(ok_res.has_validation_errors())

        # 3. async_export_view GET 차단(405) 및 POST RLS 교차 필터 검증
        admin_url = reverse('admin:ledger_companybanktransaction_async_export')
        self.client.force_login(self.admin_user)
        self.assertEqual(self.client.get(admin_url).status_code, http_status.HTTP_405_METHOD_NOT_ALLOWED)

        # has_export_permission이 있는 비슈퍼유저 스태프의 get_queryset 교차 필터링 직접 확인
        from django.contrib.auth.models import Permission as DjangoPerm
        from django.contrib.contenttypes.models import ContentType
        from django.test import RequestFactory
        from unittest.mock import patch

        staff_user = User.objects.create_user(
            username='admin_staff_a', email='admstaff@test.com', password='pw', is_staff=True
        )
        ct = ContentType.objects.get_for_model(CompanyBankTransaction)
        staff_user.user_permissions.add(
            DjangoPerm.objects.get(content_type=ct, codename='view_companybanktransaction'),
            DjangoPerm.objects.get(content_type=ct, codename='change_companybanktransaction'),
        )
        m_a = Member.objects.create(project=self.hq_issue_project, user=staff_user)
        m_a.roles.add(self.hq_role_read)

        from company.models import Company
        company_b = Company.objects.create(
            name='타사F', tax_number='666-81-66666', ceo='윤대표', org_number='666666-6666666'
        )
        IssueProject.objects.create(
            company=company_b, name='타사F 본사', slug='hq-f-ws', type='1', creator=self.admin_user
        )
        com_bank_f = CompanyBankAccount.objects.create(
            company=company_b, bankcode=self.bank_code,
            alias_name='타사F계좌', number='666-777-888', holder='타사F',
        )
        tx_allow = CompanyBankTransaction.objects.create(
            company=self.company, bank_account=self.com_bank_a, deal_date=date(2026, 8, 25),
            sort=self.sort_deposit, amount=10000, content='허용거래', creator=self.admin_user,
        )
        tx_deny = CompanyBankTransaction.objects.create(
            company=company_b, bank_account=com_bank_f, deal_date=date(2026, 8, 25),
            sort=self.sort_deposit, amount=20000, content='타사비허용거래', creator=self.admin_user,
        )

        admin_inst = CompanyBankTransactionAdmin(CompanyBankTransaction, AdminSite())
        rf = RequestFactory()
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.core.exceptions import PermissionDenied as DjangoPermissionDenied

        req_deny = rf.post(admin_url, {'ids': [str(tx_deny.pk)]})
        req_deny.user = staff_user
        req_deny.session = self.client.session
        req_deny._messages = FallbackStorage(req_deny)
        with self.assertRaises(DjangoPermissionDenied):
            admin_inst.async_export_view(req_deny)

        req_mix = rf.post(admin_url, {'ids': [str(tx_allow.pk), str(tx_deny.pk)]})
        req_mix.user = staff_user
        req_mix.session = self.client.session
        req_mix._messages = FallbackStorage(req_mix)
        resp = admin_inst.async_export_view(req_mix)
        self.assertEqual(resp.status_code, http_status.HTTP_302_FOUND)
        self.assertEqual(
            list(admin_inst.get_queryset(req_mix).filter(pk__in=[tx_allow.pk, tx_deny.pk]).values_list('pk', flat=True)),
            [tx_allow.pk],
        )

    def test_excel_formula_sanitization_project_balance_false_and_empty_budget(self):
        """엑셀 수식 주입('=SUM) 이스케이프, 프로젝트 잔고 is_balance=false 및 0건 예산집행 엑셀 생성 검증"""
        from io import BytesIO
        import openpyxl

        # 1. 수식 문자열이 포함된 거래가 .xlsx 출력 시 "'" 접두어로 무력화됨
        CompanyBankTransaction.objects.create(
            company=self.company, bank_account=self.com_bank_a, deal_date=date(2026, 8, 26),
            sort=self.sort_deposit, amount=12000, content='=SUM(A1:A2)', note='+CMD()', creator=self.admin_user,
        )
        tx_pro_formula = ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=self.bank_acc_a, deal_date=date(2026, 8, 26),
            sort=self.sort_deposit, amount=15000, content='=1+1', note='@test', creator=self.admin_user,
        )

        self.client.force_login(self.admin_user)

        res_com = self.client.get(f'/excel/com-trans/?company={self.company.pk}')
        self.assertEqual(res_com.status_code, http_status.HTTP_200_OK)
        wb_com = openpyxl.load_workbook(BytesIO(res_com.content))
        vals_com = [c.value for r in wb_com.active.iter_rows() for c in r if c.value is not None]
        self.assertIn("'=SUM(A1:A2)", vals_com)
        self.assertIn("'+CMD()", vals_com)

        res_pro = self.client.get(f'/excel/pro-trans/?project={self.project_a.pk}')
        self.assertEqual(res_pro.status_code, http_status.HTTP_200_OK)
        wb_pro = openpyxl.load_workbook(BytesIO(res_pro.content))
        vals_pro = [c.value for r in wb_pro.active.iter_rows() for c in r if c.value is not None]
        self.assertIn("'=1+1", vals_pro)
        self.assertIn("'@test", vals_pro)

        # 2. ExportProjectLedgerBalance is_balance=false 시 잔고 0 계좌 포함
        zero_proj_bank = ProjectBankAccount.objects.create(
            project=self.project_a, bankcode=self.bank_code,
            alias_name='프로젝트잔고영계좌', number='777-111-222', directpay=False,
        )
        ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=zero_proj_bank, deal_date=date(2026, 8, 26),
            sort=self.sort_withdraw, amount=15000, content='잔액상쇄출금', creator=self.admin_user,
        )
        # tx_pro_formula는 self.bank_acc_a(유잔고), zero_proj_bank는 입금 후 출금으로 잔액 0 만들기
        ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=zero_proj_bank, deal_date=date(2026, 8, 25),
            sort=self.sort_deposit, amount=15000, content='잔액상쇄입금', creator=self.admin_user,
        )
        res_bal = self.client.get(f'/excel/pro-balance/?project={self.project_a.pk}&date=2026-08-26&is_balance=false')
        self.assertEqual(res_bal.status_code, http_status.HTTP_200_OK)
        wb_bal = openpyxl.load_workbook(BytesIO(res_bal.content))
        vals_bal = [c.value for r in wb_bal.active.iter_rows() for c in r if c.value is not None]
        self.assertIn('프로젝트잔고영계좌', vals_bal)

        # 3. ExportLedgerBudgetExecutionStatus 0건 예산 프로젝트에서도 200 OK
        res_budget = self.client.get(f'/excel/pro-budget/?project={self.project_b.pk}')
        self.assertEqual(res_budget.status_code, http_status.HTTP_200_OK)
        wb_budget = openpyxl.load_workbook(BytesIO(res_budget.content))
        self.assertIsNotNone(wb_budget.active)


class ProjectMonthlyCashflowAPITest(LedgerTestBase):
    """프로젝트 월별 캐시플로우 API 및 CompanySerializer HQ 메타 테스트"""

    def _grant_ledger_read(self, user, issue_project):
        role, _ = Role.objects.get_or_create(
            name='ledger_reader_role',
            defaults={'category': 'ibs_pr_manage', 'creator': self.admin_user},
        )
        perm, _ = Permission.objects.get_or_create(
            code='ledger.read',
            defaults={'name': '원장 조회', 'category': 'ibs_pr_manage'},
        )
        role.permissions.add(perm)
        member, _ = Member.objects.get_or_create(project=issue_project, user=user)
        member.roles.add(role)

    def test_monthly_cashflow_filters_directpay_transfer_cancel_and_keeps_unclassified(self):
        from django.utils import timezone
        from dateutil.relativedelta import relativedelta

        today = timezone.localdate()
        this_month_day = today.replace(day=1)
        prev_month_day = this_month_day - relativedelta(months=1)

        direct_bank = ProjectBankAccount.objects.create(
            project=self.project_a,
            bankcode=self.bank_code,
            alias_name='직불계좌테스트',
            number='888-111-222',
            directpay=True,
        )
        rev_acc = ProjectAccount.objects.create(
            code='94101', name='분양수익테스트', category='revenue', direction='deposit', is_active=True
        )
        exp_acc = ProjectAccount.objects.create(
            code='95101', name='공사비테스트', category='expense', direction='withdraw', is_active=True
        )
        transfer_acc = ProjectAccount.objects.create(
            code='96101', name='계좌대체테스트', category='transfer', direction='withdraw', is_active=True
        )
        cancel_acc = ProjectAccount.objects.create(
            code='97101', name='취소계정테스트', category='cancel', direction='deposit', is_active=True
        )

        # 1. 당월 일반 입금(수익 100만원)
        tx_inc = ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=self.bank_acc_a,
            deal_date=this_month_day, sort=self.sort_deposit, amount=1_000_000,
            content='일반수익입금', creator=self.admin_user,
        )
        ProjectAccountingEntry.objects.create(
            project=self.project_a, transaction_id=tx_inc.transaction_id,
            account=rev_acc, amount=1_000_000,
        )

        # 2. 당월 직불계좌 입금(50만원) — 기본 제외, direct=1 포함
        ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=direct_bank,
            deal_date=this_month_day, sort=self.sort_deposit, amount=500_000,
            content='직불입금', creator=self.admin_user,
        )

        # 3. 당월 출금 70만원 (비용 40만원 + 내부이체 30만원) -> 유효 출금 40만원
        tx_out = ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=self.bank_acc_a,
            deal_date=this_month_day, sort=self.sort_withdraw, amount=700_000,
            content='복합출금', creator=self.admin_user,
        )
        ProjectAccountingEntry.objects.create(
            project=self.project_a, transaction_id=tx_out.transaction_id,
            account=exp_acc, amount=400_000,
        )
        ProjectAccountingEntry.objects.create(
            project=self.project_a, transaction_id=tx_out.transaction_id,
            account=transfer_acc, amount=300_000,
        )

        # 4. 당월 취소 입금(20만원) -> 전액 제외
        tx_cancel = ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=self.bank_acc_a,
            deal_date=this_month_day, sort=self.sort_deposit, amount=200_000,
            content='취소입금', creator=self.admin_user,
        )
        ProjectAccountingEntry.objects.create(
            project=self.project_a, transaction_id=tx_cancel.transaction_id,
            account=cancel_acc, amount=200_000,
        )

        # 5. 전월 미분류 입금(30만원, 분개 없음) -> 포함
        ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=self.bank_acc_a,
            deal_date=prev_month_day, sort=self.sort_deposit, amount=300_000,
            content='미분류입금', creator=self.admin_user,
        )

        self._grant_ledger_read(self.user_a, self.issue_project_a)
        self.client.force_authenticate(user=self.user_a)

        res = self.client.get(
            f'/api/v1/ledger/project-transaction/monthly_cashflow/?project={self.project_a.pk}&months=6'
        )
        self.assertEqual(res.status_code, http_status.HTTP_200_OK)
        self.assertEqual(len(res.data['months']), 6)
        cur = res.data['current_month']
        self.assertEqual(cur['year_month'], today.strftime('%Y-%m'))
        self.assertEqual(cur['income'], 1_000_000)
        self.assertEqual(cur['expense'], 400_000)
        self.assertEqual(cur['balance'], 600_000)
        self.assertEqual(res.data['months'][-1], cur)
        prev = res.data['months'][-2]
        self.assertEqual(prev['income'], 300_000)
        self.assertEqual(prev['expense'], 0)

        # direct=1 시 직불계좌 포함
        res_direct = self.client.get(
            f'/api/v1/ledger/project-transaction/monthly_cashflow/?project={self.project_a.pk}&months=6&direct=1'
        )
        self.assertEqual(res_direct.status_code, http_status.HTTP_200_OK)
        self.assertEqual(res_direct.data['current_month']['income'], 1_500_000)

    def test_monthly_cashflow_validation_and_permissions(self):
        # 권한 없는 사용자 403
        self.client.force_authenticate(user=self.user_b)
        res_forbidden = self.client.get(
            f'/api/v1/ledger/project-transaction/monthly_cashflow/?project={self.project_a.pk}'
        )
        self.assertEqual(res_forbidden.status_code, http_status.HTTP_403_FORBIDDEN)

        # project 누락 / 비정수 400 (슈퍼유저)
        self.client.force_authenticate(user=self.admin_user)
        res_missing = self.client.get('/api/v1/ledger/project-transaction/monthly_cashflow/')
        self.assertEqual(res_missing.status_code, http_status.HTTP_400_BAD_REQUEST)
        res_invalid = self.client.get('/api/v1/ledger/project-transaction/monthly_cashflow/?project=abc')
        self.assertEqual(res_invalid.status_code, http_status.HTTP_400_BAD_REQUEST)
        res_bad_months = self.client.get(
            f'/api/v1/ledger/project-transaction/monthly_cashflow/?project={self.project_a.pk}&months=bad'
        )
        self.assertEqual(res_bad_months.status_code, http_status.HTTP_400_BAD_REQUEST)

        # 잠금 프로젝트(status='9') 차단
        self.issue_project_a.status = '9'
        self.issue_project_a.save(update_fields=['status'])
        res_locked = self.client.get(
            f'/api/v1/ledger/project-transaction/monthly_cashflow/?project={self.project_a.pk}'
        )
        self.assertEqual(res_locked.status_code, http_status.HTTP_403_FORBIDDEN)

    def test_company_serializer_hq_issue_projects_and_locked_flag(self):
        from apiV1.serializers.company import CompanySerializer

        extra_hq = IssueProject.objects.create(
            company=self.company,
            name='본사 업무 공간 2',
            slug='hq-workspace-2',
            type='1',
            creator=self.admin_user,
        )
        data = CompanySerializer(self.company).data
        self.assertIn(self.hq_issue_project.pk, data['com_issue_projects'])
        self.assertIn(extra_hq.pk, data['com_issue_projects'])
        self.assertFalse(data['is_hq_locked'])

        locked_company = Company.objects.create(name='잠금테스트회사')
        locked_hq = IssueProject.objects.create(
            company=locked_company,
            name='잠금 본사',
            slug='locked-hq',
            type='1',
            status='9',
            creator=self.admin_user,
        )
        locked_data = CompanySerializer(locked_company).data
        self.assertEqual(locked_data['com_issue_projects'], [])
        self.assertTrue(locked_data['is_hq_locked'])
        self.assertEqual(locked_data['com_issue_project'], locked_hq.pk)







