from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import Profile
from company.models import Company
from work.models.inform import News
from work.models.issue import Issue, Tracker, IssueStatus, CodeIssuePriority
from work.models.issue import IssueRelation, IssueCategory
from work.models.logging import ActivityLogEntry, IssueLogEntry
from work.models.meeting import Meeting, MeetingCategory
from work.models.project import IssueProject, Role, Member
from work.models.project import Permission
from work.models.project import Version, ProjectBookmark
from work.services.work_services import IssueService

User = get_user_model()


class WorkAppTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', email='test@example.com', password='password')
        self.company = Company.objects.create(name='Test Company')

        self.project = IssueProject.objects.create(
            company=self.company,
            name='Test Project',
            slug='test-project',
            creator=self.user
        )

        self.status_open = IssueStatus.objects.create(name='Open', creator=self.user)
        self.status_closed = IssueStatus.objects.create(name='Closed', closed=True, creator=self.user)

        self.tracker = Tracker.objects.create(name='Bug', default_status=self.status_open, creator=self.user)
        self.priority = CodeIssuePriority.objects.create(name='Normal', creator=self.user)

    def test_issue_project_creation(self):
        self.assertEqual(self.project.name, 'Test Project')
        self.assertEqual(IssueProject.objects.count(), 1)

    def test_issue_creation_and_tracking(self):
        issue = Issue.objects.create(
            project=self.project,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='Test Issue',
            start_date=timezone.now().date(),
            creator=self.user
        )
        self.assertEqual(issue.subject, 'Test Issue')
        self.assertEqual(Issue.objects.count(), 1)

    def test_issue_service_track_changes(self):
        issue = Issue.objects.create(
            project=self.project,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='Original Subject',
            start_date=timezone.now().date(),
            creator=self.user
        )

        issue.subject = 'New Subject'
        IssueService.track_changes(issue)

        self.assertTrue(hasattr(issue, 'old_subject'))
        self.assertEqual(issue.old_subject, 'Original Subject')

    def test_project_all_members_optimization(self):
        role = Role.objects.create(name='Manager', creator=self.user)
        Member.objects.create(user=self.user, project=self.project)
        self.project.members.first().roles.add(role)

        members = self.project.all_members()
        self.assertEqual(len(members), 1)
        self.assertEqual(members[0]['user']['username'], 'testuser')
        self.assertEqual(len(members[0]['roles']), 1)
        self.assertEqual(members[0]['roles'][0]['name'], 'Manager')

    def test_project_member_inheritance(self):
        parent_project = IssueProject.objects.create(
            company=self.company,
            name='Parent Project',
            slug='parent-project',
            creator=self.user
        )
        child_project = IssueProject.objects.create(
            company=self.company,
            name='Child Project',
            slug='child-project',
            parent=parent_project,
            is_inherit_members=True,
            creator=self.user
        )

        role = Role.objects.create(name='Manager', creator=self.user)
        Member.objects.create(user=self.user, project=parent_project)
        parent_project.members.first().roles.add(role)

        members = child_project.all_members()
        self.assertEqual(len(members), 1)
        self.assertTrue(members[0]['roles'][0]['inherited'])

    def test_news_is_new(self):
        news = News.objects.create(
            project=self.project,
            title='Test Notice',
            author=self.user,
        )
        self.assertTrue(news.is_new)

        # 4일 전 공지로 업데이트
        News.objects.filter(pk=news.pk).update(created=timezone.now() - timedelta(days=4))
        news.refresh_from_db()
        self.assertFalse(news.is_new)

        # 2일 전 공지로 업데이트
        News.objects.filter(pk=news.pk).update(created=timezone.now() - timedelta(days=2))
        news.refresh_from_db()
        self.assertTrue(news.is_new)

        # 저장되지 않은 새 인스턴스 (created가 없는 경우)
        unsaved_news = News(project=self.project, title='Unsaved', author=self.user)
        self.assertTrue(unsaved_news.is_new)


class WorkMeetingAndSecurityAPITests(APITestCase):
    """
    회의(Meeting) 및 업무(Issue) 백엔드 보안 & 데이터 무결성 통합 테스트:
    1. 회의-업무 연동: 회의 생성, 회의에 연결된 업무 목록 및 완료 상태(closed) 반영 검증
    2. 비공개 워크스페이스 격리 (Row-Level Security): 비멤버에게 비공개 프로젝트 회의/업무 노출 차단 (403/404) 및 슈퍼유저 열람 검증
    3. 회의 확정 생애주기 제약: 준비('1') 상태 확정 시도 시 400 차단, 종료('2') 상태 확정 성공 및 일반 멤버의 확정 회의 수정 403 차단
    4. 회의 외부 참석자(other_attendees) 및 회의 장소(location) API 입출력 무결성 검증
    5. 활동 및 변경 이력 추적: 회의/업무 등록 시 ActivityLogEntry 생성 및 업무 필드 변경 시 IssueLogEntry 기록 검증
    """

    def setUp(self):
        # 1. 메일 발송 태스크 모킹 (테스트 격리)
        self.patcher_meeting_mail = patch('work.services.work_services.MeetingService.send_meeting_mail')
        self.patcher_issue_mail = patch('work.services.work_services.IssueService.send_issue_mail')
        self.mock_meeting_mail = self.patcher_meeting_mail.start()
        self.mock_issue_mail = self.patcher_issue_mail.start()

        # 2. 사용자 계정 생성
        self.admin_user = User.objects.create_superuser(
            username='work_admin', email='admin@example.com', password='password123'
        )
        self.manager_user = User.objects.create_user(
            username='project_manager', email='manager@example.com', password='password123'
        )
        self.staff_user = User.objects.create_user(
            username='project_staff', email='staff@example.com', password='password123'
        )
        self.outsider_user = User.objects.create_user(
            username='outsider', email='outsider@example.com', password='password123'
        )

        # 3. 회사 및 워크스페이스 생성
        self.company = Company.objects.create(name='(주)대영아이비에스')

        self.public_project = IssueProject.objects.create(
            company=self.company,
            name='공개 워크스페이스',
            slug='public-ws',
            is_public=True,
            creator=self.admin_user
        )
        self.private_project = IssueProject.objects.create(
            company=self.company,
            name='비공개 워크스페이스',
            slug='private-ws',
            is_public=False,
            creator=self.admin_user
        )

        # 4. 업무 상태, 유형, 우선순위
        self.status_open = IssueStatus.objects.create(name='진행', creator=self.admin_user)
        self.status_closed = IssueStatus.objects.create(name='완료', closed=True, creator=self.admin_user)
        self.tracker = Tracker.objects.create(name='업무', default_status=self.status_open, creator=self.admin_user)
        self.priority = CodeIssuePriority.objects.create(name='보통', creator=self.admin_user)

        # 5. 권한 생성
        self.perm_meeting_read, _ = Permission.objects.get_or_create(
            code='meeting.read', defaults={'name': '회의 조회', 'module': 'meeting'}
        )
        self.perm_meeting_create, _ = Permission.objects.get_or_create(
            code='meeting.create', defaults={'name': '회의 등록', 'module': 'meeting'}
        )
        self.perm_meeting_update, _ = Permission.objects.get_or_create(
            code='meeting.update', defaults={'name': '회의 수정', 'module': 'meeting'}
        )
        self.perm_meeting_delete, _ = Permission.objects.get_or_create(
            code='meeting.delete', defaults={'name': '회의 삭제', 'module': 'meeting'}
        )
        self.perm_meeting_confirm, _ = Permission.objects.get_or_create(
            code='meeting.confirm', defaults={'name': '회의 확정', 'module': 'meeting'}
        )
        self.perm_meeting_edit_conf, _ = Permission.objects.get_or_create(
            code='meeting.edit_confirmed', defaults={'name': '확정 회의 수정', 'module': 'meeting'}
        )

        self.perm_issue_read, _ = Permission.objects.get_or_create(
            code='issue.read', defaults={'name': '업무 조회', 'module': 'issue'}
        )
        self.perm_issue_create, _ = Permission.objects.get_or_create(
            code='issue.create', defaults={'name': '업무 등록', 'module': 'issue'}
        )
        self.perm_issue_update, _ = Permission.objects.get_or_create(
            code='issue.update', defaults={'name': '업무 수정', 'module': 'issue'}
        )

        # 6. 역할 및 권한 매핑
        self.role_manager = Role.objects.create(name='관리자 역할', creator=self.admin_user, issue_visible='ALL')
        self.role_manager.permissions.set([
            self.perm_meeting_read, self.perm_meeting_create, self.perm_meeting_update,
            self.perm_meeting_delete, self.perm_meeting_confirm, self.perm_meeting_edit_conf,
            self.perm_issue_read, self.perm_issue_create, self.perm_issue_update
        ])

        self.role_staff = Role.objects.create(name='팀원 역할', creator=self.admin_user, issue_visible='PUB')
        self.role_staff.permissions.set([
            self.perm_meeting_read, self.perm_meeting_create, self.perm_meeting_update,
            self.perm_issue_read, self.perm_issue_create, self.perm_issue_update
        ])

        Role.objects.get_or_create(pk=2, defaults={'name': '비회원', 'creator': self.admin_user, 'issue_visible': 'PUB'})

        # 7. 비공개 워크스페이스에 매니저 및 사원 등록
        m_manager = Member.objects.create(user=self.manager_user, project=self.private_project)
        m_manager.roles.add(self.role_manager)

        m_staff = Member.objects.create(user=self.staff_user, project=self.private_project)
        m_staff.roles.add(self.role_staff)

    def tearDown(self):
        self.patcher_meeting_mail.stop()
        self.patcher_issue_mail.stop()

    def test_meeting_issues_linkage_and_status(self):
        """1. 회의 생성 후 Issue.meeting 연결 및 회의 상세 API에서 issues 리스트와 완료 상태가 올바르게 반환되는지 검증"""
        # 회의 생성
        meeting = Meeting.objects.create(
            project=self.private_project,
            title='2026년도 상반기 사업계획 회의',
            agenda='1. 예산 배정\n2. 인력 운영안',
            action_items='1. 예산서 초안 작성 (담당: 사원)\n2. 운영안 승인 요청 (담당: 매니저)',
            status='1',
            creator=self.manager_user
        )

        # 회의와 연계된 업무(Issue) 2건 생성
        issue1 = Issue.objects.create(
            project=self.private_project,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='1. 예산서 초안 작성',
            meeting=meeting,
            start_date=timezone.now().date(),
            assigned_to=self.staff_user,
            creator=self.manager_user
        )
        issue2 = Issue.objects.create(
            project=self.private_project,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='2. 운영안 승인 요청',
            meeting=meeting,
            start_date=timezone.now().date(),
            assigned_to=self.manager_user,
            creator=self.manager_user
        )

        # 사원 계정으로 회의 상세 조회 API 호출
        self.client.force_authenticate(user=self.staff_user)
        url = f'/api/v1/meeting/{meeting.pk}/'
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        issues_data = response.data.get('issues', [])
        self.assertEqual(len(issues_data), 2)

        subjects = [item['subject'] for item in issues_data]
        self.assertIn('1. 예산서 초안 작성', subjects)
        self.assertIn('2. 운영안 승인 요청', subjects)

        # 첫 번째 업무의 초기 상태는 진행(closed is None)
        target_issue_data = next(item for item in issues_data if item['pk'] == issue1.pk)
        self.assertEqual(target_issue_data['status'], '진행')
        self.assertIsNone(target_issue_data['closed'])

        # 업무 1을 완료로 변경 처리
        issue1.status = self.status_closed
        issue1.closed = timezone.now()
        issue1.save()

        # 회의 상세 재조회 시 완료 상태가 즉시 반영되는지 검증
        response_after = self.client.get(url)
        self.assertEqual(response_after.status_code, status.HTTP_200_OK)
        issues_after = response_after.data.get('issues', [])
        updated_issue_data = next(item for item in issues_after if item['pk'] == issue1.pk)
        self.assertEqual(updated_issue_data['status'], '완료')
        self.assertIsNotNone(updated_issue_data['closed'])

    def test_private_workspace_security_isolation(self):
        """2. 비공개 워크스페이스의 회의/업무가 비멤버에게 완벽히 은닉(403/404)되고 슈퍼유저에게만 허용되는지 Row-Level Security 검증"""
        # 비공개 워크스페이스의 회의 및 이슈
        private_meeting = Meeting.objects.create(
            project=self.private_project,
            title='기밀 경영전략 회의',
            agenda='대외비 안건',
            creator=self.manager_user
        )
        private_issue = Issue.objects.create(
            project=self.private_project,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='기밀 전략 수립',
            start_date=timezone.now().date(),
            creator=self.manager_user
        )

        # 공개 워크스페이스의 회의 및 이슈
        public_meeting = Meeting.objects.create(
            project=self.public_project,
            title='전사 공지 회의',
            agenda='공개 안건',
            creator=self.admin_user
        )
        public_issue = Issue.objects.create(
            project=self.public_project,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='공개 업무 진행',
            start_date=timezone.now().date(),
            creator=self.admin_user
        )

        # [A] 비멤버 일반 사원(outsider_user)의 조회 시도
        self.client.force_authenticate(user=self.outsider_user)

        # 1) 회의 목록 조회: 비공개 회의는 목록에서 격리되어 보이지 않아야 함
        res_meetings = self.client.get('/api/v1/meeting/')
        self.assertEqual(res_meetings.status_code, status.HTTP_200_OK)
        meeting_results = res_meetings.data.get('results', res_meetings.data)
        meeting_pks = [m['pk'] for m in meeting_results]
        self.assertNotIn(private_meeting.pk, meeting_pks)
        self.assertIn(public_meeting.pk, meeting_pks)

        # 2) 비공개 회의 단건 조회: 404 (존재 자체 은닉)
        res_private_meeting = self.client.get(f'/api/v1/meeting/{private_meeting.pk}/')
        self.assertIn(res_private_meeting.status_code, [status.HTTP_404_NOT_FOUND, status.HTTP_403_FORBIDDEN])

        # 3) 비공개 워크스페이스에 회의 무단 생성 시도: 403 Forbidden
        res_create_meeting = self.client.post('/api/v1/meeting/', {
            'project': self.private_project.pk,
            'title': '비인가 회의 생성 시도',
            'agenda': '침입'
        })
        self.assertEqual(res_create_meeting.status_code, status.HTTP_403_FORBIDDEN)

        # 4) 업무 목록 조회: 비공개 업무는 목록에서 격리
        res_issues = self.client.get('/api/v1/issue/')
        self.assertEqual(res_issues.status_code, status.HTTP_200_OK)
        issue_results = res_issues.data.get('results', res_issues.data)
        issue_pks = [i['pk'] for i in issue_results]
        self.assertNotIn(private_issue.pk, issue_pks)
        self.assertIn(public_issue.pk, issue_pks)

        # 5) 비공개 업무 단건 조회: 404
        res_private_issue = self.client.get(f'/api/v1/issue/{private_issue.pk}/')
        self.assertIn(res_private_issue.status_code, [status.HTTP_404_NOT_FOUND, status.HTTP_403_FORBIDDEN])

        # [B] 슈퍼유저(admin_user)의 조회: 모든 회의/업무에 접근 가능해야 함
        self.client.force_authenticate(user=self.admin_user)

        res_admin_meeting = self.client.get(f'/api/v1/meeting/{private_meeting.pk}/')
        self.assertEqual(res_admin_meeting.status_code, status.HTTP_200_OK)
        self.assertEqual(res_admin_meeting.data['title'], '기밀 경영전략 회의')

        res_admin_issue = self.client.get(f'/api/v1/issue/{private_issue.pk}/')
        self.assertEqual(res_admin_issue.status_code, status.HTTP_200_OK)
        self.assertEqual(res_admin_issue.data['subject'], '기밀 전략 수립')

    def test_meeting_confirm_lifecycle_restrictions(self):
        """3. 회의 확정 생애주기: 준비('1') 상태 확정 불가(400), 종료('2') 상태 확정 성공 및 일반 멤버의 확정 회의 수정 차단(403)"""
        meeting = Meeting.objects.create(
            project=self.private_project,
            title='주간 공정 회의',
            status='1',  # 준비 상태
            creator=self.manager_user
        )

        # 1) 확정 권한이 없는 일반 사원(staff_user)이 confirm 시도: 403 차단
        self.client.force_authenticate(user=self.staff_user)
        res_unauthorized = self.client.post(f'/api/v1/meeting/{meeting.pk}/confirm/')
        self.assertEqual(res_unauthorized.status_code, status.HTTP_403_FORBIDDEN)

        # 2) 매니저(manager_user)가 준비('1') 상태에서 확정 시도: 400 Bad Request
        self.client.force_authenticate(user=self.manager_user)
        res_invalid_status = self.client.post(f'/api/v1/meeting/{meeting.pk}/confirm/')
        self.assertEqual(res_invalid_status.status_code, status.HTTP_400_BAD_REQUEST)
        meeting.refresh_from_db()
        self.assertFalse(meeting.is_confirmed)

        # 3) 회의 상태를 종료('2')로 변경 후 확정 시도: 성공 (200 OK)
        meeting.status = '2'
        meeting.save()

        res_confirm = self.client.post(f'/api/v1/meeting/{meeting.pk}/confirm/')
        self.assertEqual(res_confirm.status_code, status.HTTP_200_OK)
        self.assertTrue(res_confirm.data['is_confirmed'])

        meeting.refresh_from_db()
        self.assertTrue(meeting.is_confirmed)

        # 4) 확정된 회의를 'meeting.edit_confirmed' 권한이 없는 일반 사원이 수정 시도: 403 Forbidden
        self.client.force_authenticate(user=self.staff_user)
        res_edit_confirmed = self.client.patch(f'/api/v1/meeting/{meeting.pk}/', {
            'title': '확정된 회의 무단 수정 시도'
        })
        self.assertEqual(res_edit_confirmed.status_code, status.HTTP_403_FORBIDDEN)

        # 5) 'meeting.edit_confirmed' 권한을 가진 매니저는 수정 가능: 200 OK
        self.client.force_authenticate(user=self.manager_user)
        res_edit_manager = self.client.patch(f'/api/v1/meeting/{meeting.pk}/', {
            'title': '주간 공정 회의 (최종 검토 완료)'
        })
        self.assertEqual(res_edit_manager.status_code, status.HTTP_200_OK)
        meeting.refresh_from_db()
        self.assertEqual(meeting.title, '주간 공정 회의 (최종 검토 완료)')

        # 6) confirm 엔드포인트 재호출 시 토글(확정 해제) 동작 검증
        res_unconfirm = self.client.post(f'/api/v1/meeting/{meeting.pk}/confirm/')
        self.assertEqual(res_unconfirm.status_code, status.HTTP_200_OK)
        self.assertFalse(res_unconfirm.data['is_confirmed'])
        meeting.refresh_from_db()
        self.assertFalse(meeting.is_confirmed)

    def test_meeting_external_attendees_and_location(self):
        """4. 외부 참석자(other_attendees) 및 회의 장소(location) API 입출력 무결성 검증"""
        self.client.force_authenticate(user=self.manager_user)

        payload = {
            'project': self.private_project.pk,
            'title': '시공사/감리단 합동 대책회의',
            'location': '프로젝트 상황실 2층 대회의실 & Zoom 화상 회의',
            'other_attendees': '홍길동 수석감리원 (○○엔지니어링), 이순신 소장 (△△건설)',
            'agenda': '기초 파일 항타 공법 변경 심의',
            'status': '1',
        }

        # 회의 생성 API
        res_create = self.client.post('/api/v1/meeting/', payload)
        self.assertEqual(res_create.status_code, status.HTTP_201_CREATED)
        created_pk = res_create.data['pk']

        # 응답 데이터 검증
        self.assertEqual(res_create.data['location'], payload['location'])
        self.assertEqual(res_create.data['other_attendees'], payload['other_attendees'])

        # DB 인스턴스 검증
        meeting = Meeting.objects.get(pk=created_pk)
        self.assertEqual(meeting.location, payload['location'])
        self.assertEqual(meeting.other_attendees, payload['other_attendees'])

        # 단건 조회 API 검증
        res_get = self.client.get(f'/api/v1/meeting/{created_pk}/')
        self.assertEqual(res_get.status_code, status.HTTP_200_OK)
        self.assertEqual(res_get.data['location'], payload['location'])
        self.assertEqual(res_get.data['other_attendees'], payload['other_attendees'])
        self.assertEqual(res_get.data['other_attendees_count'], 2)
        self.assertEqual(res_get.data['other_attendees_list'], [
            '홍길동 수석감리원 (○○엔지니어링)',
            '이순신 소장 (△△건설)'
        ])
        self.assertEqual(res_get.data['attendees_count'], 0)
        self.assertEqual(res_get.data['total_attendees_count'], 2)

        # 내부 참석자 추가 후 모델 프로퍼티 재검증
        meeting.attendees.add(self.manager_user)
        self.assertEqual(meeting.attendees_count, 1)
        self.assertEqual(meeting.total_attendees_count, 3)

    def test_issue_and_meeting_activity_logging(self):
        """5. 회의 및 업무 등록 시 ActivityLogEntry 생성 및 업무 수정 시 IssueLogEntry diff 기록 검증"""
        # 1) 회의 생성 시 활동 로그(sort='3') 자동 생성 확인
        meeting = Meeting.objects.create(
            project=self.private_project,
            title='품질 안전 점검 회의',
            agenda='주간 안전 점검 결과 보고',
            creator=self.manager_user
        )
        meeting_activity = ActivityLogEntry.objects.filter(sort='3', target_id=meeting.pk).first()
        self.assertIsNotNone(meeting_activity)
        self.assertIn('품질 안전 점검 회의', meeting_activity.title)
        self.assertEqual(meeting_activity.creator, self.manager_user)

        # 2) 업무 생성 시 활동 로그(sort='1') 자동 생성 확인
        issue = Issue.objects.create(
            project=self.private_project,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='비계 설치 구간 안전망 보강',
            start_date=timezone.now().date(),
            creator=self.staff_user
        )
        issue_activity = ActivityLogEntry.objects.filter(sort='1', target_id=issue.pk).first()
        self.assertIsNotNone(issue_activity)
        self.assertIn('비계 설치 구간 안전망 보강', issue_activity.title)
        self.assertEqual(issue_activity.creator, self.staff_user)

        # 3) 업무 수정 시 IssueService 변경 추적 및 IssueLogEntry 생성 검증
        issue.subject = '비계 설치 구간 안전망 보강 (완료 보고)'
        issue.done_ratio = 100
        IssueService.track_changes(issue)
        issue.save()

        # signals post_save에서 IssueService.log_and_notify 호출됨
        IssueService.log_and_notify(issue, False, self.staff_user)

        issue_log = IssueLogEntry.objects.filter(issue=issue).first()
        self.assertIsNotNone(issue_log)
        self.assertEqual(issue_log.action, 'Updated')
        self.assertIn('비계 설치 구간 안전망 보강 (완료 보고)', issue_log.details)

    def test_project_toggle_close_and_reopen(self):
        """6. 닫힌(status='2') 워크스페이스 다시 열기(toggle_close) 및 잠금보관(status='9') 해제(toggle_lock) 검증"""
        # 1) 슈퍼유저 권한으로 열려있는 워크스페이스 닫기
        self.client.force_authenticate(user=self.admin_user)
        res_close = self.client.post(f'/api/v1/issue-project/{self.private_project.slug}/toggle_close/')
        self.assertEqual(res_close.status_code, status.HTTP_200_OK)
        self.assertEqual(res_close.data['status'], '2')
        self.private_project.refresh_from_db()
        self.assertEqual(self.private_project.status, '2')

        # 2) 닫힌 워크스페이스 내부의 하위 리소스(이슈 수정)는 차단(403)되어야 함
        issue = Issue.objects.create(
            project=self.private_project,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='닫힌 워크스페이스 내 업무',
            start_date=timezone.now().date(),
            creator=self.admin_user
        )
        res_issue_edit = self.client.patch(f'/api/v1/issue/{issue.pk}/', {'subject': '수정 시도'})
        self.assertEqual(res_issue_edit.status_code, status.HTTP_403_FORBIDDEN)

        # 3) 닫힌 워크스페이스를 다시 열기 (toggle_close: '2' -> '1') 요청이 성공해야 함 (이전 버그 회귀 방지)
        res_reopen = self.client.post(f'/api/v1/issue-project/{self.private_project.slug}/toggle_close/')
        self.assertEqual(res_reopen.status_code, status.HTTP_200_OK)
        self.assertEqual(res_reopen.data['status'], '1')
        self.private_project.refresh_from_db()
        self.assertEqual(self.private_project.status, '1')

        # 4) 다시 열린 후에는 업무 수정 정상 동작
        res_issue_edit_after = self.client.patch(f'/api/v1/issue/{issue.pk}/', {'subject': '재오픈 후 수정'})
        self.assertEqual(res_issue_edit_after.status_code, status.HTTP_200_OK)

        # 5) 잠금보관(status='9') 토글 및 잠금 해제 검증
        res_lock = self.client.post(f'/api/v1/issue-project/{self.private_project.slug}/toggle_lock/')
        self.assertEqual(res_lock.status_code, status.HTTP_200_OK)
        self.assertEqual(res_lock.data['status'], '9')

        res_unlock = self.client.post(f'/api/v1/issue-project/{self.private_project.slug}/toggle_lock/')
        self.assertEqual(res_unlock.status_code, status.HTTP_200_OK)
        self.assertEqual(res_unlock.data['status'], '1')


class WorkImprovementTests(TestCase):
    """
    work 앱 개선 사항 및 무결성 단위 테스트:
    1. Issue.clean() 날짜 역전, 진척도 범위, 상위 업무 자기참조 및 교차 프로젝트 오참조 방어
    2. IssueRelation.clean() 자기참조 및 순환 관계 방어
    3. IssueProject.clean() 자기참조 및 순환 참조 방어
    4. Meeting.clean() 카테고리 프로젝트 불일치 및 미종료 상태 확정 방어
    5. signals updater 결측 시 creator 폴백 로직 검증
    6. IssueCountByMemberView 단일 aggregate 쿼리 결과 정합성 검증
    7. is_bookmarked prefetch 캐시 활용 검증
    8. Django Admin list_select_related 설정 검증
    """

    def setUp(self):
        self.user = User.objects.create_user(username='worker1', email='worker1@example.com', password='pw')
        self.user2 = User.objects.create_user(username='worker2', email='worker2@example.com', password='pw')
        self.company = Company.objects.create(name='(주)테스트건설')

        self.project_a = IssueProject.objects.create(
            company=self.company,
            name='프로젝트 A',
            slug='proj-a',
            creator=self.user
        )
        self.project_b = IssueProject.objects.create(
            company=self.company,
            name='프로젝트 B',
            slug='proj-b',
            creator=self.user
        )

        self.status_open = IssueStatus.objects.create(name='진행', creator=self.user)
        self.status_closed = IssueStatus.objects.create(name='완료', closed=True, creator=self.user)
        self.tracker = Tracker.objects.create(name='업무', default_status=self.status_open, creator=self.user)
        self.priority = CodeIssuePriority.objects.create(name='보통', creator=self.user)

    def test_issue_clean_date_inversion(self):
        """시작일이 완료 기한보다 늦은 경우 ValidationError 발생 검증"""
        issue = Issue(
            project=self.project_a,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='날짜 역전 업무',
            start_date=timezone.now().date() + timedelta(days=5),
            due_date=timezone.now().date(),
            creator=self.user
        )
        with self.assertRaises(ValidationError) as ctx:
            issue.clean()
        self.assertIn('due_date', ctx.exception.message_dict)

    def test_issue_clean_done_ratio_range(self):
        """진척도가 0 미만이거나 100 초과인 경우 ValidationError 발생 검증"""
        issue_under = Issue(
            project=self.project_a,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='진척도 미달',
            start_date=timezone.now().date(),
            done_ratio=-1,
            creator=self.user
        )
        with self.assertRaises(ValidationError) as ctx:
            issue_under.clean()
        self.assertIn('done_ratio', ctx.exception.message_dict)

        issue_over = Issue(
            project=self.project_a,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='진척도 초과',
            start_date=timezone.now().date(),
            done_ratio=105,
            creator=self.user
        )
        with self.assertRaises(ValidationError) as ctx:
            issue_over.clean()
        self.assertIn('done_ratio', ctx.exception.message_dict)

    def test_issue_clean_parent_self_and_cross_project(self):
        """상위 업무 자기 참조 및 교차 프로젝트 지정 차단 검증"""
        issue1 = Issue.objects.create(
            project=self.project_a,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='기본 업무 1',
            start_date=timezone.now().date(),
            creator=self.user
        )
        # 1. 자기 참조
        issue1.parent = issue1
        with self.assertRaises(ValidationError) as ctx:
            issue1.clean()
        self.assertIn('parent', ctx.exception.message_dict)

        # 2. 다른 프로젝트의 업무를 상위 업무로 지정
        issue_b = Issue.objects.create(
            project=self.project_b,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='프로젝트 B 업무',
            start_date=timezone.now().date(),
            creator=self.user
        )
        issue1.parent = issue_b
        with self.assertRaises(ValidationError) as ctx:
            issue1.clean()
        self.assertIn('parent', ctx.exception.message_dict)

    def test_issue_clean_category_and_version_mismatch(self):
        """범주 및 목표 단계가 타 프로젝트 소속일 때의 차단 검증"""
        cat_b = IssueCategory.objects.create(project=self.project_b, name='B 범주')
        issue = Issue(
            project=self.project_a,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='범주 불일치 업무',
            category=cat_b,
            start_date=timezone.now().date(),
            creator=self.user
        )
        with self.assertRaises(ValidationError) as ctx:
            issue.clean()
        self.assertIn('category', ctx.exception.message_dict)

        # 타 프로젝트의 비공유 단계 지정
        ver_b = Version.objects.create(project=self.project_b, name='v1.0', sharing='0')
        issue.category = None
        issue.fixed_version = ver_b
        with self.assertRaises(ValidationError) as ctx:
            issue.clean()
        self.assertIn('fixed_version', ctx.exception.message_dict)

    def test_issue_relation_clean_self_and_cycle(self):
        """선후행 관계 자기참조 및 상호 순환 참조(A->B, B->A) 방어 검증"""
        issue1 = Issue.objects.create(
            project=self.project_a, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='업무 1', start_date=timezone.now().date(), creator=self.user
        )
        issue2 = Issue.objects.create(
            project=self.project_a, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='업무 2', start_date=timezone.now().date(), creator=self.user
        )

        # 1. 자기 자신과 관계 맺기
        rel_self = IssueRelation(source=issue1, target=issue1)
        with self.assertRaises(ValidationError) as ctx:
            rel_self.clean()
        self.assertIn('target', ctx.exception.message_dict)

        # 2. 1 -> 2 관계 생성 후 2 -> 1 관계 시도
        IssueRelation.objects.create(source=issue1, target=issue2, creator=self.user)
        rel_cycle = IssueRelation(source=issue2, target=issue1)
        with self.assertRaises(ValidationError) as ctx:
            rel_cycle.clean()
        self.assertIn('target', ctx.exception.message_dict)

    def test_issue_project_clean_cycles(self):
        """워크스페이스 상위 지정 시 자기참조 및 순환 참조 방어 검증"""
        # 1. 자기 참조
        self.project_a.parent = self.project_a
        with self.assertRaises(ValidationError) as ctx:
            self.project_a.clean()
        self.assertIn('parent', ctx.exception.message_dict)
        self.project_a.parent = None

        # 2. 순환 참조: A -> B -> A
        self.project_b.parent = self.project_a
        self.project_b.save()
        self.project_a.parent = self.project_b
        with self.assertRaises(ValidationError) as ctx:
            self.project_a.clean()
        self.assertIn('parent', ctx.exception.message_dict)

    def test_meeting_clean_category_and_status(self):
        """Meeting.clean() 카테고리 프로젝트 불일치 및 준비 상태 확정 방어 검증"""
        cat_b = MeetingCategory.objects.create(project=self.project_b, name='B 회의 카테고리')

        meeting = Meeting(
            project=self.project_a,
            title='전략 회의',
            category=cat_b,
            status='1',
            creator=self.user
        )
        # 타 프로젝트 카테고리 차단
        with self.assertRaises(ValidationError) as ctx:
            meeting.clean()
        self.assertIn('category', ctx.exception.message_dict)

        # 준비 상태('1')인데 확정(is_confirmed=True) 차단
        meeting.category = None
        meeting.is_confirmed = True
        with self.assertRaises(ValidationError) as ctx:
            meeting.clean()
        self.assertIn('is_confirmed', ctx.exception.message_dict)

    @patch('work.services.work_services.IssueService.send_issue_mail')
    def test_signals_issue_log_changes_fallback_to_creator(self, mock_mail):
        """updater가 None인 경우에도 creator로 폴백되어 로그가 기록되는지 검증"""
        issue = Issue.objects.create(
            project=self.project_a,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='업데이터 누락 테스트',
            start_date=timezone.now().date(),
            creator=self.user
        )
        ActivityLogEntry.objects.all().delete()
        IssueLogEntry.objects.all().delete()

        # updater를 지정하지 않고 수정 후 save
        issue.subject = '업데이터 누락 테스트 (수정됨)'
        issue.updater = None
        issue.save()

        # post_save 신호에서 updater or creator 폴백이 동작하여 로그가 남아야 함
        log_entry = IssueLogEntry.objects.filter(issue=issue).first()
        self.assertIsNotNone(log_entry)
        self.assertEqual(log_entry.creator, self.user)

    def test_admin_list_select_related_configs(self):
        """Admin 클래스들의 list_select_related 설정이 정상 적용되었는지 검증"""
        from django.contrib import admin
        from work.models import (
            IssueProject, Module, Role, Member, Version,
            ProjectSubscription, ProjectBookmark, Issue, Tracker,
            IssueCategory, IssueStatus, Workflow, CodeIssuePriority,
            Meeting, MeetingCategory, ActivityLogEntry, IssueLogEntry,
            News, CustomQuery
        )

        models_to_check = [
            (IssueProject, ('company', 'parent', 'creator')),
            (Module, ('project',)),
            (Role, ('creator',)),
            (Member, ('user', 'project')),
            (Version, ('project',)),
            (ProjectSubscription, ('user', 'project')),
            (ProjectBookmark, ('user', 'project')),
            (Issue, ('tracker', 'project', 'parent', 'status', 'priority')),
            (Tracker, ('default_status',)),
            (IssueCategory, ('project', 'assigned_to')),
            (IssueStatus, ('creator',)),
            (Workflow, ('role', 'tracker', 'old_status')),
            (CodeIssuePriority, ('creator',)),
            (Meeting, ('project', 'category', 'creator', 'updater')),
            (MeetingCategory, ('project',)),
            (ActivityLogEntry, ('project', 'creator')),
            (IssueLogEntry, ('issue', 'comment', 'creator')),
            (News, ('project', 'author')),
            (CustomQuery, ('user', 'project')),
        ]

        for model, expected_select_related in models_to_check:
            model_admin = admin.site._registry.get(model)
            self.assertIsNotNone(model_admin, f"{model.__name__}이(가) admin에 등록되지 않았습니다.")
            self.assertEqual(
                model_admin.list_select_related,
                expected_select_related,
                f"{model.__name__}Admin의 list_select_related 설정이 일치하지 않습니다."
            )

    def test_issue_count_by_member_aggregate(self):
        """IssueCountByMemberView가 단일 aggregate 쿼리로 올바른 개수를 반환하는지 검증"""
        from rest_framework.test import APIClient
        client = APIClient()
        client.force_authenticate(user=self.user)

        # 담당 업무 2건 (진행 1, 완료 1)
        Issue.objects.create(
            project=self.project_a, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='내 담당 진행', start_date=timezone.now().date(),
            assigned_to=self.user, creator=self.user2
        )
        Issue.objects.create(
            project=self.project_a, tracker=self.tracker, status=self.status_closed,
            priority=self.priority, subject='내 담당 완료', start_date=timezone.now().date(),
            assigned_to=self.user, creator=self.user2
        )

        res = client.get('/api/v1/issue-by-member/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['open_charged'], 1)
        self.assertEqual(res.data['closed_charged'], 1)
        self.assertEqual(res.data['all_charged'], 2)

    def test_is_bookmarked_prefetch_cache(self):
        """ProjectBookmark prefetch 캐시가 활용되어 is_bookmarked가 올바르게 반환되는지 검증"""
        ProjectBookmark.objects.create(user=self.user, project=self.project_a)

        from rest_framework.test import APIClient
        client = APIClient()
        client.force_authenticate(user=self.user)

        res = client.get('/api/v1/issue-project/')
        self.assertEqual(res.status_code, 200)
        results = res.data.get('results', res.data)
        item_a = next((p for p in results if p['pk'] == self.project_a.pk), None)
        item_b = next((p for p in results if p['pk'] == self.project_b.pk), None)

        self.assertIsNotNone(item_a)
        self.assertTrue(item_a['is_bookmarked'])
        if item_b:
            self.assertFalse(item_b['is_bookmarked'])


# ──────────────────────────────────────────────────────────────────────────────
# Profile 알림 설정 기반 메일 발송 시나리오 테스트
# ──────────────────────────────────────────────────────────────────────────────

class NotificationProfileSettingsTests(TestCase):
    """
    Profile 모델의 알림 설정 필드 값에 따라 메일 태스크가 올바르게 동작하는지 검증합니다.

    검증 대상 필드 및 시나리오:
    ┌─────────────────────────────────────────┬─────────────────────────────┐
    │ Profile 필드                            │ 연관 태스크 / 이벤트         │
    ├─────────────────────────────────────────┼─────────────────────────────┤
    │ auto_watch_created (기본 True)          │ 업무 생성 시 creator 메일    │
    │ auto_watch_assigned (기본 True)         │ 업무 생성 시 담당자 메일     │
    │ meeting_created_notification (기본 True)│ 회의록 생성 알림 메일        │
    │ meeting_confirmed_notification (기본 T) │ 회의록 확정 알림 메일        │
    └─────────────────────────────────────────┴─────────────────────────────┘

    테스트 전략:
    - send_mail / send_push_notification 을 mock 처리하여 실제 외부 I/O 없이 검증
    - Celery 태스크를 동기적으로 직접 호출(CELERY_TASK_ALWAYS_EAGER 없이 함수 직접 호출)
    - 수신자 이메일 주소 / 수신자 없음(미발송) 양쪽을 모두 검증
    """

    SEND_MAIL_PATH = 'work.tasks.send_mail'
    SEND_PUSH_PATH = 'work.tasks.send_push_notification'
    RENDER_PATH = 'work.tasks.render_to_string'

    def setUp(self):
        self.company = Company.objects.create(name='(주)알림테스트건설')

        # 사용자 계정을 가장 먼저 생성 — IssueStatus·Tracker·CodeIssuePriority 등이 creator NOT NULL
        self.creator = User.objects.create_user(
            username='issue_creator', email='creator@notif-test.com', password='pw'
        )
        self.assignee = User.objects.create_user(
            username='issue_assignee', email='assignee@notif-test.com', password='pw'
        )
        self.attendee = User.objects.create_user(
            username='meeting_attendee', email='attendee@notif-test.com', password='pw'
        )

        self.status_open = IssueStatus.objects.create(name='진행', creator=self.creator)
        self.status_closed = IssueStatus.objects.create(name='완료', closed=True, creator=self.creator)
        self.tracker = Tracker.objects.create(name='업무', default_status=self.status_open, creator=self.creator)
        self.priority = CodeIssuePriority.objects.create(name='보통', creator=self.creator)

        self.project = IssueProject.objects.create(
            company=self.company,
            name='알림 테스트 워크스페이스',
            slug='notif-test-ws',
            creator=self.creator,
        )

    # ──────────────────────────────────────────────────────────
    # 공통 헬퍼
    # ──────────────────────────────────────────────────────────

    def _make_profile(self, user, **kwargs):
        """Profile 생성 또는 업데이트 헬퍼"""
        profile, _ = Profile.objects.get_or_create(user=user)
        for field, value in kwargs.items():
            setattr(profile, field, value)
        profile.save()
        return profile

    def _make_issue(self, assigned_to=None):
        """테스트용 업무 생성"""
        return Issue.objects.create(
            project=self.project,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='테스트 업무',
            start_date=timezone.now().date(),
            assigned_to=assigned_to,
            creator=self.creator,
        )

    def _make_meeting(self, is_confirmed=False):
        """테스트용 회의록 생성"""
        meeting = Meeting.objects.create(
            project=self.project,
            title='테스트 회의록',
            agenda='테스트 안건',
            status='2' if is_confirmed else '1',
            is_confirmed=is_confirmed,
            creator=self.creator,
        )
        meeting.attendees.add(self.attendee)
        return meeting

    # ──────────────────────────────────────────────────────────
    # [업무 생성] auto_watch_created
    # ──────────────────────────────────────────────────────────

    @patch('work.tasks.send_push_notification')
    @patch('work.tasks.render_to_string', return_value='<html>mail</html>')
    @patch('work.tasks.send_mail')
    def test_issue_create_mail_sent_when_auto_watch_created_true(self, mock_send_mail, mock_render, mock_push):
        """auto_watch_created=True 인 창작자(creator)는 업무 생성 시 메일을 수신해야 한다."""
        self._make_profile(self.creator, auto_watch_created=True)
        issue = self._make_issue()

        from work.tasks import send_issue_mail_task
        send_issue_mail_task(issue.pk, self.creator.pk, 'create')

        mock_send_mail.assert_called_once()
        _, kwargs = mock_send_mail.call_args
        recipient_list = kwargs.get('recipient_list',
                                    mock_send_mail.call_args[0][4] if mock_send_mail.call_args[0] else [])
        self.assertIn(self.creator.email, recipient_list)

    @patch('work.tasks.send_push_notification')
    @patch('work.tasks.render_to_string', return_value='<html>mail</html>')
    @patch('work.tasks.send_mail')
    def test_issue_create_mail_not_sent_when_auto_watch_created_false(self, mock_send_mail, mock_render, mock_push):
        """auto_watch_created=False 인 창작자(creator)는 업무 생성 시 메일을 수신하지 않아야 한다."""
        self._make_profile(self.creator, auto_watch_created=False)
        issue = self._make_issue()  # 담당자 없음 → creator만 후보

        from work.tasks import send_issue_mail_task
        send_issue_mail_task(issue.pk, self.creator.pk, 'create')

        # 수신자가 없어 send_mail 이 호출되지 않아야 함
        mock_send_mail.assert_not_called()

    # ──────────────────────────────────────────────────────────
    # [업무 생성] auto_watch_assigned
    # ──────────────────────────────────────────────────────────

    @patch('work.tasks.send_push_notification')
    @patch('work.tasks.render_to_string', return_value='<html>mail</html>')
    @patch('work.tasks.send_mail')
    def test_issue_create_mail_sent_to_assignee_when_auto_watch_assigned_true(self, mock_send_mail, mock_render,
                                                                              mock_push):
        """auto_watch_assigned=True 인 담당자는 업무 생성 시 메일을 수신해야 한다."""
        self._make_profile(self.creator, auto_watch_created=False)  # creator 제외
        self._make_profile(self.assignee, auto_watch_assigned=True)
        issue = self._make_issue(assigned_to=self.assignee)

        from work.tasks import send_issue_mail_task
        send_issue_mail_task(issue.pk, self.creator.pk, 'create')

        mock_send_mail.assert_called_once()
        _, kwargs = mock_send_mail.call_args
        recipient_list = kwargs.get('recipient_list',
                                    mock_send_mail.call_args[0][4] if mock_send_mail.call_args[0] else [])
        self.assertIn(self.assignee.email, recipient_list)
        self.assertNotIn(self.creator.email, recipient_list)

    @patch('work.tasks.send_push_notification')
    @patch('work.tasks.render_to_string', return_value='<html>mail</html>')
    @patch('work.tasks.send_mail')
    def test_issue_create_mail_not_sent_to_assignee_when_auto_watch_assigned_false(self, mock_send_mail, mock_render,
                                                                                   mock_push):
        """auto_watch_assigned=False 인 담당자는 업무 생성 시 메일을 수신하지 않아야 한다."""
        self._make_profile(self.creator, auto_watch_created=False)
        self._make_profile(self.assignee, auto_watch_assigned=False)
        issue = self._make_issue(assigned_to=self.assignee)

        from work.tasks import send_issue_mail_task
        send_issue_mail_task(issue.pk, self.creator.pk, 'create')

        mock_send_mail.assert_not_called()

    @patch('work.tasks.send_push_notification')
    @patch('work.tasks.render_to_string', return_value='<html>mail</html>')
    @patch('work.tasks.send_mail')
    def test_issue_create_mail_both_recipients_when_both_flags_true(self, mock_send_mail, mock_render, mock_push):
        """creator·담당자 모두 알림 ON일 때 두 주소가 recipient_list에 포함되어야 한다."""
        self._make_profile(self.creator, auto_watch_created=True)
        self._make_profile(self.assignee, auto_watch_assigned=True)
        issue = self._make_issue(assigned_to=self.assignee)

        from work.tasks import send_issue_mail_task
        send_issue_mail_task(issue.pk, self.creator.pk, 'create')

        mock_send_mail.assert_called_once()
        _, kwargs = mock_send_mail.call_args
        recipient_list = kwargs.get('recipient_list',
                                    mock_send_mail.call_args[0][4] if mock_send_mail.call_args[0] else [])
        self.assertIn(self.creator.email, recipient_list)
        self.assertIn(self.assignee.email, recipient_list)

    # ──────────────────────────────────────────────────────────
    # [업무 생성] Profile 없음 → 기본값(True) 폴백
    # ──────────────────────────────────────────────────────────

    @patch('work.tasks.send_push_notification')
    @patch('work.tasks.render_to_string', return_value='<html>mail</html>')
    @patch('work.tasks.send_mail')
    def test_issue_create_mail_fallback_when_no_profile(self, mock_send_mail, mock_render, mock_push):
        """Profile이 없는 사용자는 기본값(True)로 폴백되어 메일을 수신해야 한다."""
        # Profile을 생성하지 않고 그대로 사용
        issue = self._make_issue(assigned_to=self.assignee)

        from work.tasks import send_issue_mail_task
        send_issue_mail_task(issue.pk, self.creator.pk, 'create')

        mock_send_mail.assert_called_once()
        _, kwargs = mock_send_mail.call_args
        recipient_list = kwargs.get('recipient_list',
                                    mock_send_mail.call_args[0][4] if mock_send_mail.call_args[0] else [])
        self.assertIn(self.creator.email, recipient_list)
        self.assertIn(self.assignee.email, recipient_list)

    # ──────────────────────────────────────────────────────────
    # [회의록 생성] meeting_created_notification
    # ──────────────────────────────────────────────────────────

    @patch('work.tasks.send_push_notification')
    @patch('work.tasks.render_to_string', return_value='<html>mail</html>')
    @patch('work.tasks.send_mail')
    def test_meeting_create_mail_sent_when_notification_true(self, mock_send_mail, mock_render, mock_push):
        """meeting_created_notification=True 인 참석자는 회의록 등록 시 메일을 수신해야 한다."""
        self._make_profile(self.creator, meeting_created_notification=True)
        self._make_profile(self.attendee, meeting_created_notification=True)
        meeting = self._make_meeting()

        from work.tasks import send_meeting_mail_task
        send_meeting_mail_task(meeting.pk, self.creator.pk, 'create')

        mock_send_mail.assert_called_once()
        _, kwargs = mock_send_mail.call_args
        recipient_list = kwargs.get('recipient_list',
                                    mock_send_mail.call_args[0][4] if mock_send_mail.call_args[0] else [])
        self.assertIn(self.creator.email, recipient_list)
        self.assertIn(self.attendee.email, recipient_list)

    @patch('work.tasks.send_push_notification')
    @patch('work.tasks.render_to_string', return_value='<html>mail</html>')
    @patch('work.tasks.send_mail')
    def test_meeting_create_mail_not_sent_when_notification_false_for_all(self, mock_send_mail, mock_render, mock_push):
        """모든 후보자의 meeting_created_notification=False 이면 메일이 발송되지 않아야 한다."""
        self._make_profile(self.creator, meeting_created_notification=False)
        self._make_profile(self.attendee, meeting_created_notification=False)
        meeting = self._make_meeting()

        from work.tasks import send_meeting_mail_task
        send_meeting_mail_task(meeting.pk, self.creator.pk, 'create')

        mock_send_mail.assert_not_called()

    @patch('work.tasks.send_push_notification')
    @patch('work.tasks.render_to_string', return_value='<html>mail</html>')
    @patch('work.tasks.send_mail')
    def test_meeting_create_mail_partial_when_one_opt_out(self, mock_send_mail, mock_render, mock_push):
        """creator만 meeting_created_notification=False 이면 참석자(attendee)에게만 메일이 발송되어야 한다."""
        self._make_profile(self.creator, meeting_created_notification=False)
        self._make_profile(self.attendee, meeting_created_notification=True)
        meeting = self._make_meeting()

        from work.tasks import send_meeting_mail_task
        send_meeting_mail_task(meeting.pk, self.creator.pk, 'create')

        mock_send_mail.assert_called_once()
        _, kwargs = mock_send_mail.call_args
        recipient_list = kwargs.get('recipient_list',
                                    mock_send_mail.call_args[0][4] if mock_send_mail.call_args[0] else [])
        self.assertNotIn(self.creator.email, recipient_list)
        self.assertIn(self.attendee.email, recipient_list)

    # ──────────────────────────────────────────────────────────
    # [회의록 확정] meeting_confirmed_notification
    # ──────────────────────────────────────────────────────────

    @patch('work.tasks.send_push_notification')
    @patch('work.tasks.render_to_string', return_value='<html>mail</html>')
    @patch('work.tasks.send_mail')
    def test_meeting_confirm_mail_sent_when_notification_true(self, mock_send_mail, mock_render, mock_push):
        """meeting_confirmed_notification=True 인 참석자는 회의록 확정 시 메일을 수신해야 한다."""
        self._make_profile(self.creator, meeting_confirmed_notification=True)
        self._make_profile(self.attendee, meeting_confirmed_notification=True)
        meeting = self._make_meeting(is_confirmed=True)

        from work.tasks import send_meeting_mail_task
        send_meeting_mail_task(meeting.pk, self.creator.pk, 'confirm')

        mock_send_mail.assert_called_once()
        _, kwargs = mock_send_mail.call_args
        recipient_list = kwargs.get('recipient_list',
                                    mock_send_mail.call_args[0][4] if mock_send_mail.call_args[0] else [])
        self.assertIn(self.creator.email, recipient_list)
        self.assertIn(self.attendee.email, recipient_list)

    @patch('work.tasks.send_push_notification')
    @patch('work.tasks.render_to_string', return_value='<html>mail</html>')
    @patch('work.tasks.send_mail')
    def test_meeting_confirm_mail_not_sent_when_notification_false_for_all(self, mock_send_mail, mock_render,
                                                                           mock_push):
        """모든 후보자의 meeting_confirmed_notification=False 이면 확정 알림 메일이 발송되지 않아야 한다."""
        self._make_profile(self.creator, meeting_confirmed_notification=False)
        self._make_profile(self.attendee, meeting_confirmed_notification=False)
        meeting = self._make_meeting(is_confirmed=True)

        from work.tasks import send_meeting_mail_task
        send_meeting_mail_task(meeting.pk, self.creator.pk, 'confirm')

        mock_send_mail.assert_not_called()

    @patch('work.tasks.send_push_notification')
    @patch('work.tasks.render_to_string', return_value='<html>mail</html>')
    @patch('work.tasks.send_mail')
    def test_meeting_confirm_mail_partial_when_one_opt_out(self, mock_send_mail, mock_render, mock_push):
        """attendee만 meeting_confirmed_notification=False 이면 creator에게만 확정 알림이 발송되어야 한다."""
        self._make_profile(self.creator, meeting_confirmed_notification=True)
        self._make_profile(self.attendee, meeting_confirmed_notification=False)
        meeting = self._make_meeting(is_confirmed=True)

        from work.tasks import send_meeting_mail_task
        send_meeting_mail_task(meeting.pk, self.creator.pk, 'confirm')

        mock_send_mail.assert_called_once()
        _, kwargs = mock_send_mail.call_args
        recipient_list = kwargs.get('recipient_list',
                                    mock_send_mail.call_args[0][4] if mock_send_mail.call_args[0] else [])
        self.assertIn(self.creator.email, recipient_list)
        self.assertNotIn(self.attendee.email, recipient_list)

    # ──────────────────────────────────────────────────────────
    # [회의록] Profile 없음 → 기본값(True) 폴백
    # ──────────────────────────────────────────────────────────

    @patch('work.tasks.send_push_notification')
    @patch('work.tasks.render_to_string', return_value='<html>mail</html>')
    @patch('work.tasks.send_mail')
    def test_meeting_mail_fallback_when_no_profile(self, mock_send_mail, mock_render, mock_push):
        """Profile이 없는 사용자는 기본값(True)로 폴백되어 회의록 알림 메일을 수신해야 한다."""
        # Profile 생성 없이 진행
        meeting = self._make_meeting()

        from work.tasks import send_meeting_mail_task
        send_meeting_mail_task(meeting.pk, self.creator.pk, 'create')

        mock_send_mail.assert_called_once()
        _, kwargs = mock_send_mail.call_args
        recipient_list = kwargs.get('recipient_list',
                                    mock_send_mail.call_args[0][4] if mock_send_mail.call_args[0] else [])
        self.assertIn(self.creator.email, recipient_list)
        self.assertIn(self.attendee.email, recipient_list)

    # ──────────────────────────────────────────────────────────
    # [업무 수정 워처 관리] auto_watch_created / auto_watch_assigned
    # ──────────────────────────────────────────────────────────

    def test_watcher_added_for_creator_when_auto_watch_created_true(self):
        """auto_watch_created=True 일 때 log_and_notify() 수정 처리 시 creator가 watcher에 추가되어야 한다."""
        self._make_profile(self.creator, auto_watch_created=True)
        issue = self._make_issue()

        # 초기 watcher 비어있음 확인
        issue.watchers.clear()
        self.assertNotIn(self.creator, issue.watchers.all())

        with patch('work.services.work_services.IssueService.send_issue_mail'):
            IssueService.log_and_notify(issue, created=False, user=self.creator)

        self.assertIn(self.creator, issue.watchers.all())

    def test_watcher_not_added_for_creator_when_auto_watch_created_false(self):
        """auto_watch_created=False 일 때 log_and_notify() 수정 처리 시 creator가 watcher에 추가되지 않아야 한다."""
        self._make_profile(self.creator, auto_watch_created=False)
        issue = self._make_issue()
        issue.watchers.clear()

        with patch('work.services.work_services.IssueService.send_issue_mail'):
            IssueService.log_and_notify(issue, created=False, user=self.creator)

        self.assertNotIn(self.creator, issue.watchers.all())

    def test_watcher_added_for_assignee_when_auto_watch_assigned_true(self):
        """auto_watch_assigned=True 일 때 log_and_notify() 수정 처리 시 담당자가 watcher에 추가되어야 한다."""
        self._make_profile(self.creator, auto_watch_created=False)
        self._make_profile(self.assignee, auto_watch_assigned=True)
        issue = self._make_issue(assigned_to=self.assignee)
        issue.watchers.clear()

        with patch('work.services.work_services.IssueService.send_issue_mail'):
            IssueService.log_and_notify(issue, created=False, user=self.creator)

        self.assertIn(self.assignee, issue.watchers.all())

    def test_watcher_not_added_for_assignee_when_auto_watch_assigned_false(self):
        """auto_watch_assigned=False 일 때 log_and_notify() 수정 처리 시 담당자가 watcher에 추가되지 않아야 한다."""
        self._make_profile(self.creator, auto_watch_created=False)
        self._make_profile(self.assignee, auto_watch_assigned=False)
        issue = self._make_issue(assigned_to=self.assignee)
        issue.watchers.clear()

        with patch('work.services.work_services.IssueService.send_issue_mail'):
            IssueService.log_and_notify(issue, created=False, user=self.creator)

        self.assertNotIn(self.assignee, issue.watchers.all())

    # ──────────────────────────────────────────────────────────
    # [서비스 레이어] MeetingService.notify_meeting_changes → send_meeting_mail 호출 여부
    # ──────────────────────────────────────────────────────────

    @patch('work.services.work_services.MeetingService.send_meeting_mail')
    def test_notify_meeting_changes_calls_create_mail_on_created(self, mock_send):
        """회의 생성(created=True) 시 MeetingService.notify_meeting_changes가 'create' 타입 메일을 트리거해야 한다."""
        from work.services.work_services import MeetingService
        meeting = self._make_meeting()
        # Meeting.objects.create() → post_save 시그널로 이미 'create' 1회 호출됨 → 초기화 후 검증
        mock_send.reset_mock()
        MeetingService.notify_meeting_changes(meeting, created=True, user=self.creator)
        mock_send.assert_called_once_with(meeting, self.creator, 'create')

    @patch('work.services.work_services.MeetingService.send_meeting_mail')
    def test_notify_meeting_changes_calls_confirm_mail_on_confirmation(self, mock_send):
        """회의가 미확정→확정으로 변경될 때 'confirm' 타입 메일을 트리거해야 한다."""
        from work.services.work_services import MeetingService
        meeting = self._make_meeting(is_confirmed=True)
        # post_save 시그널 호출분 초기화
        mock_send.reset_mock()
        MeetingService.notify_meeting_changes(
            meeting, created=False, user=self.creator, old_is_confirmed=False
        )
        mock_send.assert_called_once_with(meeting, self.creator, 'confirm')

    @patch('work.services.work_services.MeetingService.send_meeting_mail')
    def test_notify_meeting_changes_no_mail_when_no_state_change(self, mock_send):
        """이미 확정 상태(old_is_confirmed=True → is_confirmed=True)인 경우 메일이 발송되지 않아야 한다."""
        from work.services.work_services import MeetingService
        meeting = self._make_meeting(is_confirmed=True)
        # post_save 시그널 호출분 초기화
        mock_send.reset_mock()
        MeetingService.notify_meeting_changes(
            meeting, created=False, user=self.creator, old_is_confirmed=True
        )
        mock_send.assert_not_called()

    @patch('work.services.work_services.MeetingService.send_meeting_mail')
    def test_notify_meeting_changes_no_mail_on_unconfirm(self, mock_send):
        """확정 해제(old_is_confirmed=True → is_confirmed=False)일 때는 메일이 발송되지 않아야 한다."""
        from work.services.work_services import MeetingService
        meeting = self._make_meeting(is_confirmed=False)
        # post_save 시그널 호출분 초기화
        mock_send.reset_mock()
        MeetingService.notify_meeting_changes(
            meeting, created=False, user=self.creator, old_is_confirmed=True
        )
        mock_send.assert_not_called()

    def test_meeting_confirmation_creates_activity_log(self):
        """회의가 확정(is_confirmed=True)되면 ActivityLogEntry에 '확정' 활동이 정상 기록되어야 한다."""
        meeting = self._make_meeting(is_confirmed=False)
        meeting.status = '2'  # 종료 상태로 설정
        meeting.save()

        # 확정 처리
        meeting.is_confirmed = True
        meeting.save()

        confirm_log = ActivityLogEntry.objects.filter(
            sort='3',
            target_id=meeting.pk,
            status_log='확정'
        ).first()
        self.assertIsNotNone(confirm_log)
        self.assertIn('(확정)', confirm_log.title)


class IssueProjectHiddenTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username='admin_hidden', email='admin_hidden@test.com', password='password123'
        )
        self.company = Company.objects.create(name='테스트건설')
        self.client.force_authenticate(user=self.user)

        self.project_visible = IssueProject.objects.create(
            company=self.company,
            name='노출 워크스페이스',
            slug='visible-proj',
            is_hidden=False,
            creator=self.user
        )
        self.project_hidden = IssueProject.objects.create(
            company=self.company,
            name='숨김 워크스페이스',
            slug='hidden-proj',
            is_hidden=True,
            creator=self.user
        )

    def test_default_project_list_excludes_hidden(self):
        """기본 워크스페이스 목록 조회 시 is_hidden=True인 워크스페이스는 제외(은닉)되어야 한다."""
        res = self.client.get('/api/v1/issue-project/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        slugs = [item['slug'] for item in res.data['results']]
        self.assertIn(self.project_visible.slug, slugs)
        self.assertNotIn(self.project_hidden.slug, slugs)

    def test_include_hidden_parameter_includes_all(self):
        """include_hidden=true 쿼리 시 숨김 워크스페이스도 포함하여 모두 조회되어야 한다."""
        res = self.client.get('/api/v1/issue-project/?include_hidden=true')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        slugs = [item['slug'] for item in res.data['results']]
        self.assertIn(self.project_visible.slug, slugs)
        self.assertIn(self.project_hidden.slug, slugs)

    def test_is_hidden_parameter_filters_only_hidden(self):
        """is_hidden=true 쿼리 시 숨김 워크스페이스만 조회되어야 한다."""
        res = self.client.get('/api/v1/issue-project/?is_hidden=true')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        slugs = [item['slug'] for item in res.data['results']]
        self.assertNotIn(self.project_visible.slug, slugs)
        self.assertIn(self.project_hidden.slug, slugs)

    def test_hidden_project_direct_access_and_normal_operation(self):
        """is_hidden=True인 워크스페이스라도 slug 직접 접근 상세 조회 및 수정이 정상 동작해야 한다."""
        res = self.client.get(f'/api/v1/issue-project/{self.project_hidden.slug}/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['slug'], self.project_hidden.slug)
        self.assertTrue(res.data['is_hidden'])

    def test_toggle_hidden_action(self):
        """toggle_hidden API 호출 시 is_hidden 상태가 반전되어야 한다."""
        # 1. 숨김 -> 노출로 토글
        res = self.client.post(f'/api/v1/issue-project/{self.project_hidden.slug}/toggle_hidden/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertFalse(res.data['is_hidden'])
        self.project_hidden.refresh_from_db()
        self.assertFalse(self.project_hidden.is_hidden)

        # 2. 노출 -> 숨김으로 다시 토글
        res2 = self.client.post(f'/api/v1/issue-project/{self.project_hidden.slug}/toggle_hidden/')
        self.assertEqual(res2.status_code, status.HTTP_200_OK)
        self.assertTrue(res2.data['is_hidden'])
        self.project_hidden.refresh_from_db()
        self.assertTrue(self.project_hidden.is_hidden)

    def test_my_projects_action_excludes_hidden(self):
        """my_projects 엔드포인트에서도 숨김 워크스페이스는 기본 제외되어야 한다."""
        res = self.client.get('/api/v1/issue-project/my_projects/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        slugs = [item['slug'] for item in res.data]
        self.assertIn(self.project_visible.slug, slugs)
        self.assertNotIn(self.project_hidden.slug, slugs)

        # include_hidden=true 시 포함
        res_include = self.client.get('/api/v1/issue-project/my_projects/?include_hidden=true')
        self.assertEqual(res_include.status_code, status.HTTP_200_OK)
        slugs_include = [item['slug'] for item in res_include.data]
        self.assertIn(self.project_visible.slug, slugs_include)
        self.assertIn(self.project_hidden.slug, slugs_include)


class IssueCountByTrackerApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='trackeruser', email='tracker@example.com', password='password')
        self.client.force_authenticate(user=self.user)
        self.company = Company.objects.create(name='Tracker Company')

        self.project = IssueProject.objects.create(
            company=self.company,
            name='Tracker Project',
            slug='tracker-project',
            creator=self.user
        )

        self.status_open = IssueStatus.objects.create(name='진행', creator=self.user)
        self.status_closed = IssueStatus.objects.create(name='완료', closed=True, creator=self.user)
        self.tracker = Tracker.objects.create(name='버그', default_status=self.status_open, creator=self.user)
        self.project.trackers.add(self.tracker)
        self.priority = CodeIssuePriority.objects.create(name='보통', creator=self.user)

        # 1 open issue
        self.issue_open = Issue.objects.create(
            project=self.project,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='오픈 이슈',
            start_date=timezone.now().date(),
            creator=self.user
        )

        # 1 closed issue
        self.issue_closed = Issue.objects.create(
            project=self.project,
            tracker=self.tracker,
            status=self.status_closed,
            priority=self.priority,
            subject='완료 이슈',
            start_date=timezone.now().date(),
            closed=timezone.now(),
            creator=self.user
        )

    def test_issue_count_by_tracker_summary_without_param(self):
        """파라미터 없이 조회 시 200 OK 및 트래커별 이슈 수 집계 검증"""
        res = self.client.get('/api/v1/issue-by-tracker-summary/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        results = res.data.get('results', res.data)
        tracker_data = next((item for item in results if item['pk'] == self.tracker.pk), None)
        self.assertIsNotNone(tracker_data)
        self.assertEqual(tracker_data['open'], 1)
        self.assertEqual(tracker_data['closed'], 1)

    def test_issue_count_by_tracker_summary_with_project_pk(self):
        """projects={pk} 파라미터 전달 시 정상 동작 및 해당 프로젝트 집계 검증 (이전 FieldError 버그 재발 방지)"""
        res = self.client.get(f'/api/v1/issue-by-tracker-summary/?projects={self.project.pk}')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        results = res.data.get('results', res.data)
        tracker_data = next((item for item in results if item['pk'] == self.tracker.pk), None)
        self.assertIsNotNone(tracker_data)
        self.assertEqual(tracker_data['open'], 1)
        self.assertEqual(tracker_data['closed'], 1)






from work.models import (
    IssueProject, Tracker, IssueStatus, CodeIssuePriority,
    Issue, IssueRelation, IssueFile, IssueCategory,
    Meeting, News, IssueComment, NewsComment, Member
)


from django.core.files.uploadedfile import SimpleUploadedFile


class WorkAuditAndRLSTests(TestCase):
    """
    work 앱 정밀 감사 신규 검증 테스트:
    1. Issue.save() 호출 시 clean() 강제 무결성 검증 (날짜 역전)
    2. IssueRelation.save() 호출 시 clean() 강제 무결성 검증 (순환 관계)
    3. Meeting.save() 호출 시 clean() 강제 무결성 검증 (미종료 상태 확정)
    4. IssueComment 및 NewsComment 타 글 부모 댓글 지정 차단 검증
    5. IssueRelationViewSet, IssueFileViewSet, IssueCategoryViewSet RLS 격리 검증
    6. Django Admin (IssueProjectAdmin, IssueAdmin, MeetingAdmin) Staff RLS 격리 검증
    """

    def setUp(self):
        from accounts.models import User
        from company.models import Company
        from work.models import (
            IssueProject, Tracker, IssueStatus, CodeIssuePriority,
            Issue, IssueRelation, IssueFile, IssueCategory,
            Meeting, News, IssueComment, NewsComment, Member
        )
        self.company = Company.objects.create(name='(주)보안테스트건설')
        self.admin_user = User.objects.create_superuser(username='work_admin', email='admin@example.com', password='pw')
        self.member_user = User.objects.create_user(username='work_member', email='member@example.com', password='pw')
        self.outsider_user = User.objects.create_user(username='work_outsider', email='outsider@example.com', password='pw')
        self.staff_user = User.objects.create_user(username='work_staff', email='staff@example.com', password='pw', is_staff=True)

        # 비공개 프로젝트
        self.private_project = IssueProject.objects.create(
            company=self.company,
            name='기밀 프로젝트',
            slug='confidential-prj',
            is_public=False,
            creator=self.admin_user
        )
        # 공개 프로젝트
        self.public_project = IssueProject.objects.create(
            company=self.company,
            name='공개 프로젝트',
            slug='public-prj',
            is_public=True,
            creator=self.admin_user
        )

        # 멤버 할당 (member_user -> private_project)
        Member.objects.create(user=self.member_user, project=self.private_project)

        self.status_open = IssueStatus.objects.create(name='진행', creator=self.admin_user)
        self.status_closed = IssueStatus.objects.create(name='종료', closed=True, creator=self.admin_user)
        self.tracker = Tracker.objects.create(name='기밀업무', default_status=self.status_open, creator=self.admin_user)
        self.priority = CodeIssuePriority.objects.create(name='높음', creator=self.admin_user)

    def test_issue_save_enforces_clean(self):
        """Issue.save() 직접 호출 시 날짜 역전 방어 clean()이 강제 실행되는지 검증"""
        issue = Issue(
            project=self.public_project,
            tracker=self.tracker,
            status=self.status_open,
            priority=self.priority,
            subject='직접 저장 날짜 역전',
            start_date=timezone.now().date() + timedelta(days=10),
            due_date=timezone.now().date(),
            creator=self.admin_user
        )
        with self.assertRaises(ValidationError) as ctx:
            issue.save()
        self.assertIn('due_date', ctx.exception.message_dict)

    def test_issue_relation_save_enforces_clean(self):
        """IssueRelation.save() 호출 시 역방향 순환 참조 방어 clean()이 강제 실행되는지 검증"""
        issue1 = Issue.objects.create(
            project=self.public_project, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='업무 1', start_date=timezone.now().date(), creator=self.admin_user
        )
        issue2 = Issue.objects.create(
            project=self.public_project, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='업무 2', start_date=timezone.now().date(), creator=self.admin_user
        )

        # 1. 선행 관계: issue1 -> issue2 저장
        rel1 = IssueRelation(source=issue1, target=issue2, creator=self.admin_user)
        rel1.save()

        # 2. 역방향 순환 관계 시도: issue2 -> issue1 저장 시 차단
        rel2 = IssueRelation(source=issue2, target=issue1, creator=self.admin_user)
        with self.assertRaises(ValidationError) as ctx:
            rel2.save()
        self.assertIn('target', ctx.exception.message_dict)

    def test_meeting_save_enforces_clean(self):
        """Meeting.save() 호출 시 미종료 상태 확정 방어 clean()이 강제 실행되는지 검증"""
        meeting = Meeting(
            project=self.public_project,
            title='미종료 확정 시도 회의',
            status='1',  # 준비/진행
            is_confirmed=True,  # 미종료 상태에서 확정 시도
            creator=self.admin_user
        )
        with self.assertRaises(ValidationError) as ctx:
            meeting.save()
        self.assertIn('is_confirmed', ctx.exception.message_dict)

    def test_comment_parent_mismatch_clean(self):
        """타 업무/타 공지의 댓글을 부모 댓글로 지정 시 clean()에서 차단되는지 검증"""
        issue_a = Issue.objects.create(
            project=self.public_project, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='업무 A', start_date=timezone.now().date(), creator=self.admin_user
        )
        issue_b = Issue.objects.create(
            project=self.public_project, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='업무 B', start_date=timezone.now().date(), creator=self.admin_user
        )
        comment_a = IssueComment.objects.create(issue=issue_a, content='A 댓글', creator=self.admin_user)

        # B 업무의 댓글인데 부모 댓글로 comment_a(A 업무 댓글)를 지정
        cross_comment = IssueComment(issue=issue_b, parent=comment_a, content='B 댓글 (오류)', creator=self.admin_user)
        with self.assertRaises(ValidationError) as ctx:
            cross_comment.save()
        self.assertIn('parent', ctx.exception.message_dict)

        # NewsComment도 검증
        news_a = News.objects.create(project=self.public_project, title='공지 A', author=self.admin_user)
        news_b = News.objects.create(project=self.public_project, title='공지 B', author=self.admin_user)
        news_comment_a = NewsComment.objects.create(news=news_a, content='A 공지 댓글', creator=self.admin_user)

        cross_news_comment = NewsComment(news=news_b, parent=news_comment_a, content='B 공지 댓글 (오류)', creator=self.admin_user)
        with self.assertRaises(ValidationError) as ctx:
            cross_news_comment.save()
        self.assertIn('parent', ctx.exception.message_dict)

    def test_viewsets_rls_isolation(self):
        """IssueRelationViewSet, IssueFileViewSet, IssueCategoryViewSet RLS 격리 검증"""
        from rest_framework.test import APIClient
        client = APIClient()

        # 비공개 프로젝트 내 업무 및 관계, 파일, 범주 생성
        p_issue1 = Issue.objects.create(
            project=self.private_project, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='비공개 업무 1', start_date=timezone.now().date(), creator=self.admin_user
        )
        p_issue2 = Issue.objects.create(
            project=self.private_project, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='비공개 업무 2', start_date=timezone.now().date(), creator=self.admin_user
        )
        p_rel = IssueRelation.objects.create(source=p_issue1, target=p_issue2, creator=self.admin_user)
        p_file = IssueFile.objects.create(
            issue=p_issue1,
            file=SimpleUploadedFile('secret.txt', b'confidential content'),
            file_name='secret.txt',
            creator=self.admin_user
        )
        p_cat = IssueCategory.objects.create(project=self.private_project, name='비공개 범주')

        # 1. 비인가 사용자(outsider_user)로 조회 시 비공개 데이터는 결과에 포함되지 않아야 함
        client.force_authenticate(user=self.outsider_user)

        res_rel = client.get('/api/v1/issue-relation/')
        self.assertEqual(res_rel.status_code, 200)
        rel_results = res_rel.data.get('results', res_rel.data)
        self.assertFalse(any(r['pk'] == p_rel.pk for r in rel_results))

        res_file = client.get('/api/v1/issue-file/')
        self.assertEqual(res_file.status_code, 200)
        file_results = res_file.data.get('results', res_file.data)
        self.assertFalse(any(f['pk'] == p_file.pk for f in file_results))

        res_cat = client.get('/api/v1/issue-category/')
        self.assertEqual(res_cat.status_code, 200)
        cat_results = res_cat.data.get('results', res_cat.data)
        self.assertFalse(any(c['pk'] == p_cat.pk for c in cat_results))

        # 2. 관리자(admin_user)로 조회 시 정상 노출 검증
        client.force_authenticate(user=self.admin_user)
        res_cat_admin = client.get('/api/v1/issue-category/')
        cat_admin_results = res_cat_admin.data.get('results', res_cat_admin.data)
        self.assertTrue(any(c['pk'] == p_cat.pk for c in cat_admin_results))

    def test_admin_rls_isolation(self):
        """Django Admin (IssueProjectAdmin, IssueAdmin, MeetingAdmin) Staff RLS 격리 검증"""
        from django.test import RequestFactory
        from django.contrib.admin.sites import AdminSite
        from work.admin.project import IssueProjectAdmin
        from work.admin.issue import IssueAdmin
        from work.admin.meeting import MeetingAdmin

        rf = RequestFactory()
        request = rf.get('/admin/')
        request.user = self.staff_user  # 비슈퍼유저 스태프

        site = AdminSite()
        proj_admin = IssueProjectAdmin(IssueProject, site)
        issue_admin = IssueAdmin(Issue, site)
        meet_admin = MeetingAdmin(Meeting, site)

        # 비공개 데이터 생성
        p_issue = Issue.objects.create(
            project=self.private_project, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='비공개 어드민 업무', start_date=timezone.now().date(), creator=self.admin_user
        )
        p_meet = Meeting.objects.create(
            project=self.private_project, title='비공개 어드민 회의', creator=self.admin_user
        )

        # 1. Staff의 get_queryset()에서는 비공개 프로젝트 항목이 은닉되어야 함
        proj_qs = proj_admin.get_queryset(request)
        self.assertNotIn(self.private_project, proj_qs)
        self.assertIn(self.public_project, proj_qs)

        issue_qs = issue_admin.get_queryset(request)
        self.assertNotIn(p_issue, issue_qs)

        meet_qs = meet_admin.get_queryset(request)
        self.assertNotIn(p_meet, meet_qs)

        # 2. Superuser의 get_queryset()에서는 모든 항목이 조회되어야 함
        request.user = self.admin_user
        self.assertIn(self.private_project, proj_admin.get_queryset(request))
        self.assertIn(p_issue, issue_admin.get_queryset(request))
        self.assertIn(p_meet, meet_admin.get_queryset(request))


class IssueSearchAPITestCase(APITestCase):
    """업무관리 시스템 통합 검색(SearchViewSet) API 검증"""

    def setUp(self):
        self.user = User.objects.create_user(username='search_user', email='search@test.com', password='password123')
        self.company = Company.objects.create(name='검색테스트회사')
        self.project = IssueProject.objects.create(
            company=self.company,
            name='검색 프로젝트',
            slug='search-proj',
            status='1',
            is_public=True,
            creator=self.user
        )
        Member.objects.create(project=self.project, user=self.user)

    def test_search_run_all_targets_normal_user(self):
        """일반 사용자로 전체 타겟(documents, meetings, issues, comments, news, posts) 통합 검색 시 500 에러 없이 200 반환"""
        self.client.force_authenticate(user=self.user)
        url = '/api/v1/issue-search/run/?q=테스트&scope=all&title_only=0&opened_only=0&attach_mode=1&t=meetings&t=issues&t=comments&t=news&t=documents&t=posts'
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertIn('documents', res.data)
        self.assertIn('issues', res.data)
        self.assertIn('meetings', res.data)
        self.assertIn('news', res.data)
        self.assertIn('comments', res.data)
        self.assertIn('posts', res.data)

    def test_search_min_query_length_validation(self):
        """검색어가 2자 미만인 경우 400 에러 반환"""
        self.client.force_authenticate(user=self.user)
        res = self.client.get('/api/v1/issue-search/run/?q=a')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)


class WorkDeepInspectionRegressionTests(APITestCase):
    """
    work 앱 정밀검사 7대 개선사항 회귀 검증 테스트:
    1. PdfExportMeeting 비인증/비인가 차단(403) 및 미존재 PK 404 처리
    2. ProjectPermission의 MeetingFile 업로드 권한 매핑 및 IssueRelation 비인가 업무 연결 차단
    3. IssueCountByMemberView 비숫자 파라미터 400 방어, SearchViewSet 비공개 업무 댓글 은닉, ActivityLogEntry 공개 워크스페이스 조회
    4. Issue / IssueRelation / IssueComment / NewsComment 다단계 순환 참조 방어
    5. Workflow.old_status 다중 역할/트래커 등록 및 하위 워크스페이스 캐시 무효화
    6. IssueProjectSerializer 비관리자 status='9' 변조 차단 및 CustomQuerySerializer 공용 전환 권한 검증
    7. VersionViewSet 이슈 집계 annotation 및 VersionListSerializer 정합성 검증
    """

    def setUp(self):
        self.patcher_meeting_mail = patch('work.services.work_services.MeetingService.send_meeting_mail')
        self.patcher_issue_mail = patch('work.services.work_services.IssueService.send_issue_mail')
        self.patcher_meeting_mail.start()
        self.patcher_issue_mail.start()

        self.admin_user = User.objects.create_superuser(
            username='deep_admin', email='deep_admin@test.com', password='pw'
        )
        self.member_user = User.objects.create_user(
            username='deep_member', email='deep_member@test.com', password='pw'
        )
        self.outsider_user = User.objects.create_user(
            username='deep_outsider', email='deep_outsider@test.com', password='pw'
        )
        self.company = Company.objects.create(name='정밀검사건설')

        self.public_ws = IssueProject.objects.create(
            company=self.company, name='공개 워크스페이스', slug='deep-public',
            is_public=True, creator=self.admin_user
        )
        self.private_ws = IssueProject.objects.create(
            company=self.company, name='비공개 워크스페이스', slug='deep-private',
            is_public=False, creator=self.admin_user
        )

        self.status_open = IssueStatus.objects.create(name='진행', creator=self.admin_user)
        self.status_closed = IssueStatus.objects.create(name='완료', closed=True, creator=self.admin_user)
        self.tracker_bug = Tracker.objects.create(name='결함', default_status=self.status_open, creator=self.admin_user)
        self.tracker_task = Tracker.objects.create(name='작업', default_status=self.status_open, creator=self.admin_user)
        self.priority = CodeIssuePriority.objects.create(name='보통', creator=self.admin_user)

        self.perm_meeting_read, _ = Permission.objects.get_or_create(
            code='meeting.read', defaults={'name': '회의 조회', 'module': 'meeting'}
        )
        self.perm_meeting_update, _ = Permission.objects.get_or_create(
            code='meeting.update', defaults={'name': '회의 수정', 'module': 'meeting'}
        )
        self.perm_issue_rel, _ = Permission.objects.get_or_create(
            code='issue.rel_manage', defaults={'name': '연결업무 관리', 'module': 'issue'}
        )
        self.perm_proj_update, _ = Permission.objects.get_or_create(
            code='project.update', defaults={'name': '프로젝트 수정', 'module': 'project'}
        )
        self.perm_save_query, _ = Permission.objects.get_or_create(
            code='project.save_query', defaults={'name': '검색양식 저장', 'module': 'project'}
        )

        self.role_member = Role.objects.create(name='실무자', creator=self.admin_user, issue_visible='PUB')
        self.role_member.permissions.set([
            self.perm_meeting_read, self.perm_meeting_update,
            self.perm_issue_rel, self.perm_proj_update, self.perm_save_query
        ])
        Role.objects.get_or_create(pk=2, defaults={'name': '비회원', 'creator': self.admin_user, 'issue_visible': 'PUB'})

        m = Member.objects.create(user=self.member_user, project=self.private_ws)
        m.roles.add(self.role_member)
        m_pub = Member.objects.create(user=self.member_user, project=self.public_ws)
        m_pub.roles.add(self.role_member)

    def tearDown(self):
        self.patcher_meeting_mail.stop()
        self.patcher_issue_mail.stop()

    def test_1_pdf_export_meeting_security_and_404(self):
        """1. PdfExportMeeting 비인증/비인가 403 차단 및 미존재 PK 404 반환 검증"""
        from django.http import HttpResponse
        meeting = Meeting.objects.create(
            project=self.private_ws, title='비공개 회의록', creator=self.admin_user
        )

        # 비인증 요청 -> 302(로그인 리다이렉트) 또는 403
        self.client.logout()
        res_anon = self.client.get(f'/pdf/work/meeting/{meeting.pk}/')
        self.assertIn(res_anon.status_code, [status.HTTP_302_FOUND, status.HTTP_403_FORBIDDEN])

        # 비멤버(outsider) 요청 -> 403
        self.client.force_login(self.outsider_user)
        res_outsider = self.client.get(f'/pdf/work/meeting/{meeting.pk}/')
        self.assertEqual(res_outsider.status_code, status.HTTP_403_FORBIDDEN)

        # 권한 있는 멤버 요청 -> 200
        self.client.force_login(self.member_user)
        with patch('work.exports.pdf.PdfExportMeeting.create_pdf_response', return_value=HttpResponse(b'%PDF-1.4')):
            res_member = self.client.get(f'/pdf/work/meeting/{meeting.pk}/')
            self.assertEqual(res_member.status_code, status.HTTP_200_OK)

        # 존재하지 않는 PK -> 404 (500 에러 방지)
        res_404 = self.client.get('/pdf/work/meeting/999999/')
        self.assertEqual(res_404.status_code, status.HTTP_404_NOT_FOUND)

    def test_2_meeting_file_permission_and_cross_project_issue_relation_guard(self):
        """2. 일반 멤버의 MeetingFile 업로드 허용 및 타 비공개 워크스페이스 업무 연결 차단 검증"""
        meeting = Meeting.objects.create(
            project=self.private_ws, title='첨부파일 회의', creator=self.member_user
        )
        self.client.force_authenticate(user=self.member_user)
        res_file = self.client.post('/api/v1/meeting-file/', {
            'meeting': meeting.pk,
            'file': SimpleUploadedFile('minutes.txt', b'meeting file content'),
            'description': '회의록 첨부'
        }, format='multipart')
        self.assertEqual(res_file.status_code, status.HTTP_201_CREATED)

        # outsider가 멤버로 속하지 않은 private_ws의 업무를 public_ws 업무에 연결 시도 -> 400 차단
        pub_issue = Issue.objects.create(
            project=self.public_ws, tracker=self.tracker_bug, status=self.status_open,
            priority=self.priority, subject='공개 업무', start_date=timezone.now().date(), creator=self.member_user
        )
        secret_ws = IssueProject.objects.create(
            company=self.company, name='타인 기밀 워크스페이스', slug='other-secret-ws',
            is_public=False, creator=self.admin_user
        )
        secret_issue = Issue.objects.create(
            project=secret_ws, tracker=self.tracker_bug, status=self.status_open,
            priority=self.priority, subject='타인 기밀 업무', start_date=timezone.now().date(), creator=self.admin_user
        )
        res_rel = self.client.post('/api/v1/issue-relation/', {
            'source': pub_issue.pk,
            'target': secret_issue.pk
        })
        self.assertEqual(res_rel.status_code, status.HTTP_400_BAD_REQUEST)

    def test_3_rls_and_query_param_guards(self):
        """3. IssueCountByMember 비숫자 400, 통합검색 비공개 업무 댓글 은닉, ActivityLog 공개 워크스페이스 노출 검증"""
        self.client.force_authenticate(user=self.outsider_user)

        # 비숫자 user 파라미터 -> 400
        res_bad_user = self.client.get('/api/v1/issue-by-member/?user=not-an-int')
        self.assertEqual(res_bad_user.status_code, status.HTTP_400_BAD_REQUEST)

        # 공개 워크스페이스의 비공개 업무에 달린 일반 댓글은 outsider 통합검색에서 은닉되어야 함
        priv_issue_in_pub = Issue.objects.create(
            project=self.public_ws, tracker=self.tracker_bug, status=self.status_open,
            priority=self.priority, subject='공개방 내 비공개업무', is_private=True,
            start_date=timezone.now().date(), creator=self.admin_user
        )
        IssueComment.objects.create(
            issue=priv_issue_in_pub, content='비공개업무특수키워드댓글', is_private=False, creator=self.admin_user
        )
        res_search = self.client.get(
            '/api/v1/issue-search/run/?q=비공개업무특수키워드댓글&t=comments&attach_mode=invalid'
        )
        self.assertEqual(res_search.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_search.data['comments']), 0)

        # 공개 워크스페이스의 공지 활동 로그는 비멤버(outsider)에게도 조회되어야 함
        News.objects.create(project=self.public_ws, title='공개 공지사항 활동로그', author=self.admin_user)
        res_logs = self.client.get('/api/v1/act-entry/')
        self.assertEqual(res_logs.status_code, status.HTTP_200_OK)
        log_results = res_logs.data.get('results', res_logs.data)
        self.assertTrue(any('공개 공지사항 활동로그' in item['title'] for item in log_results))

    def test_4_multi_step_cycle_detection(self):
        """4. Issue, IssueRelation, IssueComment, NewsComment 다단계 순환 참조 방어 검증"""
        i1 = Issue.objects.create(
            project=self.public_ws, tracker=self.tracker_bug, status=self.status_open,
            priority=self.priority, subject='I1', start_date=timezone.now().date(), creator=self.admin_user
        )
        i2 = Issue.objects.create(
            project=self.public_ws, tracker=self.tracker_bug, status=self.status_open,
            priority=self.priority, subject='I2', parent=i1, start_date=timezone.now().date(), creator=self.admin_user
        )
        i3 = Issue.objects.create(
            project=self.public_ws, tracker=self.tracker_bug, status=self.status_open,
            priority=self.priority, subject='I3', parent=i2, start_date=timezone.now().date(), creator=self.admin_user
        )

        # Issue 다단계 상위 순환: i1.parent = i3 (i1 -> i2 -> i3 -> i1)
        i1.parent = i3
        with self.assertRaises(ValidationError):
            i1.save()
        i1.refresh_from_db()

        # IssueRelation 다단계 선후행 순환: i1 -> i2, i2 -> i3 상태에서 i3 -> i1 생성 시도
        IssueRelation.objects.create(source=i1, target=i2, creator=self.admin_user)
        IssueRelation.objects.create(source=i2, target=i3, creator=self.admin_user)
        with self.assertRaises(ValidationError):
            IssueRelation.objects.create(source=i3, target=i1, creator=self.admin_user)

        # IssueComment 및 NewsComment 순환 참조
        c1 = IssueComment.objects.create(issue=i1, content='댓글1', creator=self.admin_user)
        c2 = IssueComment.objects.create(issue=i1, parent=c1, content='댓글2', creator=self.admin_user)
        c1.parent = c2
        with self.assertRaises(ValidationError):
            c1.save()

        news = News.objects.create(project=self.public_ws, title='공지', author=self.admin_user)
        nc1 = NewsComment.objects.create(news=news, content='공지댓글1', creator=self.admin_user)
        nc2 = NewsComment.objects.create(news=news, parent=nc1, content='공지댓글2', creator=self.admin_user)
        nc1.parent = nc2
        with self.assertRaises(ValidationError):
            nc1.save()

    def test_5_workflow_old_status_foreign_key_and_subproject_cache_invalidation(self):
        """5. Workflow.old_status 다중 등록 허용 및 하위 워크스페이스 추가 시 트리 캐시 무효화 검증"""
        from work.models.issue import Workflow
        from apiV1.views.work.logging import get_sub_project_ids

        wf1 = Workflow.objects.create(role=self.role_member, tracker=self.tracker_bug, old_status=self.status_open)
        wf2 = Workflow.objects.create(role=self.role_member, tracker=self.tracker_task, old_status=self.status_open)
        self.assertNotEqual(wf1.pk, wf2.pk)

        # 초기 하위 프로젝트 캐시 생성
        initial_ids = get_sub_project_ids(self.public_ws)
        self.assertEqual(initial_ids, [self.public_ws.pk])

        # 하위 워크스페이스 생성 시 캐시가 즉시 무효화되어 새 하위 워크스페이스 PK가 포함되어야 함
        child_ws = IssueProject.objects.create(
            company=self.company, name='하위 워크스페이스', slug='deep-child-ws',
            parent=self.public_ws, creator=self.admin_user
        )
        updated_ids = get_sub_project_ids(self.public_ws)
        self.assertIn(child_ws.pk, updated_ids)

    def test_6_serializer_status_lock_and_custom_query_public_guard(self):
        """6. 비관리자의 워크스페이스 status='9' 변조 차단 및 CustomQuery 공용 전환 권한 검증"""
        from work.models.inform import CustomQuery
        self.client.force_authenticate(user=self.member_user)

        # 일반 멤버가 PATCH로 status='9'(잠금보관) 변경 시도 -> 400 차단
        res_lock_bypass = self.client.patch(f'/api/v1/issue-project/{self.private_ws.slug}/', {
            'status': '9'
        })
        self.assertEqual(res_lock_bypass.status_code, status.HTTP_400_BAD_REQUEST)
        self.private_ws.refresh_from_db()
        self.assertEqual(self.private_ws.status, '1')

        # project.save_query만 있고 project.pub_query는 없는 멤버가 개인 양식을 is_public=True로 PATCH 시도 -> 400 차단
        cq = CustomQuery.objects.create(
            name='내 개인 양식', target_type='issue', project=self.private_ws,
            user=self.member_user, is_public=False
        )
        res_pub_bypass = self.client.patch(f'/api/v1/custom-query/{cq.pk}/', {
            'is_public': True
        })
        self.assertEqual(res_pub_bypass.status_code, status.HTTP_400_BAD_REQUEST)
        cq.refresh_from_db()
        self.assertFalse(cq.is_public)

    def test_7_version_viewset_counts_and_done_ratio(self):
        """7. VersionViewSet의 이슈 집계 annotation 기반 open_num, closed_num, total_num, done_ratio 검증"""
        ver = Version.objects.create(project=self.public_ws, name='v2.0')
        Issue.objects.create(
            project=self.public_ws, tracker=self.tracker_bug, status=self.status_open,
            priority=self.priority, subject='오픈 업무', fixed_version=ver,
            start_date=timezone.now().date(), creator=self.admin_user
        )
        Issue.objects.create(
            project=self.public_ws, tracker=self.tracker_bug, status=self.status_closed,
            priority=self.priority, subject='완료 업무', fixed_version=ver,
            start_date=timezone.now().date(), closed=timezone.now(), creator=self.admin_user
        )

        self.client.force_authenticate(user=self.member_user)
        res = self.client.get(f'/api/v1/version/?project__slug={self.public_ws.slug}')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        results = res.data.get('results', res.data)
        ver_data = next((v for v in results if v['pk'] == ver.pk), None)
        self.assertIsNotNone(ver_data)
        self.assertEqual(ver_data['total_num'], 2)
        self.assertEqual(ver_data['open_num'], 1)
        self.assertEqual(ver_data['closed_num'], 1)
        self.assertEqual(ver_data['done_ratio'], 50.0)

    def test_8_issue_create_without_status_and_news_push_hq_type(self):
        """8. status 생략 업무 생성 시 tracker.default_status 폴백 및 send_news_push_task type='1' 참조 검증"""
        from work.tasks import send_news_push_task
        self.client.force_authenticate(user=self.admin_user)

        res = self.client.post('/api/v1/issue/', {
            'project': self.public_ws.slug,
            'tracker': self.tracker_bug.pk,
            'priority': self.priority.pk,
            'subject': '상태 생략 생성 업무',
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res.data['status']['pk'], self.status_open.pk)

        hq_private_ws = IssueProject.objects.create(
            company=self.company, name='본사 비공개 워크스페이스', slug='hq-private-ws',
            type='1', is_public=False, creator=self.admin_user
        )
        hq_member = Member.objects.create(user=self.member_user, project=hq_private_ws)
        hq_member.roles.add(self.role_member)
        hq_news = News.objects.create(project=hq_private_ws, title='본사 공지', author=self.admin_user)
        with patch('work.tasks.send_push_notification') as mock_push:
            send_news_push_task(hq_news.pk)
            mock_push.assert_called_once()
            pushed_user_ids = set(mock_push.call_args.kwargs['user_ids'])
            self.assertIn(self.member_user.pk, pushed_user_ids)
            self.assertNotIn(self.outsider_user.pk, pushed_user_ids)

    def test_9_private_comment_rls_in_activity_log_and_search(self):
        """9. 비공개 댓글의 활동 로그(ActivityLogEntry) 은닉 및 private_comment_read 권한자 통합검색 허용 검증"""
        pub_issue = Issue.objects.create(
            project=self.public_ws, tracker=self.tracker_bug, status=self.status_open,
            priority=self.priority, subject='비공개댓글테스트업무',
            start_date=timezone.now().date(), creator=self.admin_user
        )
        priv_comment = IssueComment.objects.create(
            issue=pub_issue, content='기밀의견내용노출금지키워드', is_private=True, creator=self.admin_user
        )

        # 비인가 사용자(outsider)는 활동 로그 및 통합 검색에서 비공개 댓글을 볼 수 없어야 함
        self.client.force_authenticate(user=self.outsider_user)
        res_act = self.client.get('/api/v1/act-entry/?sort=2')
        self.assertEqual(res_act.status_code, status.HTTP_200_OK)
        act_items = res_act.data.get('results', res_act.data)
        self.assertFalse(any(item['target_id'] == priv_comment.pk for item in act_items))

        # private_comment_read 권한을 부여받은 멤버는 활동 로그와 통합 검색 모두에서 조회 가능해야 함
        perm_priv_comment, _ = Permission.objects.get_or_create(
            code='issue.private_comment_read', defaults={'name': '비공개 댓글 조회', 'module': 'issue'}
        )
        self.role_member.permissions.add(perm_priv_comment)
        self.client.force_authenticate(user=self.member_user)

        res_act_mem = self.client.get('/api/v1/act-entry/?sort=2')
        act_mem_items = res_act_mem.data.get('results', res_act_mem.data)
        self.assertTrue(any(item['target_id'] == priv_comment.pk for item in act_mem_items))

        res_search_mem = self.client.get('/api/v1/issue-search/run/?q=기밀의견내용노출금지키워드&t=comments')
        self.assertEqual(res_search_mem.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_search_mem.data['comments']), 1)

    def test_10_nested_private_issue_filtering_and_json_links_and_version_default_unset(self):
        """10. 중첩 시리얼라이저 비공개 업무 은닉, JSON 요청 링크 생성/수정/삭제, 버전 기본값 해제 검증"""
        ver = Version.objects.create(project=self.public_ws, name='v3.0')
        self.public_ws.default_version = ver
        self.public_ws.save()

        parent_issue = Issue.objects.create(
            project=self.public_ws, tracker=self.tracker_bug, status=self.status_open,
            priority=self.priority, subject='상위 공개 업무', fixed_version=ver,
            start_date=timezone.now().date(), creator=self.admin_user
        )
        priv_sub = Issue.objects.create(
            project=self.public_ws, tracker=self.tracker_bug, status=self.status_open,
            priority=self.priority, subject='하위 비공개 업무', parent=parent_issue,
            fixed_version=ver, is_private=True,
            start_date=timezone.now().date(), creator=self.admin_user
        )
        IssueRelation.objects.create(source=parent_issue, target=priv_sub, creator=self.admin_user)

        # 비인가 사용자(outsider) 조회 시 하위 비공개 업무 및 연결 업무, 버전 내 비공개 업무가 은닉되어야 함
        self.client.force_authenticate(user=self.outsider_user)
        res_parent = self.client.get(f'/api/v1/issue/{parent_issue.pk}/')
        self.assertEqual(res_parent.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_parent.data['sub_issues']), 0)
        self.assertEqual(len(res_parent.data['outgoing_relations']), 0)

        res_ver = self.client.get(f'/api/v1/version/{ver.pk}/')
        self.assertEqual(res_ver.status_code, status.HTTP_200_OK)
        self.assertEqual(res_ver.data['total_num'], 1)
        self.assertFalse(any(i['pk'] == priv_sub.pk for i in res_ver.data['issues']))

        # JSON 요청으로 회의록 생성 시 newLinks 처리 및 버전 is_default=False 해제 검증
        self.client.force_authenticate(user=self.admin_user)
        res_meet = self.client.post('/api/v1/meeting/', {
            'project': self.public_ws.pk,
            'title': 'JSON 링크 회의',
            'newLinks': ['https://example.com/doc'],
            'newLinkNames': ['예시 문서']
        }, format='json')
        self.assertEqual(res_meet.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(res_meet.data['links']), 1)
        self.assertEqual(res_meet.data['links'][0]['link'], 'https://example.com/doc')

        res_ver_unset = self.client.patch(f'/api/v1/version/{ver.pk}/', {
            'is_default': False
        }, format='json')
        self.assertEqual(res_ver_unset.status_code, status.HTTP_200_OK)
        self.public_ws.refresh_from_db()
        self.assertIsNone(self.public_ws.default_version)

    def test_11_bookmark_subscription_rls_and_module_admin_rls(self):
        """11. 비인가/미존재 워크스페이스 북마크·구독 차단 및 ModuleAdmin 스태프 RLS 검증"""
        from django.test import RequestFactory
        from django.contrib.admin.sites import AdminSite
        from work.models import Module
        from work.admin.project import ModuleAdmin

        self.client.force_authenticate(user=self.outsider_user)

        # 비인가 비공개 워크스페이스 북마크 시도 -> 404 차단
        res_bm = self.client.post('/api/v1/project-bookmark/toggle/', {
            'project': self.private_ws.pk
        }, format='json')
        self.assertEqual(res_bm.status_code, status.HTTP_404_NOT_FOUND)

        # 비인가 비공개 워크스페이스 구독 일괄 업데이트 시도 -> 무시됨
        res_sub = self.client.post('/api/v1/project-subscription/bulk-update/', {
            'project_ids': [self.private_ws.pk, self.public_ws.pk]
        }, format='json')
        self.assertEqual(res_sub.status_code, status.HTTP_200_OK)
        sub_pids = [item['project'] for item in res_sub.data]
        self.assertIn(self.public_ws.pk, sub_pids)
        self.assertNotIn(self.private_ws.pk, sub_pids)

        # ModuleAdmin 스태프 RLS 검증
        mod_priv, _ = Module.objects.get_or_create(project=self.private_ws)
        mod_pub, _ = Module.objects.get_or_create(project=self.public_ws)
        staff_user = User.objects.create_user(
            username='mod_staff', email='mod_staff@test.com', password='pw', is_staff=True
        )
        rf = RequestFactory()
        req = rf.get('/admin/')
        req.user = staff_user
        mod_admin = ModuleAdmin(Module, AdminSite())
        mod_qs = mod_admin.get_queryset(req)
        self.assertIn(mod_pub, mod_qs)
        self.assertNotIn(mod_priv, mod_qs)


class WorkSecurityHardeningRegressionTests(APITestCase):
    """Phases 1-5 보안/무결성/XSS/LFI/AI/Admin 정밀 강화 회귀 테스트"""

    def setUp(self):
        self.patcher_meeting_mail = patch('work.services.work_services.MeetingService.send_meeting_mail')
        self.patcher_issue_mail = patch('work.services.work_services.IssueService.send_issue_mail')
        self.patcher_meeting_mail.start()
        self.patcher_issue_mail.start()

        self.admin = User.objects.create_superuser(
            username='sec_admin', email='sec_admin@test.com', password='pw'
        )
        self.manager = User.objects.create_user(
            username='sec_mgr', email='sec_mgr@test.com', password='pw', is_staff=True
        )
        self.member = User.objects.create_user(
            username='sec_mem', email='sec_mem@test.com', password='pw', is_staff=True
        )
        self.outsider = User.objects.create_user(
            username='sec_out', email='sec_out@test.com', password='pw', is_staff=True
        )
        self.company = Company.objects.create(name='Sec Company')
        self.other_company = Company.objects.create(name='Other Company')

        self.public_ws = IssueProject.objects.create(
            company=self.company, name='Public WS', slug='sec-pub', is_public=True, creator=self.admin
        )
        self.private_ws = IssueProject.objects.create(
            company=self.company, name='Private WS', slug='sec-priv', is_public=False, creator=self.admin
        )
        self.closed_ws = IssueProject.objects.create(
            company=self.company, name='Closed WS', slug='sec-closed', is_public=True, status='2', creator=self.admin
        )
        self.locked_ws = IssueProject.objects.create(
            company=self.company, name='Locked WS', slug='sec-locked', is_public=True, status='9', creator=self.admin
        )

        self.status_open = IssueStatus.objects.create(name='진행', creator=self.admin)
        self.status_closed = IssueStatus.objects.create(name='완료', closed=True, creator=self.admin)
        self.tracker = Tracker.objects.create(name='작업', default_status=self.status_open, creator=self.admin)
        self.tracker.projects.add(self.public_ws, self.private_ws, self.locked_ws)
        self.priority = CodeIssuePriority.objects.create(name='보통', creator=self.admin)

        perm_codes = [
            ('project.update', 'project'),
            ('project.member', 'project'),
            ('project.delete', 'project'),
            ('project.save_query', 'project'),
            ('issue.read', 'issue'),
            ('issue.create', 'issue'),
            ('issue.update', 'issue'),
            ('issue.delete', 'issue'),
            ('issue.comment_create', 'issue'),
            ('issue.comment_update', 'issue'),
            ('issue.private_comment_read', 'issue'),
            ('meeting.read', 'meeting'),
            ('meeting.create', 'meeting'),
            ('meeting.update', 'meeting'),
            ('news.read', 'news'),
            ('news.manage', 'news'),
            ('news.comment', 'news'),
        ]
        self.perms = {}
        for code, mod in perm_codes:
            self.perms[code], _ = Permission.objects.get_or_create(
                code=code, defaults={'name': code[:20], 'module': mod}
            )
        self.hq_perm, _ = Permission.objects.get_or_create(
            code='hr_work.secret', defaults={'name': 'HQ Secret', 'module': 'hr_work', 'is_for_hq': True, 'is_confidential': True}
        )

        self.role_mgr = Role.objects.create(name='SecMgr', creator=self.admin, issue_visible='ALL')
        self.role_mgr.permissions.set(self.perms.values())
        self.role_mem = Role.objects.create(name='SecMem', creator=self.admin, issue_visible='PUB')
        self.role_mem.permissions.set([
            self.perms['issue.read'], self.perms['issue.create'],
            self.perms['meeting.read'], self.perms['meeting.create'],
            self.perms['news.read'], self.perms['news.comment'],
            self.perms['project.save_query'],
        ])
        self.role_conf = Role.objects.create(
            name='ConfRole', category='ibs_hq_manage', is_confidential=True, creator=self.admin
        )
        self.role_conf.permissions.add(self.hq_perm)

        m1 = Member.objects.create(user=self.manager, project=self.public_ws)
        m1.roles.add(self.role_mgr)
        m2 = Member.objects.create(user=self.manager, project=self.private_ws)
        m2.roles.add(self.role_mgr)
        m3 = Member.objects.create(user=self.member, project=self.public_ws)
        m3.roles.add(self.role_mem)
        m4 = Member.objects.create(user=self.outsider, project=self.closed_ws)
        m4.roles.add(self.role_mgr)

    def tearDown(self):
        self.patcher_meeting_mail.stop()
        self.patcher_issue_mail.stop()

    def test_member_user_swap_and_readonly_viewsets_blocked(self):
        """역할 하이재킹(Member user_id 교체) 및 통계/로그 ViewSet 쓰기(405) 차단"""
        target_member = Member.objects.get(user=self.member, project=self.public_ws)
        self.client.force_authenticate(user=self.manager)
        res = self.client.patch(f'/api/v1/member/{target_member.pk}/', {
            'user_id': self.outsider.pk,
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        target_member.refresh_from_db()
        self.assertEqual(target_member.user_id, self.member.pk)

        # 동일 user_id 재전송은 허용
        res_same = self.client.patch(f'/api/v1/member/{target_member.pk}/', {
            'user_id': self.member.pk,
            'role_ids': [self.role_mem.pk],
        }, format='json')
        self.assertEqual(res_same.status_code, status.HTTP_200_OK)

        # ReadOnly ViewSets -> 405
        self.client.force_authenticate(user=self.admin)
        for endpoint in ('/api/v1/act-entry/', '/api/v1/log-entry/', '/api/v1/issue-by-tracker-summary/'):
            self.assertEqual(self.client.post(endpoint, {}, format='json').status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_project_type_company_escalation_and_destroy_archive(self):
        """일반 관리자의 type/company 변경 차단 및 이슈 보유 워크스페이스 삭제 시 보존/하위 미분리 검증"""
        child_ws = IssueProject.objects.create(
            company=self.company, name='Child WS', slug='sec-child',
            parent=self.public_ws, is_public=True, creator=self.admin
        )
        Issue.objects.create(
            project=self.public_ws, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='보존 업무', start_date=timezone.now().date(), creator=self.admin
        )

        self.client.force_authenticate(user=self.manager)
        res = self.client.patch(f'/api/v1/issue-project/{self.public_ws.slug}/', {
            'type': '1',
            'company': self.other_company.pk,
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

        res_del = self.client.delete(f'/api/v1/issue-project/{self.public_ws.slug}/')
        self.assertIn(res_del.status_code, (status.HTTP_200_OK, status.HTTP_204_NO_CONTENT))
        self.public_ws.refresh_from_db()
        child_ws.refresh_from_db()
        self.assertEqual(self.public_ws.status, '9')
        self.assertEqual(child_ws.parent_id, self.public_ws.pk)

    def test_decoy_project_key_spoofing_blocked(self):
        """미끼 'project' 키를 이용한 권한 우회 차단 (IssueComment, NewsComment, MeetingFile)"""
        from work.models.inform import News
        priv_issue = Issue.objects.create(
            project=self.private_ws, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='비공개 업무', start_date=timezone.now().date(), creator=self.admin
        )
        priv_news = News.objects.create(project=self.private_ws, title='비공개 공지', author=self.admin)

        self.client.force_authenticate(user=self.member)
        res_ic = self.client.post('/api/v1/issue-comment/', {
            'project': self.public_ws.slug,
            'issue': priv_issue.pk,
            'content': '스푸핑 댓글',
        }, format='json')
        self.assertEqual(res_ic.status_code, status.HTTP_403_FORBIDDEN)

        res_nc = self.client.post('/api/v1/news-comment/', {
            'project': self.public_ws.slug,
            'news': priv_news.pk,
            'content': '스푸핑 공지 댓글',
        }, format='json')
        self.assertEqual(res_nc.status_code, status.HTTP_403_FORBIDDEN)

    def test_markdown_xss_pdf_lfi_and_meeting_pdf_rls(self):
        """마크다운 XSS/img 차단, PDF MEDIA_ROOT LFI 차단, 회의 PDF 비공개 업무/퇴사자 차단"""
        from django.conf import settings
        from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
        from django.test import RequestFactory
        from _pdf.mixins import PdfExportMixin
        from work.exports.pdf import PdfExportMeeting
        from work.templatetags.markdown_filters import markdown_filter

        raw_md = (
            '<script>alert(1)</script>'
            '<img src="file:///etc/passwd" onerror="alert(2)">'
            '[evil](javascript:alert(3)) '
            '[safe](https://example.com)'
        )
        rendered = str(markdown_filter(raw_md))
        self.assertNotIn('<script', rendered.lower())
        self.assertNotIn('<img', rendered.lower())
        self.assertNotIn('javascript:', rendered.lower())
        self.assertIn('href="https://example.com"', rendered)
        self.assertIn('rel="noopener noreferrer"', rendered)

        roots = PdfExportMixin._get_allowed_file_roots()
        media_root = getattr(settings, 'MEDIA_ROOT', None)
        if media_root:
            from pathlib import Path
            self.assertNotIn(Path(media_root).resolve(), roots)

        meeting = Meeting.objects.create(project=self.private_ws, title='비공개 회의', creator=self.admin)
        meeting.attendees.add(self.outsider)  # 권한 회수된 과거 참석자
        rf = RequestFactory()
        req = rf.get(f'/pdf/meeting/{meeting.pk}/')
        req.user = self.outsider
        with self.assertRaises(DjangoPermissionDenied):
            PdfExportMeeting().get(req, meeting.pk)

    def test_meeting_ai_security_header_redaction_and_cleanup(self):
        """AI 회의 요약: x-goog-api-key 헤더, 시크릿 마스킹, >20MB ACTIVE 폴링 및 files/files 중복 방지"""
        from unittest.mock import MagicMock
        from work.services import meeting_ai_service as ai

        with self.assertRaises(ValueError):
            ai._normalize_mime_type('text/html')
        with self.assertRaises(ValueError):
            ai._normalize_mime_type('audio/webm\r\nX-Injected: 1')

        redacted = ai._redact_secret('err key=SECRET123 and SECRET123', 'SECRET123')
        self.assertNotIn('SECRET123', redacted)
        self.assertEqual(ai._normalize_file_name('files/abc123'), 'files/abc123')
        self.assertEqual(ai._normalize_file_name('abc123'), 'files/abc123')

        from django.test import override_settings

        resp_upload = MagicMock(ok=True, status_code=200)
        resp_upload.json.return_value = {
            'file': {'uri': 'https://example/f', 'name': 'files/test123', 'state': 'PROCESSING'}
        }
        resp_active = MagicMock(ok=True, status_code=200)
        resp_active.json.return_value = {'state': 'ACTIVE'}
        resp_gen = MagicMock(ok=True, status_code=200)
        resp_gen.json.return_value = {
            'candidates': [{
                'content': {
                    'parts': [{
                        'text': '{"title":"T","category_name":"기타","agenda":"A","content":"C","decisions":"D","action_items":"X"}'
                    }]
                }
            }]
        }
        resp_del = MagicMock(ok=True, status_code=200)

        with override_settings(GEMINI_API_KEY='MY_KEY'), \
             patch('work.services.meeting_ai_service.requests.post', side_effect=[resp_upload, resp_gen]) as mock_post, \
             patch('work.services.meeting_ai_service.requests.get', return_value=resp_active) as mock_get, \
             patch('work.services.meeting_ai_service.requests.delete', return_value=resp_del) as mock_del:
            result = ai.summarize_meeting_audio(b'a' * (20 * 1024 * 1024 + 1), 'audio/webm')
            self.assertEqual(result['title'], 'T')
            self.assertTrue(mock_get.call_args.args[0].endswith('/v1beta/files/test123'))
            self.assertNotIn('MY_KEY', mock_get.call_args.args[0])
            self.assertTrue(mock_del.call_args.args[0].endswith('/v1beta/files/test123'))
            self.assertNotIn('files/files/', mock_del.call_args.args[0])
            self.assertNotIn('MY_KEY', mock_del.call_args.args[0])
            for call in mock_post.call_args_list:
                self.assertEqual(call.kwargs['headers']['x-goog-api-key'], 'MY_KEY')
            self.assertEqual(mock_get.call_args.kwargs['headers']['x-goog-api-key'], 'MY_KEY')
            self.assertEqual(mock_del.call_args.kwargs['headers']['x-goog-api-key'], 'MY_KEY')

        # ai_summarize는 meeting.create 보유 멤버에게 허용(빈 파일 요청이므로 400 반환, 403 아님)
        self.client.force_authenticate(user=self.member)
        res = self.client.post('/api/v1/meeting/ai-summarize/', {}, format='multipart')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_issue_rls_tracker_parent_comment_oracle_and_child_diff(self):
        """Tracker 은닉, 비공개 댓글 블라인드 오라클 차단, IssueList watchers/parent 마스킹, 하위 diff 미누출"""
        from work.models.issue import IssueComment

        # Tracker.projects에서 비공개/잠금 워크스페이스 제외
        self.client.force_authenticate(user=self.member)
        res_tr = self.client.get(f'/api/v1/tracker/{self.tracker.pk}/')
        self.assertEqual(res_tr.status_code, status.HTTP_200_OK)
        proj_ids = [p['pk'] if isinstance(p, dict) else p for p in res_tr.data.get('projects', [])]
        self.assertIn(self.public_ws.pk, proj_ids)
        self.assertNotIn(self.private_ws.pk, proj_ids)
        self.assertNotIn(self.locked_ws.pk, proj_ids)

        parent = Issue.objects.create(
            project=self.public_ws, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='공개 부모', start_date=timezone.now().date(), creator=self.admin
        )
        priv = Issue.objects.create(
            project=self.public_ws, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='비공개 업무', is_private=True,
            start_date=timezone.now().date(), creator=self.admin
        )
        priv.watchers.add(self.admin, self.member)
        IssueComment.objects.create(issue=parent, content='비밀키워드XYZ', is_private=True, creator=self.admin)

        # 비인가자 comment 필터 오라클 차단
        res_oracle = self.client.get('/api/v1/issue/?comment=비밀키워드XYZ')
        self.assertEqual(res_oracle.status_code, status.HTTP_200_OK)
        items = res_oracle.data.get('results', res_oracle.data)
        self.assertFalse(any(i['pk'] == parent.pk for i in items))

        # 자식 업무 description 변경 시 부모 로그에 diff 미복사
        child = Issue.objects.create(
            project=self.public_ws, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='하위 업무', parent=parent,
            description='초기 내용', start_date=timezone.now().date(), creator=self.admin
        )
        child.description = '변경된 기밀 내용'
        IssueService.track_changes(child)
        child.save()
        IssueService.log_and_notify(child, 'update', self.admin)
        parent_logs = IssueLogEntry.objects.filter(issue=parent, details__icontains=f'#{child.pk}')
        for log in parent_logs:
            self.assertEqual(log.diff, '')

        # 비공개 업무 watchers 마스킹 (비인가자가 creator/assigned 아닌 경우 list에서 비공개 업무 미노출)
        res_list = self.client.get(f'/api/v1/issue/?project__slug={self.public_ws.slug}')
        list_items = res_list.data.get('results', res_list.data)
        self.assertFalse(any(i['pk'] == priv.pk for i in list_items))

    def test_custom_query_owner_and_meeting_is_confirmed_readonly(self):
        """타인 비공개 CustomQuery 수정/삭제 차단 및 MeetingSerializer is_confirmed 직접 조작 방지"""
        from work.models.inform import CustomQuery

        q = CustomQuery.objects.create(
            name='내 비공개 쿼리', target_type='issue', user=self.manager, project=self.public_ws,
            is_public=False, filters={'status': 'open'}
        )
        self.client.force_authenticate(user=self.member)
        self.assertIn(
            self.client.patch(f'/api/v1/custom-query/{q.pk}/', {'name': '탈취'}, format='json').status_code,
            (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND),
        )
        self.assertIn(
            self.client.delete(f'/api/v1/custom-query/{q.pk}/').status_code,
            (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND),
        )

        # is_confirmed는 read_only이므로 생성 시 True 전달해도 False로 저장
        res_m = self.client.post('/api/v1/meeting/', {
            'project': self.public_ws.pk,
            'title': '확정 우회 테스트',
            'status': '2',
            'is_confirmed': True,
        }, format='json')
        self.assertEqual(res_m.status_code, status.HTTP_201_CREATED)
        self.assertFalse(res_m.data['is_confirmed'])

    def test_private_issue_mail_task_excludes_unauthorized_watchers(self):
        """send_issue_mail_task 실제 템플릿 렌더링 및 비공개 업무 비인가 watcher 제외 검증"""
        from work.tasks import send_issue_mail_task

        priv = Issue.objects.create(
            project=self.public_ws, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='비공개 메일 테스트', is_private=True,
            start_date=timezone.now().date(), creator=self.admin
        )
        priv.watchers.add(self.manager, self.outsider)

        with patch('work.tasks.send_mail') as mock_send_mail:
            send_issue_mail_task(priv.pk, self.admin.pk, 'progress')
            self.assertTrue(mock_send_mail.called)
            recipient_list = mock_send_mail.call_args.kwargs.get('recipient_list') or mock_send_mail.call_args.args[3]
            self.assertIn(self.manager.email, recipient_list)
            self.assertNotIn(self.outsider.email, recipient_list)

    def test_django_admin_security_isolation(self):
        """Django Admin: 보안격리 Role/Permission 은닉, MemberAdmin 보호, IssueCommentInline/CustomQuery 격리, 로그 불변, 닫힘/잠금 차단"""
        from django.contrib.admin.sites import AdminSite
        from django.test import RequestFactory
        from work.admin.inform import CustomQueryAdmin
        from work.admin.issue import IssueCommentInline
        from work.admin.logging import ActivityLogEntryAdmin, IssueLogEntryAdmin
        from work.admin.meeting import MeetingAdmin
        from work.admin.project import MemberAdmin, PermissionAdmin, RoleAdmin
        from work.models.inform import CustomQuery
        from work.models.issue import IssueComment

        site = AdminSite()
        rf = RequestFactory()
        req = rf.get('/admin/')
        req.user = self.manager

        # RoleAdmin / PermissionAdmin
        role_admin = RoleAdmin(Role, site)
        perm_admin = PermissionAdmin(Permission, site)
        self.assertNotIn(self.role_conf, role_admin.get_queryset(req))
        self.assertNotIn('is_confidential', role_admin.list_editable)
        self.assertFalse(role_admin.has_change_permission(req, self.role_mgr))
        self.assertNotIn(self.hq_perm, perm_admin.get_queryset(req))
        self.assertNotIn('is_confidential', perm_admin.list_editable)

        # MemberAdmin: confidential 멤버 은닉 & list_editable 제거
        conf_member = Member.objects.create(user=self.outsider, project=self.public_ws)
        conf_member.roles.add(self.role_conf)
        mem_admin = MemberAdmin(Member, site)
        self.assertNotIn(conf_member, mem_admin.get_queryset(req))
        self.assertNotIn('project', getattr(mem_admin, 'list_editable', ()))

        # MeetingAdmin: is_confirmed list_editable 제거
        meet_admin = MeetingAdmin(Meeting, site)
        self.assertNotIn('is_confirmed', meet_admin.list_editable)

        # IssueCommentInline: 비공개 댓글 필터링
        pub_issue = Issue.objects.create(
            project=self.public_ws, tracker=self.tracker, status=self.status_open,
            priority=self.priority, subject='인라인 테스트', start_date=timezone.now().date(), creator=self.admin
        )
        priv_c = IssueComment.objects.create(issue=pub_issue, content='비밀', is_private=True, creator=self.admin)
        req_out = rf.get('/admin/')
        req_out.user = self.outsider
        c_inline = IssueCommentInline(Issue, site)
        self.assertNotIn(priv_c, c_inline.get_queryset(req_out))

        # CustomQueryAdmin: 잠금 워크스페이스 공개 쿼리 은닉
        locked_q = CustomQuery.objects.create(
            name='잠금 공개 쿼리', target_type='issue', user=self.admin, project=self.locked_ws,
            is_public=True, filters={}
        )
        q_admin = CustomQueryAdmin(CustomQuery, site)
        self.assertNotIn(locked_q, q_admin.get_queryset(req))

        # Log Admins: 읽기 전용
        for cls, model in ((ActivityLogEntryAdmin, ActivityLogEntry), (IssueLogEntryAdmin, IssueLogEntry)):
            la = cls(model, site)
            self.assertFalse(la.has_add_permission(req))
            self.assertFalse(la.has_change_permission(req))
            self.assertFalse(la.has_delete_permission(req))




