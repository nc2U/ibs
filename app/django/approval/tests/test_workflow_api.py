import json
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import Profile
from approval.models import (
    DocCategory,
    DocumentType,
    ApprovalDocument,
    ApprovalStep,
    ApprovalAction,
    ApprovalDelegation,
    ApprovalAttachment,
)
from company.models import Company, Department, Staff, StaffAssignment, DutyTitle, Position

User = get_user_model()


class ApprovalWorkflowAPITestCase(APITestCase):
    """
    전자결재 시스템 백엔드 통합 API 테스트 케이스:
    - 기안 / 임시저장
    - 상신(Submit) 및 결재선 동적 생성
    - 권한 제어 (비인가자/순번 외 결재자 403/404 차단)
    - 단계별 승인 및 최종 승인 (자동 채번 검증)
    - 반려(Reject) 및 사유 기록
    - 기안 회수(Cancel) 허용 및 차단 조건
    - 대결(Delegation) 처리 검증
    - 보안등급(Security Level)별 열람 제어
    """

    def setUp(self):
        # 1. 회사 및 직급/직책 생성
        self.company = Company.objects.create(
            name='(주)대영아이비에스',
            tax_number='123-45-67890',
            ceo='홍대표',
            org_number='123456-1234567',
            is_default=True,
        )
        self.pos_staff = Position.objects.create(company=self.company, name='사원')
        self.pos_leader = Position.objects.create(company=self.company, name='팀장')
        self.pos_ceo = Position.objects.create(company=self.company, name='대표이사')

        self.duty_team_leader = DutyTitle.objects.create(company=self.company, name='팀장', code='TL')
        self.duty_ceo = DutyTitle.objects.create(company=self.company, name='대표이사', code='CEO')

        # 2. 부서 생성
        self.dept_dev = Department.objects.create(company=self.company, name='개발팀', level=1)
        self.dept_hr = Department.objects.create(company=self.company, name='인사팀', level=1)

        # 3. 사용자 및 직원/보직 설정
        # 1) 기안자 (개발팀 사원)
        self.user_drafter = User.objects.create_user(username='drafter', email='drafter@example.com', password='password123')
        Profile.objects.create(user=self.user_drafter, name='김기안')
        self.staff_drafter = Staff.objects.create(
            company=self.company, user=self.user_drafter, name='김기안',
            position=self.pos_staff, id_number='900101-1234567', personal_phone='010-1111-2222',
            date_join='2025-01-01', status='1'
        )
        self.assign_drafter = StaffAssignment.objects.create(
            staff=self.staff_drafter, company=self.company, department=self.dept_dev,
            is_primary=True
        )

        # 2) 1차 결재자 (개발팀 팀장)
        self.user_leader = User.objects.create_user(username='leader', email='leader@example.com', password='password123')
        Profile.objects.create(user=self.user_leader, name='박팀장')
        self.staff_leader = Staff.objects.create(
            company=self.company, user=self.user_leader, name='박팀장',
            position=self.pos_leader, id_number='850101-1234567', personal_phone='010-2222-3333',
            date_join='2023-01-01', status='1'
        )
        self.dept_dev.manager = self.staff_leader
        self.dept_dev.save()
        self.assign_leader = StaffAssignment.objects.create(
            staff=self.staff_leader, company=self.company, department=self.dept_dev,
            duty=self.duty_team_leader, is_primary=True
        )

        # 3) 최종 결재자 (대표이사)
        self.user_ceo = User.objects.create_user(username='ceo', email='ceo@example.com', password='password123')
        Profile.objects.create(user=self.user_ceo, name='홍대표')
        self.staff_ceo = Staff.objects.create(
            company=self.company, user=self.user_ceo, name='홍대표',
            position=self.pos_ceo, id_number='750101-1234567', personal_phone='010-3333-4444',
            date_join='2020-01-01', status='1'
        )
        self.assign_ceo = StaffAssignment.objects.create(
            staff=self.staff_ceo, company=self.company, department=self.dept_dev,
            duty=self.duty_ceo, is_primary=True
        )

        # 4) 대결자 (부재중인 박팀장 대신 결재할 대결자)
        self.user_delegate = User.objects.create_user(username='delegate', email='delegate@example.com', password='password123')
        Profile.objects.create(user=self.user_delegate, name='최대결')
        self.staff_delegate = Staff.objects.create(
            company=self.company, user=self.user_delegate, name='최대결',
            position=self.pos_leader, id_number='880101-1234567', personal_phone='010-4444-5555',
            date_join='2024-01-01', status='1'
        )
        self.assign_delegate = StaffAssignment.objects.create(
            staff=self.staff_delegate, company=self.company, department=self.dept_dev,
            is_primary=True
        )

        # 5) 타 부서 비인가자 (인사팀 사원)
        self.user_outsider = User.objects.create_user(username='outsider', email='outsider@example.com', password='password123')
        Profile.objects.create(user=self.user_outsider, name='이타부서')
        self.staff_outsider = Staff.objects.create(
            company=self.company, user=self.user_outsider, name='이타부서',
            position=self.pos_staff, id_number='950101-2234567', personal_phone='010-5555-6666',
            date_join='2025-06-01', status='1'
        )
        self.assign_outsider = StaffAssignment.objects.create(
            staff=self.staff_outsider, company=self.company, department=self.dept_hr,
            is_primary=True
        )

        # 4. 문서 유형 설정
        self.category = DocCategory.objects.create(name='일반품의', code='COMMON')
        self.doc_type = DocumentType.objects.create(
            category=self.category,
            name='업무품의서',
            code='BIZ',
            route_type=DocumentType.ROUTE_ORGANIZATION,
            default_security_level=ApprovalDocument.SECURITY_DEPT,
        )

    # ─────────────────────────────────────────────────────────────
    # 1. 기안 작성 및 임시저장 테스트
    # ─────────────────────────────────────────────────────────────
    def test_create_draft_document(self):
        """기안자가 임시저장 상태로 문서를 생성할 수 있는지 검증"""
        self.client.force_authenticate(user=self.user_drafter)
        payload = {
            'doc_type': self.doc_type.id,
            'title': '2026 상반기 서버 증설의 건',
            'content': {'amount': 5000000, 'purpose': '트래픽 증가 대비'},
            'drafter_assignment': self.assign_drafter.id,
            'security_level': ApprovalDocument.SECURITY_DEPT,
        }
        response = self.client.post('/api/v1/approval-document/', payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['status'], ApprovalDocument.STATUS_DRAFT)
        self.assertIsNone(response.data['doc_number'])  # 임시저장 상태에서는 문서번호 미채번

    def test_update_and_destroy_restricted_to_drafter_and_draft_status(self):
        """[T-4 / C-2] 결재 문서는 기안자 본인이면서 DRAFT 또는 REJECTED 상태일 때만 수정/삭제 가능하며, 타인 또는 PENDING 상태에서는 403 차단 검증"""
        # 1. 기안자의 임시저장 문서 생성
        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='임시저장 문서',
            content={'amount': 1000000},
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            status=ApprovalDocument.STATUS_DRAFT,
        )

        # 2. 타인(user_outsider)이 임시저장 문서 수정/삭제 시도 -> 403 Forbidden 또는 404 Not Found (RLS 차단)
        self.client.force_authenticate(user=self.user_outsider)
        res_patch_other = self.client.patch(f'/api/v1/approval-document/{doc.id}/', {'title': '타인 수정 시도'}, format='json')
        self.assertIn(res_patch_other.status_code, [status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND])

        res_del_other = self.client.delete(f'/api/v1/approval-document/{doc.id}/')
        self.assertIn(res_del_other.status_code, [status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND])


        # 3. 문서가 결재 진행 중(STATUS_PENDING)으로 변경된 경우 기안자 본인이어도 수정/삭제 시도 -> 400 Bad Request
        doc.status = ApprovalDocument.STATUS_PENDING
        doc.save()

        self.client.force_authenticate(user=self.user_drafter)
        res_patch_pending = self.client.patch(f'/api/v1/approval-document/{doc.id}/', {'title': '진행중 수정 시도'}, format='json')
        self.assertEqual(res_patch_pending.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('임시저장 또는 반려 상태의 문서만', str(res_patch_pending.data))

        res_del_pending = self.client.delete(f'/api/v1/approval-document/{doc.id}/')
        self.assertEqual(res_del_pending.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('임시저장 또는 반려 상태의 문서만', str(res_del_pending.data))


        # 4. 반려(STATUS_REJECTED) 상태로 변경 시 기안자 본인의 수정 허용 (200 OK)
        doc.status = ApprovalDocument.STATUS_REJECTED
        doc.save()

        res_patch_rejected = self.client.patch(f'/api/v1/approval-document/{doc.id}/', {'title': '반려 후 재작성 제목'}, format='json')
        self.assertEqual(res_patch_rejected.status_code, status.HTTP_200_OK)
        doc.refresh_from_db()
        self.assertEqual(doc.title, '반려 후 재작성 제목')


    def test_create_draft_document_with_file_multipart(self):
        """파일 첨부와 함께 multipart/form-data로 기안 시 content JSON이 유실 없이 dict로 보존되고 첨부파일이 등록되는지 검증"""
        self.client.force_authenticate(user=self.user_drafter)
        mock_file = SimpleUploadedFile(
            'test_spec.pdf',
            b'%PDF-1.4 mock content for test',
            content_type='application/pdf'
        )
        content_dict = {
            'amount': 2500000,
            'purpose': '개발용 장비 구매',
            'items': [{'name': '모니터', 'qty': 2, 'price': 1250000}],
        }
        payload = {
            'doc_type': self.doc_type.id,
            'title': '개발 장비 구매 신청',
            'content': json.dumps(content_dict),
            'drafter_assignment': self.assign_drafter.id,
            'security_level': ApprovalDocument.SECURITY_DEPT,
            'files': [mock_file],
        }
        response = self.client.post('/api/v1/approval-document/', payload, format='multipart')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        doc_id = response.data['id']
        doc = ApprovalDocument.objects.get(id=doc_id)

        # 🌟 핵심 검증 1: multipart 요청임에도 content JSON이 dict 구조로 완벽히 보존되었는지 검증
        self.assertIsInstance(doc.content, dict)
        self.assertEqual(doc.content.get('amount'), 2500000)
        self.assertEqual(doc.content.get('purpose'), '개발용 장비 구매')
        self.assertEqual(len(doc.content.get('items', [])), 1)

        # 🌟 핵심 검증 2: ApprovalAttachment 레코드가 문서에 정상 생성 및 링크되었는지 검증
        self.assertEqual(doc.attachments.count(), 1)
        attachment = doc.attachments.first()
        self.assertEqual(attachment.creator, self.user_drafter)
        self.assertEqual(attachment.file_name, 'test_spec.pdf')

    # ─────────────────────────────────────────────────────────────
    # 2. 상신 및 결재 단계 생성 테스트
    # ─────────────────────────────────────────────────────────────
    @patch('approval.tasks.notify_approvers_task.delay')
    def test_submit_document_generates_approval_steps(self, mock_notify):
        """임시저장 문서를 상신하면 조직도 기반으로 결재선이 자동 구성되는지 검증"""
        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='테스트 상신 문서',
            content={'amount': 1000000},
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            status=ApprovalDocument.STATUS_DRAFT,
        )

        self.client.force_authenticate(user=self.user_drafter)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f'/api/v1/approval-document/{doc.id}/submit/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        doc.refresh_from_db()
        self.assertEqual(doc.status, ApprovalDocument.STATUS_PENDING)
        self.assertEqual(doc.current_step, 1)
        self.assertTrue(bool(doc.content_hash))  # 해시 생성 검증
        self.assertGreaterEqual(doc.steps.count(), 1)
        self.assertTrue(mock_notify.called)

    @patch('approval.tasks.generate_approval_pdf_task.delay')
    def test_submit_document_by_ceo_auto_approves_instantly(self, mock_pdf):
        """대표이사 본인이 기안 및 상신 시 즉시 최종 승인(STATUS_APPROVED) 및 채번 완료되는지 검증"""
        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='대표이사 직접 기안 문서',
            content={'purpose': '전사 경영 방침 지시'},
            drafter=self.user_ceo,
            drafter_assignment=self.assign_ceo,
            status=ApprovalDocument.STATUS_DRAFT,
        )

        self.client.force_authenticate(user=self.user_ceo)
        response = self.client.post(f'/api/v1/approval-document/{doc.id}/submit/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        doc.refresh_from_db()
        self.assertEqual(doc.status, ApprovalDocument.STATUS_APPROVED)
        self.assertIsNotNone(doc.doc_number)  # 즉시 정식 문서번호 채번 완료
        self.assertEqual(doc.steps.count(), 1)  # 승인된 1단계 기록 생성
        self.assertEqual(doc.steps.first().status, ApprovalStep.STATUS_APPROVED)
        self.assertEqual(doc.steps.first().role_label, '대표이사 승인')

    def test_submit_by_non_drafter_forbidden(self):
        """기안자가 아닌 타인이 상신 API를 호출하면 차단(403 또는 404)되는지 검증"""
        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='타인 상신 시도',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            status=ApprovalDocument.STATUS_DRAFT,
        )
        self.client.force_authenticate(user=self.user_outsider)
        response = self.client.post(f'/api/v1/approval-document/{doc.id}/submit/')
        self.assertIn(response.status_code, [status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND])

    # ─────────────────────────────────────────────────────────────
    # 3. 단계별 승인 및 최종 승인(채번) 테스트
    # ─────────────────────────────────────────────────────────────
    @patch('approval.tasks.generate_approval_pdf_task.delay')
    @patch('approval.tasks.notify_drafter_task.delay')
    @patch('approval.tasks.notify_approvers_task.delay')
    def test_full_approval_lifecycle_and_doc_numbering(self, mock_notify_app, mock_notify_draft, mock_pdf):
        """1차 결재자 승인 -> 최종 결재자 승인 -> 최종 완료 및 자동 채번 생성 검증"""
        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='최종 승인 검증 품의서',
            content={'amount': 300000},
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            status=ApprovalDocument.STATUS_PENDING,
            current_step=1,
        )
        step1 = ApprovalStep.objects.create(document=doc, step_order=1, role_label='개발팀 팀장')
        step1.approvers.add(self.user_leader)
        step2 = ApprovalStep.objects.create(document=doc, step_order=2, role_label='대표이사 최종 승인')
        step2.approvers.add(self.user_ceo)

        # 1. 비인가자(대표이사)가 1단계에서 먼저 승인 시도 -> 403 차단
        self.client.force_authenticate(user=self.user_ceo)
        res_fail = self.client.post(f'/api/v1/approval-document/{doc.id}/act/', {'action': 'approved', 'comment': '월권 결재 시도'})
        self.assertEqual(res_fail.status_code, status.HTTP_403_FORBIDDEN)

        # 2. 1차 결재자(팀장) 정상 승인
        self.client.force_authenticate(user=self.user_leader)
        res_step1 = self.client.post(f'/api/v1/approval-document/{doc.id}/act/', {'action': 'approved', 'comment': '1차 승인합니다.'})
        self.assertEqual(res_step1.status_code, status.HTTP_200_OK)

        doc.refresh_from_db()
        self.assertEqual(doc.current_step, 2)
        self.assertEqual(doc.status, ApprovalDocument.STATUS_PENDING)

        # 3. 1차 결재자가 중복 승인 시도 -> 403 차단 (2단계 권한 없음)
        res_dup = self.client.post(f'/api/v1/approval-document/{doc.id}/act/', {'action': 'approved'})
        self.assertEqual(res_dup.status_code, status.HTTP_403_FORBIDDEN)

        # 4. 최종 결재자(대표이사) 최종 승인
        self.client.force_authenticate(user=self.user_ceo)
        res_step2 = self.client.post(f'/api/v1/approval-document/{doc.id}/act/', {'action': 'approved', 'comment': '최종 승인 완료'})
        self.assertEqual(res_step2.status_code, status.HTTP_200_OK)

        doc.refresh_from_db()
        self.assertEqual(doc.status, ApprovalDocument.STATUS_APPROVED)
        self.assertIsNotNone(doc.completed_at)
        self.assertIsNotNone(doc.doc_number)
        self.assertTrue(doc.doc_number.startswith('BIZ-'))

    # ─────────────────────────────────────────────────────────────
    # 4. 반려(Reject) 테스트
    # ─────────────────────────────────────────────────────────────
    @patch('approval.tasks.notify_drafter_task.delay')
    def test_reject_document_stops_workflow(self, mock_notify):
        """결재자가 반려 처리 시 결재선이 즉시 중단되고 상태가 반려로 변경되는지 검증"""
        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='반려 테스트 품의서',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            status=ApprovalDocument.STATUS_PENDING,
            current_step=1,
        )
        step1 = ApprovalStep.objects.create(document=doc, step_order=1, role_label='개발팀 팀장')
        step1.approvers.add(self.user_leader)

        self.client.force_authenticate(user=self.user_leader)
        response = self.client.post(f'/api/v1/approval-document/{doc.id}/act/', {
            'action': 'rejected',
            'comment': '예산 초과로 인한 반려'
        })
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        doc.refresh_from_db()
        self.assertEqual(doc.status, ApprovalDocument.STATUS_REJECTED)
        action_record = ApprovalAction.objects.filter(step=step1, action='rejected').first()
        self.assertIsNotNone(action_record)
        self.assertEqual(action_record.comment, '예산 초과로 인한 반려')

    # ─────────────────────────────────────────────────────────────
    # 5. 상신 회수(Cancel) 테스트
    # ─────────────────────────────────────────────────────────────
    @patch('approval.tasks.notify_cancel_task.delay')
    def test_cancel_document_before_approval(self, mock_cancel_task):
        """1차 결재 승인 전 기안자가 정상 회수(임시저장 복귀)할 수 있는지 검증"""
        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='회수 테스트 문서 1',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            status=ApprovalDocument.STATUS_PENDING,
            current_step=1,
        )
        step1 = ApprovalStep.objects.create(document=doc, step_order=1, role_label='개발팀 팀장')
        step1.approvers.add(self.user_leader)

        self.client.force_authenticate(user=self.user_drafter)
        res_cancel = self.client.post(f'/api/v1/approval-document/{doc.id}/cancel/')
        self.assertEqual(res_cancel.status_code, status.HTTP_200_OK)

        doc.refresh_from_db()
        self.assertEqual(doc.status, ApprovalDocument.STATUS_DRAFT)
        self.assertEqual(doc.steps.count(), 0)

    def test_cancel_document_after_approval_blocked(self):
        """1차 결재자가 이미 승인을 완료한 문서는 회수할 수 없도록 400 차단되는지 검증"""
        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='회수 테스트 문서 2',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            status=ApprovalDocument.STATUS_PENDING,
            current_step=1,
        )
        step1 = ApprovalStep.objects.create(document=doc, step_order=1, role_label='개발팀 팀장')
        step1.approvers.add(self.user_leader)
        ApprovalAction.objects.create(step=step1, approver=self.user_leader, action=ApprovalAction.ACTION_APPROVED)

        self.client.force_authenticate(user=self.user_drafter)
        res_cancel_fail = self.client.post(f'/api/v1/approval-document/{doc.id}/cancel/')
        self.assertEqual(res_cancel_fail.status_code, status.HTTP_400_BAD_REQUEST)

    # ─────────────────────────────────────────────────────────────
    # 6. 결재 권한 위임 (대결, Delegation) 테스트
    # ─────────────────────────────────────────────────────────────
    def test_approval_by_delegated_user(self):
        """위임 기간 내 대결자가 원 결재자를 대신하여 승인할 수 있는지 검증"""
        today = timezone.localdate()
        ApprovalDelegation.objects.create(
            delegator=self.user_leader,
            delegatee=self.user_delegate,
            start_date=today,
            end_date=today,
            is_active=True,
            reason='출장으로 인한 결재 권한 위임',
        )

        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='대결 테스트 문서',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            status=ApprovalDocument.STATUS_PENDING,
            current_step=1,
        )
        step1 = ApprovalStep.objects.create(document=doc, step_order=1, role_label='개발팀 팀장')
        step1.approvers.add(self.user_leader)

        # 대결자(user_delegate)로 로그인하여 승인
        self.client.force_authenticate(user=self.user_delegate)
        response = self.client.post(f'/api/v1/approval-document/{doc.id}/act/', {
            'action': 'approved',
            'comment': '팀장 출장으로 대리 결재합니다.'
        })
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        action = ApprovalAction.objects.filter(step=step1).first()
        self.assertTrue(action.is_delegated)
        self.assertEqual(action.delegated_from, self.user_leader)
        self.assertEqual(action.approver, self.user_delegate)

    # ─────────────────────────────────────────────────────────────
    # 7. 보안등급(Security Level) 접근 권한 테스트
    # ─────────────────────────────────────────────────────────────
    def test_security_level_visibility_control(self):
        """1등급(비공개) 문서는 타 부서원에게 조회 목록에서 배제되는지 검증"""
        secret_doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='1급 비밀 문서',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            security_level=ApprovalDocument.SECURITY_SECRET,
            status=ApprovalDocument.STATUS_APPROVED,
        )

        # 1. 타 부서원(outsider) 목록 조회 시 1등급 문서 미노출
        self.client.force_authenticate(user=self.user_outsider)
        response = self.client.get('/api/v1/approval-document/')
        doc_ids = [d['id'] for d in response.data.get('results', response.data)]
        self.assertNotIn(secret_doc.id, doc_ids)

        # 2. 타 부서원이 상세 URL로 직접 접근 시 403 또는 404 차단
        res_detail = self.client.get(f'/api/v1/approval-document/{secret_doc.id}/')
        self.assertIn(res_detail.status_code, [status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND])

    def test_security_level_dept_and_public_visibility(self):
        """2등급(부서공개) 문서의 동일부서/타부서 열람 격리 및 3등급(전사공개) 문서의 전사 열람 허용 검증"""
        # 1. 2등급(부서공개) 승인 완료 문서
        dept_doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='개발팀 2등급 부서공개 문서',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,  # 개발팀(dept_dev)
            security_level=ApprovalDocument.SECURITY_DEPT,
            status=ApprovalDocument.STATUS_APPROVED,
        )

        # 2. 3등급(전사공개) 승인 완료 문서
        public_doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='전사 공지 3등급 공개 문서',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            security_level=ApprovalDocument.SECURITY_PUBLIC,
            status=ApprovalDocument.STATUS_APPROVED,
        )

        # ── 개발팀 소속 동료(user_delegate) 시점 ──
        # 기안자나 결재자가 아니지만 개발팀 소속이므로 2등급, 3등급 모두 열람 가능
        self.client.force_authenticate(user=self.user_delegate)
        res_team = self.client.get('/api/v1/approval-document/')
        team_doc_ids = [d['id'] for d in res_team.data.get('results', res_team.data)]
        self.assertIn(dept_doc.id, team_doc_ids)
        self.assertIn(public_doc.id, team_doc_ids)

        # ── 인사팀 타 부서원(user_outsider) 시점 ──
        # 2등급 문서는 목록에 미노출, 3등급 문서는 목록에 노출
        self.client.force_authenticate(user=self.user_outsider)
        res_outsider = self.client.get('/api/v1/approval-document/')
        outsider_doc_ids = [d['id'] for d in res_outsider.data.get('results', res_outsider.data)]
        self.assertNotIn(dept_doc.id, outsider_doc_ids)
        self.assertIn(public_doc.id, outsider_doc_ids)

        # 타 부서원이 2등급 문서 상세 URL 직접 접근 -> 차단
        res_dept_detail = self.client.get(f'/api/v1/approval-document/{dept_doc.id}/')
        self.assertIn(res_dept_detail.status_code, [status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND])

        # 타 부서원이 3등급 문서 상세 URL 직접 접근 -> 성공
        res_public_detail = self.client.get(f'/api/v1/approval-document/{public_doc.id}/')
        self.assertEqual(res_public_detail.status_code, status.HTTP_200_OK)

    def test_confidential_document_accessible_by_assigned_observer(self):
        """1등급(비공개) 비밀 문서라도 '참조자(Observer)'로 지정된 직원은 정상 열람할 수 있는지 검증"""
        confidential_doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='극비 전략 기획서',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            security_level=ApprovalDocument.SECURITY_SECRET,
            status=ApprovalDocument.STATUS_APPROVED,
        )
        # 타 부서원(user_outsider)을 참조자로 등록
        confidential_doc.observers.add(self.user_outsider)

        # user_outsider로 조회 시 목록에 노출되고 상세 조회가 허용되어야 함
        self.client.force_authenticate(user=self.user_outsider)
        res_list = self.client.get('/api/v1/approval-document/')
        doc_ids = [d['id'] for d in res_list.data.get('results', res_list.data)]
        self.assertIn(confidential_doc.id, doc_ids)

        res_detail = self.client.get(f'/api/v1/approval-document/{confidential_doc.id}/')
        self.assertEqual(res_detail.status_code, status.HTTP_200_OK)
        self.assertEqual(res_detail.data['title'], '극비 전략 기획서')

    def test_approval_delegation_creation_defaults_to_request_user(self):
        """대결(위임) 등록 시 delegator_id가 누락되어도 슈퍼유저 및 일반 유저 모두 요청 유저로 정상 생성되는지 검증"""
        # 1. 슈퍼유저 생성
        admin_user = User.objects.create_superuser(
            username='admin_boss', email='admin@example.com', password='password123'
        )

        # 2. 슈퍼유저가 본인의 대결 등록 (delegator_id 미전달)
        self.client.force_authenticate(user=admin_user)
        payload = {
            'delegatee_id': self.user_leader.id,
            'start_date': '2026-10-12',
            'end_date': '2026-10-19',
            'reason': '출장으로 인한 대결 위임',
            'is_active': True,
        }
        res_admin = self.client.post('/api/v1/approval-delegation/', payload)
        self.assertEqual(res_admin.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res_admin.data['delegator']['id'], admin_user.id)
        self.assertEqual(res_admin.data['delegatee']['id'], self.user_leader.id)

        # 3. 일반 사용자(user_leader)가 본인의 대결 등록 (delegator_id 미전달)
        self.client.force_authenticate(user=self.user_leader)
        payload_leader = {
            'delegatee_id': self.user_drafter.id,
            'start_date': '2026-10-20',
            'end_date': '2026-10-25',
            'reason': '휴가',
            'is_active': True,
        }
        res_leader = self.client.post('/api/v1/approval-delegation/', payload_leader)
        self.assertEqual(res_leader.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res_leader.data['delegator']['id'], self.user_leader.id)
        self.assertEqual(res_leader.data['delegatee']['id'], self.user_drafter.id)


    def test_file_cleanup_on_document_delete(self):
        """ApprovalDocument 삭제 시 attachment 및 pdf_file 파일이 스토리지에서 자동 삭제되는지 검증"""
        from django.core.files.base import ContentFile
        from django.core.files.storage import default_storage

        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            title='파일 정리 테스트 품의',
            status=ApprovalDocument.STATUS_DRAFT,
        )
        doc.attachment.save('test_att.txt', ContentFile(b'sample attachment content'))
        doc.pdf_file.save('test_pdf.pdf', ContentFile(b'%PDF-1.4 sample pdf'))
        doc.save()

        att_path = doc.attachment.name
        pdf_path = doc.pdf_file.name

        self.assertTrue(default_storage.exists(att_path))
        self.assertTrue(default_storage.exists(pdf_path))

        # 문서 삭제 시 파일도 함께 삭제되는지 검증
        with self.captureOnCommitCallbacks(execute=True):
            doc.delete()

        self.assertFalse(default_storage.exists(att_path))
        self.assertFalse(default_storage.exists(pdf_path))

    @patch('approval.tasks.generate_approval_pdf_task.delay')
    def test_ceo_direct_submit_auto_finalizes(self, mock_pdf_task):
        """대표이사 직접 기안 후 submit 호출 시 단독 승인으로 즉시 approved 상태 및 채번 완료 검증"""
        self.client.force_authenticate(user=self.user_ceo)
        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            drafter=self.user_ceo,
            drafter_assignment=self.assign_ceo,
            title='대표이사 직접 기안 결재',
            status=ApprovalDocument.STATUS_DRAFT,
        )

        res = self.client.post(f'/api/v1/approval-document/{doc.id}/submit/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        doc.refresh_from_db()
        self.assertEqual(doc.status, ApprovalDocument.STATUS_APPROVED)
        self.assertIsNotNone(doc.completed_at)
        self.assertIsNotNone(doc.doc_number)
        self.assertTrue(len(doc.doc_number) > 0)
        self.assertEqual(doc.steps.count(), 1)
        self.assertEqual(doc.steps.first().status, ApprovalStep.STATUS_APPROVED)
        self.assertEqual(doc.steps.first().actions.filter(action=ApprovalAction.ACTION_APPROVED).count(), 1)

    def test_and_condition_delegation_approval_completes(self):
        """[T-AND] AND(전원 합의) 조건 결재 단계에서 대결자가 원결재자를 대신해 승인 시, 모든 필수 결재자의 승인이 완료되면 단계 및 문서가 정상 승인되는지 검증"""
        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            title='AND 조건 결재 대결 테스트',
            status=ApprovalDocument.STATUS_PENDING,
            current_step=1,
        )
        step = ApprovalStep.objects.create(
            document=doc,
            step_order=1,
            role_label='팀장 및 대표이사 합의',
            condition=ApprovalStep.CONDITION_AND,
            status=ApprovalStep.STATUS_PENDING,
        )
        step.approvers.set([self.user_leader, self.user_ceo])

        # leader -> delegate 위임 등록
        today = timezone.localdate()
        ApprovalDelegation.objects.create(
            delegator=self.user_leader,
            delegatee=self.user_delegate,
            start_date=today,
            end_date=today,
            is_active=True,
            reason='출장 대결',
        )

        # 1. 대결자(user_delegate)가 leader 대신 승인
        self.client.force_authenticate(user=self.user_delegate)
        res1 = self.client.post(f'/api/v1/approval-document/{doc.id}/act/', {
            'action': 'approved',
            'comment': '팀장 대결 승인',
        })
        self.assertEqual(res1.status_code, status.HTTP_200_OK)

        # 아직 ceo 승인이 남았으므로 step 및 doc는 pending 상태 유지
        step.refresh_from_db()
        doc.refresh_from_db()
        self.assertEqual(step.status, ApprovalStep.STATUS_PENDING)
        self.assertEqual(doc.status, ApprovalDocument.STATUS_PENDING)

        # 2. 대표이사(user_ceo) 승인
        self.client.force_authenticate(user=self.user_ceo)
        with patch('approval.tasks.generate_approval_pdf_task.delay'):
            res2 = self.client.post(f'/api/v1/approval-document/{doc.id}/act/', {
                'action': 'approved',
                'comment': '대표이사 최종 승인',
            })
        self.assertEqual(res2.status_code, status.HTTP_200_OK)

        # AND 조건이 모두 충족되어 step과 doc가 STATUS_APPROVED로 완료되었는지 검증
        step.refresh_from_db()
        doc.refresh_from_db()
        self.assertEqual(step.status, ApprovalStep.STATUS_APPROVED)
        self.assertEqual(doc.status, ApprovalDocument.STATUS_APPROVED)
        self.assertIsNotNone(doc.completed_at)
        self.assertIsNotNone(doc.doc_number)

    def test_double_action_prevention_with_delegation(self):
        """[T-DOUBLE] 원결재자와 대결자 간의 상호 중복 결재(Double Approval) 완벽 차단 검증"""
        today = timezone.localdate()
        ApprovalDelegation.objects.create(
            delegator=self.user_leader,
            delegatee=self.user_delegate,
            start_date=today,
            end_date=today,
            is_active=True,
            reason='대결',
        )

        # 케이스 1: 대결자 승인 후 원결재자 또는 대결자 재승인 차단
        doc1 = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            title='중복 결재 차단 1',
            status=ApprovalDocument.STATUS_PENDING,
            current_step=1,
        )
        step1 = ApprovalStep.objects.create(
            document=doc1,
            step_order=1,
            role_label='팀장 승인',
            condition=ApprovalStep.CONDITION_OR,
            status=ApprovalStep.STATUS_PENDING,
        )
        step1.approvers.set([self.user_leader])

        # 대결자 승인
        self.client.force_authenticate(user=self.user_delegate)
        res = self.client.post(f'/api/v1/approval-document/{doc1.id}/act/', {'action': 'approved'})
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        # 대결자가 다시 승인 시도 -> 차단 (문서 상태를 pending으로 유지한 다단계 상황 가정하여 검증하기 위해 강제 pending)
        doc1.status = ApprovalDocument.STATUS_PENDING
        doc1.save(update_fields=['status'])
        res_dup_delegate = self.client.post(f'/api/v1/approval-document/{doc1.id}/act/', {'action': 'approved'})
        self.assertEqual(res_dup_delegate.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('이미 승인 또는 반려 처리하셨습니다', res_dup_delegate.data['detail'])

        # 원결재자(user_leader)가 직접 승인 시도 -> 차단
        self.client.force_authenticate(user=self.user_leader)
        res_dup_leader = self.client.post(f'/api/v1/approval-document/{doc1.id}/act/', {'action': 'approved'})
        self.assertEqual(res_dup_leader.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('이미 승인 또는 반려 처리하셨습니다', res_dup_leader.data['detail'])

        # 케이스 2: 원결재자가 먼저 승인한 후 대결자가 대리 승인 시도 -> 차단
        doc2 = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            title='중복 결재 차단 2',
            status=ApprovalDocument.STATUS_PENDING,
            current_step=1,
        )
        step2 = ApprovalStep.objects.create(
            document=doc2,
            step_order=1,
            role_label='팀장 승인',
            condition=ApprovalStep.CONDITION_OR,
            status=ApprovalStep.STATUS_PENDING,
        )
        step2.approvers.set([self.user_leader])

        # 원결재자 직접 승인
        self.client.force_authenticate(user=self.user_leader)
        res_leader_ok = self.client.post(f'/api/v1/approval-document/{doc2.id}/act/', {'action': 'approved'})
        self.assertEqual(res_leader_ok.status_code, status.HTTP_200_OK)

        # 대결자가 대리 승인 시도 -> 차단
        doc2.status = ApprovalDocument.STATUS_PENDING
        doc2.save(update_fields=['status'])
        self.client.force_authenticate(user=self.user_delegate)
        res_delegate_blocked = self.client.post(f'/api/v1/approval-document/{doc2.id}/act/', {'action': 'approved'})
        self.assertEqual(res_delegate_blocked.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('이미 승인 또는 반려 처리하셨습니다', res_delegate_blocked.data['detail'])

    def test_attachment_access_and_modification_guards(self):
        """[T-ATT] 결재 첨부파일 접근 제어(BOLA 방지) 및 기안자/문서상태 기반 추가·삭제 방어 검증"""
        # 1. 1등급(비공개) 문서 생성
        conf_doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            title='비공개 특수 품의서',
            security_level=ApprovalDocument.SECURITY_SECRET,
            status=ApprovalDocument.STATUS_DRAFT,
        )

        # 2. 기안자가 첨부파일 업로드 성공
        self.client.force_authenticate(user=self.user_drafter)
        upload_file = SimpleUploadedFile('secret_plan.pdf', b'Confidential Plan Content', content_type='application/pdf')
        res_upload = self.client.post(
            '/api/v1/approval-attachment/',
            {'document': conf_doc.id, 'file': upload_file},
            format='multipart'
        )
        self.assertEqual(res_upload.status_code, status.HTTP_201_CREATED)
        attachment_id = res_upload.data['id']

        # 3. 비인가자(user_outsider)의 BOLA 공격 차단: 목록 및 상세 조회 차단
        self.client.force_authenticate(user=self.user_outsider)
        res_list = self.client.get('/api/v1/approval-attachment/')
        att_ids = [att['id'] for att in res_list.data.get('results', res_list.data)]
        self.assertNotIn(attachment_id, att_ids)

        res_detail = self.client.get(f'/api/v1/approval-attachment/{attachment_id}/')
        self.assertEqual(res_detail.status_code, status.HTTP_404_NOT_FOUND)

        # 4. 타인이 첨부파일 업로드 시도 시 403 차단
        other_file = SimpleUploadedFile('hack.pdf', b'hack content', content_type='application/pdf')
        res_unauth_upload = self.client.post(
            '/api/v1/approval-attachment/',
            {'document': conf_doc.id, 'file': other_file},
            format='multipart'
        )
        self.assertEqual(res_unauth_upload.status_code, status.HTTP_403_FORBIDDEN)

        # 5. 문서가 PENDING(진행 중) 상태일 때 첨부파일 삭제 및 추가 차단 검증
        conf_doc.status = ApprovalDocument.STATUS_PENDING
        conf_doc.save(update_fields=['status'])

        self.client.force_authenticate(user=self.user_drafter)
        # 삭제 시도 -> 400 차단
        res_del = self.client.delete(f'/api/v1/approval-attachment/{attachment_id}/')
        self.assertEqual(res_del.status_code, status.HTTP_400_BAD_REQUEST)

        # 추가 시도 -> 400 차단
        new_file = SimpleUploadedFile('new.pdf', b'new content', content_type='application/pdf')
        res_add = self.client.post(
            '/api/v1/approval-attachment/',
            {'document': conf_doc.id, 'file': new_file},
            format='multipart'
        )
        self.assertEqual(res_add.status_code, status.HTTP_400_BAD_REQUEST)

    def test_delegation_self_delegation_and_delegatee_modification_blocked(self):
        """[T-DEL] 자기 자신에게 위임 불가 검증 및 수임자(대결자)의 임의 수정/삭제 403 차단 검증"""
        # 1. 자기 자신에게 위임 시도 (400 차단)
        self.client.force_authenticate(user=self.user_leader)
        today = timezone.localdate()
        res_self = self.client.post('/api/v1/approval-delegation/', {
            'delegatee_id': self.user_leader.id,
            'start_date': str(today),
            'end_date': str(today),
            'reason': '셀프 위임 시도',
        })
        self.assertEqual(res_self.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('delegatee', res_self.data)

        # 2. 정상 위임 등록 (user_leader -> user_delegate)
        res_create = self.client.post('/api/v1/approval-delegation/', {
            'delegatee_id': self.user_delegate.id,
            'start_date': str(today),
            'end_date': str(today),
            'reason': '정상 위임',
            'is_active': True,
        })
        self.assertEqual(res_create.status_code, status.HTTP_201_CREATED)
        del_id = res_create.data['id']

        # 3. 수임자(user_delegate)가 해당 위임 건을 수정(PATCH)하려 할 때 403 차단
        self.client.force_authenticate(user=self.user_delegate)
        res_patch = self.client.patch(f'/api/v1/approval-delegation/{del_id}/', {
            'reason': '수임자가 위임 사유 임의 변경',
        })
        self.assertEqual(res_patch.status_code, status.HTTP_403_FORBIDDEN)

        # 4. 수임자(user_delegate)가 해당 위임 건을 삭제(DELETE)하려 할 때 403 차단
        res_delete = self.client.delete(f'/api/v1/approval-delegation/{del_id}/')
        self.assertEqual(res_delete.status_code, status.HTTP_403_FORBIDDEN)

        # 5. 위임자 본인(user_leader)은 정상적으로 삭제 가능 (204 No Content)
        self.client.force_authenticate(user=self.user_leader)
        res_del_ok = self.client.delete(f'/api/v1/approval-delegation/{del_id}/')
        self.assertEqual(res_del_ok.status_code, status.HTTP_204_NO_CONTENT)

    @patch('approval.tasks.generate_approval_pdf_task.delay')
    def test_policy_rule_final_authority_drafter_auto_approves_on_submit(self, mock_pdf_task):
        """전결 규정(ApprovalPolicyRule)에 의해 전결권자로 지정된 팀장이 해당 금액 범위의 문서를 기안·상신할 때 400 에러 없이 단독 자동 승인되는지 검증"""
        from approval.models import ApprovalPolicyRule

        expense_type = DocumentType.objects.create(
            category=self.category,
            code='EXP-RULE',
            name='지출결의서(전결규정)',
            final_approval_duty=None,
        )
        ApprovalPolicyRule.objects.create(
            doc_type=expense_type,
            priority=1,
            name='100만원 이하 팀장 전결',
            min_amount=0,
            max_amount=1_000_000,
            final_approval_duty=self.duty_team_leader,
        )

        doc = ApprovalDocument.objects.create(
            doc_type=expense_type,
            drafter=self.user_leader,
            drafter_assignment=self.assign_leader,
            title='팀장 50만원 소액 지출결의',
            content={'amount': 500_000},
            status=ApprovalDocument.STATUS_DRAFT,
        )

        self.client.force_authenticate(user=self.user_leader)
        res = self.client.post(f'/api/v1/approval-document/{doc.id}/submit/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        doc.refresh_from_db()
        self.assertEqual(doc.status, ApprovalDocument.STATUS_APPROVED)
        self.assertIsNotNone(doc.doc_number)
        self.assertEqual(doc.steps.count(), 1)
        self.assertEqual(doc.steps.first().status, ApprovalStep.STATUS_APPROVED)
        self.assertEqual(doc.steps.first().actions.filter(action=ApprovalAction.ACTION_APPROVED).count(), 1)

    def test_drafter_assignment_ownership_and_doc_type_restrictions(self):
        """기안 시 타인의 보직(drafter_assignment) 도용 차단 및 서식별 허용 부서(allowed_departments) 검증"""
        self.client.force_authenticate(user=self.user_drafter)

        # 1. 타인(팀장)의 drafter_assignment를 지정하여 기안 시도 -> 400 차단
        res_spoof = self.client.post('/api/v1/approval-document/', {
            'doc_type': self.doc_type.id,
            'title': '보직 도용 기안 시도',
            'drafter_assignment': self.assign_leader.id,
            'content': {},
        }, format='json')
        self.assertEqual(res_spoof.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('drafter_assignment', res_spoof.data)

        # 2. 인사팀(dept_hr) 전용 서식을 개발팀(dept_dev) 직원이 기안 시도 -> 400 차단
        hr_only_type = DocumentType.objects.create(
            category=self.category,
            code='HR-ONLY',
            name='인사팀 전용 품의서',
        )
        hr_only_type.allowed_departments.add(self.dept_hr)

        res_dept = self.client.post('/api/v1/approval-document/', {
            'doc_type': hr_only_type.id,
            'title': '타 부서 전용 서식 기안 시도',
            'content': {},
        }, format='json')
        self.assertEqual(res_dept.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('doc_type', res_dept.data)

        # 3. 직위 제한(allowed_positions) 서식을 사원(pos_staff)이 기안 시도 -> 500 AttributeError 없이 400 차단, 팀장(pos_leader)은 201 허용
        leader_pos_type = DocumentType.objects.create(
            category=self.category,
            code='LEADER-POS-ONLY',
            name='팀장 직위 전용 품의서',
        )
        leader_pos_type.allowed_positions.add(self.pos_leader)

        res_pos_blocked = self.client.post('/api/v1/approval-document/', {
            'doc_type': leader_pos_type.id,
            'title': '사원이 팀장 직위 서식 기안 시도',
            'content': {},
        }, format='json')
        self.assertEqual(res_pos_blocked.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('doc_type', res_pos_blocked.data)

        self.client.force_authenticate(user=self.user_leader)
        res_pos_ok = self.client.post('/api/v1/approval-document/', {
            'doc_type': leader_pos_type.id,
            'title': '팀장이 팀장 직위 서식 기안',
            'content': {},
        }, format='json')
        self.assertEqual(res_pos_ok.status_code, status.HTTP_201_CREATED)

    def test_my_pending_excludes_future_step_and_already_acted_approvers(self):
        """my_pending 조회 시 순번 미도래 결재자, 이전 단계 기승인자, 동일 AND 단계 기승인자가 오노출되지 않는지 검증"""
        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='다단계 대기함 검증 문서',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            status=ApprovalDocument.STATUS_PENDING,
            current_step=1,
        )
        step1 = ApprovalStep.objects.create(
            document=doc, step_order=1, role_label='1단계 합의', condition=ApprovalStep.CONDITION_AND
        )
        step1.approvers.set([self.user_leader, self.user_delegate])
        step2 = ApprovalStep.objects.create(
            document=doc, step_order=2, role_label='2단계 최종', condition=ApprovalStep.CONDITION_AND
        )
        step2.approvers.set([self.user_ceo])

        # 1. current_step=1일 때 2단계 결재자(user_ceo)의 my_pending에는 노출되지 않아야 함
        self.client.force_authenticate(user=self.user_ceo)
        res_ceo_early = self.client.get('/api/v1/approval-document/my_pending/')
        self.assertNotIn(doc.id, [d['id'] for d in res_ceo_early.data])

        # 2. 1단계 합의자 중 user_leader가 먼저 승인 -> 아직 step1은 PENDING이지만 user_leader의 my_pending에서는 제외되어야 함
        self.client.force_authenticate(user=self.user_leader)
        res_leader_pending = self.client.get('/api/v1/approval-document/my_pending/')
        self.assertIn(doc.id, [d['id'] for d in res_leader_pending.data])

        self.client.post(f'/api/v1/approval-document/{doc.id}/act/', {'action': 'approved'})
        res_leader_after = self.client.get('/api/v1/approval-document/my_pending/')
        self.assertNotIn(doc.id, [d['id'] for d in res_leader_after.data])

        # 3. 다른 1단계 합의자(user_delegate)의 my_pending에는 여전히 노출되며 승인 시 current_step=2로 이동
        self.client.force_authenticate(user=self.user_delegate)
        res_del_pending = self.client.get('/api/v1/approval-document/my_pending/')
        self.assertIn(doc.id, [d['id'] for d in res_del_pending.data])

        self.client.post(f'/api/v1/approval-document/{doc.id}/act/', {'action': 'approved'})

        # 4. current_step=2일 때 1단계 결재자들의 my_pending에는 미노출, 2단계 결재자(user_ceo)에게만 노출
        res_del_after = self.client.get('/api/v1/approval-document/my_pending/')
        self.assertNotIn(doc.id, [d['id'] for d in res_del_after.data])

        self.client.force_authenticate(user=self.user_ceo)
        res_ceo_now = self.client.get('/api/v1/approval-document/my_pending/')
        self.assertIn(doc.id, [d['id'] for d in res_ceo_now.data])

    def test_archive_to_docs_security_level_mapping_and_allowed_users(self):
        """archive_to_docs 시 보안등급 매핑(3등급 전사공개 -> Document 4등급 전사공개) 및 1등급 비공개 문서의 결재자/참조자 열람 권한 부여 검증"""
        from docs.models import Category as DocsCategory, Document as DocsDocument
        from work.models.project import IssueProject
        from approval.services.document_service import archive_to_docs

        workspace = IssueProject.objects.create(
            company=self.company, type='1', name='본사 워크스페이스', slug='hq-ws', creator=self.user_ceo
        )
        target_cat = DocsCategory.objects.create(name='결재완료문서함', doc_type='1')
        self.doc_type.target_doc_category = target_cat
        self.doc_type.save(update_fields=['target_doc_category'])

        # 1) 3등급(전사공개) 결재 문서 아카이빙 -> DocsDocument.SECURITY_COMPANY('4') 매핑 확인
        pub_doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='전사공개 아카이빙 문서',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            workspace=workspace,
            security_level=ApprovalDocument.SECURITY_PUBLIC,
            status=ApprovalDocument.STATUS_APPROVED,
            doc_number='BIZ-2026-9001',
        )
        archived_pub = archive_to_docs(pub_doc)
        self.assertEqual(archived_pub.security_level, DocsDocument.SECURITY_COMPANY)

        # 2) 1등급(비공개) 결재 문서 아카이빙 -> 결재자(user_leader)와 참조자(user_outsider) 열람 가능 확인
        sec_doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='1등급 비공개 아카이빙 문서',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            workspace=workspace,
            security_level=ApprovalDocument.SECURITY_SECRET,
            status=ApprovalDocument.STATUS_APPROVED,
            doc_number='BIZ-2026-9002',
        )
        sec_step = ApprovalStep.objects.create(document=sec_doc, step_order=1, role_label='팀장 승인', status=ApprovalStep.STATUS_APPROVED)
        sec_step.approvers.set([self.user_leader])
        sec_doc.observers.set([self.user_outsider])

        archived_sec = archive_to_docs(sec_doc)
        self.assertEqual(archived_sec.security_level, DocsDocument.SECURITY_PRIVATE)
        self.assertTrue(archived_sec.is_visible_to(self.user_leader))
        self.assertTrue(archived_sec.is_visible_to(self.user_outsider))

    @patch('approval.tasks.generate_approval_pdf_task.delay')
    @patch('approval.tasks.notify_drafter_task.delay')
    def test_inbound_letter_receipt_only_closed_on_final_approval(self, mock_notify, mock_pdf):
        """수신공문 연동 결재에서 action_type='RECEIPT_ONLY'는 최종 승인 시 'closed'로 전환되고 'INTERNAL_ACTION'은 'in_progress'를 유지하는지 검증"""
        from docs.models import InboundLetter

        inbound_receipt = InboundLetter.objects.create(
            company=self.company,
            document_number='EXT-2026-01',
            sender_name='국토교통부',
            title='단순 공람 수신공문',
            status='in_progress',
        )
        doc_receipt = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='단순 공람 보고',
            content={'action_type': 'RECEIPT_ONLY'},
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            related_inbound_letter=inbound_receipt,
            status=ApprovalDocument.STATUS_PENDING,
            current_step=1,
        )
        step_r = ApprovalStep.objects.create(document=doc_receipt, step_order=1, role_label='팀장 승인')
        step_r.approvers.set([self.user_leader])

        self.client.force_authenticate(user=self.user_leader)
        res_r = self.client.post(f'/api/v1/approval-document/{doc_receipt.id}/act/', {'action': 'approved'})
        self.assertEqual(res_r.status_code, status.HTTP_200_OK)
        inbound_receipt.refresh_from_db()
        self.assertEqual(inbound_receipt.status, 'closed')

        inbound_internal = InboundLetter.objects.create(
            company=self.company,
            document_number='EXT-2026-02',
            sender_name='시청',
            title='내부 조치 필요 수신공문',
            status='in_progress',
        )
        doc_internal = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='내부 조치 계획 보고',
            content={'action_type': 'INTERNAL_ACTION'},
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            related_inbound_letter=inbound_internal,
            status=ApprovalDocument.STATUS_PENDING,
            current_step=1,
        )
        step_i = ApprovalStep.objects.create(document=doc_internal, step_order=1, role_label='팀장 승인')
        step_i.approvers.set([self.user_leader])

        res_i = self.client.post(f'/api/v1/approval-document/{doc_internal.id}/act/', {'action': 'approved'})
        self.assertEqual(res_i.status_code, status.HTTP_200_OK)
        inbound_internal.refresh_from_db()
        self.assertEqual(inbound_internal.status, 'in_progress')

    # ─────────────────────────────────────────────────────────────
    # 8. 정밀 점검 회귀 방지 테스트 (보안 격리 / 첨부파일 위변조 / PATCH 무결성)
    # ─────────────────────────────────────────────────────────────
    def test_attachment_update_blocked_method_not_allowed(self):
        """결재 첨부파일 PATCH/PUT으로 승인 완료 문서의 첨부파일 교체·이동 차단 검증"""
        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='첨부 무결성 테스트',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            status=ApprovalDocument.STATUS_APPROVED,
        )
        att = ApprovalAttachment.objects.create(
            document=doc,
            file=SimpleUploadedFile('orig.pdf', b'original', content_type='application/pdf'),
            creator=self.user_drafter,
        )
        self.client.force_authenticate(user=self.user_drafter)
        res_patch = self.client.patch(
            f'/api/v1/approval-attachment/{att.id}/',
            {'file': SimpleUploadedFile('evil.pdf', b'evil', content_type='application/pdf')},
            format='multipart',
        )
        self.assertEqual(res_patch.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_multi_company_public_visibility_and_work_manager_isolated(self):
        """3등급 전사공개 문서의 타 회사 격리 및 work_manager의 비공개/임시저장 열람 차단 검증"""
        other_company = Company.objects.create(name='타회사(주)', tax_number='999-99-99999')
        other_dept = Department.objects.create(company=other_company, name='타사팀', level=1)
        other_user = User.objects.create_user(username='other_co_user', email='other_co@example.com', password='password123')
        other_staff = Staff.objects.create(
            company=other_company, user=other_user, name='타사직원',
            id_number='900101-1234567', personal_phone='010-9999-8888', date_join='2024-01-01', status='1'
        )
        other_assign = StaffAssignment.objects.create(
            staff=other_staff, company=other_company, department=other_dept, is_primary=True
        )
        other_public_doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='타회사 전사공개 문서',
            drafter=other_user,
            drafter_assignment=other_assign,
            security_level=ApprovalDocument.SECURITY_PUBLIC,
            status=ApprovalDocument.STATUS_APPROVED,
        )

        # 1. A회사 사용자는 B회사 전사공개 문서를 열람할 수 없어야 함
        self.client.force_authenticate(user=self.user_drafter)
        res_list = self.client.get('/api/v1/approval-document/')
        doc_ids = [d['id'] for d in res_list.data.get('results', res_list.data)]
        self.assertNotIn(other_public_doc.id, doc_ids)

        # 2. work_manager라도 비참여 1등급 비공개/임시저장 결재 문서 및 첨부파일 열람 차단
        work_mgr = User.objects.create_user(
            username='work_mgr', email='wm@example.com', password='password123', work_manager=True
        )
        secret_doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='1급 기밀 결재',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            security_level=ApprovalDocument.SECURITY_SECRET,
            status=ApprovalDocument.STATUS_PENDING,
        )
        self.client.force_authenticate(user=work_mgr)
        res_wm = self.client.get(f'/api/v1/approval-document/{secret_doc.id}/')
        self.assertEqual(res_wm.status_code, status.HTTP_404_NOT_FOUND)

    def test_patch_preserves_content_and_rejects_invalid_json(self):
        """PATCH 시 content 미전달이면 기존 JSON 유지, 잘못된 JSON 문자열 전달 시 500 대신 400 반환"""
        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='초기 제목',
            content={'amount': 100000, 'reason': '기존 사유'},
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            status=ApprovalDocument.STATUS_DRAFT,
        )
        self.client.force_authenticate(user=self.user_drafter)

        res_ok = self.client.patch(f'/api/v1/approval-document/{doc.id}/', {'title': '변경 제목'}, format='json')
        self.assertEqual(res_ok.status_code, status.HTTP_200_OK)
        doc.refresh_from_db()
        self.assertEqual(doc.title, '변경 제목')
        self.assertEqual(doc.content, {'amount': 100000, 'reason': '기존 사유'})

        res_bad = self.client.patch(f'/api/v1/approval-document/{doc.id}/', {'content': '{bad json'})
        self.assertEqual(res_bad.status_code, status.HTTP_400_BAD_REQUEST)

    def test_delegation_patch_locks_delegator_and_validates_partial_dates(self):
        """결재 위임 PATCH 시 delegator 변조 차단 및 부분 날짜 수정 시 역전 검증"""
        today = timezone.localdate()
        delegation = ApprovalDelegation.objects.create(
            delegator=self.user_leader,
            delegatee=self.user_delegate,
            start_date=today,
            end_date=today + timezone.timedelta(days=3),
            is_active=True,
        )
        self.client.force_authenticate(user=self.user_leader)

        # delegator_id 변경 시도 -> 무시되고 원 위임자 유지
        res_patch = self.client.patch(f'/api/v1/approval-delegation/{delegation.id}/', {
            'delegator_id': self.user_outsider.id,
            'reason': '사유 수정',
        }, format='json')
        self.assertEqual(res_patch.status_code, status.HTTP_200_OK)
        delegation.refresh_from_db()
        self.assertEqual(delegation.delegator_id, self.user_leader.id)

        # end_date만 시작일보다 이전으로 수정 -> 400 차단
        res_bad_date = self.client.patch(f'/api/v1/approval-delegation/{delegation.id}/', {
            'end_date': str(today - timezone.timedelta(days=1)),
        }, format='json')
        self.assertEqual(res_bad_date.status_code, status.HTTP_400_BAD_REQUEST)

    def test_cross_company_letter_idor_blocked(self):
        """타 회사 수신공문/발송공문 ID를 결재 문서에 연결 시 400 차단 검증"""
        from docs.models import InboundLetter, OfficialLetter

        other_company = Company.objects.create(name='타사공문(주)', tax_number='888-88-88888')
        other_inbound = InboundLetter.objects.create(
            company=other_company, document_number='EXT-99', sender_name='외부', title='타사 수신공문'
        )
        other_official = OfficialLetter.objects.create(
            company=other_company, title='타사 발송공문',
            recipient_name='수신처', content='공문 본문',
            issue_date=timezone.localdate(), drafter_name='작성자', is_solo_approval=True
        )

        self.client.force_authenticate(user=self.user_drafter)
        res_in = self.client.post('/api/v1/approval-document/', {
            'doc_type': self.doc_type.id,
            'title': '타사 수신공문 도용',
            'related_inbound_letter': other_inbound.id,
            'content': {},
        }, format='json')
        self.assertEqual(res_in.status_code, status.HTTP_400_BAD_REQUEST)

        res_out = self.client.post('/api/v1/approval-document/', {
            'doc_type': self.doc_type.id,
            'title': '타사 발송공문 도용',
            'content': {'official_letter_id': other_official.id},
        }, format='json')
        self.assertEqual(res_out.status_code, status.HTTP_400_BAD_REQUEST)

    def test_archive_to_docs_copies_files_safely(self):
        """archive_to_docs 시 파일 바이트가 복사되어 자료실 파일 삭제 후에도 결재 원본 파일이 유지되는지 검증"""
        from django.core.files.storage import default_storage
        from docs.models import Category as DocsCategory
        from work.models.project import IssueProject
        from approval.services.document_service import archive_to_docs

        workspace = IssueProject.objects.create(
            company=self.company, type='1', name='본사WS복사', slug='hq-copy-ws', creator=self.user_ceo
        )
        target_cat = DocsCategory.objects.create(name='복사보관함', doc_type='1')
        self.doc_type.target_doc_category = target_cat
        self.doc_type.save(update_fields=['target_doc_category'])

        doc = ApprovalDocument.objects.create(
            doc_type=self.doc_type,
            title='복사 아카이빙 검증',
            drafter=self.user_drafter,
            drafter_assignment=self.assign_drafter,
            workspace=workspace,
            status=ApprovalDocument.STATUS_APPROVED,
            doc_number='BIZ-2026-9999',
        )
        att = ApprovalAttachment.objects.create(
            document=doc,
            file=SimpleUploadedFile('keep_me.pdf', b'keep original bytes', content_type='application/pdf'),
            creator=self.user_drafter,
        )
        orig_path = att.file.name

        archived_doc = archive_to_docs(doc)
        archived_file = archived_doc.files.first()
        self.assertIsNotNone(archived_file)
        self.assertNotEqual(archived_file.file.name, orig_path)

        with self.captureOnCommitCallbacks(execute=True):
            archived_file.delete()

        self.assertTrue(default_storage.exists(orig_path))
        doc.delete()
