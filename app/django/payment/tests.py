import uuid
from datetime import date
from decimal import Decimal
from unittest.mock import patch
from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.urls import reverse
from rest_framework.test import APITestCase
from rest_framework import status

from apiV1.serializers.payment import (
    SalesPriceSerializer, DownPaymentSerializer, PaymentPerInstallmentSerializer
)
from company.models import Company
from contract.models import OrderGroup, Contract, ContractPrice, Contractor
from items.models import UnitType, KeyUnit, HouseUnit, BuildingUnit, UnitFloorType
from project.models import Project, ProjectIncBudget
from work.models.project import IssueProject, Member, Role, Permission
from ibs.models import AccountSort
from ledger.models import ProjectAccount, ProjectBankAccount, ProjectBankTransaction, ProjectAccountingEntry, BankCode
from payment.admin import (
    InstallmentPaymentOrderAdmin, SalesPriceByGTAdmin, ContractPaymentAdmin,
    DownPaymentAdmin, OverDueRuleAdmin
)
from payment.models import (
    InstallmentPaymentOrder, SalesPriceByGT, PaymentPerInstallment,
    DownPayment, ContractPayment, OverDueRule,
    SpecialPaymentOrder, SpecialDownPay, SpecialOverDueRule
)

User = get_user_model()


class PaymentTestCaseBase(APITestCase):
    def setUp(self):
        # Create superuser
        self.user = User.objects.create_superuser(
            username='testadmin',
            email='admin@test.com',
            password='password123'
        )
        self.client.force_authenticate(user=self.user)

        # Create basic company and issue project
        self.company = Company.objects.create(name='Test Company')
        self.issue_project = IssueProject.objects.create(
            company=self.company,
            name='Test Issue Project',
            slug='test-issue-project',
            type='2',
            creator=self.user
        )

        # Create project
        self.project = Project.objects.create(
            issue_project=self.issue_project,
            name='Test Project',
            order=1,
            kind='1',
            start_year='2026',
            monthly_aggr_start_date='2026-01-01',
            construction_start_date='2026-06-01',
            construction_period_months=24
        )

        # Regular users and permissions for RLS testing
        self.user_a = User.objects.create_user(
            username='user_proj_a',
            email='usera@test.com',
            password='password123'
        )
        self.user_b = User.objects.create_user(
            username='user_proj_b',
            email='userb@test.com',
            password='password123'
        )

        self.perm_read = Permission.objects.create(module='payment', code='payment.read', name='수납 읽기')
        self.perm_create = Permission.objects.create(module='payment', code='payment.create', name='수납 생성')
        self.perm_update = Permission.objects.create(module='payment', code='payment.update', name='수납 수정')
        self.perm_delete = Permission.objects.create(module='payment', code='payment.delete', name='수납 삭제')
        self.role_staff = Role.objects.create(name='직원', creator=self.user)
        self.role_staff.permissions.add(self.perm_read, self.perm_create, self.perm_update, self.perm_delete)

        member_a = Member.objects.create(project=self.issue_project, user=self.user_a)
        member_a.roles.add(self.role_staff)

        # Project B for isolation tests
        self.issue_project_b = IssueProject.objects.create(
            company=self.company,
            name='Test Issue Project B',
            slug='test-issue-project-b',
            type='2',
            creator=self.user
        )
        self.project_b = Project.objects.create(
            issue_project=self.issue_project_b,
            name='Test Project B',
            order=2,
            kind='1',
            start_year='2026',
            monthly_aggr_start_date='2026-01-01',
            construction_start_date='2026-06-01',
            construction_period_months=24
        )
        member_b = Member.objects.create(project=self.issue_project_b, user=self.user_b)
        member_b.roles.add(self.role_staff)

        # Create order group
        self.order_group = OrderGroup.objects.create(
            project=self.project,
            order_number=1,
            sort='2',
            name='1차 일반분양',
            is_default_for_uncontracted=True
        )

        # Create unit type
        self.unit_type = UnitType.objects.create(
            project=self.project,
            name='84A',
            sort='1',
            color='#FF0000',
            average_price=300000000,
            num_unit=10
        )

        # Create floor type
        self.floor_type = UnitFloorType.objects.create(
            project=self.project,
            start_floor=1,
            end_floor=5,
            extra_cond='',
            alias_name='1-5층'
        )

        # Create building and key units
        self.building_unit = BuildingUnit.objects.create(
            project=self.project,
            name='101동'
        )
        self.key_unit = KeyUnit.objects.create(
            project=self.project,
            unit_type=self.unit_type,
            unit_code='A001'
        )
        self.house_unit = HouseUnit.objects.create(
            unit_type=self.unit_type,
            building_unit=self.building_unit,
            floor_type=self.floor_type,
            key_unit=self.key_unit,
            name='101호',
            bldg_line=1,
            floor_no=1
        )

        # Create installment orders
        self.pay_order_down = InstallmentPaymentOrder.objects.create(
            project=self.project,
            type_sort='1',
            pay_sort='1',
            pay_code=1,
            pay_time=1,
            pay_name='계약금',
            pay_ratio=10.0,
            pay_due_date=date(2026, 1, 15)
        )
        self.pay_order_remain = InstallmentPaymentOrder.objects.create(
            project=self.project,
            type_sort='1',
            pay_sort='3',
            pay_code=10,
            pay_time=10,
            pay_name='잔금',
            pay_ratio=90.0,
            pay_due_date=date(2026, 12, 31)
        )

        # Sales Price
        self.sales_price = SalesPriceByGT.objects.create(
            project=self.project,
            order_group=self.order_group,
            unit_type=self.unit_type,
            unit_floor_type=self.floor_type,
            price=300000000
        )

        # Down payment
        self.down_payment = DownPayment.objects.create(
            project=self.project,
            order_group=self.order_group,
            unit_type=self.unit_type,
            payment_amount=30000000
        )

        # Bank elements
        self.bank_code = BankCode.objects.create(code='001', name='Test Bank')
        self.project_bank_account = ProjectBankAccount.objects.create(
            project=self.project,
            bankcode=self.bank_code,
            alias_name='Test Project Account',
            number='123-456-7890',
            holder='Test Holder'
        )
        self.account_sort_deposit = AccountSort.objects.create(name='입금')
        self.project_account_payment = ProjectAccount.objects.create(
            name='분양대금',
            code='4100',
            category='revenue',
            is_payment=True,
            requires_contract=True
        )

        # Create ProjectIncBudget
        self.project_inc_budget = ProjectIncBudget.objects.create(
            project=self.project,
            account=self.project_account_payment,
            order_group=self.order_group,
            unit_type=self.unit_type,
            quantity=10,
            budget=3000000000
        )

        # Create Contract and Contract Price
        self.contract = Contract.objects.create(
            project=self.project,
            serial_number='CONT-2026-0001',
            order_group=self.order_group,
            unit_type=self.unit_type,
            key_unit=self.key_unit
        )
        self.contractor = Contractor.objects.create(
            contract=self.contract,
            name='홍길동',
            contract_date=date(2026, 1, 1),
            status='2'
        )
        self.contract_price = ContractPrice.objects.create(
            contract=self.contract,
            house_unit=self.house_unit,
            price=300000000,
            is_cache_valid=True,
            payment_amounts={"1": 30000000, "10": 270000000}
        )

        # ProjectBankTransaction
        self.bank_transaction = ProjectBankTransaction.objects.create(
            project=self.project,
            bank_account=self.project_bank_account,
            deal_date=date(2026, 1, 1),
            sort=self.account_sort_deposit,
            amount=30000000,
            content='1차 계약금 납부',
            creator=self.user
        )

        # ProjectAccountingEntry
        self.accounting_entry = ProjectAccountingEntry.objects.create(
            project=self.project,
            transaction_id=self.bank_transaction.transaction_id,
            account=self.project_account_payment,
            amount=30000000,
            trader='홍길동',
            contract=self.contract
        )


class InstallmentPaymentOrderModelTests(PaymentTestCaseBase):
    def test_validation_prep_discount_ratio(self):
        order = InstallmentPaymentOrder(
            project=self.project,
            pay_name="test order",
            pay_code=2,
            pay_time=2,
            is_prep_discount=True,
            prep_discount_ratio=None
        )
        with self.assertRaises(ValidationError):
            order.clean()

    def test_validation_late_penalty_ratio(self):
        order = InstallmentPaymentOrder(
            project=self.project,
            pay_name="test order",
            pay_code=2,
            pay_time=2,
            is_late_penalty=True,
            late_penalty_ratio=None
        )
        with self.assertRaises(ValidationError):
            order.clean()

    def test_str_representation(self):
        self.assertEqual(str(self.pay_order_down), '[계약금] - 계약금')


class SalesPriceByGTModelTests(PaymentTestCaseBase):
    def test_str_representation(self):
        self.assertEqual(
            str(self.sales_price),
            f'1차 일반분양 / 84A / 1-5층 - {300000000:,}원'
        )

    def test_sales_price_clean_mismatch_project(self):
        """차수 또는 타입의 프로젝트가 일치하지 않을 때 ValidationError 검증"""
        other_og = OrderGroup.objects.create(
            project=self.project_b, order_number=1, sort='1', name='타프로젝트 차수'
        )
        invalid_sp = SalesPriceByGT(
            project=self.project,
            order_group=other_og,
            unit_type=self.unit_type,
            unit_floor_type=self.floor_type,
            price=300000000
        )
        with self.assertRaises(ValidationError):
            invalid_sp.clean()


class PaymentPerInstallmentModelTests(PaymentTestCaseBase):
    def test_creation_and_str(self):
        ppi = PaymentPerInstallment.objects.create(
            sales_price=self.sales_price,
            pay_order=self.pay_order_down,
            amount=29000000
        )
        self.assertEqual(
            str(ppi),
            f'{self.sales_price.project}-{self.sales_price.order_group}-{self.sales_price.unit_type}-[{self.sales_price.unit_floor_type}]'
        )

    def test_clean_project_mismatch(self):
        """sales_price와 pay_order의 프로젝트가 다를 때 ValidationError 발생 검증"""
        other_pay_order = InstallmentPaymentOrder.objects.create(
            project=self.project_b,
            type_sort='1',
            pay_sort='1',
            pay_code=1,
            pay_time=1,
            pay_name='타프로젝트 회차',
            pay_ratio=10.0
        )
        ppi = PaymentPerInstallment(
            sales_price=self.sales_price,
            pay_order=other_pay_order,
            amount=30000000
        )
        with self.assertRaises(ValidationError):
            ppi.clean()


class DownPaymentModelTests(PaymentTestCaseBase):
    def test_str_representation(self):
        self.assertEqual(
            str(self.down_payment),
            f'{self.order_group} / {self.unit_type} - {30000000:,}원'
        )

    def test_down_payment_clean_mismatch_project(self):
        """차수 또는 타입의 프로젝트가 일치하지 않을 때 ValidationError 검증"""
        other_og = OrderGroup.objects.create(
            project=self.project_b, order_number=1, sort='1', name='타프로젝트 차수'
        )
        invalid_dp = DownPayment(
            project=self.project,
            order_group=other_og,
            unit_type=self.unit_type,
            payment_amount=30000000
        )
        with self.assertRaises(ValidationError):
            invalid_dp.clean()


class OverDueRuleModelTests(PaymentTestCaseBase):
    def test_clean_validation(self):
        rule = OverDueRule(
            project=self.project,
            term_start=10,
            term_end=5,
            rate_year=5.0
        )
        with self.assertRaises(ValidationError):
            rule.clean()


class ContractPaymentModelTests(PaymentTestCaseBase):
    def test_automatic_contract_payment_creation(self):
        contract_payments = ContractPayment.objects.all()
        self.assertEqual(contract_payments.count(), 1)
        cp = contract_payments.first()
        self.assertEqual(cp.accounting_entry, self.accounting_entry)
        self.assertEqual(cp.project, self.project)
        self.assertEqual(cp.contract, self.contract)
        self.assertEqual(cp.deal_date, date(2026, 1, 1))
        self.assertFalse(cp.is_payment_mismatch)

    def test_mismatched_project_raises_validation_error(self):
        other_issue_project = IssueProject.objects.create(
            company=self.company,
            name='Other Issue Project',
            slug='other-issue-project',
            creator=self.user
        )
        other_project = Project.objects.create(
            issue_project=other_issue_project,
            name='Other Project',
            order=2,
            kind='1',
            start_year='2026',
            monthly_aggr_start_date='2026-01-01',
            construction_start_date='2026-06-01',
            construction_period_months=24
        )
        cp = ContractPayment.objects.first()
        cp.project = other_project
        with self.assertRaises(ValidationError):
            cp.clean()


class PaymentAPITests(PaymentTestCaseBase):
    def test_installment_order_list(self):
        url = reverse('api:installmentpaymentorder-list')
        response = self.client.get(url, {'project': self.project.pk})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('results', response.data)

    def test_sales_price_list(self):
        url = reverse('api:salespricebygt-list')
        response = self.client.get(url, {'project': self.project.pk})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('results', response.data)

    def test_payment_summary_list(self):
        url = reverse('api:payment-summary-list')
        response = self.client.get(url, {'project': self.project.pk})
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_payment_status_by_unit_type_list(self):
        url = reverse('api:payment-status-by-unit-type-list')
        response = self.client.get(url, {'project': self.project.pk})
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_overall_summary_list(self):
        url = reverse('api:overall-summary-list')
        response = self.client.get(url, {'project': self.project.pk})
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_ledger_payment_list(self):
        url = reverse('api:ledger-payment-list')
        response = self.client.get(url, {'project': self.project.pk})
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_ledger_payment_summary_list(self):
        url = reverse('api:ledger-payment-summary-list')
        response = self.client.get(url, {'project': self.project.pk})
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_ledger_payment_status_by_unit_type_list(self):
        url = reverse('api:ledger-payment-status-by-unit-type-list')
        response = self.client.get(url, {'project': self.project.pk})
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_ledger_overall_summary_list(self):
        url = reverse('api:ledger-overall-summary-list')
        response = self.client.get(url, {'project': self.project.pk})
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_permission_and_rls_isolation(self):
        """ViewSet 5종의 권한 및 RLS 격리(타 프로젝트 접근 403 차단) 검증"""
        viewsets_urls = [
            reverse('api:installmentpaymentorder-list'),
            reverse('api:salespricebygt-list'),
            reverse('api:paymentperinstallment-list'),
            reverse('api:downpayment-list'),
            reverse('api:overduerule-list'),
        ]

        # User A는 Project A 소속이므로 200 OK
        self.client.force_authenticate(user=self.user_a)
        for url in viewsets_urls:
            res = self.client.get(url, {'project': self.project.pk})
            self.assertEqual(res.status_code, status.HTTP_200_OK)

        # User B는 Project A에 권한이 없으므로 403 Forbidden
        self.client.force_authenticate(user=self.user_b)
        for url in viewsets_urls:
            res = self.client.get(url, {'project': self.project.pk})
            self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    def test_payment_aggregation_viewsets_rls_isolation(self):
        """수납 집계 ViewSet 6종의 권한 및 타 프로젝트 격리(403 Forbidden) 검증"""
        aggregation_urls = [
            reverse('api:payment-summary-list'),
            reverse('api:payment-status-by-unit-type-list'),
            reverse('api:overall-summary-list'),
            reverse('api:ledger-payment-summary-list'),
            reverse('api:ledger-payment-status-by-unit-type-list'),
            reverse('api:ledger-overall-summary-list'),
        ]

        # 1. Project A 권한자(User A)는 200 OK
        self.client.force_authenticate(user=self.user_a)
        for url in aggregation_urls:
            res = self.client.get(url, {'project': self.project.pk})
            self.assertEqual(res.status_code, status.HTTP_200_OK, f'User A should access {url}')

        # 2. 타 프로젝트 권한자(User B)가 Project A 조회 시 403 Forbidden 차단
        self.client.force_authenticate(user=self.user_b)
        for url in aggregation_urls:
            res = self.client.get(url, {'project': self.project.pk})
            self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN, f'User B must be forbidden from {url}')

    def test_member_without_payment_perm_blocked_by_rls(self):
        """워크스페이스 멤버이지만 payment.read 권한이 없는 사용자는 RLS에 의해 프로젝트 데이터 노출 차단"""
        # payment 권한이 없는 별도 역할 생성
        perm_other, _ = Permission.objects.get_or_create(
            module='work', code='issue.read', defaults={'name': '업무 읽기'}
        )
        role_no_payment = Role.objects.create(name='일반참여자', creator=self.user)
        role_no_payment.permissions.add(perm_other)

        user_no_payment = User.objects.create_user(
            username='user_no_pay', email='nopay@test.com', password='password123'
        )
        member = Member.objects.create(project=self.issue_project, user=user_no_payment)
        member.roles.add(role_no_payment)

        self.client.force_authenticate(user=user_no_payment)

        # 1. 파라미터 없이 전체 조회 시 get_accessible_project_ids()에서 제외되어 빈 결과 반환
        res_pay = self.client.get(reverse('api:ledger-payment-list'))
        self.assertEqual(res_pay.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_pay.data['results']), 0)

        res_order = self.client.get(reverse('api:installmentpaymentorder-list'))
        self.assertEqual(res_order.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_order.data['results']), 0)

    def test_contract_payment_filter_bank_account_invalid_value(self):
        """ContractPaymentFilterSet의 bank_account 필터에 유효하지 않은 문자열 전달 시 500 에러 없이 빈 결과 반환"""
        self.client.force_authenticate(user=self.user_a)
        url = reverse('api:ledger-payment-list')

        # 유효하지 않은 문자열 필터링
        res_invalid = self.client.get(url, {'project': self.project.pk, 'bank_account': 'invalid_string'})
        self.assertEqual(res_invalid.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_invalid.data['results']), 0)

        # 정상 계좌 필터링
        res_valid = self.client.get(url, {'project': self.project.pk, 'bank_account': self.project_bank_account.pk})
        self.assertEqual(res_valid.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(len(res_valid.data['results']), 1)


class PaymentExportTests(PaymentTestCaseBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    @patch('weasyprint.HTML.write_pdf')
    def test_pdf_export_ledger_payment(self, mock_write_pdf):
        """납부 확인서 PDF 내보내기 인메모리 반환 및 예외 처리 검증"""
        mock_write_pdf.return_value = b'%PDF-1.4 payment test'

        # 1. 정상 요청
        url = reverse('pdf:ledger-payment') + f'?contract={self.contract.pk}'
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Content-Type'], 'application/pdf')
        self.assertEqual(res.content, b'%PDF-1.4 payment test')
        self.assertIn("filename*=UTF-8''", res['Content-Disposition'])

        # 2. 계약 파라미터 누락 시 400 Bad Request
        res_no_cont = self.client.get(reverse('pdf:ledger-payment'))
        self.assertEqual(res_no_cont.status_code, 400)

        # 3. 존재하지 않는 계약 ID 시 404 Not Found
        res_404 = self.client.get(reverse('pdf:ledger-payment') + '?contract=999999')
        self.assertEqual(res_404.status_code, 404)

        # 4. 동호수 미지정 계약건도 정상 출력 (AttributeError 방어)
        self.contract.key_unit = None
        self.contract.save()
        res_no_unit = self.client.get(url)
        self.assertEqual(res_no_unit.status_code, 200)

    @patch('weasyprint.HTML.write_pdf')
    def test_pdf_export_ledger_daily_late_fee(self, mock_write_pdf):
        """일자별 연체료 PDF 내보내기 검증"""
        mock_write_pdf.return_value = b'%PDF-1.4 daily late fee test'

        # 1. 정상 요청
        url = reverse('pdf:ledger-daily-late-fee') + f'?contract={self.contract.pk}'
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Content-Type'], 'application/pdf')

        # 2. 파라미터 누락 400
        res_no_cont = self.client.get(reverse('pdf:ledger-daily-late-fee'))
        self.assertEqual(res_no_cont.status_code, 400)

        # 3. 미존재 계약 404
        res_404 = self.client.get(reverse('pdf:ledger-daily-late-fee') + '?contract=999999')
        self.assertEqual(res_404.status_code, 404)

    @patch('weasyprint.HTML.write_pdf')
    def test_pdf_export_ledger_calculation(self, mock_write_pdf):
        """선납할인/연체가산 내역서 PDF 내보내기 검증"""
        mock_write_pdf.return_value = b'%PDF-1.4 calculation test'

        # 1. 정상 요청
        url = reverse('pdf:ledger-calculation') + f'?project={self.project.pk}&contract={self.contract.pk}'
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Content-Type'], 'application/pdf')

        # 2. 계약 파라미터 누락 400
        res_no_cont = self.client.get(reverse('pdf:ledger-calculation') + f'?project={self.project.pk}')
        self.assertEqual(res_no_cont.status_code, 400)

        # 3. 미존재 계약 404
        res_404 = self.client.get(reverse('pdf:ledger-calculation') + f'?project={self.project.pk}&contract=999999')
        self.assertEqual(res_404.status_code, 404)

    def test_excel_export_payments(self):
        """수납건별 납부내역 Excel 내보내기 검증"""
        # 정상 요청
        url = reverse('excel:ledger-payment') + f'?project={self.project.pk}'
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertIn('spreadsheetml.sheet', res['Content-Type'])

        # 프로젝트 파라미터 누락 시 400 Bad Request
        res_no_proj = self.client.get(reverse('excel:ledger-payment'))
        self.assertEqual(res_no_proj.status_code, 400)

    def test_excel_export_payments_by_cont(self):
        """계약자별 납부내역 Excel 내보내기 및 회차 미존재 시 안전 생성 검증"""
        # 정상 요청
        url = reverse('excel:ledger-paid-by-cont') + f'?project={self.project.pk}'
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)

        # 회차 없는 프로젝트에서도 에러 없이 200 반환
        url_b = reverse('excel:ledger-paid-by-cont') + f'?project={self.project_b.pk}'
        res_b = self.client.get(url_b)
        self.assertEqual(res_b.status_code, 200)

        # 프로젝트 누락 400
        res_no_proj = self.client.get(reverse('excel:ledger-paid-by-cont'))
        self.assertEqual(res_no_proj.status_code, 400)

    def test_excel_export_payment_status(self):
        """차수 및 타입별 수납 현황 Excel 내보내기 검증"""
        url = reverse('excel:ledger-paid-status') + f'?project={self.project.pk}'
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)

        # 프로젝트 누락 400
        res_no_proj = self.client.get(reverse('excel:ledger-paid-status'))
        self.assertEqual(res_no_proj.status_code, 400)

    def test_excel_export_overall_summary(self):
        """총괄 집계 현황 Excel 내보내기 검증"""
        url = reverse('excel:ledger-overall-summary') + f'?project={self.project.pk}'
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)

        # 프로젝트 누락 400
        res_no_proj = self.client.get(reverse('excel:ledger-overall-summary'))
        self.assertEqual(res_no_proj.status_code, 400)

    @patch('weasyprint.HTML.write_pdf')
    def test_pdf_exports_forbidden_for_unauthorized_user(self, mock_write_pdf):
        """PDF 내보내기 뷰 3종에 대해 타 프로젝트 사용자(user_b) 접근 시 403 Forbidden 차단 검증"""
        mock_write_pdf.return_value = b'%PDF-1.4 test'
        self.client.force_login(self.user_b)

        # 1. 납부 확인서 403 차단
        url_payment = reverse('pdf:ledger-payment') + f'?contract={self.contract.pk}'
        res1 = self.client.get(url_payment)
        self.assertEqual(res1.status_code, 403)

        # 2. 일자별 연체료 403 차단
        url_daily = reverse('pdf:ledger-daily-late-fee') + f'?contract={self.contract.pk}'
        res2 = self.client.get(url_daily)
        self.assertEqual(res2.status_code, 403)

        # 3. 선납할인/연체가산 내역서 403 차단
        url_calc = reverse('pdf:ledger-calculation') + f'?project={self.project.pk}&contract={self.contract.pk}'
        res3 = self.client.get(url_calc)
        self.assertEqual(res3.status_code, 403)

        # 권한 있는 사용자(user_a)는 200 OK
        self.client.force_login(self.user_a)
        res_ok = self.client.get(url_payment)
        self.assertEqual(res_ok.status_code, 200)

    def test_excel_exports_forbidden_for_unauthorized_user(self):
        """Excel 내보내기 뷰 4종에 대해 타 프로젝트 사용자(user_b) 접근 시 403 Forbidden 차단 검증"""
        self.client.force_login(self.user_b)
        urls = [
            reverse('excel:ledger-payment') + f'?project={self.project.pk}',
            reverse('excel:ledger-paid-by-cont') + f'?project={self.project.pk}',
            reverse('excel:ledger-paid-status') + f'?project={self.project.pk}',
            reverse('excel:ledger-overall-summary') + f'?project={self.project.pk}',
        ]
        for url in urls:
            res = self.client.get(url)
            self.assertEqual(res.status_code, 403, f'User B should be forbidden from {url}')

        # 권한 있는 사용자(user_a)는 200 OK
        self.client.force_login(self.user_a)
        for url in urls:
            res_ok = self.client.get(url)
            self.assertEqual(res_ok.status_code, 200, f'User A should access {url}')


class SpecialPaymentModelsTests(PaymentTestCaseBase):
    def test_special_down_pay_clean_mismatch_project(self):
        """SpecialDownPay 차수/타입 프로젝트 불일치 시 ValidationError 검증"""
        other_og = OrderGroup.objects.create(
            project=self.project_b, order_number=1, sort='1', name='타프로젝트 차수'
        )
        invalid_sdp = SpecialDownPay(
            project=self.project,
            order_group=other_og,
            unit_type=self.unit_type,
            payment_amount=50000000
        )
        with self.assertRaises(ValidationError):
            invalid_sdp.clean()

    def test_special_overdue_rule_clean_validation(self):
        """SpecialOverDueRule term_start >= term_end 시 ValidationError 검증"""
        rule = SpecialOverDueRule(
            project=self.project,
            term_start=20,
            term_end=10,
            rate_year=7.5
        )
        with self.assertRaises(ValidationError):
            rule.clean()


class PaymentSerializerValidationTests(PaymentTestCaseBase):
    def test_sales_price_serializer_mismatch_project(self):
        """SalesPriceSerializer에서 차수 프로젝트 불일치 시 유효성 에러 검증"""
        other_og = OrderGroup.objects.create(
            project=self.project_b, order_number=1, sort='1', name='타프로젝트 차수'
        )
        serializer = SalesPriceSerializer(data={
            'project': self.project.pk,
            'order_group': other_og.pk,
            'unit_type': self.unit_type.pk,
            'unit_floor_type': self.floor_type.pk,
            'price': 300000000
        })
        self.assertFalse(serializer.is_valid())
        self.assertIn('order_group', serializer.errors)

    def test_down_payment_serializer_mismatch_project(self):
        """DownPaymentSerializer에서 타입 프로젝트 불일치 시 유효성 에러 검증"""
        other_ut = UnitType.objects.create(
            project=self.project_b, name='타타입', sort='1', color='#000000', average_price=200000000, num_unit=5
        )
        serializer = DownPaymentSerializer(data={
            'project': self.project.pk,
            'order_group': self.order_group.pk,
            'unit_type': other_ut.pk,
            'payment_amount': 30000000
        })
        self.assertFalse(serializer.is_valid())
        self.assertIn('unit_type', serializer.errors)

    def test_payment_per_installment_serializer_mismatch_project(self):
        """PaymentPerInstallmentSerializer에서 기준가와 납부회차 프로젝트 불일치 시 유효성 에러 검증"""
        other_pay_order = InstallmentPaymentOrder.objects.create(
            project=self.project_b,
            type_sort='1',
            pay_sort='1',
            pay_code=1,
            pay_time=1,
            pay_name='타프로젝트 회차',
            pay_ratio=10.0
        )
        serializer = PaymentPerInstallmentSerializer(data={
            'sales_price': self.sales_price.pk,
            'pay_order': other_pay_order.pk,
            'amount': 29000000
        })
        self.assertFalse(serializer.is_valid())
        self.assertIn('pay_order', serializer.errors)


class PaymentAdminRLSTests(PaymentTestCaseBase):
    def test_admin_get_queryset_rls_filtering(self):
        """Admin 클래스별 get_queryset RLS 필터링 검증"""
        factory = RequestFactory()
        site = AdminSite()

        # 1. InstallmentPaymentOrderAdmin
        ipo_admin = InstallmentPaymentOrderAdmin(InstallmentPaymentOrder, site)
        req_a = factory.get('/admin/payment/installmentpaymentorder/')
        req_a.user = self.user_a
        qs_a = ipo_admin.get_queryset(req_a)
        self.assertIn(self.pay_order_down, qs_a)

        req_b = factory.get('/admin/payment/installmentpaymentorder/')
        req_b.user = self.user_b
        qs_b = ipo_admin.get_queryset(req_b)
        self.assertNotIn(self.pay_order_down, qs_b)

        # 2. SalesPriceByGTAdmin
        sp_admin = SalesPriceByGTAdmin(SalesPriceByGT, site)
        qs_sp_a = sp_admin.get_queryset(req_a)
        self.assertIn(self.sales_price, qs_sp_a)
        qs_sp_b = sp_admin.get_queryset(req_b)
        self.assertNotIn(self.sales_price, qs_sp_b)

        # 3. ContractPaymentAdmin
        cp = ContractPayment.objects.first()
        cp_admin = ContractPaymentAdmin(ContractPayment, site)
        qs_cp_a = cp_admin.get_queryset(req_a)
        self.assertIn(cp, qs_cp_a)
        qs_cp_b = cp_admin.get_queryset(req_b)
        self.assertNotIn(cp, qs_cp_b)

        # Superuser는 모두 조회 가능
        req_admin = factory.get('/admin/payment/contractpayment/')
        req_admin.user = self.user
        qs_cp_admin = cp_admin.get_queryset(req_admin)
        self.assertIn(cp, qs_cp_admin)

    def test_contract_payment_admin_change_form_renders_without_field_error(self):
        """ContractPaymentAdmin 상세/수정 폼 생성 시 editable=False 필드(project, contract, deal_date)로 인한 FieldError 미발생 검증"""
        factory = RequestFactory()
        site = AdminSite()
        cp = ContractPayment.objects.first()
        cp_admin = ContractPaymentAdmin(ContractPayment, site)
        req_admin = factory.get(f'/admin/payment/contractpayment/{cp.pk}/change/')
        req_admin.user = self.user
        form_class = cp_admin.get_form(req_admin, obj=cp)
        self.assertIsNotNone(form_class)


class PaymentAuditFixRegressionTests(PaymentTestCaseBase):
    """payment 정밀검사 보완사항 회귀 검증 테스트"""

    def test_mismatched_contract_or_unassigned_contract_validation_and_sync(self):
        """ContractPayment.clean()의 contract 일치 검증 및 AccountingEntry 계약 해제 동기화 검증"""
        cp = ContractPayment.objects.first()
        # 1. accounting_entry.contract가 설정된 상태에서 cp.contract만 None으로 변경 시 ValidationError 발생
        cp.contract = None
        with self.assertRaises(ValidationError):
            cp.clean()

        # 2. accounting_entry에서 contract를 None으로 해제하면 ContractPayment.contract도 None으로 동기화
        self.accounting_entry.contract = None
        self.accounting_entry.save()
        cp.refresh_from_db()
        self.assertIsNone(cp.contract)

    def test_contract_payment_search_filter_with_uuid_transaction_fields(self):
        """ContractPaymentViewSet 검색(?search=) 시 FieldError 없이 계약자/동호수/계좌별칭/적요 통합 검색 동작 검증"""
        url = reverse('api:ledger-payment-list')
        for keyword in ('홍길동', '101동', 'Test Project Account', '1차 계약금'):
            res = self.client.get(url, {'project': self.project.pk, 'search': keyword})
            self.assertEqual(res.status_code, status.HTTP_200_OK, f'search={keyword} failed')
            self.assertEqual(len(res.data['results']), 1, f'search={keyword} did not match')

    def test_contract_payment_serializer_validation_and_settlement_lock(self):
        """ContractPayment 수정 시 미존재 FK 400 방어, 초과납부 방어, 정산 마감 잠금 검증"""
        from ledger.models import ProjectLedgerCalculation

        cp = ContractPayment.objects.first()
        detail_url = reverse('api:ledger-payment-detail', args=[cp.pk])

        # 1. 존재하지 않는 contract / installment_order 전달 시 500 대신 400 반환
        res_bad_cont = self.client.patch(detail_url, {'contract': 999999}, format='json')
        self.assertEqual(res_bad_cont.status_code, status.HTTP_400_BAD_REQUEST)

        res_bad_order = self.client.patch(detail_url, {'installment_order': 999999}, format='json')
        self.assertEqual(res_bad_order.status_code, status.HTTP_400_BAD_REQUEST)

        # 2. AllContractPaymentViewSet은 읽기 전용이므로 POST/DELETE 차단 (405)
        all_url = reverse('api:ledger-all-payment-list')
        self.assertEqual(self.client.post(all_url, {}).status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

        # 3. 미등록 수납 건이 계약 잔여 분양대금을 초과할 때 해당 계약으로 매핑 차단
        unmatched_tx = ProjectBankTransaction.objects.create(
            project=self.project,
            bank_account=self.project_bank_account,
            deal_date=date(2026, 1, 2),
            sort=self.account_sort_deposit,
            amount=300000000,
            content='초과 수납 테스트',
            creator=self.user
        )
        unmatched_entry = ProjectAccountingEntry.objects.create(
            project=self.project,
            transaction_id=unmatched_tx.transaction_id,
            account=self.project_account_payment,
            amount=300000000,
            trader='홍길동',
            contract=None
        )
        unmatched_cp = ContractPayment.objects.get(accounting_entry=unmatched_entry)
        unmatched_url = reverse('api:ledger-payment-detail', args=[unmatched_cp.pk])
        # 이미 30,000,000원이 납부된 300,000,000원 계약에 300,000,000원 추가 매핑 시도 -> 400
        res_overpay = self.client.patch(unmatched_url, {'contract': self.contract.pk}, format='json')
        self.assertEqual(res_overpay.status_code, status.HTTP_400_BAD_REQUEST)

        # 4. 회계 정산 마감일(calculated) 이전 거래 수정 차단 (일반 담당자 user_a는 차단, 관리자 self.user는 허용)
        ProjectLedgerCalculation.objects.create(
            project=self.project,
            calculated=date(2026, 1, 15),
            creator=self.user
        )
        self.client.force_authenticate(user=self.user_a)
        res_locked = self.client.patch(detail_url, {'installment_order': self.pay_order_down.pk}, format='json')
        self.assertEqual(res_locked.status_code, status.HTTP_400_BAD_REQUEST)

        self.client.force_authenticate(user=self.user)
        res_admin_allowed = self.client.patch(detail_url, {'installment_order': self.pay_order_down.pk}, format='json')
        self.assertEqual(res_admin_allowed.status_code, status.HTTP_200_OK)

    def test_ledger_overall_summary_excludes_unmatched_and_falls_back_on_invalid_cache(self):
        """ContractPaymentOverallSummaryViewSet에서 미계약 수납건 제외 및 캐시 무효 시 동적 계산 폴백 검증"""
        cp = ContractPayment.objects.first()
        cp.installment_order = self.pay_order_down
        cp.save(update_fields=['installment_order', 'updated_at'])

        # 계약 미지정 수납건 생성 (회차는 지정됨)
        unmatched_tx = ProjectBankTransaction.objects.create(
            project=self.project,
            bank_account=self.project_bank_account,
            deal_date=date(2026, 1, 1),
            sort=self.account_sort_deposit,
            amount=10000000,
            content='미매칭 입금',
            creator=self.user
        )
        unmatched_entry = ProjectAccountingEntry.objects.create(
            project=self.project,
            transaction_id=unmatched_tx.transaction_id,
            account=self.project_account_payment,
            amount=10000000,
            trader='미확인',
            contract=None
        )
        unmatched_cp = ContractPayment.objects.get(accounting_entry=unmatched_entry)
        unmatched_cp.installment_order = self.pay_order_down
        unmatched_cp.save(update_fields=['installment_order', 'updated_at'])

        # 캐시 무효화 설정 후에도 폴백으로 계약금액(30,000,000)이 정상 계산되고 미매칭 입금(10,000,000)은 제외되는지 확인
        self.contract_price.is_cache_valid = False
        self.contract_price.save(update_fields=['is_cache_valid'])

        url = reverse('api:ledger-overall-summary-list')
        res = self.client.get(url, {'project': self.project.pk, 'date': '2026-01-31'})
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        down_order_data = next(o for o in res.data['pay_orders'] if o['pk'] == self.pay_order_down.pk)
        self.assertEqual(down_order_data['contract_amount'], 30000000)
        self.assertEqual(down_order_data['collection']['collected_amount'], 30000000)

    def test_excel_exports_with_filters_and_edge_cases(self):
        """엑셀 내보내기 시 ba/q/nc 필터 FieldError 미발생 및 동호 미지정/단일 계약금 회차 ZeroDivisionError 방어 검증"""
        self.client.force_login(self.user)

        # 1. ExportLedgerPayments의 ba, q, nc 필터 정상 동작 확인
        url_pay = reverse('excel:ledger-payment')
        res_filtered = self.client.get(url_pay, {
            'project': self.project.pk,
            'ba': self.project_bank_account.pk,
            'q': '홍길동',
        })
        self.assertEqual(res_filtered.status_code, 200)

        res_nc = self.client.get(url_pay, {
            'project': self.project.pk,
            'nc': 'true',
        })
        self.assertEqual(res_nc.status_code, 200)

        # 2. ExportLedgerPaymentsByCont에서 DownPayment 삭제(down_num=1일 때 폴백) 및 key_unit=None 상태에서도 에러 없이 200 반환
        DownPayment.objects.filter(project=self.project).delete()
        self.contract.key_unit = None
        self.contract.save()

        url_by_cont = reverse('excel:ledger-paid-by-cont')
        res_by_cont = self.client.get(url_by_cont, {'project': self.project.pk})
        self.assertEqual(res_by_cont.status_code, 200)

    def test_contract_payment_direct_create_destroy_disallowed(self):
        """ContractPaymentViewSet 직접 POST/DELETE 시 405 Method Not Allowed 반환 검증 (원장 정합성 보호)"""
        self.client.force_authenticate(user=self.user)
        cp = ContractPayment.objects.first()

        list_url = reverse('api:ledger-payment-list')
        detail_url = reverse('api:ledger-payment-detail', args=[cp.pk])

        self.assertEqual(self.client.post(list_url, {}).status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertEqual(self.client.delete(detail_url).status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_cross_project_floor_type_and_excluded_order_groups_validation(self):
        """SalesPriceByGT 층별타입 및 InstallmentPaymentOrder 제외차수 교차 프로젝트 검증"""
        from apiV1.serializers.payment import InstallmentOrderSerializer

        other_floor = UnitFloorType.objects.create(
            project=self.project_b, start_floor=1, end_floor=10, alias_name='타프로젝트층'
        )
        sp_serializer = SalesPriceSerializer(data={
            'project': self.project.pk,
            'order_group': self.order_group.pk,
            'unit_type': self.unit_type.pk,
            'unit_floor_type': other_floor.pk,
            'price': 300000000,
        })
        self.assertFalse(sp_serializer.is_valid())
        self.assertIn('unit_floor_type', sp_serializer.errors)

        other_og = OrderGroup.objects.create(
            project=self.project_b, order_number=1, sort='1', name='타프로젝트차수'
        )
        ipo_serializer = InstallmentOrderSerializer(data={
            'project': self.project.pk,
            'type_sort': '1',
            'pay_sort': '2',
            'pay_code': 5,
            'pay_time': 5,
            'pay_name': '중도금1차',
            'excluded_order_groups': [other_og.pk],
        })
        self.assertFalse(ipo_serializer.is_valid())
        self.assertIn('excluded_order_groups', ipo_serializer.errors)

    def test_null_date_and_large_bigint_payment_amounts_aggregation(self):
        """date='null' 전달 시 수납액 정상 집계 및 21억 초과(BIGINT) 회차 금액 오버플로우 방어 검증"""
        self.client.force_authenticate(user=self.user)

        # 1. JSON payment_amounts에 21.47억(32비트 INTEGER 상한) 초과 금액 설정
        ContractPrice.objects.filter(pk=self.contract_price.pk).update(
            payment_amounts={"1": 30000000, "10": 2970000000}
        )

        # 2. date='null' 파라미터로 호출 시 DataError/ValueError 없이 수납액(30,000,000)과 총매출액(3,000,000,000) 정상 반환
        status_url = reverse('api:ledger-payment-status-by-unit-type-list')
        res_status = self.client.get(status_url, {'project': self.project.pk, 'date': 'null'})
        self.assertEqual(res_status.status_code, status.HTTP_200_OK)
        self.assertEqual(res_status.data[0]['total_sales_amount'], 3000000000)
        self.assertEqual(res_status.data[0]['paid_amount'], 30000000)

        overall_url = reverse('api:ledger-overall-summary-list')
        res_overall = self.client.get(overall_url, {'project': self.project.pk, 'date': 'null'})
        self.assertEqual(res_overall.status_code, status.HTTP_200_OK)
        remain_order = next(o for o in res_overall.data['pay_orders'] if o['pk'] == self.pay_order_remain.pk)
        self.assertEqual(remain_order['contract_amount'], 2970000000)

    def test_payment_only_user_composite_transaction_permissions(self):
        """ledger.* 권한 없이 payment.* 권한만 가진 사용자는 입금/수납분개 범위에서만 복합거래 CRUD 가능"""
        sort_deposit, _ = AccountSort.objects.get_or_create(pk=1, defaults={'name': '입금'})
        non_payment_account = ProjectAccount.objects.create(
            name='일반기타수입',
            code='4900',
            category='revenue',
            is_payment=False,
        )
        self.client.force_authenticate(user=self.user_a)
        base_url = '/api/v1/ledger/project-composite-transaction/'

        # 1. 수납(is_payment=True, sort=1) 복합거래 생성 허용
        create_res = self.client.post(
            base_url,
            {
                'project': self.project.pk,
                'bank_account': self.project_bank_account.pk,
                'deal_date': '2026-02-01',
                'amount': 10000000,
                'sort': sort_deposit.pk,
                'content': '홍길동[CONT-2026-0001] 대금납부',
                'accounting_entries': [
                    {
                        'account': self.project_account_payment.pk,
                        'amount': 10000000,
                        'trader': '홍길동',
                        'contract': self.contract.pk,
                        'installment_order': self.pay_order_down.pk,
                    }
                ],
            },
            format='json',
        )
        self.assertEqual(create_res.status_code, status.HTTP_201_CREATED, create_res.data)
        tx_pk = create_res.data['bank_transaction']['pk']
        entry_pk = create_res.data['accounting_entries'][0]['pk']

        # 2. 수납 분개 PATCH / PUT 허용
        patch_res = self.client.patch(
            f'{base_url}{tx_pk}/',
            {
                'accounting_entries': [
                    {'pk': entry_pk, 'installment_order': self.pay_order_remain.pk}
                ],
            },
            format='json',
        )
        self.assertEqual(patch_res.status_code, status.HTTP_200_OK)

        # 3. 일반 비수납 계정 거래 생성 시도 -> 403 차단
        non_pay_res = self.client.post(
            base_url,
            {
                'project': self.project.pk,
                'bank_account': self.project_bank_account.pk,
                'deal_date': '2026-02-01',
                'amount': 500000,
                'sort': sort_deposit.pk,
                'content': '비수납 입금',
                'accounting_entries': [
                    {'account': non_payment_account.pk, 'amount': 500000, 'trader': '기타'}
                ],
            },
            format='json',
        )
        self.assertEqual(non_pay_res.status_code, status.HTTP_403_FORBIDDEN)

        # 4. 수납 전용 거래 삭제 허용
        del_res = self.client.delete(f'{base_url}{tx_pk}/')
        self.assertEqual(del_res.status_code, status.HTTP_204_NO_CONTENT)

        # 5. 비수납 형제 분개가 섞인 거래는 readonly 유지 PUT만 허용하고 비수납 삭제/거래 삭제는 403 차단
        mixed_tx = ProjectBankTransaction.objects.create(
            project=self.project,
            bank_account=self.project_bank_account,
            deal_date=date(2026, 2, 5),
            sort=sort_deposit,
            amount=15000000,
            content='복합 입금',
            creator=self.user,
        )
        pay_entry = ProjectAccountingEntry.objects.create(
            project=self.project,
            transaction_id=mixed_tx.transaction_id,
            account=self.project_account_payment,
            contract=self.contract,
            amount=10000000,
            trader='홍길동',
        )
        non_pay_entry = ProjectAccountingEntry.objects.create(
            project=self.project,
            transaction_id=mixed_tx.transaction_id,
            account=non_payment_account,
            amount=5000000,
            trader='기타',
        )

        # readonlyEntries 유지 PUT -> 200 OK
        mixed_put_ok = self.client.put(
            f'{base_url}{mixed_tx.pk}/',
            {
                'project': self.project.pk,
                'bank_account': self.project_bank_account.pk,
                'deal_date': '2026-02-05',
                'amount': 15000000,
                'sort': 1,
                'content': '복합 입금',
                'accounting_entries': [
                    {
                        'pk': pay_entry.pk,
                        'account': self.project_account_payment.pk,
                        'amount': 10000000,
                        'trader': '홍길동',
                        'contract': self.contract.pk,
                        'installment_order': self.pay_order_down.pk,
                    },
                    {
                        'pk': non_pay_entry.pk,
                        'account': non_payment_account.pk,
                        'amount': 5000000,
                        'trader': '기타',
                    },
                ],
            },
            format='json',
        )
        self.assertEqual(mixed_put_ok.status_code, status.HTTP_200_OK)

        # 비수납 형제 분개 변조 PUT -> 403 차단
        mixed_put_forbidden = self.client.put(
            f'{base_url}{mixed_tx.pk}/',
            {
                'project': self.project.pk,
                'bank_account': self.project_bank_account.pk,
                'deal_date': '2026-02-05',
                'amount': 15000000,
                'sort': 1,
                'content': '복합 입금',
                'accounting_entries': [
                    {
                        'pk': pay_entry.pk,
                        'account': self.project_account_payment.pk,
                        'amount': 10000000,
                        'trader': '홍길동',
                        'contract': self.contract.pk,
                        'installment_order': self.pay_order_down.pk,
                    },
                    {
                        'pk': non_pay_entry.pk,
                        'account': non_payment_account.pk,
                        'amount': 5000000,
                        'trader': '변조시도',
                    },
                ],
            },
            format='json',
        )
        self.assertEqual(mixed_put_forbidden.status_code, status.HTTP_403_FORBIDDEN)

        # 비수납 형제 분개 포함 거래 삭제 시도 -> 403 차단
        mixed_del = self.client.delete(f'{base_url}{mixed_tx.pk}/')
        self.assertEqual(mixed_del.status_code, status.HTTP_403_FORBIDDEN)

    def test_excel_paid_by_cont_accepts_date_and_to_date(self):
        """ExportLedgerPaymentsByCont가 to_date/date 및 빈 문자열 파라미터를 정상 처리"""
        self.client.force_login(self.user)
        url_by_cont = reverse('excel:ledger-paid-by-cont')
        for params in (
            {'project': self.project.pk, 'to_date': '2026-01-31'},
            {'project': self.project.pk, 'date': '2026-01-31'},
            {'project': self.project.pk, 'date': ''},
        ):
            res = self.client.get(url_by_cont, params)
            self.assertEqual(res.status_code, 200)


class PaymentHardeningRegressionTests(PaymentTestCaseBase):
    """payment 앱 및 관련 API/유틸/Admin/Excel/PDF 하드닝 회귀 테스트"""

    @staticmethod
    def _extract_xlsx_text(content: bytes) -> str:
        import io
        import zipfile
        import xml.etree.ElementTree as ET

        chunks = []
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            for name in sorted(zf.namelist()):
                if name.endswith('.xml'):
                    root = ET.fromstring(zf.read(name))
                    for elem in root.iter():
                        if elem.text:
                            chunks.append(elem.text)
        return '\n'.join(chunks)

    def _create_member_with_perms(self, username, issue_proj, codes):
        user = User.objects.create_user(
            username=username,
            email=f'{username}@test.com',
            password='password123',
        )
        role = Role.objects.create(name=f'role-{username}', creator=self.user)
        for code in codes:
            module = code.split('.')[0]
            perm, _ = Permission.objects.get_or_create(
                module=module,
                code=code,
                defaults={'name': code},
            )
            role.permissions.add(perm)
        member = Member.objects.create(project=issue_proj, user=user)
        member.roles.add(role)
        return user

    # ------------------------------------------------------------------
    # 1. API Permissions (Option A) & Locked/Closed Isolation
    # ------------------------------------------------------------------
    def test_payment_per_installment_permissions_and_lock(self):
        ppi = PaymentPerInstallment.objects.create(
            sales_price=self.sales_price,
            pay_order=self.pay_order_down,
            amount=30000000,
        )
        list_url = '/api/v1/payment-installment/'
        detail_url = f'{list_url}{ppi.pk}/'

        # Anonymous blocked
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get(list_url).status_code, status.HTTP_401_UNAUTHORIZED)

        # User with project.read can GET, cannot PATCH/POST
        user_proj_read = self._create_member_with_perms('proj_reader', self.issue_project, ['project.read'])
        self.client.force_authenticate(user=user_proj_read)
        self.assertEqual(self.client.get(list_url).status_code, status.HTTP_200_OK)
        self.assertEqual(
            self.client.patch(detail_url, {'amount': 31000000}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # User with project.update can PATCH
        user_proj_upd = self._create_member_with_perms(
            'proj_updater', self.issue_project, ['project.read', 'project.update']
        )
        self.client.force_authenticate(user=user_proj_upd)
        self.assertEqual(
            self.client.patch(detail_url, {'amount': 31000000}, format='json').status_code,
            status.HTTP_200_OK,
        )

        # Cross-project user cannot see or modify project A's PPI
        self.client.force_authenticate(user=self.user_b)
        self.assertEqual(self.client.get(detail_url).status_code, status.HTTP_404_NOT_FOUND)

        # Locked/closed project blocks writes even for superuser; status='9' excluded from read
        self.issue_project.status = '2'
        self.issue_project.save(update_fields=['status'])
        self.client.force_authenticate(user=self.user)
        self.assertEqual(
            self.client.patch(detail_url, {'amount': 32000000}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        self.issue_project.status = '9'
        self.issue_project.save(update_fields=['status'])
        self.assertEqual(self.client.get(list_url).data['count'], 0)
        self.assertEqual(self.client.get(detail_url).status_code, status.HTTP_404_NOT_FOUND)

    def test_status_by_unit_type_allows_contract_or_payment_read(self):
        url_legacy = f'/api/v1/payment-status-by-unit-type/?project={self.project.pk}'
        url_ledger = f'/api/v1/ledger/payment-status-by-unit-type/?project={self.project.pk}'

        contract_reader = self._create_member_with_perms('cont_reader', self.issue_project, ['contract.read'])
        self.client.force_authenticate(user=contract_reader)
        self.assertEqual(self.client.get(url_legacy).status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get(url_ledger).status_code, status.HTTP_200_OK)

        unrelated_user = self._create_member_with_perms('no_perm', self.issue_project, ['forum.read'])
        self.client.force_authenticate(user=unrelated_user)
        self.assertEqual(self.client.get(url_legacy).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get(url_ledger).status_code, status.HTTP_403_FORBIDDEN)

        # Cross-project access denied
        self.client.force_authenticate(user=self.user_b)
        self.assertEqual(self.client.get(url_legacy).status_code, status.HTTP_403_FORBIDDEN)

    def test_locked_project_excluded_from_payment_viewsets_and_oversized_ids(self):
        self.issue_project_b.status = '9'
        self.issue_project_b.save(update_fields=['status'])
        InstallmentPaymentOrder.objects.create(
            project=self.project_b,
            pay_code=1,
            pay_time=1,
            pay_name='잠금차수',
        )
        DownPayment.objects.create(
            project=self.project_b,
            order_group=OrderGroup.objects.create(project=self.project_b, order_number=1, sort='2', name='B차수'),
            unit_type=UnitType.objects.create(project=self.project_b, name='B59', sort='1', num_unit=5),
            payment_amount=10000000,
        )
        OverDueRule.objects.create(project=self.project_b, term_start=1, term_end=30, rate_year='5.00')

        self.client.force_authenticate(user=self.user)
        for endpoint in (
            '/api/v1/price/',
            '/api/v1/pay-order/',
            '/api/v1/payment-installment/',
            '/api/v1/down-payment/',
            '/api/v1/over-due-rule/',
            '/api/v1/ledger/payment/',
            '/api/v1/ledger/all-payment/',
        ):
            res_list = self.client.get(endpoint)
            self.assertEqual(res_list.status_code, status.HTTP_200_OK, endpoint)
            results = res_list.data.get('results', res_list.data)
            self.assertTrue(
                all(item.get('project') != self.project_b.pk for item in results if isinstance(item, dict)),
                endpoint,
            )
            res_locked_q = self.client.get(f'{endpoint}?project={self.project_b.pk}')
            self.assertEqual(res_locked_q.status_code, status.HTTP_403_FORBIDDEN, endpoint)

        # Locked project rejected on summary endpoints and oversized integer returns 400/404, not 500
        self.assertEqual(
            self.client.get(f'/api/v1/ledger/overall-summary/?project={self.project_b.pk}').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        oversized = '99999999999999999999999999'
        self.assertIn(
            self.client.get(f'/api/v1/price/?project={oversized}').status_code,
            (status.HTTP_400_BAD_REQUEST, status.HTTP_404_NOT_FOUND),
        )
        self.assertIn(
            self.client.get(f'/api/v1/ledger/overall-summary/?project={oversized}').status_code,
            (status.HTTP_400_BAD_REQUEST, status.HTTP_404_NOT_FOUND),
        )

    def test_config_viewsets_option_a_perms_immutability_and_overduerule_filter(self):
        rule = OverDueRule.objects.create(
            project=self.project, term_start=1, term_end=30, rate_year='5.00'
        )
        proj_updater = self._create_member_with_perms(
            'cfg_updater', self.issue_project, ['project.read', 'project.update']
        )
        self.client.force_authenticate(user=proj_updater)

        # Cross-project target blocked (403); even superuser cannot mutate project (400)
        res = self.client.patch(
            f'/api/v1/over-due-rule/{rule.pk}/',
            {'project': self.project_b.pk, 'rate_year': '6.00'},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        self.client.force_authenticate(user=self.user)
        res_immut = self.client.patch(
            f'/api/v1/over-due-rule/{rule.pk}/',
            {'project': self.project_b.pk, 'rate_year': '6.00'},
            format='json',
        )
        self.assertEqual(res_immut.status_code, status.HTTP_400_BAD_REQUEST)
        self.client.force_authenticate(user=proj_updater)

        # Valid update succeeds + OverDueRuleViewSet filterset works
        ok_res = self.client.patch(
            f'/api/v1/over-due-rule/{rule.pk}/',
            {'rate_year': '6.50'},
            format='json',
        )
        self.assertEqual(ok_res.status_code, status.HTTP_200_OK)
        filt_res = self.client.get(f'/api/v1/over-due-rule/?project={self.project.pk}&term_start=1')
        self.assertEqual(filt_res.status_code, status.HTTP_200_OK)
        self.assertEqual(filt_res.data['count'], 1)

        # Out-of-range ratio rejected
        bad_order = self.client.post(
            '/api/v1/pay-order/',
            {
                'project': self.project.pk,
                'pay_code': 20,
                'pay_time': 20,
                'pay_name': '오류비율',
                'pay_ratio': '150.00',
            },
            format='json',
        )
        self.assertEqual(bad_order.status_code, status.HTTP_400_BAD_REQUEST)

    # ------------------------------------------------------------------
    # 2. ContractPaymentSerializer, Models, BigInt, Signals & M2M
    # ------------------------------------------------------------------
    def test_contract_payment_serializer_hardening_and_inactive_contract(self):
        from apiV1.serializers.payment import ContractPaymentSerializer

        payment = ContractPayment.objects.get(accounting_entry=self.accounting_entry)
        payment.installment_order = self.pay_order_down
        payment.creator = self.user
        payment.save(update_fields=['installment_order', 'creator'])

        # Mass assignment ignored for read-only fields
        serializer = ContractPaymentSerializer(
            instance=payment,
            data={
                'project': self.project_b.pk,
                'is_payment_mismatch': True,
                'creator': self.user_b.pk,
                'installment_order': self.pay_order_remain.pk,
            },
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        updated = serializer.save()
        self.assertEqual(updated.project_id, self.project.pk)
        self.assertFalse(updated.is_payment_mismatch)
        self.assertEqual(updated.creator_id, self.user.pk)

        # Inactive contract rejected via API serializer validation
        self.contract.is_active = False
        self.contract.save(update_fields=['is_active'])
        self.client.force_authenticate(user=self.user)
        bad_res = self.client.patch(
            f'/api/v1/ledger/payment/{payment.pk}/',
            {'contract': self.contract.pk, 'installment_order': self.pay_order_down.pk},
            format='json',
        )
        self.assertEqual(bad_res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_bigint_sales_price_m2m_cross_project_and_cache_bump(self):
        from django.core.cache import cache
        from _utils.contract_price import get_payment_summary_cache_version

        floor_type_big = UnitFloorType.objects.create(
            project=self.project,
            start_floor=6,
            end_floor=10,
            extra_cond='',
            alias_name='6-10층',
        )
        big_price = SalesPriceByGT.objects.create(
            project=self.project,
            order_group=self.order_group,
            unit_type=self.unit_type,
            unit_floor_type=floor_type_big,
            price=3_500_000_000,
        )
        big_price.refresh_from_db()
        self.assertEqual(big_price.price, 3_500_000_000)

        # Cross-project M2M excluded_order_groups rejected
        from django.db import transaction

        og_b = OrderGroup.objects.create(project=self.project_b, order_number=1, sort='2', name='B그룹')
        with self.assertRaises(ValidationError):
            with transaction.atomic():
                self.pay_order_down.excluded_order_groups.add(og_b)

        # Cache version bumps on model save (via transaction.on_commit) and ContractPrice invalidated
        cache.clear()
        v1 = get_payment_summary_cache_version(self.project.pk)
        with self.captureOnCommitCallbacks(execute=True):
            self.down_payment.payment_amount = 35000000
            self.down_payment.save()
        v2 = get_payment_summary_cache_version(self.project.pk)
        self.assertGreater(v2, v1)
        self.contract_price.refresh_from_db()
        self.assertFalse(self.contract_price.is_cache_valid)

    # ------------------------------------------------------------------
    # 3. Pricing Utils & Ledger Sync
    # ------------------------------------------------------------------
    def test_pricing_utils_except_price_calculation_method_falsy_zero_and_due_date(self):
        from _utils.contract_price import (
            calculate_remain_payment,
            get_due_date_per_order,
            get_payment_amount,
        )

        # is_except_price=True must NOT reduce remain payment
        InstallmentPaymentOrder.objects.create(
            project=self.project,
            type_sort='1',
            pay_sort='9',
            pay_code=2,
            pay_time=2,
            pay_name='업무대행비',
            pay_amt=15000000,
            is_except_price=True,
            days_since_prev=15,
            pay_due_date=date(2026, 2, 1),
        )
        # Same pay_code=2 sharing days_since_prev=15 must deduplicate in get_due_date_per_order
        InstallmentPaymentOrder.objects.create(
            project=self.project,
            type_sort='1',
            pay_sort='6',
            pay_code=2,
            pay_time=99,
            pay_name='기타분담금',
            pay_amt=5000000,
            is_except_price=True,
            days_since_prev=15,
        )
        remain = calculate_remain_payment(self.contract, self.pay_order_remain)
        # 300,000,000 - 30,000,000(downpayment) = 270,000,000 (not 250/255,000,000)
        self.assertEqual(remain, 270000000)

        # calculation_method='ratio' uses pay_ratio(10% -> 30M) even if DownPayment=45M;
        # falsy pay_amt=0 returns 0 cleanly
        self.down_payment.payment_amount = 45000000
        self.down_payment.save()
        self.pay_order_down.calculation_method = 'ratio'
        self.pay_order_down.save()
        self.assertEqual(get_payment_amount(self.contract, self.pay_order_down), 30000000)

        zero_order = InstallmentPaymentOrder.objects.create(
            project=self.project,
            type_sort='1',
            pay_sort='6',
            pay_code=3,
            pay_time=3,
            pay_name='면제회차',
            pay_amt=0,
            days_since_prev=10,
        )
        self.assertEqual(get_payment_amount(self.contract, zero_order), 0)

        # get_due_date_per_order deduplicates pay_code=2 (15 days) + zero_order (10 days) -> 2026-01-26
        self.assertEqual(get_due_date_per_order(self.contract, zero_order), date(2026, 1, 26))

    def test_bank_transaction_sort_change_and_project_move_sync(self):
        payment = ContractPayment.objects.get(accounting_entry=self.accounting_entry)
        payment.installment_order = self.pay_order_down
        payment.save(update_fields=['installment_order'])
        sort_withdraw = AccountSort.objects.create(name='출금')
        self.bank_transaction.sort = sort_withdraw
        self.bank_transaction.save()
        payment.refresh_from_db()
        self.assertTrue(payment.is_payment_mismatch)

        # Move back to deposit -> recovers mismatch
        self.bank_transaction.sort = self.account_sort_deposit
        self.bank_transaction.save()
        payment.refresh_from_db()
        self.assertFalse(payment.is_payment_mismatch)

        # Moving bank transaction to project_b clears contract from entry/payment
        bank_acc_b = ProjectBankAccount.objects.create(
            project=self.project_b,
            bankcode=self.bank_code,
            alias_name='B Account',
            number='999-000',
            holder='B',
        )
        self.bank_transaction.project = self.project_b
        self.bank_transaction.bank_account = bank_acc_b
        self.bank_transaction.save()
        self.accounting_entry.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(self.accounting_entry.project_id, self.project_b.pk)
        self.assertIsNone(self.accounting_entry.contract_id)
        self.assertIsNone(payment.contract_id)

    # ------------------------------------------------------------------
    # 4. Admin Hardening
    # ------------------------------------------------------------------
    def test_admin_rls_lock_import_and_resync_action(self):
        site = AdminSite()
        order_admin = InstallmentPaymentOrderAdmin(InstallmentPaymentOrder, site)
        cp_admin = ContractPaymentAdmin(ContractPayment, site)
        rf = RequestFactory()

        # Staff user_a can see project A orders, not import, and cannot change locked project
        req = rf.get('/admin/')
        req.user = self.user_a
        self.assertFalse(order_admin.has_import_permission(req))
        self.assertFalse(order_admin.has_export_permission(req))
        self.assertTrue(order_admin.get_queryset(req).filter(pk=self.pay_order_down.pk).exists())

        self.issue_project.status = '9'
        self.issue_project.save(update_fields=['status'])
        req_su = rf.get('/admin/')
        req_su.user = self.user
        self.assertFalse(order_admin.get_queryset(req_su).filter(pk=self.pay_order_down.pk).exists())
        self.assertFalse(order_admin.has_change_permission(req_su, obj=self.pay_order_down))

        # ContractPaymentAdmin disables add/delete and resync action restores mismatch
        self.issue_project.status = '1'
        self.issue_project.save(update_fields=['status'])
        self.assertFalse(cp_admin.has_add_permission(req_su))
        self.assertFalse(cp_admin.has_delete_permission(req_su))

        cp = ContractPayment.objects.get(accounting_entry=self.accounting_entry)
        cp.installment_order = self.pay_order_down
        cp.is_payment_mismatch = True
        cp.save(update_fields=['installment_order', 'is_payment_mismatch'])
        from django.contrib.messages.storage.fallback import FallbackStorage

        setattr(req_su, 'session', 'session')
        setattr(req_su, '_messages', FallbackStorage(req_su))
        cp_admin.resync_from_ledger(req_su, ContractPayment.objects.filter(pk=cp.pk))
        cp.refresh_from_db()
        self.assertFalse(cp.is_payment_mismatch)

    # ------------------------------------------------------------------
    # 5. Overall Summary Multi-type_sort Shared pay_time
    # ------------------------------------------------------------------
    def test_overall_summary_preserves_distinct_type_sort_rows(self):
        # Create second unit_type with type_sort='2' sharing pay_time=1
        ut_commercial = UnitType.objects.create(
            project=self.project, name='근린상가', sort='2', color='#00FF00', average_price=200000000, num_unit=2
        )
        ft_c = UnitFloorType.objects.create(
            project=self.project, start_floor=1, end_floor=1, extra_cond='', alias_name='1층상가'
        )
        SalesPriceByGT.objects.create(
            project=self.project, order_group=self.order_group, unit_type=ut_commercial, unit_floor_type=ft_c, price=200000000
        )
        InstallmentPaymentOrder.objects.create(
            project=self.project,
            type_sort='2',
            pay_sort='1',
            pay_code=1,
            pay_time=1,
            pay_name='상가 계약금',
            pay_ratio=10.0,
            pay_due_date=date(2026, 1, 15),
        )
        self.client.force_authenticate(user=self.user)
        res = self.client.get(f'/api/v1/ledger/overall-summary/?project={self.project.pk}&date=2026-02-01')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        pay_orders = res.data['pay_orders']
        type_sorts = {o['type_sort'] for o in pay_orders if o['pay_time'] == 1}
        self.assertEqual(type_sorts, {'1', '2'})

    # ------------------------------------------------------------------
    # 6. Excel Exports
    # ------------------------------------------------------------------
    def test_excel_exports_security_sanitization_and_filters(self):
        cp = ContractPayment.objects.get(accounting_entry=self.accounting_entry)
        cp.installment_order = self.pay_order_down
        cp.save(update_fields=['installment_order'])
        self.accounting_entry.trader = '=CMD("calc")'
        self.accounting_entry.save(update_fields=['trader'])

        self.client.force_login(self.user)
        pay_url = reverse('excel:ledger-payment')

        # Formula injection sanitized in workbook XML
        res = self.client.get(pay_url, {'project': self.project.pk, 'sd': '2026-01-01', 'ed': '2026-12-31'})
        self.assertEqual(res.status_code, 200)
        xlsx_text = self._extract_xlsx_text(res.content)
        self.assertIn("'=CMD(\"calc\")", xlsx_text)

        # ?ni=false and 동/호수 search work
        self.assertEqual(self.client.get(pay_url, {'project': self.project.pk, 'ni': 'false', 'q': '101동'}).status_code, 200)

        # Invalid date / ID -> 400
        self.assertEqual(self.client.get(pay_url, {'project': self.project.pk, 'sd': 'not-a-date'}).status_code, 400)
        self.assertEqual(self.client.get(pay_url, {'project': 'abc'}).status_code, 400)

        # Paid status & overall summary succeed
        self.assertEqual(
            self.client.get(reverse('excel:ledger-paid-status'), {'project': self.project.pk, 'date': '2026-02-01'}).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(reverse('excel:ledger-overall-summary'), {'project': self.project.pk, 'date': '2026-02-01'}).status_code,
            200,
        )

        # Locked project -> 403
        self.issue_project.status = '9'
        self.issue_project.save(update_fields=['status'])
        self.assertEqual(self.client.get(pay_url, {'project': self.project.pk}).status_code, 403)

    # ------------------------------------------------------------------
    # 7. PDF Exports & Late Fee Math
    # ------------------------------------------------------------------
    def test_pdf_get_late_fee_nulls_first_and_discount_vs_penalty(self):
        from _pdf.utils import get_late_fee

        OverDueRule.objects.create(project=self.project, term_start=-365, term_end=-1, rate_year='5.00')
        OverDueRule.objects.create(project=self.project, term_start=1, term_end=None, rate_year='10.00')

        # Negative days (prepayment discount) -> negative fee
        self.assertLess(get_late_fee(self.project, 10000000, -10), 0)
        # Positive days -> open-ended rule with term_end=None matches despite PostgreSQL NULLS FIRST
        self.assertGreater(get_late_fee(self.project, 10000000, 10), 0)

    def test_pdf_exports_edge_cases_and_oversized_contract_id(self):
        cp = ContractPayment.objects.get(accounting_entry=self.accounting_entry)
        cp.installment_order = self.pay_order_down
        cp.save(update_fields=['installment_order'])
        # Unlinked order payment (installment_order=None) + daily late fee
        tx_unlinked = ProjectBankTransaction.objects.create(
            project=self.project,
            bank_account=self.project_bank_account,
            deal_date=date(2026, 2, 1),
            sort=self.account_sort_deposit,
            amount=5000000,
            content='미지정 납부',
            creator=self.user,
        )
        ae_unlinked = ProjectAccountingEntry.objects.create(
            project=self.project,
            transaction_id=tx_unlinked.transaction_id,
            account=self.project_account_payment,
            amount=5000000,
            trader='홍길동',
            contract=self.contract,
        )
        ContractPayment.objects.filter(accounting_entry=ae_unlinked).update(installment_order=None)
        self.pay_order_down.is_prep_discount = True
        self.pay_order_down.prep_discount_ratio = Decimal('5.00')
        self.pay_order_down.is_late_penalty = True
        self.pay_order_down.late_penalty_ratio = Decimal('10.00')
        self.pay_order_down.save()

        self.client.force_login(self.user)
        with patch('_pdf.mixins.HTML.write_pdf', return_value=b'%PDF-1.4 dummy'):
            res_calc = self.client.get(
                reverse('pdf:ledger-payment'),
                {'project': self.project.pk, 'contract': self.contract.pk, 'is_calc': '1', 'pub_date': '2026-03-01'},
            )
            self.assertEqual(res_calc.status_code, 200)

            res_no_calc = self.client.get(
                reverse('pdf:ledger-payment'),
                {'project': self.project.pk, 'contract': self.contract.pk, 'is_calc': 'false', 'pub_date': '2026-03-01'},
            )
            self.assertEqual(res_no_calc.status_code, 200)

            res_daily = self.client.get(
                reverse('pdf:ledger-daily-late-fee'),
                {'contract': self.contract.pk, 'pub_date': '2026-03-01'},
            )
            self.assertEqual(res_daily.status_code, 200)

        # Oversized contract ID returns 404 instead of 500 DataError
        res_big = self.client.get(
            reverse('pdf:ledger-payment'),
            {'project': self.project.pk, 'contract': '10000000000000000000000000'},
        )
        self.assertEqual(res_big.status_code, 404)



