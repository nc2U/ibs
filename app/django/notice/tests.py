from unittest.mock import patch
from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, Client, RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apiV1.serializers.notice import SalesBillIssueSerializer
from company.models import Company
from contract.models import Contract, Contractor, ContractorContact, ContractorAddress, OrderGroup
from items.models import UnitType
from notice.admin import (
    SalesBillIssueAdmin, MessageSendHistoryAdmin, EmailNoticeAdmin, EmailSendLogAdmin
)
from notice.models import (
    SalesBillIssue, MessageSendHistory, RegisteredSenderNumber, MessageTemplate,
    EmailNotice, EmailSendLog
)
from payment.models import InstallmentPaymentOrder
from project.models import Project
from work.models.project import IssueProject, Member, Role, Permission

User = get_user_model()


class NoticeAppSecurityTests(TestCase):
    def setUp(self):
        self.client = APIClient()

        # 회사 및 사용자 생성
        self.company = Company.objects.create(name='테스트건설')
        self.admin_user = User.objects.create_superuser(
            username='admin_notice', email='admin@test.com', password='password123'
        )
        self.user_a = User.objects.create_user(
            username='user_proj_a', email='usera@test.com', password='password123'
        )
        self.user_b = User.objects.create_user(
            username='user_proj_b', email='userb@test.com', password='password123'
        )

        # 권한 및 역할 생성
        self.perm_read = Permission.objects.create(module='notice', code='notice.read', name='공지 읽기')
        self.perm_create = Permission.objects.create(module='notice', code='notice.create', name='공지 생성')
        self.perm_update = Permission.objects.create(module='notice', code='notice.update', name='공지 수정')
        self.perm_delete = Permission.objects.create(module='notice', code='notice.delete', name='공지 삭제')
        self.role_staff = Role.objects.create(name='직원', creator=self.admin_user)
        self.role_staff.permissions.add(self.perm_read, self.perm_create, self.perm_update, self.perm_delete)

        # 워크스페이스 및 프로젝트 A 생성
        self.issue_proj_a = IssueProject.objects.create(
            company=self.company, name='워크스페이스 A', slug='workspace-a', type='2', creator=self.admin_user
        )
        self.project_a = Project.objects.create(
            issue_project=self.issue_proj_a,
            name='프로젝트 A',
            kind='1',
            start_year=2026,
            monthly_aggr_start_date='2026-01-01',
            construction_start_date='2026-06-01',
            construction_period_months=24
        )
        member_a = Member.objects.create(project=self.issue_proj_a, user=self.user_a)
        member_a.roles.add(self.role_staff)

        # 워크스페이스 및 프로젝트 B 생성
        self.issue_proj_b = IssueProject.objects.create(
            company=self.company, name='워크스페이스 B', slug='workspace-b', type='2', creator=self.admin_user
        )
        self.project_b = Project.objects.create(
            issue_project=self.issue_proj_b,
            name='프로젝트 B',
            kind='1',
            start_year=2026,
            monthly_aggr_start_date='2026-01-01',
            construction_start_date='2026-06-01',
            construction_period_months=24
        )
        member_b = Member.objects.create(project=self.issue_proj_b, user=self.user_b)
        member_b.roles.add(self.role_staff)

        # UnitType 생성 (Project A)
        self.unit_type_a = UnitType.objects.create(
            project=self.project_a,
            sort='1',
            name='84A',
            color='#123456',
            actual_area=84.0,
            supply_area=110.0,
            contract_area=130.0,
            average_price=500000000,
            num_unit=100
        )

        # 계약 및 계약자 데이터 생성 (Project A)
        self.order_group_a = OrderGroup.objects.create(project=self.project_a, order_number=1, sort='1', name='1차')
        self.contract_a = Contract.objects.create(
            project=self.project_a,
            order_group=self.order_group_a,
            unit_type=self.unit_type_a,
            serial_number='A-001',
            is_active=True,
            creator=self.admin_user
        )
        self.contractor_a = Contractor.objects.create(
            contract=self.contract_a,
            name='홍길동',
            is_active=True,
            creator=self.admin_user
        )
        self.contact_a = ContractorContact.objects.create(
            contractor=self.contractor_a,
            cell_phone='010-1234-5678',
            email='hong@test.com'
        )
        self.address_a = ContractorAddress.objects.create(
            contractor=self.contractor_a,
            id_zipcode='06100',
            id_address1='서울시 강남구 테헤란로 1',
            is_current=True
        )

        # InstallmentPaymentOrder 생성
        self.order_1 = InstallmentPaymentOrder.objects.create(
            project=self.project_a,
            pay_sort='1',
            pay_code=1,
            pay_time=1,
            pay_name='1차 계약금',
            pay_due_date='2026-06-30'
        )

        # SalesBillIssue 데이터 생성
        self.bill_a = SalesBillIssue.objects.create(
            project=self.project_a,
            now_payment_order=self.order_1,
            host_name='시행사A',
            host_tel='02-1111-2222',
            bank_account1='국민은행',
            bank_number1='123-456-789',
            bank_host1='시행사A',
            zipcode='06100',
            address1='서울시 강남구',
            title='수납 고지서',
            content='납부 바랍니다.',
            creator=self.admin_user
        )
        self.bill_b = SalesBillIssue.objects.create(
            project=self.project_b,
            host_name='시행사B',
            host_tel='02-3333-4444',
            bank_account1='신한은행',
            bank_number1='987-654-321',
            bank_host1='시행사B',
            zipcode='06200',
            address1='서울시 서초구',
            title='수납 고지서 B',
            content='납부 바랍니다 B.',
            creator=self.admin_user
        )

        now = timezone.now()
        # 발송 이력 데이터 생성
        self.history_a = MessageSendHistory.objects.create(
            project=self.project_a,
            sent_by=self.user_a,
            sent_at=now,
            sender_number='02-1234-5678',
            message_content='프로젝트 A 공지',
            recipients=['010-1234-5678'],
            recipient_count=1
        )
        self.history_b = MessageSendHistory.objects.create(
            project=self.project_b,
            sent_by=self.user_b,
            sent_at=now,
            sender_number='02-1234-5678',
            message_content='프로젝트 B 공지',
            recipients=['010-9876-5432'],
            recipient_count=1
        )
        self.history_user_b_unbound = MessageSendHistory.objects.create(
            project=None,
            sent_by=self.user_b,
            sent_at=now,
            sender_number='02-1234-5678',
            message_content='개별 발송 건',
            recipients=['010-0000-0000'],
            recipient_count=1
        )

        # 활성 발신번호 사전 등록
        self.sender_main = RegisteredSenderNumber.objects.create(
            phone_number='02-1234-5678', label='대표번호'
        )
        self.sender_sub = RegisteredSenderNumber.objects.create(
            phone_number='02-111-2222', label='9자리국번'
        )

    def test_bill_issue_unauthenticated_blocked(self):
        """미인증 사용자 BillIssue 접근 401 차단"""
        res = self.client.get('/api/v1/sales-bill-issue/')
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_bill_issue_row_level_security(self):
        """프로젝트 멤버십 기반 BillIssue 조회 격리 검증"""
        # User A는 Project A의 BillIssue만 조회 가능
        self.client.force_authenticate(user=self.user_a)
        res_a = self.client.get('/api/v1/sales-bill-issue/')
        self.assertEqual(res_a.status_code, status.HTTP_200_OK)
        ids_a = [item.get('pk') or item.get('id') for item in res_a.data.get('results', res_a.data)]
        self.assertIn(self.bill_a.pk, ids_a)
        self.assertNotIn(self.bill_b.pk, ids_a)

        # Superuser는 전체 BillIssue 조회 가능
        self.client.force_authenticate(user=self.admin_user)
        res_admin = self.client.get('/api/v1/sales-bill-issue/')
        self.assertEqual(res_admin.status_code, status.HTTP_200_OK)
        ids_admin = [item.get('pk') or item.get('id') for item in res_admin.data.get('results', res_admin.data)]
        self.assertIn(self.bill_a.pk, ids_admin)
        self.assertIn(self.bill_b.pk, ids_admin)

    def test_recipient_groups_project_authorization(self):
        """수신자 그룹 연락처 조회 시 비인가 프로젝트 403 차단 검증"""
        # User B가 Project A 연락처 조회 시도 시 403 Forbidden
        self.client.force_authenticate(user=self.user_b)
        res_forbidden = self.client.get(f'/api/v1/messages/recipient-groups/?project={self.project_a.pk}&group_type=all')
        self.assertEqual(res_forbidden.status_code, status.HTTP_403_FORBIDDEN)

        # User A는 Project A 연락처 정상 조회 (200 OK)
        self.client.force_authenticate(user=self.user_a)
        res_ok = self.client.get(f'/api/v1/messages/recipient-groups/?project={self.project_a.pk}&group_type=all')
        self.assertEqual(res_ok.status_code, status.HTTP_200_OK)
        self.assertEqual(res_ok.data['count'], 1)
        self.assertIn('010-1234-5678', res_ok.data['phone_numbers'])

    def test_send_message_unauthorized_project_blocked(self):
        """타 프로젝트로 메시지 발송 시도 시 403 차단 검증"""
        self.client.force_authenticate(user=self.user_b)
        payload = {
            'project': self.project_a.pk,
            'sender_number': '02-1234-5678',
            'message': '비인가 발송 시도',
            'recipients': ['010-1234-5678']
        }
        res_sms = self.client.post('/api/v1/messages/send-sms/', payload, format='json')
        self.assertEqual(res_sms.status_code, status.HTTP_403_FORBIDDEN)

        res_kakao = self.client.post('/api/v1/messages/send-kakao/', payload, format='json')
        self.assertEqual(res_kakao.status_code, status.HTTP_403_FORBIDDEN)

    def test_message_send_history_isolation(self):
        """메시지 발송 기록 프로젝트 및 작성자 격리 검증"""
        # User A는 Project A의 발송 기록만 조회
        self.client.force_authenticate(user=self.user_a)
        res_a = self.client.get('/api/v1/message-send-history/')
        self.assertEqual(res_a.status_code, status.HTTP_200_OK)
        history_ids_a = [item.get('pk') or item.get('id') for item in res_a.data.get('results', res_a.data)]
        self.assertIn(self.history_a.pk, history_ids_a)
        self.assertNotIn(self.history_b.pk, history_ids_a)
        self.assertNotIn(self.history_user_b_unbound.pk, history_ids_a)

        # User B는 Project B 발송 기록과 본인이 보낸 개별 발송 건 조회
        self.client.force_authenticate(user=self.user_b)
        res_b = self.client.get('/api/v1/message-send-history/')
        self.assertEqual(res_b.status_code, status.HTTP_200_OK)
        history_ids_b = [item.get('pk') or item.get('id') for item in res_b.data.get('results', res_b.data)]
        self.assertNotIn(self.history_a.pk, history_ids_b)
        self.assertIn(self.history_b.pk, history_ids_b)
        self.assertIn(self.history_user_b_unbound.pk, history_ids_b)

        # Superuser는 모든 발송 기록 조회
        self.client.force_authenticate(user=self.admin_user)
        res_admin = self.client.get('/api/v1/message-send-history/')
        self.assertEqual(res_admin.status_code, status.HTTP_200_OK)
        history_ids_admin = [item.get('pk') or item.get('id') for item in res_admin.data.get('results', res_admin.data)]
        self.assertIn(self.history_a.pk, history_ids_admin)
        self.assertIn(self.history_b.pk, history_ids_admin)
        self.assertIn(self.history_user_b_unbound.pk, history_ids_admin)

    # IwinvSMSService 초기화는 API 키가 없으면 ValueError 를 발생시키므로 테스트용 더미 키를 주입한다.
    @override_settings(IWINV_API_KEY='test-api-key', IWINV_AUTH_KEY='test-auth-key')
    @patch('notice.utils.IwinvSMSService.send_kakao_alimtalk')
    def test_send_kakao_history_creation(self, mock_send_kakao):
        """카카오 알림톡 발송 성공 시 MessageSendHistory 기록 생성 검증"""
        mock_send_kakao.return_value = {
            'code': 200,
            'message': '메시지가 발송되었습니다.',
            'success': 1,
            'fail': 0
        }
        self.client.force_authenticate(user=self.user_a)
        payload = {
            'project': self.project_a.pk,
            'company_id': 'TEST_COMP',
            'sender_number': '02-1234-5678',
            'template_code': 'TMPL-001',
            'recipients': [{'phone': '010-1234-5678', 'template_param': ['홍길동']}],
        }
        res = self.client.post('/api/v1/messages/send-kakao/', payload, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        # 발송 기록 확인
        history = MessageSendHistory.objects.filter(message_type='KAKAO', project=self.project_a).first()
        self.assertIsNotNone(history)
        self.assertEqual(history.sender_number, '02-1234-5678')
        self.assertEqual(history.sent_by, self.user_a)
        self.assertEqual(history.recipient_count, 1)
        self.assertTrue('010-1234-5678' in history.recipients or '01012345678' in history.recipients)

    def test_registered_sender_and_template_soft_delete(self):
        """발신번호(관리자 전용) 및 본인 등록 메시지 템플릿 soft-delete(비활성화) 검증"""
        sender = RegisteredSenderNumber.objects.create(phone_number='02-9999-8888', label='고객센터')
        tmpl = MessageTemplate.objects.create(
            title='테스트 템플릿', message_type='SMS', content='내용', created_by=self.user_a
        )

        # 일반 직원은 전역 발신번호 삭제 불가 (403), 본인 템플릿은 soft-delete 가능
        self.client.force_authenticate(user=self.user_a)
        res_del_sender_denied = self.client.delete(f'/api/v1/registered-sender-numbers/{sender.pk}/')
        self.assertEqual(res_del_sender_denied.status_code, status.HTTP_403_FORBIDDEN)

        res_del_tmpl = self.client.delete(f'/api/v1/message-templates/{tmpl.pk}/')
        self.assertEqual(res_del_tmpl.status_code, status.HTTP_204_NO_CONTENT)
        tmpl.refresh_from_db()
        self.assertFalse(tmpl.is_active)

        # 관리자는 발신번호 soft-delete 가능
        self.client.force_authenticate(user=self.admin_user)
        res_del_sender = self.client.delete(f'/api/v1/registered-sender-numbers/{sender.pk}/')
        self.assertEqual(res_del_sender.status_code, status.HTTP_204_NO_CONTENT)
        sender.refresh_from_db()
        self.assertFalse(sender.is_active)

    @patch('notice.tasks.send_mass_email_task.delay')
    def test_email_notice_api_and_scoping(self, mock_email_task):
        """이메일 공지 발송 통계, RLS 격리, custom_recipients 프로젝트 스코핑 검증"""
        # User A는 Project A 대상자 목록 조회 가능
        self.client.force_authenticate(user=self.user_a)
        res_rec = self.client.get(f'/api/v1/email-notices/recipients/?project={self.project_a.pk}')
        self.assertEqual(res_rec.status_code, status.HTTP_200_OK)
        self.assertEqual(res_rec.data['total_contractors'], 1)
        self.assertEqual(res_rec.data['registered_count'], 1)
        self.assertEqual(res_rec.data['recipients'][0]['email'], 'hong@test.com')

        # User B는 Project A 대상자 조회 403 차단
        self.client.force_authenticate(user=self.user_b)
        res_rec_b = self.client.get(f'/api/v1/email-notices/recipients/?project={self.project_a.pk}')
        self.assertEqual(res_rec_b.status_code, status.HTTP_403_FORBIDDEN)

        # 이메일 발송 생성 (User A)
        self.client.force_authenticate(user=self.user_a)
        payload = {
            'project': self.project_a.pk,
            'title': '이메일 공지 테스트',
            'content': '<p>안녕하세요 {{계약자명}}님</p>',
            'custom_recipients': [
                {'contractor_id': self.contractor_a.pk, 'name': '홍길동', 'email': 'hong@test.com'},
                {'contractor_id': 999999, 'name': '외부인', 'email': 'out@test.com'}
            ]
        }
        with self.captureOnCommitCallbacks(execute=True):
            res_send = self.client.post('/api/v1/email-notices/send-email/', payload, format='json')
        self.assertEqual(res_send.status_code, status.HTTP_201_CREATED)
        notice_id = res_send.data['notice_id']
        mock_email_task.assert_called_once_with(notice_id)

        # EmailNotice 및 EmailSendLog 검증
        notice = EmailNotice.objects.get(pk=notice_id)
        self.assertEqual(notice.project, self.project_a)
        self.assertEqual(notice.sent_by, self.user_a)
        logs = notice.send_logs.all()
        self.assertEqual(logs.count(), 2)

        # 외부 계약자 ID(999999)는 contractor FK에 매핑되지 않아야 함 (프로젝트 격리)
        out_log = logs.filter(recipient_email='out@test.com').first()
        self.assertIsNone(out_log.contractor)

        # list 조회 시 정상 응답 확인
        res_list = self.client.get('/api/v1/email-notices/')
        self.assertEqual(res_list.status_code, status.HTTP_200_OK)

        # retrieve 조회 시 send_logs 포함 확인
        res_detail = self.client.get(f'/api/v1/email-notices/{notice_id}/')
        self.assertEqual(res_detail.status_code, status.HTTP_200_OK)
        self.assertIn('send_logs', res_detail.data)

    def test_post_label_viewset(self):
        """우편 라벨 주소 목록 조회 및 프로젝트 RLS 검증"""
        self.client.force_authenticate(user=self.user_a)
        res_a = self.client.get(f'/api/v1/post-labels/?project={self.project_a.pk}')
        self.assertEqual(res_a.status_code, status.HTTP_200_OK)
        labels_a = res_a.data.get('results', res_a.data)
        self.assertEqual(len(labels_a), 1)
        self.assertEqual(labels_a[0]['contractor_name'], '홍길동')
        self.assertEqual(labels_a[0]['effective_address1'], '서울시 강남구 테헤란로 1')

        # User B는 Project A 주소 접근 불가 (403 Forbidden)
        self.client.force_authenticate(user=self.user_b)
        res_b = self.client.get(f'/api/v1/post-labels/?project={self.project_a.pk}')
        self.assertEqual(res_b.status_code, status.HTTP_403_FORBIDDEN)



    @patch('weasyprint.HTML.write_pdf')
    def test_pdf_export_bill(self, mock_write_pdf):
        """고지서 PDF 내보내기 뷰 응답, 예외 처리 및 프로젝트 RLS 차단 검증"""
        mock_write_pdf.return_value = b'%PDF-1.4 dummy pdf'

        url_ok = reverse('pdf:bill') + f'?project={self.project_a.pk}&seq={self.contract_a.pk}'

        # 1. 미인증 요청 시 302 리다이렉트 (login_required)
        res_unauth = self.client.get(url_ok)
        self.assertEqual(res_unauth.status_code, 302)

        # 2. 비인가 사용자 (User B는 Project A 권한 없음) 접근 시 403 Forbidden
        self.client.force_login(self.user_b)
        res_forbidden = self.client.get(url_ok)
        self.assertEqual(res_forbidden.status_code, 403)

        # 3. 인가 사용자 (User A) 정상 요청 (200 OK)
        self.client.force_login(self.user_a)
        res_ok = self.client.get(url_ok)
        self.assertEqual(res_ok.status_code, 200)
        self.assertEqual(res_ok['Content-Type'], 'application/pdf')
        self.assertEqual(res_ok.content, b'%PDF-1.4 dummy pdf')

        # 4. 슈퍼유저 정상 요청 (200 OK)
        self.client.force_login(self.admin_user)
        res_admin = self.client.get(url_ok)
        self.assertEqual(res_admin.status_code, 200)

        # seq 미전달 시 400 Bad Request
        url_no_seq = reverse('pdf:bill') + f'?project={self.project_a.pk}'
        res_no_seq = self.client.get(url_no_seq)
        self.assertEqual(res_no_seq.status_code, 400)

        # SalesBillIssue 미존재 프로젝트 시 404 Not Found
        url_no_bill = reverse('pdf:bill') + f'?project=999999&seq={self.contract_a.pk}'
        res_no_bill = self.client.get(url_no_bill)
        self.assertEqual(res_no_bill.status_code, 404)

    def test_sales_bill_issue_clean_mismatch_project(self):
        """SalesBillIssue clean() 시 now_payment_order와 project 불일치 방어 검증"""
        order_b = InstallmentPaymentOrder.objects.create(
            project=self.project_b,
            pay_sort='1',
            pay_code=1,
            pay_time=1,
            pay_name='1차 계약금',
            pay_due_date='2026-06-30'
        )
        invalid_bill = SalesBillIssue(
            project=self.project_a,
            now_payment_order=order_b,
            creator=self.admin_user
        )
        with self.assertRaises(ValidationError):
            invalid_bill.clean()

    def test_sales_bill_issue_serializer_mismatch_project(self):
        """SalesBillIssueSerializer validate() 시 order와 project 불일치 방어 검증"""
        order_b = InstallmentPaymentOrder.objects.create(
            project=self.project_b,
            pay_sort='1',
            pay_code=1,
            pay_time=1,
            pay_name='1차 계약금',
            pay_due_date='2026-06-30'
        )
        serializer = SalesBillIssueSerializer(
            instance=self.bill_a,
            data={'now_payment_order': order_b.pk},
            partial=True
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn('now_payment_order', serializer.errors)

    def test_email_send_log_clean_mismatch_contractor(self):
        """EmailSendLog clean() 시 contractor와 email_notice 프로젝트 불일치 방어 검증"""
        notice_b = EmailNotice.objects.create(
            project=self.project_b,
            title='공지 B',
            content='내용',
            sent_by=self.admin_user
        )
        invalid_log = EmailSendLog(
            email_notice=notice_b,
            contractor=self.contractor_a,
            recipient_name='홍길동',
            recipient_email='hong@test.com'
        )
        with self.assertRaises(ValidationError):
            invalid_log.clean()

    def test_message_send_without_project_forbidden_for_non_superuser(self):
        """비슈퍼유저가 project 누락 시 메시지 발송 차단(400 Bad Request) 검증"""
        self.client.force_authenticate(user=self.user_a)
        payload = {
            'sender_number': '02-1234-5678',
            'message': '프로젝트 없는 발송 시도',
            'recipients': ['010-1234-5678']
        }
        res_sms = self.client.post('/api/v1/messages/send-sms/', payload, format='json')
        self.assertEqual(res_sms.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('error', res_sms.data)

        res_kakao = self.client.post('/api/v1/messages/send-kakao/', payload, format='json')
        self.assertEqual(res_kakao.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('error', res_kakao.data)

    def test_admin_query_rls_filtering(self):
        """Admin 클래스별 get_queryset RLS 필터링 검증"""
        factory = RequestFactory()
        site = AdminSite()

        # SalesBillIssueAdmin
        bill_admin = SalesBillIssueAdmin(SalesBillIssue, site)
        req_a = factory.get('/admin/notice/salesbillissue/')
        req_a.user = self.user_a
        qs_a = bill_admin.get_queryset(req_a)
        self.assertIn(self.bill_a, qs_a)
        self.assertNotIn(self.bill_b, qs_a)

        req_admin = factory.get('/admin/notice/salesbillissue/')
        req_admin.user = self.admin_user
        qs_admin = bill_admin.get_queryset(req_admin)
        self.assertIn(self.bill_a, qs_admin)
        self.assertIn(self.bill_b, qs_admin)

        # MessageSendHistoryAdmin
        msg_admin = MessageSendHistoryAdmin(MessageSendHistory, site)
        qs_msg_a = msg_admin.get_queryset(req_a)
        self.assertIn(self.history_a, qs_msg_a)
        self.assertNotIn(self.history_b, qs_msg_a)

    @patch('weasyprint.HTML.write_pdf')
    def test_pdf_export_bill_invalid_inputs_and_locked_project(self, mock_write_pdf):
        """고지서 PDF 내보내기에서 비존재 계약 ID, 잘못된 날짜 포맷 및 잠금 프로젝트 방어 검증"""
        mock_write_pdf.return_value = b'%PDF-1.4 dummy pdf'
        self.client.force_login(self.admin_user)

        # 1. 존재하지 않는 계약 ID 전달 시 500 AttributeError 없이 400 반환
        url_bad_seq = reverse('pdf:bill') + f'?project={self.project_a.pk}&seq=99999999'
        res_bad_seq = self.client.get(url_bad_seq)
        self.assertEqual(res_bad_seq.status_code, 400)

        # 2. 잘못된 date 포맷 전달 시 500 ValueError 없이 400 반환
        url_bad_date = reverse('pdf:bill') + f'?project={self.project_a.pk}&seq={self.contract_a.pk}&date=invalid-date'
        res_bad_date = self.client.get(url_bad_date)
        self.assertEqual(res_bad_date.status_code, 400)

        # 3. 잠금보관(status='9') 워크스페이스의 고지서 출력 시 403 차단
        self.issue_proj_a.status = '9'
        self.issue_proj_a.save(update_fields=['status'])
        url_locked = reverse('pdf:bill') + f'?project={self.project_a.pk}&seq={self.contract_a.pk}'
        res_locked = self.client.get(url_locked)
        self.assertEqual(res_locked.status_code, 403)

    @patch('notice.tasks.send_mass_email_task.delay')
    def test_email_notice_readonly_and_email_validation(self, mock_email_task):
        """EmailNoticeViewSet 직접 생성/수정/삭제 405 차단 및 custom_recipients 이메일 형식 검증"""
        self.client.force_authenticate(user=self.admin_user)

        notice = EmailNotice.objects.create(
            project=self.project_a,
            title='발송 이력 공지',
            content='<p>내용</p>',
            sent_by=self.admin_user,
        )

        # 1. 직접 POST / PATCH / DELETE 시도 시 405 Method Not Allowed 차단
        self.assertEqual(
            self.client.post('/api/v1/email-notices/', {'project': self.project_a.pk, 'title': '빈공지', 'content': 'c'}).status_code,
            status.HTTP_405_METHOD_NOT_ALLOWED,
        )
        self.assertEqual(
            self.client.patch(f'/api/v1/email-notices/{notice.pk}/', {'title': '변조'}).status_code,
            status.HTTP_405_METHOD_NOT_ALLOWED,
        )
        self.assertEqual(
            self.client.delete(f'/api/v1/email-notices/{notice.pk}/').status_code,
            status.HTTP_405_METHOD_NOT_ALLOWED,
        )

        # 2. custom_recipients에 잘못된 이메일 주소 포함 시 400 Bad Request 차단
        bad_payload = {
            'project': self.project_a.pk,
            'title': '공지',
            'content': '본문',
            'custom_recipients': [{'name': '홍길동', 'email': 'not-an-email'}],
        }
        res_bad_email = self.client.post('/api/v1/email-notices/send-email/', bad_payload, format='json')
        self.assertEqual(res_bad_email.status_code, status.HTTP_400_BAD_REQUEST)

    def test_message_template_patch_validation(self):
        """MessageTemplate PATCH 시 KAKAO 템플릿 코드 누락 및 variables 타입 불일치 400 차단 검증"""
        self.client.force_authenticate(user=self.admin_user)
        tmpl = MessageTemplate.objects.create(
            title='단문 템플릿', message_type='SMS', content='안녕하세요', created_by=self.admin_user
        )

        # 1. template_code 없이 KAKAO 타입으로 PATCH 변경 시도 -> 400 Bad Request
        res_kakao_no_code = self.client.patch(
            f'/api/v1/message-templates/{tmpl.pk}/',
            {'message_type': 'KAKAO'},
            format='json',
        )
        self.assertEqual(res_kakao_no_code.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('template_code', res_kakao_no_code.data)

        # 2. variables에 배열(list)이 아닌 dict 전달 시도 -> 400 Bad Request
        res_bad_vars = self.client.patch(
            f'/api/v1/message-templates/{tmpl.pk}/',
            {'variables': {'invalid': 'dict'}},
            format='json',
        )
        self.assertEqual(res_bad_vars.status_code, status.HTTP_400_BAD_REQUEST)

    def test_history_and_post_label_invalid_query_params(self):
        """MessageSendHistory 및 PostLabel 조회 시 잘못된 날짜/정수 파라미터에 대한 500 크래시 방어 검증"""
        self.client.force_authenticate(user=self.user_a)

        res_hist = self.client.get('/api/v1/message-send-history/?start_date=not-a-date')
        self.assertEqual(res_hist.status_code, status.HTTP_200_OK)

        res_label = self.client.get(f'/api/v1/post-labels/?project={self.project_a.pk}&order_group=invalid')
        self.assertEqual(res_label.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_label.data.get('results', res_label.data)), 0)

        self.client.force_authenticate(user=self.user_a)
        res_email_rec = self.client.get(
            f'/api/v1/email-notices/recipients/?project={self.project_a.pk}&order_group=invalid'
        )
        self.assertEqual(res_email_rec.status_code, status.HTTP_200_OK)
        self.assertEqual(res_email_rec.data['total_contractors'], 0)

    @override_settings(IWINV_API_KEY='test-api-key', IWINV_AUTH_KEY='test-auth-key')
    @patch('notice.utils.IwinvSMSService.send_lms')
    @patch('notice.utils.IwinvSMSService.send_sms')
    def test_personalized_sms_and_nine_digit_landline_support(self, mock_send_sms, mock_send_lms):
        """변수 템플릿 개별 SMS 발송 및 9자리 서울 국번 허용 검증"""
        mock_send_sms.return_value = {'resultCode': 0, 'message': 'ok', 'requestNo': 'REQ-S1', 'msgType': 'SMS'}
        mock_send_lms.return_value = {'resultCode': 0, 'message': 'ok', 'requestNo': 'REQ-L1', 'msgType': 'LMS'}

        self.client.force_authenticate(user=self.user_a)
        long_msg = '가' * 46  # 92 EUC-KR bytes (>90B) -> 자동 LMS 전환 검증
        payload = {
            'project': self.project_a.pk,
            'message_type': 'SMS',
            'sender_number': '02-111-2222',
            'is_personalized': True,
            'personalized_recipients': [
                {'phone': '02-111-2222', 'message': '짧은 안내'},
                {'phone': '010-1234-5678', 'message': '짧은 안내'},
                {'phone': '010-9876-5432', 'message': long_msg},
            ],
        }
        res = self.client.post('/api/v1/messages/send-sms/', payload, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        mock_send_sms.assert_called_once()
        mock_send_lms.assert_called_once()
        self.assertEqual(mock_send_sms.call_args.kwargs['recipients'], ['02-111-2222', '010-1234-5678'])

        history = MessageSendHistory.objects.filter(project=self.project_a, request_no='REQ-S1').first()
        self.assertIsNotNone(history)
        self.assertEqual(history.recipient_count, 3)

        # 빈 personalized_recipients 전달 시 400 Bad Request
        res_empty = self.client.post(
            '/api/v1/messages/send-sms/',
            {'project': self.project_a.pk, 'sender_number': '02-1234-5678', 'is_personalized': True, 'personalized_recipients': []},
            format='json',
        )
        self.assertEqual(res_empty.status_code, status.HTTP_400_BAD_REQUEST)

    def test_sender_and_template_notice_read_isolation(self):
        """notice.read 권한이 없는 타 모듈 직원은 발신번호 및 템플릿 목록 조회 불가 검증"""
        RegisteredSenderNumber.objects.create(phone_number='02-5555-6666', label='공용')
        tmpl = MessageTemplate.objects.create(title='공지', message_type='SMS', content='테스트')

        other_user = User.objects.create_user(
            username='user_no_notice', email='nonotice@test.com', password='password123'
        )
        contract_perm = Permission.objects.create(module='contract', code='contract.read', name='계약 읽기')
        other_role = Role.objects.create(name='계약전용', creator=self.admin_user)
        other_role.permissions.add(contract_perm)
        other_member = Member.objects.create(project=self.issue_proj_a, user=other_user)
        other_member.roles.add(other_role)

        # 권한 없는 사용자: 빈 결과 / 404
        self.client.force_authenticate(user=other_user)
        res_senders = self.client.get('/api/v1/registered-sender-numbers/')
        self.assertEqual(res_senders.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_senders.data.get('results', res_senders.data)), 0)

        res_tmpls = self.client.get(f'/api/v1/message-templates/{tmpl.pk}/')
        self.assertEqual(res_tmpls.status_code, status.HTTP_404_NOT_FOUND)

        # notice.read 보유 사용자: 정상 조회
        self.client.force_authenticate(user=self.user_a)
        res_ok = self.client.get('/api/v1/message-templates/')
        self.assertEqual(res_ok.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(len(res_ok.data.get('results', res_ok.data)), 1)

    def test_simple_installment_order_and_pdf_valid_payments_and_due_dates(self):
        """SimpleInstallmentOrderSerializer pay_code 포함 및 PdfExportBill 불일치 납부 제외·상대 기한 계산 검증"""
        from datetime import date
        from apiV1.serializers.payment import SimpleInstallmentOrderSerializer
        from ibs.models import AccountSort
        from ledger.models import BankCode, ProjectBankAccount, ProjectBankTransaction, ProjectAccountingEntry, ProjectAccount
        from notice.exports.pdf import PdfExportBill
        from payment.models import ContractPayment

        serialized = SimpleInstallmentOrderSerializer(self.order_1).data
        self.assertEqual(serialized['pay_code'], self.order_1.pay_code)

        # 계약일 및 상대 경과일수 기반 납부회차 설정
        self.contractor_a.contract_date = date(2026, 1, 1)
        self.contractor_a.save(update_fields=['contract_date'])

        order_2 = InstallmentPaymentOrder.objects.create(
            project=self.project_a,
            pay_sort='2',
            pay_code=2,
            pay_time=2,
            pay_name='1차 중도금',
            days_since_prev=30,
        )
        order_3 = InstallmentPaymentOrder.objects.create(
            project=self.project_a,
            pay_sort='2',
            pay_code=3,
            pay_time=3,
            pay_name='2차 중도금',
            days_since_prev=30,
        )

        # 유효 납부 1,000만원 + 불일치(환불/조정) 납부 500만원 생성
        bank_code = BankCode.objects.create(code='001', name='테스트은행')
        bank_acc = ProjectBankAccount.objects.create(
            project=self.project_a, bankcode=bank_code, alias_name='분양계좌', number='111-222-333', holder='시행사A'
        )
        sort_dep = AccountSort.objects.create(name='입금')
        pay_account = ProjectAccount.objects.create(
            code='4100', name='분양대금', category='revenue', is_payment=True, requires_contract=True
        )
        tx1 = ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=bank_acc, deal_date=date(2026, 1, 5),
            sort=sort_dep, amount=10000000, content='정상납부', creator=self.admin_user,
        )
        entry1 = ProjectAccountingEntry.objects.create(
            project=self.project_a, transaction_id=tx1.transaction_id, account=pay_account,
            amount=10000000, trader='홍길동', contract=self.contract_a,
        )
        ContractPayment.objects.update_or_create(
            accounting_entry=entry1,
            defaults={'installment_order': self.order_1, 'is_payment_mismatch': False},
        )

        tx2 = ProjectBankTransaction.objects.create(
            project=self.project_a, bank_account=bank_acc, deal_date=date(2026, 1, 6),
            sort=sort_dep, amount=5000000, content='환불조정', creator=self.admin_user,
        )
        entry2 = ProjectAccountingEntry.objects.create(
            project=self.project_a, transaction_id=tx2.transaction_id, account=pay_account,
            amount=5000000, trader='홍길동', contract=self.contract_a,
        )
        ContractPayment.objects.update_or_create(
            accounting_entry=entry2,
            defaults={'installment_order': self.order_1, 'is_payment_mismatch': True},
        )

        payment_by_order, paid_sum_total = PdfExportBill.get_paid(self.contract_a)
        self.assertEqual(paid_sum_total, 10000000)
        self.assertEqual(payment_by_order[self.order_1.id]['paid_amt'], 10000000)

        # 전체 payment_orders 기준 remain_orders 의 due_date 는 order_2(30일)+order_3(30일)=60일 반영 (2026-03-02)
        all_orders = InstallmentPaymentOrder.objects.filter(project=self.project_a).order_by('pay_code', 'pay_time')
        orders_info = [{'order': o, 'pay_amount': 10000000, 'sum_pay_amount': 10000000 * (idx + 1), 'unpaid_amount': 10000000, 'pm_cost_sum': 0} for idx, o in enumerate(all_orders)]
        remain = PdfExportBill.get_remain_orders(self.contract_a, orders_info, all_orders, now_due_order=2)
        self.assertEqual(len(remain), 1)
        self.assertEqual(remain[0]['due_date'], date(2026, 3, 2))


class NoticeHardeningRegressionTests(NoticeAppSecurityTests):
    """notice 앱 정밀검사 취약점/결함 전반 회귀 테스트"""

    def test_get_body_project_spoofing_blocked_and_recipients_rls(self):
        """GET 본문 {"project": A} + 쿼리 ?project=B 스푸핑 PII IDOR 차단 검증"""
        self.client.force_authenticate(user=self.user_a)
        res = self.client.generic(
            'GET',
            f'/api/v1/email-notices/recipients/?project={self.project_b.pk}',
            data='{"project": ' + str(self.project_a.pk) + '}',
            content_type='application/json',
        )
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    @override_settings(IWINV_API_KEY='test-api-key', IWINV_AUTH_KEY='test-auth-key')
    @patch('notice.utils.IwinvSMSService.get_send_history')
    @patch('notice.utils.IwinvSMSService.get_balance')
    def test_send_history_and_balance_rls_isolation(self, mock_balance, mock_history):
        """send-history 크로스-프로젝트 IDOR 차단 및 balance 권한 제한 검증"""
        today_str = timezone.localdate().strftime('%Y-%m-%d')
        MessageSendHistory.objects.filter(pk=self.history_a.pk).update(request_no='REQ-A-1', company_id='COMP-A')
        MessageSendHistory.objects.filter(pk=self.history_b.pk).update(request_no='REQ-B-1', company_id='COMP-B')

        mock_history.return_value = {'resultCode': 0, 'list': [{'msgType': 'LMS', 'sendStatusCode': '1000'}]}
        mock_balance.return_value = {'code': 0, 'charge': 50000}

        self.client.force_authenticate(user=self.user_a)
        # 1. request_no 누락 전역 조회 차단
        res_global = self.client.get(
            f'/api/v1/messages/send-history/?company_id=COMP-B&start_date={today_str}&end_date={today_str}'
        )
        self.assertEqual(res_global.status_code, status.HTTP_403_FORBIDDEN)

        # 2. 타 프로젝트 B의 request_no 조회 차단
        res_cross = self.client.get(
            f'/api/v1/messages/send-history/?company_id=COMP-B&start_date={today_str}&end_date={today_str}&request_no=REQ-B-1'
        )
        self.assertEqual(res_cross.status_code, status.HTTP_403_FORBIDDEN)

        # 3. 본인 프로젝트 A의 request_no + 일치하는 company_id 조회 허용 및 1000 상태코드 매핑 확인
        res_ok = self.client.get(
            f'/api/v1/messages/send-history/?company_id=COMP-A&start_date={today_str}&end_date={today_str}&request_no=REQ-A-1'
        )
        self.assertEqual(res_ok.status_code, status.HTTP_200_OK)
        self.assertEqual(res_ok.data['list'][0]['sendStatusMessage'], '전송 성공')

        # 4. notice.read 전용 사용자는 잔액 조회 차단
        user_read = User.objects.create_user(username='reader_only', email='r@test.com', password='pw')
        role_read = Role.objects.create(name='읽기전용', creator=self.admin_user)
        role_read.permissions.add(self.perm_read)
        Member.objects.create(project=self.issue_proj_a, user=user_read).roles.add(role_read)
        self.client.force_authenticate(user=user_read)
        self.assertEqual(self.client.get('/api/v1/messages/balance/').status_code, status.HTTP_403_FORBIDDEN)

    def test_global_sender_template_isolation_and_reactivation(self):
        """전역 발신번호/템플릿 권한 격리, 비ASCII 검증, 정규화 및 소프트삭제 후 재등록 검증"""
        tmpl_admin = MessageTemplate.objects.create(
            title='관리자템플릿', message_type='SMS', content='원본', created_by=self.admin_user
        )
        self.client.force_authenticate(user=self.user_a)

        # 타인 템플릿 수정/삭제 차단
        self.assertEqual(
            self.client.patch(f'/api/v1/message-templates/{tmpl_admin.pk}/', {'content': '변조'}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.delete(f'/api/v1/message-templates/{tmpl_admin.pk}/').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        # 전역 발신번호 생성/수정/삭제 차단
        self.assertEqual(
            self.client.post('/api/v1/registered-sender-numbers/', {'phone_number': '1588-1234'}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # 관리자: 8자리 대표번호 등록 -> 비활성화 -> 동일 번호 재등록 정상 복원
        self.client.force_authenticate(user=self.admin_user)
        res_rep = self.client.post(
            '/api/v1/registered-sender-numbers/',
            {'phone_number': '1588-1234', 'label': '대표콜센터', 'is_active': False},
            format='json',
        )
        self.assertEqual(res_rep.status_code, status.HTTP_201_CREATED)
        self.assertTrue(res_rep.data['is_active'])  # is_active mass assignment 무시

        # 동일 숫자 하이픈 없이 중복 등록 차단 (400)
        res_dup = self.client.post(
            '/api/v1/registered-sender-numbers/', {'phone_number': '15881234'}, format='json'
        )
        self.assertEqual(res_dup.status_code, status.HTTP_400_BAD_REQUEST)

        # 소프트 삭제 후 재등록 허용
        sender_id = res_rep.data['id']
        self.assertEqual(
            self.client.delete(f'/api/v1/registered-sender-numbers/{sender_id}/').status_code,
            status.HTTP_204_NO_CONTENT,
        )
        res_reactivate = self.client.post(
            '/api/v1/registered-sender-numbers/', {'phone_number': '15881234', 'label': '재활성'}, format='json'
        )
        self.assertEqual(res_reactivate.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res_reactivate.data['id'], sender_id)
        self.assertEqual(res_reactivate.data['label'], '재활성')

    @override_settings(IWINV_API_KEY='key', IWINV_AUTH_KEY='auth')
    def test_iwinv_sms_service_unit_hardening(self):
        """IwinvSMSService MMS 다중수신자·한글자동LMS·EUC-KR바이트·이미지매직바이트·예약창 검증"""
        from datetime import timedelta
        from io import BytesIO
        from unittest.mock import MagicMock
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image
        from notice.utils import IwinvSMSService, build_safe_lms_title, get_euckr_byte_length

        service = IwinvSMSService()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {'resultCode': 0, 'message': 'ok', 'requestNo': 'REQ-1', 'msgType': 'LMS'}
        service.session.post = MagicMock(return_value=mock_resp)

        # 1. 한글 40자(EUC-KR 80B <= 90B) -> SMS 분기, 50자(100B > 90B) -> 안전 자동 LMS 제목(<=40B)
        self.assertEqual(get_euckr_byte_length('가' * 40), 80)
        res_sms = service.send_auto_message(['010-1111-2222'], '가' * 40, '02-1234-5678')
        self.assertEqual(res_sms['resultCode'], 0)
        self.assertEqual(service.session.post.call_args.kwargs['json']['text'], '가' * 40)

        res_lms = service.send_auto_message(['010-1111-2222'], '안녕하세요... 계약안내!\n' + ('가' * 50), '02-1234-5678')
        self.assertEqual(res_lms['resultCode'], 0)
        sent_title = service.session.post.call_args.kwargs['json']['title']
        self.assertLessEqual(get_euckr_byte_length(sent_title), 40)
        self.assertNotIn('\n', sent_title)
        self.assertNotIn('.', sent_title)
        self.assertLessEqual(get_euckr_byte_length(build_safe_lms_title('가' * 30)), 40)

        # 2. MMS 다중 수신자 순차 인덱스(0=...&1=...) + 실제 JPEG 검증 + 위조 PNG 차단
        fake_png = SimpleUploadedFile('fake.jpg', b'\x89PNG\r\n\x1a\nfake', content_type='image/jpeg')
        res_fake_img = service.send_mms(['010-1111-2222'], '본문', '제목', '02-1234-5678', fake_png)
        self.assertEqual(res_fake_img['resultCode'], -1)
        self.assertEqual(res_fake_img.get('errorType'), 'validation')

        buf = BytesIO()
        Image.new('RGB', (10, 10), color='red').save(buf, format='JPEG')
        real_jpg = SimpleUploadedFile('evil/../../test.jpg', buf.getvalue(), content_type='text/plain')
        service.send_mms(['010-1111-2222', '010-3333-4444', '01011112222'], '본문', '제목', '02-1234-5678', real_jpg)
        mms_data = service.session.post.call_args.kwargs['data']
        mms_files = service.session.post.call_args.kwargs['files']
        self.assertEqual(mms_data['to'], '0=01011112222&1=01033334444')
        self.assertEqual(mms_files['image'][0], 'mms_image.jpg')
        self.assertEqual(mms_files['image'][2], 'image/jpeg')

        # 3. 90일 초과 과거 조회 거부
        old_date = (timezone.localdate() - timedelta(days=95)).strftime('%Y-%m-%d')
        today_str = timezone.localdate().strftime('%Y-%m-%d')
        res_old = service.get_send_history('COMP', old_date, today_str)
        self.assertEqual(res_old['resultCode'], -1)

        # 4. 미등록 발신번호 차단 & API 키 미설정 시 UnboundLocalError 없이 503 반환
        self.client.force_authenticate(user=self.user_a)
        res_unreg = self.client.post(
            '/api/v1/messages/send-sms/',
            {'project': self.project_a.pk, 'message': '테스트', 'sender_number': '02-9999-0000', 'recipients': ['010-1234-5678']},
            format='json',
        )
        self.assertEqual(res_unreg.status_code, status.HTTP_400_BAD_REQUEST)

        with override_settings(IWINV_API_KEY='', IWINV_AUTH_KEY=''):
            res_503 = self.client.post(
                '/api/v1/messages/send-sms/',
                {'project': self.project_a.pk, 'message': '테스트', 'sender_number': '02-1234-5678', 'recipients': ['010-1234-5678']},
                format='json',
            )
            self.assertEqual(res_503.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
            self.assertNotIn('IWINV_', res_503.data['message'])

    @override_settings(DEFAULT_FROM_EMAIL='공식발신 <official@ibs.local>')
    @patch('notice.tasks.send_mass_email_task.delay')
    @patch('notice.tasks.get_connection')
    def test_email_send_and_celery_task_hardening(self, mock_get_conn, mock_delay):
        """이메일 빈배열 발송 차단, HTML XSS/백슬래시 안전성, From 스푸핑 방지, 중복 발송 차단, prev_contract Clean 검증"""
        from unittest.mock import MagicMock
        from celery.exceptions import SoftTimeLimitExceeded
        from notice.tasks import _render_template, send_mass_email_task

        # 1. 빈 custom_recipients / contractor_ids 전달 시 전체 발송 폴백 차단 (400)
        self.client.force_authenticate(user=self.user_a)
        res_empty_custom = self.client.post(
            '/api/v1/email-notices/send-email/',
            {'project': self.project_a.pk, 'title': '제목', 'content': '<p>내용</p>', 'custom_recipients': []},
            format='json',
        )
        self.assertEqual(res_empty_custom.status_code, status.HTTP_400_BAD_REQUEST)
        res_empty_ids = self.client.post(
            '/api/v1/email-notices/send-email/',
            {'project': self.project_a.pk, 'title': '제목', 'content': '<p>내용</p>', 'contractor_ids': []},
            format='json',
        )
        self.assertEqual(res_empty_ids.status_code, status.HTTP_400_BAD_REQUEST)

        # 2. 악성 HTML 새니타이징 및 on_commit 콜백 확인
        with self.captureOnCommitCallbacks(execute=True):
            res_send = self.client.post(
                '/api/v1/email-notices/send-email/',
                {
                    'project': self.project_a.pk,
                    'title': '공지 {{계약자명}}',
                    'content': '<p onclick="alert(1)">안녕 {{계약자명}} {{동호수}}</p><script>evil()</script>',
                    'sender_email': 'spoof@evil.com',
                    'sender_name': '스푸핑',
                    'custom_recipients': [
                        {'contractor_id': self.contractor_a.pk, 'name': '<b>김\\1백슬래시</b>', 'email': 'kim@test.com', 'unit_info': '101동\\g<0>'},
                    ],
                },
                format='json',
            )
        self.assertEqual(res_send.status_code, status.HTTP_201_CREATED)
        notice_id = res_send.data['notice_id']
        mock_delay.assert_called_once_with(notice_id)
        notice = EmailNotice.objects.get(pk=notice_id)
        self.assertNotIn('<script>', notice.content)
        self.assertNotIn('onclick', notice.content)

        # 3. _render_template 백슬래시 안전성 및 HTML 이스케이프 검증
        rendered = _render_template('<p>{{name}} {{unit}}</p>', {'name': '김\\1<b>X</b>', 'unit': '101\\g<0>'}, escape_html=True)
        self.assertEqual(rendered, '<p>김\\1&lt;b&gt;X&lt;/b&gt; 101\\g&lt;0&gt;</p>')

        # 4. send_mass_email_task: From 고정 + Reply-To + 원자적 중복 발송 차단
        mock_conn = MagicMock()
        mock_get_conn.return_value = mock_conn
        res_task = send_mass_email_task.run(notice_id)
        self.assertEqual(res_task['success'], 1)
        self.assertEqual(mock_conn.send_messages.call_count, 1)
        sent_msg = mock_conn.send_messages.call_args[0][0][0]
        self.assertIn('official@ibs.local', sent_msg.from_email)
        self.assertEqual(sent_msg.reply_to, ['spoof@evil.com'])

        # 재실행 시 status='completed' 이므로 스킵
        res_dup = send_mass_email_task.run(notice_id)
        self.assertEqual(res_dup['status'], 'skipped')

        # 5. SoftTimeLimitExceeded 발생 시 status='pending' 안전 보존
        notice2 = EmailNotice.objects.create(
            project=self.project_a, title='대용량', content='<p>안녕</p>', total_recipients=1, status='pending'
        )
        EmailSendLog.objects.create(
            email_notice=notice2, contractor=self.contractor_a, recipient_name='홍길동', recipient_email='h@test.com'
        )
        mock_conn.send_messages.side_effect = SoftTimeLimitExceeded()
        with self.assertRaises(SoftTimeLimitExceeded):
            send_mass_email_task.run(notice2.pk)
        notice2.refresh_from_db()
        self.assertEqual(notice2.status, 'pending')

        # 6. EmailSendLog.save() 시 prev_contract 기반 타 프로젝트 계약자 검증
        contract_b = Contract.objects.create(
            project=self.project_b,
            order_group=OrderGroup.objects.create(project=self.project_b, order_number=1, sort='1', name='B1차'),
            unit_type=UnitType.objects.create(project=self.project_b, sort='1', name='59A', color='#000000', num_unit=10),
            serial_number='B-001',
            creator=self.admin_user,
        )
        released_b = Contractor.objects.create(
            contract=None, prev_contract=contract_b, name='양도자B', is_active=False, creator=self.admin_user
        )
        with self.assertRaises(ValidationError):
            EmailSendLog.objects.create(
                email_notice=notice, contractor=released_b, recipient_name='양도자B', recipient_email='b@test.com'
            )

    def test_locked_and_closed_workspace_and_admin_hardening(self):
        """잠금('9')·닫힘('2') 워크스페이스 API/Admin 차단 및 Admin 감사로그 불변성·ImportExport제거·N+1 검증"""
        from notice.admin import (
            EmailNoticeAdmin, EmailSendLogAdmin, MessageSendHistoryAdmin,
            RegisteredSenderNumberAdmin, SalesBillIssueAdmin,
        )

        # 1. 닫힘('2') 프로젝트에서 슈퍼유저의 메시지/이메일 발송 및 Admin 수정 차단
        self.issue_proj_a.status = '2'
        self.issue_proj_a.save(update_fields=['status'])
        self.client.force_authenticate(user=self.admin_user)
        self.assertEqual(
            self.client.post(
                '/api/v1/messages/send-sms/',
                {'project': self.project_a.pk, 'message': '테스트', 'sender_number': '02-1234-5678', 'recipients': ['010-1234-5678']},
                format='json',
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(
                '/api/v1/email-notices/send-email/',
                {
                    'project': self.project_a.pk, 'title': '제목', 'content': '<p>내용</p>',
                    'custom_recipients': [{'name': '홍길동', 'email': 'hong@test.com'}],
                },
                format='json',
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # 2. 잠금('9') 프로젝트는 슈퍼유저도 조회 차단
        self.issue_proj_b.status = '9'
        self.issue_proj_b.save(update_fields=['status'])
        self.assertEqual(
            self.client.get(f'/api/v1/sales-bill-issue/{self.bill_b.pk}/').status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.get(f'/api/v1/messages/recipient-groups/?project={self.project_b.pk}&group_type=all').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # 3. Admin 불변성, ImportExportMixin 제거, 잠금 제외 및 N+1 검증
        site = AdminSite()
        rf = RequestFactory()
        req_admin = rf.get('/admin/notice/')
        req_admin.user = self.admin_user
        req_staff_a = rf.get('/admin/notice/')
        self.user_a.is_staff = True
        self.user_a.save(update_fields=['is_staff'])
        req_staff_a.user = self.user_a

        hist_admin = MessageSendHistoryAdmin(MessageSendHistory, site)
        self.assertFalse(hasattr(hist_admin, 'import_action'))
        self.assertFalse(hist_admin.has_add_permission(req_admin))
        self.assertFalse(hist_admin.has_change_permission(req_admin, self.history_a))
        self.assertFalse(hist_admin.has_delete_permission(req_staff_a, self.history_a))

        bill_admin = SalesBillIssueAdmin(SalesBillIssue, site)
        self.assertNotIn(self.bill_b, bill_admin.get_queryset(req_admin))
        self.assertFalse(bill_admin.has_change_permission(req_admin, self.bill_a))  # status='2' 차단
        self.assertFalse(bill_admin.has_delete_permission(req_admin, self.bill_b))  # status='9' 차단

        sender_admin = RegisteredSenderNumberAdmin(RegisteredSenderNumber, site)
        self.assertFalse(sender_admin.has_add_permission(req_staff_a))
        self.assertFalse(sender_admin.has_delete_permission(req_staff_a, self.sender_main))

        en = EmailNotice.objects.create(project=self.project_a, title='N', content='C', total_recipients=2)
        EmailSendLog.objects.create(email_notice=en, contractor=self.contractor_a, recipient_name='홍길동', recipient_email='a@t.com')
        EmailSendLog.objects.create(email_notice=en, contractor=self.contractor_a, recipient_name='홍길동2', recipient_email='b@t.com')
        log_admin = EmailSendLogAdmin(EmailSendLog, site)
        self.assertFalse(EmailNoticeAdmin(EmailNotice, site).has_change_permission(req_admin, en))
        with self.assertNumQueries(1):
            rows = list(log_admin.get_queryset(req_admin))
            _ = [str(r.contractor) for r in rows]

    def test_project_serializer_salesbillissue_permission_gate(self):
        """ProjectSerializer가 notice.read 없는 사용자와 잠금 프로젝트의 salesbillissue를 차단하는지 검증"""
        user_public_only = User.objects.create_user(username='pub_only', email='pub@test.com', password='pw')
        perm_pub = Permission.objects.create(module='project', code='project.public', name='프로젝트 조회')
        role_pub = Role.objects.create(name='프로젝트기본', creator=self.admin_user)
        role_pub.permissions.add(perm_pub)
        Member.objects.create(project=self.issue_proj_a, user=user_public_only).roles.add(role_pub)
        self.role_staff.permissions.add(perm_pub)

        self.client.force_authenticate(user=user_public_only)
        res_no_notice = self.client.get(f'/api/v1/project/{self.project_a.pk}/')
        self.assertEqual(res_no_notice.status_code, status.HTTP_200_OK)
        self.assertIsNone(res_no_notice.data['salesbillissue'])

        self.client.force_authenticate(user=self.user_a)
        res_with_notice = self.client.get(f'/api/v1/project/{self.project_a.pk}/')
        self.assertEqual(res_with_notice.status_code, status.HTTP_200_OK)
        self.assertIsNotNone(res_with_notice.data['salesbillissue'])

    @patch('weasyprint.HTML.write_pdf')
    def test_pdf_export_bill_financial_accuracy_and_batch_hardening(self, mock_write_pdf):
        """PdfExportBill PM수수료(pay_sort='9') 정확성, 수기약정액(PaymentPerInstallment), 중복pay_code, 연체원금 및 템플릿 검증"""
        from datetime import date
        from decimal import Decimal
        from _utils.payment_adjustment import calculate_daily_interest
        from items.models import BuildingUnit, HouseUnit, KeyUnit, UnitFloorType
        from notice.exports.pdf import PdfExportBill
        from payment.models import PaymentPerInstallment, SalesPriceByGT

        # 1. 일할 이자 선곱셈 정밀도 검증 (3.8%, 73일, 1,000만원 == 정확히 76,000원)
        self.assertEqual(calculate_daily_interest(10_000_000, Decimal('3.8'), 73), 76000)

        mock_write_pdf.return_value = b'%PDF-1.4 ok'
        floor_type = UnitFloorType.objects.create(
            project=self.project_a, sort='1', start_floor=1, end_floor=10, alias_name='기준층'
        )
        bldg = BuildingUnit.objects.create(project=self.project_a, name='101동')
        key_unit = KeyUnit.objects.create(project=self.project_a, unit_code='A101', unit_type=self.unit_type_a)
        HouseUnit.objects.create(
            unit_type=self.unit_type_a, floor_type=floor_type, building_unit=bldg,
            key_unit=key_unit, name='101호', bldg_line=1, floor_no=5,
        )
        self.contract_a.key_unit = key_unit
        self.contract_a.save(update_fields=['key_unit'])
        self.contractor_a.contract_date = date(2026, 6, 1)
        self.contractor_a.save(update_fields=['contract_date'])

        sp = SalesPriceByGT.objects.create(
            project=self.project_a, order_group=self.order_group_a, unit_type=self.unit_type_a,
            unit_floor_type=floor_type, price=100_000_000,
        )
        # order_1(계약금, pay_sort='1') = 10M, order_tax(pay_sort='7' 제세공과금, PM아님) = 2M, order_pm(pay_sort='9' 업무대행비) = 5M
        order_tax = InstallmentPaymentOrder.objects.create(
            project=self.project_a, pay_sort='7', pay_code=2, pay_time=1, pay_name='취득세',
            pay_due_date='2026-07-01',
        )
        order_pm = InstallmentPaymentOrder.objects.create(
            project=self.project_a, pay_sort='9', pay_code=2, pay_time=2, pay_name='업무대행비',
            pay_due_date='2026-07-15', is_late_penalty=True, late_penalty_ratio=Decimal('10.0'),
        )
        order_mid = InstallmentPaymentOrder.objects.create(
            project=self.project_a, pay_sort='2', pay_code=3, pay_time=1, pay_name='1차 중도금',
            pay_due_date='2026-08-01',
        )
        PaymentPerInstallment.objects.create(sales_price=sp, pay_order=self.order_1, amount=10_000_000)
        PaymentPerInstallment.objects.create(sales_price=sp, pay_order=order_tax, amount=2_000_000)
        PaymentPerInstallment.objects.create(sales_price=sp, pay_order=order_pm, amount=5_000_000)
        PaymentPerInstallment.objects.create(sales_price=sp, pay_order=order_mid, amount=30_000_000)

        self.bill_a.now_payment_order = order_pm
        self.bill_a.save(update_fields=['now_payment_order'])

        self.client.force_login(self.user_a)
        # 2. 비정상 큰 정수 & 중복 seq / nl=0(false 처리) / 동호수 렌더링 검증
        self.assertEqual(
            self.client.get(reverse('pdf:bill') + f'?project={self.project_a.pk}&seq=99999999999999999999999').status_code,
            400,
        )
        url = reverse('pdf:bill') + f'?project={self.project_a.pk}&seq={self.contract_a.pk}-{self.contract_a.pk}&date=2026-08-10&nl=false'
        with patch.object(PdfExportBill, 'create_pdf_response', wraps=PdfExportBill.create_pdf_response) as spy_resp:
            res = self.client.get(url)
            self.assertEqual(res.status_code, 200)
            _, context, _ = spy_resp.call_args[0]
            self.assertEqual(len(context['data_list']), 1)
            b_data = context['data_list'][0]
            # pm_cost_sum은 pay_sort='9' 미납액(+연체료)만 1회 집계 (10배 과다/pay_sort='7' 오인/이중합산 없음)
            sale_amt, pm_amt = b_data['pay_method']
            self.assertGreater(pm_amt, 5_000_000)
            self.assertLess(pm_amt, 6_000_000)
            self.assertEqual(sale_amt + pm_amt, b_data['this_pay_sum']['amount_total'])
            self.assertEqual(sale_amt, 12_000_000)
            # 동일 pay_code=2의 두 회차(취득세/업무대행비) 모두 표시되고 연체 원금이 5,000,000으로 기록됨
            due_names = [d['order'] for d in b_data['due_orders']]
            self.assertEqual(due_names, ['1차 계약금', '취득세', '업무대행비'])
            pm_due = b_data['due_orders'][2]
            self.assertEqual(pm_due['unpaid_amt'], 5_000_000)

            from django.template.loader import render_to_string
            rendered_html = render_to_string('pdf/bill_control.html', context)
            self.assertEqual(rendered_html.count('<html'), 1)
            self.assertIn('class="bill-page"', rendered_html)
            self.assertIn('홍길동101동-101호', rendered_html)

    def test_malformed_inputs_and_history_unbound_retrieve(self):
        """비정상 입력 400 방어, SalesBillIssue project 불변성, MessageSendHistory 미지정 건 단건 조회 검증"""
        self.client.force_authenticate(user=self.admin_user)

        # 1. 비-dict 본문 [] -> 400
        self.assertEqual(
            self.client.post('/api/v1/messages/send-sms/', [], format='json').status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        # 2. recipient-groups 비정수/지원안되는 group_type -> 400
        self.assertEqual(
            self.client.get('/api/v1/messages/recipient-groups/?project=abc&group_type=all').status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.get(f'/api/v1/messages/recipient-groups/?project={self.project_a.pk}&group_type=order_abc').status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        # 3. send-email contractor_id="abc" / unit_info=null -> 400 (500 아님)
        self.assertEqual(
            self.client.post(
                '/api/v1/email-notices/send-email/',
                {
                    'project': self.project_a.pk, 'title': 'T', 'content': 'C',
                    'custom_recipients': [{'contractor_id': 'abc', 'name': 'A', 'email': 'a@test.com', 'unit_info': None}],
                },
                format='json',
            ).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        # 4. SalesBillIssue PATCH 시 project 변경 차단 -> 400
        self.assertEqual(
            self.client.patch(
                f'/api/v1/sales-bill-issue/{self.bill_a.pk}/',
                {'project': self.project_b.pk},
                format='json',
            ).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        # 5. MessageSendHistory project=None 본인 이력 단건 retrieve 허용
        self.client.force_authenticate(user=self.user_b)
        self.assertEqual(
            self.client.get(f'/api/v1/message-send-history/{self.history_user_b_unbound.pk}/').status_code,
            status.HTTP_200_OK,
        )

