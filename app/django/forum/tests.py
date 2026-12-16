from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from company.models import Company
from forum.models import Forum, PostCategory, Post, PostFile, PostImage, Comment, Tag
from work.models.project import IssueProject, Member, Role, Permission
from work.models.logging import ActivityLogEntry

User = get_user_model()


class ForumAppSecurityTests(TestCase):
    def setUp(self):
        self.client = APIClient()

        # 회사 및 사용자 생성
        self.company = Company.objects.create(name='테스트건설')
        self.admin_user = User.objects.create_superuser(
            username='admin_forum', email='admin@test.com', password='password123'
        )
        self.forum_manager = User.objects.create_user(
            username='manager_forum', email='manager@test.com', password='password123'
        )
        self.member_user = User.objects.create_user(
            username='member_forum', email='member@test.com', password='password123'
        )
        self.other_user = User.objects.create_user(
            username='other_forum', email='other@test.com', password='password123'
        )

        # 권한 및 역할 생성
        self.perm_read = Permission.objects.create(module='forum', code='forum.read', name='포럼 읽기')
        self.perm_create = Permission.objects.create(module='forum', code='forum.create', name='포럼 글쓰기')
        self.perm_update = Permission.objects.create(module='forum', code='forum.update', name='포럼 글수정')
        self.perm_delete = Permission.objects.create(module='forum', code='forum.delete', name='포럼 글삭제')
        self.perm_own_update = Permission.objects.create(module='forum', code='forum.own_update', name='본인 글수정')
        self.perm_own_delete = Permission.objects.create(module='forum', code='forum.own_delete', name='본인 글삭제')

        self.role_member = Role.objects.create(name='일반회원', creator=self.admin_user)
        self.role_member.permissions.add(self.perm_read, self.perm_create, self.perm_own_update, self.perm_own_delete)

        # 1. 비공개 프로젝트 워크스페이스
        self.private_project = IssueProject.objects.create(
            company=self.company,
            name='비공개 프로젝트',
            slug='private-proj',
            is_public=False,
            type='2',
            creator=self.admin_user
        )
        # 멤버 등록 (forum_manager, member_user 등록 / other_user는 미등록)
        m1 = Member.objects.create(project=self.private_project, user=self.forum_manager)
        m1.roles.add(self.role_member)
        m2 = Member.objects.create(project=self.private_project, user=self.member_user)
        m2.roles.add(self.role_member)

        # 2. 포럼 생성
        # (1) 일반 포럼
        self.general_forum = Forum.objects.create(
            project=self.private_project,
            name='자유게시판',
            manager_only=False
        )
        self.general_forum.manager.add(self.forum_manager)

        # (2) 관리자 전용 포럼
        self.notice_forum = Forum.objects.create(
            project=self.private_project,
            name='공지게시판 (관리자전용)',
            manager_only=True
        )
        self.notice_forum.manager.add(self.forum_manager)

        # 3. 게시글 생성
        # (A) 일반 게시글
        self.normal_post = Post.objects.create(
            forum=self.general_forum,
            title='일반 글 제목',
            content='일반 글 본문 내용입니다.',
            creator=self.member_user
        )

        # (B) 비밀글
        self.secret_post = Post.objects.create(
            forum=self.general_forum,
            title='비밀 글 제목',
            content='1급 기밀 본문 내용입니다.',
            is_secret=True,
            password='secret_password_123',
            creator=self.member_user
        )

        # (C) 블라인드글
        self.blind_post = Post.objects.create(
            forum=self.general_forum,
            title='블라인드 글 제목',
            content='유해 게시물 본문입니다.',
            is_blind=True,
            creator=self.member_user
        )

    def test_forum_project_isolation(self):
        """비공개 프로젝트 포럼 열람 격리 검증"""
        # 프로젝트 멤버(member_user)는 포럼 목록 조회 가능
        self.client.force_authenticate(user=self.member_user)
        res_member = self.client.get('/api/v1/forum/')
        self.assertEqual(res_member.status_code, status.HTTP_200_OK)
        forum_ids = [item.get('pk') or item.get('id') for item in res_member.data.get('results', res_member.data)]
        self.assertIn(self.general_forum.pk, forum_ids)

        # 프로젝트 비멤버(other_user)는 포럼 목록에서 제외
        self.client.force_authenticate(user=self.other_user)
        res_other = self.client.get('/api/v1/forum/')
        self.assertEqual(res_other.status_code, status.HTTP_200_OK)
        other_forum_ids = [item.get('pk') or item.get('id') for item in res_other.data.get('results', res_other.data)]
        self.assertNotIn(self.general_forum.pk, other_forum_ids)

    def test_manager_only_forum_write_restriction(self):
        """관리자 전용 포럼(manager_only=True) 작성 제한 검증"""
        # 일반 멤버가 공지게시판 작성 시도 시 차단
        self.client.force_authenticate(user=self.member_user)
        payload = {
            'forum': self.notice_forum.pk,
            'title': '일반 멤버의 공지 작성 시도',
            'content': '작성 실패해야 함'
        }
        res_fail = self.client.post('/api/v1/post/', payload, format='json')
        # ForumPermission에서 403 Forbidden 또는 Serializer validate에서 400 Bad Request
        self.assertIn(res_fail.status_code, [status.HTTP_400_BAD_REQUEST, status.HTTP_403_FORBIDDEN])

        # 포럼 매니저는 정상 작성 (201 Created)
        self.client.force_authenticate(user=self.forum_manager)
        payload_mgr = {
            'forum': self.notice_forum.pk,
            'title': '공지사항 안내',
            'content': '포럼 매니저의 정상 공지'
        }
        res_ok = self.client.post('/api/v1/post/', payload_mgr, format='json')
        self.assertEqual(res_ok.status_code, status.HTTP_201_CREATED)

    def test_secret_post_masking_and_authorization(self):
        """비밀글 본문 마스킹 및 패스워드 은닉 검증"""
        # 1. 제3자(다른 멤버)가 비밀글 조회 시 본문 마스킹
        # another_member를 워크스페이스에 추가
        another_member = User.objects.create_user(
            username='another_m', email='another@test.com', password='password123'
        )
        m = Member.objects.create(project=self.private_project, user=another_member)
        m.roles.add(self.role_member)

        self.client.force_authenticate(user=another_member)
        res_masked = self.client.get(f'/api/v1/post/{self.secret_post.pk}/')
        self.assertEqual(res_masked.status_code, status.HTTP_200_OK)
        self.assertEqual(res_masked.data['content'], '비밀글입니다.')
        # password 필드가 API 응답에 노출되지 않음
        self.assertNotIn('password', res_masked.data)

        # 2. 작성자 본인은 원본 본문 열람 가능
        self.client.force_authenticate(user=self.member_user)
        res_author = self.client.get(f'/api/v1/post/{self.secret_post.pk}/')
        self.assertEqual(res_author.status_code, status.HTTP_200_OK)
        self.assertEqual(res_author.data['content'], '1급 기밀 본문 내용입니다.')

        # 3. 포럼 매니저 및 Superuser도 원본 본문 열람 가능
        self.client.force_authenticate(user=self.forum_manager)
        res_mgr = self.client.get(f'/api/v1/post/{self.secret_post.pk}/')
        self.assertEqual(res_mgr.status_code, status.HTTP_200_OK)
        self.assertEqual(res_mgr.data['content'], '1급 기밀 본문 내용입니다.')

    def test_blind_post_masking(self):
        """블라인드 처리된 게시글 마스킹 검증"""
        # 일반 멤버 조회 시 마스킹
        self.client.force_authenticate(user=self.member_user)
        res_blind = self.client.get(f'/api/v1/post/{self.blind_post.pk}/')
        self.assertEqual(res_blind.status_code, status.HTTP_200_OK)
        self.assertEqual(res_blind.data['content'], '블라인드 처리된 게시물입니다.')

        # 관리자 조회 시 원문 확인 가능
        self.client.force_authenticate(user=self.admin_user)
        res_admin = self.client.get(f'/api/v1/post/{self.blind_post.pk}/')
        self.assertEqual(res_admin.status_code, status.HTTP_200_OK)
        self.assertEqual(res_admin.data['content'], '유해 게시물 본문입니다.')

    def test_post_modify_delete_permission(self):
        """게시글 수정/삭제 시 작성자 및 관리자 통제 검증"""
        # 제3자 사용자가 타인의 글 수정 시도 시 403 차단
        another_member = User.objects.create_user(
            username='third_party', email='third@test.com', password='password123'
        )
        m = Member.objects.create(project=self.private_project, user=another_member)
        m.roles.add(self.role_member)

        self.client.force_authenticate(user=another_member)
        res_modify_denied = self.client.patch(
            f'/api/v1/post/{self.normal_post.pk}/', {'title': '해킹된 제목'}
        )
        self.assertEqual(res_modify_denied.status_code, status.HTTP_403_FORBIDDEN)

        # 작성자 본인은 정상 수정 가능 (200 OK)
        self.client.force_authenticate(user=self.member_user)
        res_modify_ok = self.client.patch(
            f'/api/v1/post/{self.normal_post.pk}/', {'title': '작성자가 수정한 제목'}
        )
        self.assertEqual(res_modify_ok.status_code, status.HTTP_200_OK)
        self.normal_post.refresh_from_db()
        self.assertEqual(self.normal_post.title, '작성자가 수정한 제목')

    def test_post_trash_workspace_security(self):
        """휴지통(PostInTrashViewSet) 워크스페이스 권한 격리 검증"""
        # 일반 글을 소프트 삭제 처리
        self.normal_post.delete()
        self.normal_post.refresh_from_db()
        self.assertIsNotNone(self.normal_post.deleted)

        # 1. 비공개 워크스페이스에 속하지 않은 타 사용자 조회 시 미노출 (0건)
        self.client.force_authenticate(user=self.other_user)
        res_other = self.client.get('/api/v1/post-trash-can/')
        self.assertEqual(res_other.status_code, status.HTTP_200_OK)
        trash_ids = [item['pk'] for item in res_other.data.get('results', res_other.data)]
        self.assertNotIn(self.normal_post.pk, trash_ids)

        # 2. 해당 워크스페이스 멤버 조회 시 삭제된 글 노출
        self.client.force_authenticate(user=self.member_user)
        res_member = self.client.get('/api/v1/post-trash-can/')
        self.assertEqual(res_member.status_code, status.HTTP_200_OK)
        member_trash_ids = [item['pk'] for item in res_member.data.get('results', res_member.data)]
        self.assertIn(self.normal_post.pk, member_trash_ids)

    def test_copy_post_idor_blocked_and_allowed(self):
        """[H-1] 타 비공개 프로젝트 글 복사 시도 시 IDOR 차단(404) 및 권한 있는 글 복사(201) 검증"""
        # 1. 권한 없는 사용자(other_user)가 비공개 프로젝트 글 복사 시도 -> 404 차단
        self.client.force_authenticate(user=self.other_user)
        payload = {'forum': self.general_forum.pk}
        res_denied = self.client.post(f'/api/v1/post/{self.normal_post.pk}/copy/', payload, format='json')
        self.assertEqual(res_denied.status_code, status.HTTP_404_NOT_FOUND)

        # 2. 권한 있는 프로젝트 멤버(member_user)가 복사 시도 -> 201 Created
        self.client.force_authenticate(user=self.member_user)
        res_ok = self.client.post(f'/api/v1/post/{self.normal_post.pk}/copy/', payload, format='json')
        self.assertEqual(res_ok.status_code, status.HTTP_201_CREATED)
        self.assertIn('복사됨', res_ok.data['content'])

    def test_post_trash_permanent_delete(self):
        """[H-2] 휴지통에서 영구 삭제(DELETE) 시 실제 DB 레코드가 완전히 삭제되는지 검증"""
        # 글 삭제 (소프트 삭제)
        self.normal_post.delete()
        post_pk = self.normal_post.pk
        self.assertFalse(Post.objects.filter(pk=post_pk).exists())
        self.assertTrue(Post.all_objects.filter(pk=post_pk).exists())

        # 관리자 계정으로 휴지통에서 영구 삭제 실행
        self.client.force_authenticate(user=self.admin_user)
        res_del = self.client.delete(f'/api/v1/post-trash-can/{post_pk}/')
        self.assertEqual(res_del.status_code, status.HTTP_204_NO_CONTENT)

        # 실제 DB에서 완전히 삭제되었는지 검증 (소프트 삭제가 아니라 영구 삭제)
        self.assertFalse(Post.all_objects.filter(pk=post_pk).exists())

    def test_forum_admin_query_optimization(self):
        """[M-2] ForumAdmin, PostAdmin, CommentAdmin의 list_select_related 적용으로 외래키 추가 쿼리 0건 검증"""
        from django.contrib.admin.sites import AdminSite
        from django.test import RequestFactory
        from forum.admin import ForumAdmin, PostAdmin, CommentAdmin
        from forum.models import Comment

        factory = RequestFactory()
        req = factory.get('/admin/')
        req.user = self.admin_user

        # 1. ForumAdmin
        forum_admin = ForumAdmin(Forum, AdminSite())
        f_qs = list(forum_admin.get_queryset(req).filter(pk=self.general_forum.pk))
        self.assertEqual(len(f_qs), 1)
        with self.assertNumQueries(0):
            item = f_qs[0]
            _ = item.project.name

        # 2. PostAdmin
        post_admin = PostAdmin(Post, AdminSite())
        p_qs = list(post_admin.get_queryset(req).filter(pk=self.secret_post.pk))
        self.assertEqual(len(p_qs), 1)
        with self.assertNumQueries(0):
            item = p_qs[0]
            _ = item.forum.name
            _ = item.creator.username

        # 3. CommentAdmin
        comment = Comment.objects.create(
            post=self.secret_post,
            content='비밀글에 달린 댓글',
            creator=self.member_user
        )
        comm_admin = CommentAdmin(Comment, AdminSite())
        c_qs = list(comm_admin.get_queryset(req).filter(pk=comment.pk))
        self.assertEqual(len(c_qs), 1)
        with self.assertNumQueries(0):
            item = c_qs[0]
            _ = item.post.title
            _ = item.creator.username

    def test_like_blame_delete_method_blocked(self):
        """[Security] Like/Blame 뷰셋에서 DELETE 메서드 호출 시 405 Method Not Allowed 차단 검증"""
        self.client.force_authenticate(user=self.member_user)
        # 1. Post Like DELETE 차단
        res_post_like_del = self.client.delete(f'/api/v1/post-like/{self.normal_post.pk}/')
        self.assertEqual(res_post_like_del.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        # 글이 여전히 존재하는지 확인
        self.assertTrue(Post.objects.filter(pk=self.normal_post.pk).exists())

        # 2. Comment Like DELETE 차단
        comment = Comment.objects.create(
            post=self.normal_post, content='테스트 댓글', creator=self.member_user
        )
        res_cmt_like_del = self.client.delete(f'/api/v1/comment-like/{comment.pk}/')
        self.assertEqual(res_cmt_like_del.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertTrue(Comment.objects.filter(pk=comment.pk).exists())

    def test_secret_post_file_and_image_isolation(self):
        """[Security] 비밀글 첨부파일/이미지에 대한 비인가 열람(RLS 우회) 차단 검증"""
        from django.core.files.uploadedfile import SimpleUploadedFile
        test_file = SimpleUploadedFile("secret_file.pdf", b"confidential content", content_type="application/pdf")
        post_file = PostFile.objects.create(post=self.secret_post, file=test_file, file_name="secret_file.pdf")

        # 1. 워크스페이스 타 멤버(another_m)가 비밀글의 파일 직접 조회 시도 -> 빈 목록 혹은 404
        another_member = User.objects.create_user(
            username='file_intruder', email='intruder@test.com', password='password123'
        )
        m = Member.objects.create(project=self.private_project, user=another_member)
        m.roles.add(self.role_member)

        self.client.force_authenticate(user=another_member)
        res_list = self.client.get(f'/api/v1/post-file/?post={self.secret_post.pk}')
        self.assertEqual(res_list.status_code, status.HTTP_200_OK)
        file_ids = [item['pk'] for item in res_list.data.get('results', res_list.data)]
        self.assertNotIn(post_file.pk, file_ids)

        res_detail = self.client.get(f'/api/v1/post-file/{post_file.pk}/')
        self.assertEqual(res_detail.status_code, status.HTTP_404_NOT_FOUND)

        # 2. 작성자 본인은 정상 조회 가능
        self.client.force_authenticate(user=self.member_user)
        res_author = self.client.get(f'/api/v1/post-file/{post_file.pk}/')
        self.assertEqual(res_author.status_code, status.HTTP_200_OK)

        # 3. 포럼 매니저도 정상 조회 가능
        self.client.force_authenticate(user=self.forum_manager)
        res_mgr = self.client.get(f'/api/v1/post-file/{post_file.pk}/')
        self.assertEqual(res_mgr.status_code, status.HTTP_200_OK)

    def test_secret_comment_masking_and_authorization(self):
        """[Security] 비밀 댓글(secret=True) 본문 마스킹 및 IP/기기 정보 은닉 검증"""
        secret_comment = Comment.objects.create(
            post=self.normal_post,
            content='비밀 댓글 기밀 내용입니다.',
            secret=True,
            ip='192.168.1.100',
            device='Mozilla/5.0 Test',
            creator=self.member_user
        )

        another_member = User.objects.create_user(
            username='comment_reader', email='reader@test.com', password='password123'
        )
        m = Member.objects.create(project=self.private_project, user=another_member)
        m.roles.add(self.role_member)

        # 1. 제3자 일반 멤버가 비밀 댓글 조회 시 마스킹 및 IP/device 비노출
        self.client.force_authenticate(user=another_member)
        res_masked = self.client.get(f'/api/v1/comment/{secret_comment.pk}/')
        self.assertEqual(res_masked.status_code, status.HTTP_200_OK)
        self.assertEqual(res_masked.data['content'], '비밀 댓글입니다.')
        self.assertNotIn('ip', res_masked.data)
        self.assertNotIn('device', res_masked.data)

        # 2. 댓글 작성자 본인은 원문 확인 가능
        self.client.force_authenticate(user=self.member_user)
        res_author = self.client.get(f'/api/v1/comment/{secret_comment.pk}/')
        self.assertEqual(res_author.status_code, status.HTTP_200_OK)
        self.assertEqual(res_author.data['content'], '비밀 댓글 기밀 내용입니다.')

        # 3. 포럼 매니저도 원문 확인 가능
        self.client.force_authenticate(user=self.forum_manager)
        res_mgr = self.client.get(f'/api/v1/comment/{secret_comment.pk}/')
        self.assertEqual(res_mgr.status_code, status.HTTP_200_OK)
        self.assertEqual(res_mgr.data['content'], '비밀 댓글 기밀 내용입니다.')

    def test_comments_on_secret_post_and_hide_comments_isolated(self):
        """[Security] 비밀글에 달린 댓글 및 댓글숨김(is_hide_comment) 글의 댓글 RLS 격리 검증"""
        # (1) 비밀글에 달린 댓글
        secret_post_comment = Comment.objects.create(
            post=self.secret_post, content='비밀글에 대한 코멘트', creator=self.member_user
        )
        # (2) 댓글숨김 설정된 글
        hide_post = Post.objects.create(
            forum=self.general_forum,
            title='댓글숨김 글',
            content='댓글을 숨긴 게시글',
            is_hide_comment=True,
            creator=self.member_user
        )
        hide_post_comment = Comment.objects.create(
            post=hide_post, content='숨겨진 댓글 내용', creator=self.member_user
        )

        another_member = User.objects.create_user(
            username='intruder_comment', email='intruder_c@test.com', password='password123'
        )
        m = Member.objects.create(project=self.private_project, user=another_member)
        m.roles.add(self.role_member)

        # 제3자 멤버는 비밀글/댓글숨김 글의 댓글 목록 조회 시 미노출 (0건)
        self.client.force_authenticate(user=another_member)
        res_secret_cmts = self.client.get(f'/api/v1/comment/?post={self.secret_post.pk}')
        self.assertEqual(len(res_secret_cmts.data.get('results', res_secret_cmts.data)), 0)

        res_hide_cmts = self.client.get(f'/api/v1/comment/?post={hide_post.pk}')
        self.assertEqual(len(res_hide_cmts.data.get('results', res_hide_cmts.data)), 0)

        # 작성자 본인은 조회 가능
        self.client.force_authenticate(user=self.member_user)
        res_author_secret = self.client.get(f'/api/v1/comment/?post={self.secret_post.pk}')
        self.assertEqual(len(res_author_secret.data.get('results', res_author_secret.data)), 1)

    def test_copy_post_cross_project_and_category_isolation(self):
        """[Security] 타 비공개 프로젝트 포럼으로의 게시글 무인가 복사 차단 및 카테고리 외래키 오염 방지 검증"""
        # 권한 없는 다른 비공개 프로젝트 및 포럼 생성
        other_project = IssueProject.objects.create(
            company=self.company, name='타사 프로젝트', slug='other-proj', is_public=False, type='2', creator=self.admin_user
        )
        other_forum = Forum.objects.create(project=other_project, name='타사 포럼')
        origin_category = PostCategory.objects.create(forum=self.general_forum, name='일반카테고리')
        self.normal_post.category = origin_category
        self.normal_post.save()

        # 1. 권한 없는 프로젝트 포럼으로 복사 시도 -> 403 Forbidden 차단
        self.client.force_authenticate(user=self.member_user)
        res_denied = self.client.post(
            f'/api/v1/post/{self.normal_post.pk}/copy/',
            {'forum': other_forum.pk},
            format='json'
        )
        self.assertEqual(res_denied.status_code, status.HTTP_403_FORBIDDEN)

        # 2. 동일 프로젝트 내 다른 포럼(notice_forum)으로 포럼매니저가 복사 시 원본 카테고리가 대상 포럼과 불일치하므로 None으로 정제
        self.client.force_authenticate(user=self.forum_manager)
        res_ok = self.client.post(
            f'/api/v1/post/{self.normal_post.pk}/copy/',
            {'forum': self.notice_forum.pk},
            format='json'
        )
        self.assertEqual(res_ok.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(res_ok.data['category'])

    def test_activity_log_secret_masked_and_soft_delete_cleanup(self):
        """[Privacy] 비밀/블라인드 글 활동 로그 미생성 및 사후 비밀전환/소프트 삭제 시 활동 로그 정리 검증"""
        # 1. 비밀글/블라인드 글은 최초 생성 시에도 ActivityLogEntry 미생성 (원본 제목 유출 차단)
        self.assertFalse(ActivityLogEntry.objects.filter(sort='6', target_id=self.secret_post.pk).exists())
        self.assertFalse(ActivityLogEntry.objects.filter(sort='6', target_id=self.blind_post.pk).exists())

        # 2. 일반 글 생성 시 활동 로그 생성 -> 비밀 전환/소프트 삭제 시 정리 확인
        self.assertTrue(ActivityLogEntry.objects.filter(sort='6', target_id=self.normal_post.pk).exists())
        self.normal_post.is_secret = True
        self.normal_post.save()
        self.assertFalse(ActivityLogEntry.objects.filter(sort='6', target_id=self.normal_post.pk).exists())

        normal_2 = Post.objects.create(
            forum=self.general_forum, title='삭제정리글', content='본문', creator=self.member_user
        )
        self.assertTrue(ActivityLogEntry.objects.filter(sort='6', target_id=normal_2.pk).exists())
        normal_2.delete()
        self.assertFalse(ActivityLogEntry.objects.filter(sort='6', target_id=normal_2.pk).exists())

    def test_tag_viewset_forum_project_isolation_and_permission(self):
        """[Quality] 신규 생성된 태그(게시물 미할당)의 프로젝트 멤버 열람 및 권한 일원화 검증"""
        tag = Tag.objects.create(forum=self.general_forum, name='신규태그')

        # 1. 프로젝트 멤버는 게시글이 연결되지 않은 태그도 정상 조회 가능
        self.client.force_authenticate(user=self.member_user)
        res_member = self.client.get('/api/v1/tag/')
        self.assertEqual(res_member.status_code, status.HTTP_200_OK)
        tag_ids = [item['pk'] for item in res_member.data.get('results', res_member.data)]
        self.assertIn(tag.pk, tag_ids)

        # 2. 프로젝트 비멤버는 조회 불가
        self.client.force_authenticate(user=self.other_user)
        res_other = self.client.get('/api/v1/tag/')
        self.assertEqual(res_other.status_code, status.HTTP_200_OK)
        other_tag_ids = [item['pk'] for item in res_other.data.get('results', res_other.data)]
        self.assertNotIn(tag.pk, other_tag_ids)

    def test_secret_and_blind_post_copy_blocked(self):
        """제3자 멤버가 비밀글 또는 블라인드 글을 복사(/copy/)하여 원문을 탈취하려는 시도 403 차단 검증"""
        another_member = User.objects.create_user(
            username='copy_intruder', email='copy_in@test.com', password='password123'
        )
        m = Member.objects.create(project=self.private_project, user=another_member)
        m.roles.add(self.role_member)

        self.client.force_authenticate(user=another_member)
        # 1. 제3자의 비밀글 복사 시도 -> 403 Forbidden
        res_secret = self.client.post(
            f'/api/v1/post/{self.secret_post.pk}/copy/',
            {'forum': self.general_forum.pk},
            format='json',
        )
        self.assertEqual(res_secret.status_code, status.HTTP_403_FORBIDDEN)

        # 2. 일반 멤버의 블라인드 글 복사 시도 -> 403 Forbidden
        res_blind = self.client.post(
            f'/api/v1/post/{self.blind_post.pk}/copy/',
            {'forum': self.general_forum.pk},
            format='json',
        )
        self.assertEqual(res_blind.status_code, status.HTTP_403_FORBIDDEN)

        # 3. 비밀글 작성자 본인은 복사 가능 -> 201 Created
        self.client.force_authenticate(user=self.member_user)
        res_author = self.client.post(
            f'/api/v1/post/{self.secret_post.pk}/copy/',
            {'forum': self.general_forum.pk},
            format='json',
        )
        self.assertEqual(res_author.status_code, status.HTTP_201_CREATED)

    def test_post_trash_masking_and_restore_restrictions(self):
        """휴지통 내 비밀글 마스킹, POST 직접 생성 405 차단 및 작성자/관리자 외 복원/영구삭제 403 차단 검증"""
        self.secret_post.delete()

        another_member = User.objects.create_user(
            username='trash_intruder', email='trash_in@test.com', password='password123'
        )
        m = Member.objects.create(project=self.private_project, user=another_member)
        m.roles.add(self.role_member)

        # 1. 휴지통 직접 생성(POST) -> 405 Method Not Allowed
        self.client.force_authenticate(user=self.admin_user)
        res_create = self.client.post('/api/v1/post-trash-can/', {'title': '불법생성'}, format='json')
        self.assertEqual(res_create.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

        # 2. 제3자 멤버가 휴지통 목록 조회 시 타인 삭제글 비노출 및 복원/영구삭제 403/404 차단
        self.client.force_authenticate(user=another_member)
        res_list = self.client.get('/api/v1/post-trash-can/')
        self.assertEqual(res_list.status_code, status.HTTP_200_OK)
        items = res_list.data.get('results', res_list.data)
        secret_item = next((i for i in items if i['pk'] == self.secret_post.pk), None)
        self.assertIsNone(secret_item)

        res_restore_denied = self.client.patch(f'/api/v1/post-trash-can/{self.secret_post.pk}/', {}, format='json')
        self.assertIn(res_restore_denied.status_code, [status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND])

        res_del_denied = self.client.delete(f'/api/v1/post-trash-can/{self.secret_post.pk}/')
        self.assertIn(res_del_denied.status_code, [status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND])

        # 3. 작성자 본인은 복원 가능 -> 200 OK
        self.client.force_authenticate(user=self.member_user)
        res_restore_ok = self.client.patch(f'/api/v1/post-trash-can/{self.secret_post.pk}/', {}, format='json')
        self.assertEqual(res_restore_ok.status_code, status.HTTP_200_OK)
        self.secret_post.refresh_from_db()
        self.assertIsNone(self.secret_post.deleted)

    def test_comment_creation_validations_and_device_fallback(self):
        """User-Agent 없는 댓글 생성/수정 정상 동작, 비밀글 제3자 댓글 차단 및 교차 게시글 대댓글 오염 차단 검증"""
        another_member = User.objects.create_user(
            username='cmt_tester', email='cmt_t@test.com', password='password123'
        )
        m = Member.objects.create(project=self.private_project, user=another_member)
        m.roles.add(self.role_member)

        other_post = Post.objects.create(
            forum=self.general_forum,
            title='다른 게시글',
            content='본문',
            creator=self.member_user,
        )
        other_comment = Comment.objects.create(
            post=other_post,
            content='다른 글의 댓글',
            creator=self.member_user,
        )

        self.client.force_authenticate(user=another_member)
        # 1. 제3자가 비밀글에 댓글 작성 시도 -> 400 Bad Request
        res_secret_cmt = self.client.post(
            '/api/v1/comment/',
            {'post': self.secret_post.pk, 'content': '비밀글 침투 댓글'},
            format='json',
        )
        self.assertEqual(res_secret_cmt.status_code, status.HTTP_400_BAD_REQUEST)

        # 2. 타 게시글의 댓글을 parent로 지정해 대댓글 작성 시도 -> 400 Bad Request
        res_cross_parent = self.client.post(
            '/api/v1/comment/',
            {'post': self.normal_post.pk, 'parent': other_comment.pk, 'content': '교차 대댓글'},
            format='json',
        )
        self.assertEqual(res_cross_parent.status_code, status.HTTP_400_BAD_REQUEST)

        # 3. 일반 글에 정상 댓글 생성 및 수정 (HTTP_USER_AGENT 미전달 시에도 500 에러 없이 201/200)
        res_ok = self.client.post(
            '/api/v1/comment/',
            {'post': self.normal_post.pk, 'content': '정상 댓글'},
            format='json',
        )
        self.assertEqual(res_ok.status_code, status.HTTP_201_CREATED)
        cmt_pk = res_ok.data['pk']

        res_patch = self.client.patch(
            f'/api/v1/comment/{cmt_pk}/',
            {'content': '수정된 댓글'},
            format='json',
        )
        self.assertEqual(res_patch.status_code, status.HTTP_200_OK)

    def test_post_file_own_permissions_and_tag_cross_forum_validation(self):
        """본인 게시글 첨부파일 삭제(own_delete) 허용, 타인 게시글 첨부 차단 및 태그 교차 포럼 검증"""
        from django.core.files.uploadedfile import SimpleUploadedFile

        my_file = PostFile.objects.create(
            post=self.normal_post,
            file=SimpleUploadedFile("my.txt", b"hello"),
            file_name="my.txt",
        )

        another_member = User.objects.create_user(
            username='file_tester', email='ft@test.com', password='password123'
        )
        m = Member.objects.create(project=self.private_project, user=another_member)
        m.roles.add(self.role_member)

        # 1. 제3자(own_delete만 보유)가 타인 게시글 첨부파일 삭제 시도 -> 403 Forbidden
        self.client.force_authenticate(user=another_member)
        res_del_denied = self.client.delete(f'/api/v1/post-file/{my_file.pk}/')
        self.assertEqual(res_del_denied.status_code, status.HTTP_403_FORBIDDEN)

        # 2. 게시글 작성자 본인(member_user, own_delete 보유)은 첨부파일 삭제 가능 -> 204 No Content
        self.client.force_authenticate(user=self.member_user)
        res_del_ok = self.client.delete(f'/api/v1/post-file/{my_file.pk}/')
        self.assertEqual(res_del_ok.status_code, status.HTTP_204_NO_CONTENT)

        # 3. TagSerializer에서 타 포럼의 게시글 연결 시도 시 400 차단
        self.client.force_authenticate(user=self.admin_user)
        res_tag_cross = self.client.post(
            '/api/v1/tag/',
            {'forum': self.notice_forum.pk, 'name': '교차태그', 'post': [self.normal_post.pk]},
            format='json',
        )
        self.assertEqual(res_tag_cross.status_code, status.HTTP_400_BAD_REQUEST)

    def test_forum_model_clean_validations(self):
        """Forum/PostCategory/Comment 순환 참조 및 교차 소속 clean() 검증"""
        from django.core.exceptions import ValidationError

        # 1. Forum 순환 참조 (A -> B -> A)
        f_a = Forum.objects.create(project=self.private_project, name='상위포럼')
        f_b = Forum.objects.create(project=self.private_project, name='하위포럼', parent=f_a)
        f_a.parent = f_b
        with self.assertRaises(ValidationError):
            f_a.clean()

        # 2. PostCategory 타 포럼 상위 카테고리 지정 차단
        cat_general = PostCategory.objects.create(forum=self.general_forum, name='자유카테고리')
        cat_notice = PostCategory(forum=self.notice_forum, name='공지하위', parent=cat_general)
        with self.assertRaises(ValidationError):
            cat_notice.clean()

        # 3. Comment 타 게시글 상위 댓글 지정 차단
        post_2 = Post.objects.create(forum=self.general_forum, title='글2', content='내용', creator=self.member_user)
        cmt_1 = Comment.objects.create(post=self.normal_post, content='댓글1', creator=self.member_user)
        cmt_bad = Comment(post=post_2, parent=cmt_1, content='교차댓글', creator=self.member_user)
        with self.assertRaises(ValidationError):
            cmt_bad.clean()


class ForumDeepAuditRegressionTests(TestCase):
    """forum 앱 정밀감사(보안/권한/오라클/순환/스토리지/스크랩/Admin/연동) 회귀 테스트"""

    def setUp(self):
        from accounts.models import PostScrape, Profile
        self.client = APIClient()
        self.PostScrape = PostScrape
        self.Profile = Profile

        self.company = Company.objects.create(name='감사건설')
        self.superuser = User.objects.create_superuser(
            username='f_audit_super', email='fsuper@test.com', password='password123'
        )
        self.work_mgr = User.objects.create_user(
            username='f_audit_wm', email='fwm@test.com', password='password123', work_manager=True
        )
        self.member_a = User.objects.create_user(
            username='f_audit_a', email='fa@test.com', password='password123'
        )
        self.no_read_user = User.objects.create_user(
            username='f_audit_noread', email='fnr@test.com', password='password123'
        )
        self.outsider = User.objects.create_user(
            username='f_audit_out', email='fout@test.com', password='password123'
        )

        self.perm_read = Permission.objects.create(module='forum', code='forum.read', name='읽기')
        self.perm_create = Permission.objects.create(module='forum', code='forum.create', name='등록')
        self.perm_update = Permission.objects.create(module='forum', code='forum.update', name='수정')
        self.perm_own_update = Permission.objects.create(module='forum', code='forum.own_update', name='본인수정')
        self.perm_delete = Permission.objects.create(module='forum', code='forum.delete', name='삭제')
        self.perm_own_delete = Permission.objects.create(module='forum', code='forum.own_delete', name='본인삭제')
        self.perm_manage = Permission.objects.create(module='forum', code='forum.manage', name='관리')

        self.role_full = Role.objects.create(name='포럼풀', creator=self.superuser)
        self.role_full.permissions.add(
            self.perm_read, self.perm_create, self.perm_own_update, self.perm_own_delete, self.perm_manage
        )
        self.role_no_read = Role.objects.create(name='포럼읽기없음', creator=self.superuser)

        self.ws_pub = IssueProject.objects.create(
            company=self.company, name='공개WS', slug='f-pub-ws', is_public=True, type='2', creator=self.superuser
        )
        self.ws_priv = IssueProject.objects.create(
            company=self.company, name='비공개WS', slug='f-priv-ws', is_public=False, type='1', creator=self.superuser
        )
        self.ws_locked = IssueProject.objects.create(
            company=self.company, name='잠금WS', slug='f-lock-ws', is_public=False, type='2', status='9', creator=self.superuser
        )
        self.ws_parent = IssueProject.objects.create(
            company=self.company, name='상위WS', slug='f-parent-ws', is_public=False, type='2', creator=self.superuser
        )
        self.ws_child = IssueProject.objects.create(
            company=self.company, name='상속WS', slug='f-child-ws', is_public=False, type='2',
            parent=self.ws_parent, is_inherit_members=True, creator=self.superuser
        )

        Member.objects.create(project=self.ws_pub, user=self.member_a).roles.add(self.role_full)
        Member.objects.create(project=self.ws_priv, user=self.no_read_user).roles.add(self.role_no_read)
        Member.objects.create(project=self.ws_priv, user=self.outsider).roles.add(self.role_full)
        Member.objects.create(project=self.ws_parent, user=self.member_a).roles.add(self.role_full)

        self.forum_pub = Forum.objects.create(project=self.ws_pub, name='공개포럼')
        self.forum_priv = Forum.objects.create(project=self.ws_priv, name='본사비밀포럼')
        self.forum_locked = Forum.objects.create(project=self.ws_locked, name='잠금포럼')
        self.forum_child = Forum.objects.create(project=self.ws_child, name='상속포럼')

        self.post_pub = Post.objects.create(
            forum=self.forum_pub, title='공개글', content='공개본문', creator=self.member_a
        )
        self.post_priv = Post.objects.create(
            forum=self.forum_priv, title='비공개글제목', content='TopSecretTokenXYZ',
            is_secret=True, creator=self.outsider
        )
        self.post_blind = Post.objects.create(
            forum=self.forum_pub, title='블라인드비밀제목', content='HiddenModContent999',
            is_blind=True, creator=self.member_a
        )
        self.post_locked = Post.objects.create(
            forum=self.forum_locked, title='잠금글제목', content='LockedBody777', creator=self.outsider
        )

    def test_decoy_project_key_and_cross_workspace_reparenting_blocked(self):
        """미끼 project 키 스푸핑 POST 및 PATCH 부모 FK 이동 차단"""
        self.client.force_authenticate(user=self.member_a)
        # 1. project=공개WS, forum=비공개WS 미끼 POST 차단
        res_decoy_post = self.client.post('/api/v1/post/', {
            'project': self.ws_pub.slug,
            'forum': self.forum_priv.pk,
            'title': '침투',
            'content': '침투',
        }, format='json')
        self.assertEqual(res_decoy_post.status_code, status.HTTP_403_FORBIDDEN)

        # 2. project=공개WS, post=비공개글 댓글 POST 차단
        res_decoy_cmt = self.client.post('/api/v1/comment/', {
            'project': self.ws_pub.slug,
            'post': self.post_priv.pk,
            'content': '침투댓글',
        }, format='json')
        self.assertEqual(res_decoy_cmt.status_code, status.HTTP_403_FORBIDDEN)

        # 3. PATCH로 내 글의 forum을 비공개WS/잠금WS로 변경 시도 차단
        res_move = self.client.patch(f'/api/v1/post/{self.post_pub.pk}/', {
            'forum': self.forum_priv.pk,
        }, format='json')
        self.assertIn(res_move.status_code, (status.HTTP_400_BAD_REQUEST, status.HTTP_403_FORBIDDEN))

        # 4. PATCH로 Forum.project 변경 시도 차단
        res_move_forum = self.client.patch(f'/api/v1/forum/{self.forum_pub.pk}/', {
            'project': self.ws_priv.pk,
        }, format='json')
        self.assertEqual(res_move_forum.status_code, status.HTTP_400_BAD_REQUEST)

    def test_post_scrape_rls_search_oracle_and_profile_readonly(self):
        """PostScrape 비인가/비밀/블라인드/삭제 차단, user 스푸핑 차단, Profile M2M 읽기전용 검증"""
        self.client.force_authenticate(user=self.member_a)
        # 1. 타 비공개/블라인드/잠금 글 스크랩 차단
        for bad_post in (self.post_priv, self.post_blind, self.post_locked):
            res = self.client.post('/api/v1/post-scrape/', {'post': bad_post.pk}, format='json')
            self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

        # 2. 정상 글 스크랩 후 PATCH로 user 변조 시도해도 소유권 불변
        res_ok = self.client.post('/api/v1/post-scrape/', {'post': self.post_pub.pk, 'title': '내스크랩'}, format='json')
        self.assertEqual(res_ok.status_code, status.HTTP_201_CREATED)
        scrape_pk = res_ok.data['pk']
        self.client.patch(f'/api/v1/post-scrape/{scrape_pk}/', {'user': self.outsider.pk}, format='json')
        scrape_obj = self.PostScrape.objects.get(pk=scrape_pk)
        self.assertEqual(scrape_obj.user_id, self.member_a.pk)

        # 3. ProfileSerializer like_posts 초기화 우회 불가
        self.client.patch(f'/api/v1/post-like/{self.post_pub.pk}/', {}, format='json')
        profile, _ = self.Profile.objects.get_or_create(user=self.member_a)
        self.assertTrue(profile.like_posts.filter(pk=self.post_pub.pk).exists())
        self.client.patch(f'/api/v1/profile/{profile.pk}/', {'like_posts': []}, format='json')
        profile.refresh_from_db()
        self.assertTrue(profile.like_posts.filter(pk=self.post_pub.pk).exists())

    def test_mass_assignment_and_prev_next_search_oracle_blocked(self):
        """Post/Comment/File Mass Assignment 차단 및 prev_pk/search 오라클 차단"""
        self.client.force_authenticate(user=self.member_a)
        # 1. 본인 블라인드 글을 PATCH is_blind=False 로 해제 불가 + hit/like/deleted 조작 불가
        res_patch = self.client.patch(f'/api/v1/post/{self.post_blind.pk}/', {
            'is_blind': False,
            'is_notice': True,
            'hit': 9999,
            'like': 9999,
            'deleted': '2026-01-01T00:00:00Z',
        }, format='json')
        # member_a is neither superuser nor forum_manager -> blocked at permission/validation
        self.assertIn(res_patch.status_code, (status.HTTP_400_BAD_REQUEST, status.HTTP_403_FORBIDDEN))
        self.post_blind.refresh_from_db()
        self.assertTrue(self.post_blind.is_blind)

        # 2. 일반 글에서 is_notice=True / hit=9999 / is_blind=True 시도 차단
        res_normal_patch = self.client.patch(f'/api/v1/post/{self.post_pub.pk}/', {
            'is_notice': True,
            'hit': 9999,
            'deleted': '2026-01-01T00:00:00Z',
        }, format='json')
        self.assertEqual(res_normal_patch.status_code, status.HTTP_400_BAD_REQUEST)
        self.post_pub.refresh_from_db()
        self.assertIsNone(self.post_pub.deleted)
        self.assertEqual(self.post_pub.hit, 0)

        # 3. prev_pk / search 오라클 및 비정수 forum 파라미터 500 차단
        res_oracle = self.client.get(
            f'/api/v1/post/{self.post_pub.pk}/?forum={self.forum_priv.pk}&search=TopSecretTokenXYZ'
        )
        self.assertIn(res_oracle.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))

        res_blind_search = self.client.get('/api/v1/post/?search=HiddenModContent999')
        self.assertEqual(res_blind_search.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_blind_search.data.get('results', [])), 0)

        res_bad_qp = self.client.get(f'/api/v1/post/{self.post_pub.pk}/?category=notanint')
        self.assertIn(res_bad_qp.status_code, (status.HTTP_200_OK, status.HTTP_400_BAD_REQUEST))

    def test_comment_cycle_dos_blind_leak_and_storage_path_and_password_hash(self):
        """댓글 순환 참조 RecursionError 방지, 블라인드 글 댓글 격리, 파일 경로·해시 검증"""
        from django.core.exceptions import ValidationError as DjangoValidationError
        from django.core.files.uploadedfile import SimpleUploadedFile

        # 1. Comment 다단계 순환 참조 (A -> B -> A) API & ORM 차단
        cmt_a = Comment.objects.create(post=self.post_pub, content='A', creator=self.member_a)
        cmt_b = Comment.objects.create(post=self.post_pub, content='B', parent=cmt_a, creator=self.member_a)
        self.client.force_authenticate(user=self.member_a)
        res_cycle = self.client.patch(f'/api/v1/comment/{cmt_a.pk}/', {'parent': cmt_b.pk}, format='json')
        self.assertEqual(res_cycle.status_code, status.HTTP_400_BAD_REQUEST)
        cmt_a.parent = cmt_b
        with self.assertRaises(DjangoValidationError):
            cmt_a.save()

        # 2. 블라인드 게시글의 댓글 일반 멤버에게 비노출
        Comment.objects.create(post=self.post_blind, content='블라인드글댓글', creator=self.member_a)
        res_blind_cmts = self.client.get(f'/api/v1/comment/?post={self.post_blind.pk}')
        self.assertEqual(res_blind_cmts.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_blind_cmts.data.get('results', [])), 0)

        # 3. PostFile/PostImage 업로드 경로가 project.slug(f-pub-ws) 하위인지 및 위험 확장자 차단 확인
        res_xss = self.client.post('/api/v1/post-file/', {
            'post': self.post_pub.pk,
            'file': SimpleUploadedFile('xss.html', b'<script>alert(1)</script>', content_type='text/html'),
        }, format='multipart')
        self.assertEqual(res_xss.status_code, status.HTTP_400_BAD_REQUEST)

        res_ok_file = self.client.post('/api/v1/post-file/', {
            'post': self.post_pub.pk,
            'file': SimpleUploadedFile('report.txt', b'hello workspace', content_type='text/plain'),
        }, format='multipart')
        self.assertEqual(res_ok_file.status_code, status.HTTP_201_CREATED)
        pf = PostFile.objects.get(pk=res_ok_file.data['pk'])
        self.assertIn(f'projects/{self.ws_pub.slug}/forum/files/', pf.file.name)

        # 4. Post.password 자동 해시 저장 및 check_password 검증
        pw_post = Post.objects.create(
            forum=self.forum_pub, title='비번글', content='비밀', password='my_raw_password', creator=self.member_a
        )
        self.assertNotEqual(pw_post.password, 'my_raw_password')
        self.assertTrue(pw_post.check_password('my_raw_password'))
        self.assertFalse(pw_post.check_password('wrong_password'))

    def test_inherit_members_work_manager_hq_isolation_search_and_project_delete(self):
        """상속 멤버십, work_manager HQ 격리, Search/ActivityLog 격리, Post 존재 워크스페이스 잠금보관 검증"""
        # 1. 상속 멤버(member_a -> ws_child)는 ws_child 포럼 조회 가능
        self.client.force_authenticate(user=self.member_a)
        res_child = self.client.get(f'/api/v1/forum/?project__slug={self.ws_child.slug}')
        self.assertEqual(res_child.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_child.data.get('results', [])), 1)

        # 2. work_manager는 비소속 HQ(ws_priv) 및 forum.read 없는 no_read_user는 비공개 포럼 조회 불가
        self.client.force_authenticate(user=self.work_mgr)
        res_wm = self.client.get('/api/v1/post/')
        self.assertEqual(res_wm.status_code, status.HTTP_200_OK)
        wm_pks = [item['pk'] for item in res_wm.data.get('results', [])]
        self.assertNotIn(self.post_priv.pk, wm_pks)

        self.client.force_authenticate(user=self.no_read_user)
        res_nr = self.client.get('/api/v1/post/')
        self.assertEqual(res_nr.status_code, status.HTTP_200_OK)
        nr_pks = [item['pk'] for item in res_nr.data.get('results', [])]
        self.assertNotIn(self.post_priv.pk, nr_pks)

        # 3. SearchViewSet & ActivityLogEntryViewSet(sort='6') 기밀글 차단
        res_search = self.client.get('/api/v1/issue-search/?q=TopSecretTokenXYZ')
        self.assertEqual(res_search.status_code, status.HTTP_200_OK)
        self.assertEqual(res_search.data.get('posts', []), [])

        # 4. Post만 존재하는 워크스페이스 삭제 시 ProtectedError 500 대신 status='9' 잠금보관 처리
        ws_only_post = IssueProject.objects.create(
            company=self.company, name='포스트만있음', slug='f-only-post', type='2', creator=self.superuser
        )
        f_only = Forum.objects.create(project=ws_only_post, name='단독포럼')
        Post.objects.create(forum=f_only, title='보존글', content='본문', creator=self.member_a)

        self.client.force_authenticate(user=self.superuser)
        res_del_ws = self.client.delete(f'/api/v1/issue-project/{ws_only_post.slug}/')
        self.assertEqual(res_del_ws.status_code, status.HTTP_200_OK)
        ws_only_post.refresh_from_db()
        self.assertEqual(ws_only_post.status, '9')

    def test_admin_scoping_and_comment_inline_parent_isolation(self):
        """Django Admin 비슈퍼유저 스코핑, CommentInline parent 격리, PostResource 민감필드 제외 검증"""
        from django.contrib.admin.sites import AdminSite
        from django.test import RequestFactory
        from django.urls import resolve
        from forum.admin import PostAdmin, CommentAdmin, CommentInline, PostResource

        factory = RequestFactory()
        # 1. PostResource가 password/ip/device 제외
        self.assertNotIn('password', PostResource.fields)
        self.assertNotIn('ip', PostResource.fields)
        self.assertNotIn('device', PostResource.fields)

        # 2. work_manager는 Admin에서도 비소속 HQ 비밀글 조회 불가 & Import/Export 불가
        req_wm = factory.get('/admin/')
        req_wm.user = self.work_mgr
        post_admin = PostAdmin(Post, AdminSite())
        qs_wm = post_admin.get_queryset(req_wm)
        self.assertNotIn(self.post_priv, qs_wm)
        self.assertNotIn(self.post_blind, qs_wm)
        self.assertFalse(post_admin.has_export_permission(req_wm))
        self.assertFalse(post_admin.has_import_permission(req_wm))

        # 3. CommentInline parent queryset이 해당 Post의 댓글로만 제한됨
        req_change = factory.get(f'/admin/forum/post/{self.post_pub.pk}/change/')
        req_change.user = self.superuser
        req_change.resolver_match = type('RM', (), {'kwargs': {'object_id': str(self.post_pub.pk)}})()
        cmt_other_post = Comment.objects.create(post=self.post_priv, content='타글비밀댓글', secret=True, creator=self.outsider)
        cmt_pub = Comment.objects.create(post=self.post_pub, content='공개글댓글', creator=self.member_a)
        inline = CommentInline(Post, AdminSite())
        parent_field = Comment._meta.get_field('parent')
        formfield = inline.formfield_for_foreignkey(parent_field, req_change)
        self.assertIn(cmt_pub, formfield.queryset)
        self.assertNotIn(cmt_other_post, formfield.queryset)

        # 4. CommentAdmin 비슈퍼유저는 타인 비밀댓글/블라인드글 댓글 조회 불가
        cmt_admin = CommentAdmin(Comment, AdminSite())
        self.assertNotIn(cmt_other_post, cmt_admin.get_queryset(req_wm))

