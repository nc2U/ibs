from rest_framework import permissions

from apiV1.permissions._utils import _parse_bounded_int


def _get_view_model(view):
    qs = getattr(view, 'queryset', None)
    if qs is not None and hasattr(qs, 'model'):
        return qs.model
    return None


def _is_truthy(val) -> bool:
    if isinstance(val, str):
        return val.strip().lower() in ('true', '1', 'yes')
    return bool(val)


def _can_read_private_issue(user, issue_obj) -> bool:
    if not user or not user.is_authenticated or issue_obj is None:
        return False
    if user.is_superuser or getattr(user, 'work_manager', False):
        return True
    if issue_obj.creator_id == user.pk or issue_obj.assigned_to_id == user.pk:
        return True
    project = getattr(issue_obj, 'project', None)
    if not project:
        return False
    user_perms = project.get_user_permissions(user)
    role_attrs = project.get_user_role_attributes(user)
    if role_attrs.get('issue_visible') == 'ALL':
        return True
    return 'issue.private' in user_perms


class ProjectPermission(permissions.BasePermission):
    """
    프로젝트 slug를 기반으로 사용자의 권한을 체크하는 클래스
    모델별 권위 대상 외래키(authoritative key)를 우선 해석하여 미끼 'project' 키 스푸핑을 차단합니다.
    """

    @staticmethod
    def _lookup_issue_project(model_cls, raw_id, select_path, attr_chain, view):
        pk = _parse_bounded_int(raw_id)
        if pk is None:
            return None
        try:
            obj = model_cls.objects.select_related(*select_path).filter(pk=pk).first()
            if not obj:
                return None
            curr = obj
            for attr in attr_chain:
                curr = getattr(curr, attr, None)
                if curr is None:
                    return None
            request = getattr(view, 'request', None)
            if request and curr:
                request._cached_project = curr
            return curr.slug
        except Exception:
            return None

    @staticmethod
    def get_project_slug(view, *sources):
        slug = view.kwargs.get('slug')
        if slug:
            return slug

        model_cls = _get_view_model(view)
        model_name = model_cls.__name__ if model_cls is not None else ''

        from work.models.issue import Issue
        from work.models.meeting import Meeting
        from work.models.inform import News
        from forum.models import Post, Forum
        from docs.models import Document

        for source in sources:
            if not isinstance(source, dict):
                continue

            # 모델별 권위 FK 우선 해석 (미끼 'project' 키 스푸핑 차단)
            if model_name == 'Member' and source.get('slug'):
                return source.get('slug')

            if model_name in ('IssueComment', 'IssueFile') and source.get('issue'):
                found = ProjectPermission._lookup_issue_project(
                    Issue, source.get('issue'), ('project',), ('project',), view
                )
                if found:
                    return found
                return '__invalid__'

            if model_name == 'IssueRelation' and source.get('source'):
                found = ProjectPermission._lookup_issue_project(
                    Issue, source.get('source'), ('project',), ('project',), view
                )
                if found:
                    return found
                return '__invalid__'

            if model_name == 'MeetingFile' and source.get('meeting'):
                found = ProjectPermission._lookup_issue_project(
                    Meeting, source.get('meeting'), ('project',), ('project',), view
                )
                if found:
                    return found
                return '__invalid__'

            if model_name in ('NewsComment', 'NewsFile') and source.get('news'):
                found = ProjectPermission._lookup_issue_project(
                    News, source.get('news'), ('project',), ('project',), view
                )
                if found:
                    return found
                return '__invalid__'

            # 일반 프로젝트 식별자
            slug = (
                source.get('project')
                or source.get('project__slug')
                or source.get('slug')
                or source.get('issue_project')
                or source.get('parent_slug')
                or source.get('news__project__slug')
            )
            if slug:
                return slug

            # 역추적 폴백
            issue_id = source.get('issue') or source.get('source')
            if issue_id:
                found = ProjectPermission._lookup_issue_project(
                    Issue, issue_id, ('project',), ('project',), view
                )
                if found:
                    return found

            meeting_id = source.get('meeting')
            if meeting_id:
                found = ProjectPermission._lookup_issue_project(
                    Meeting, meeting_id, ('project',), ('project',), view
                )
                if found:
                    return found

            post_id = source.get('post')
            if post_id:
                found = ProjectPermission._lookup_issue_project(
                    Post, post_id, ('forum__project',), ('forum', 'project'), view
                )
                if found:
                    return found

            forum_id = source.get('forum')
            if forum_id:
                found = ProjectPermission._lookup_issue_project(
                    Forum, forum_id, ('project',), ('project',), view
                )
                if found:
                    return found

            news_id = source.get('news')
            if news_id:
                found = ProjectPermission._lookup_issue_project(
                    News, news_id, ('project',), ('project',), view
                )
                if found:
                    return found

            docs_id = source.get('docs')
            if docs_id:
                found = ProjectPermission._lookup_issue_project(
                    Document, docs_id, ('issue_project',), ('issue_project',), view
                )
                if found:
                    return found

            parent_id = source.get('parent')
            if parent_id:
                if view.__class__.__name__ == 'IssueProjectViewSet':
                    project = ProjectPermission.find_project(parent_id, getattr(view, 'request', None))
                    if project:
                        return project.slug
                else:
                    found = ProjectPermission._lookup_issue_project(
                        Issue, parent_id, ('project',), ('project',), view
                    )
                    if found:
                        return found
        return None

    @staticmethod
    def find_project(project_slug, request=None):
        if project_slug in (None, '', '__invalid__'):
            return None
        if request and hasattr(request, '_cached_project'):
            cached = request._cached_project
            if cached and (
                cached.slug == project_slug or cached.pk == project_slug or str(cached.pk) == str(project_slug)
            ):
                return cached

        from work.models.project import IssueProject

        parsed_pk = _parse_bounded_int(project_slug) if isinstance(project_slug, int) or (
            isinstance(project_slug, str) and project_slug.isdigit()
        ) else None
        if parsed_pk is not None:
            project = IssueProject.objects.filter(pk=parsed_pk).first()
        elif isinstance(project_slug, str) and project_slug.isdigit():
            # 초대형 정수 -> 존재하지 않음 처리 (OverflowError/DataError 500 방지)
            return None
        else:
            project = IssueProject.objects.filter(slug=project_slug).first()

        if request and project:
            request._cached_project = project
        return project

    @staticmethod
    def extract_project(obj):
        from work.models.project import IssueProject, Member

        if isinstance(obj, IssueProject):
            return obj
        if isinstance(obj, Member):
            return obj.project
        if hasattr(obj, 'project'):
            return obj.project
        if hasattr(obj, 'issue_project'):
            return obj.issue_project
        if hasattr(obj, 'source') and hasattr(obj.source, 'project'):
            return obj.source.project
        if hasattr(obj, 'issue') and hasattr(obj.issue, 'project'):
            return obj.issue.project
        if hasattr(obj, 'meeting') and hasattr(obj.meeting, 'project'):
            return obj.meeting.project
        if hasattr(obj, 'news') and hasattr(obj.news, 'project'):
            return obj.news.project
        # 게시판(Forum) 및 게시물 관련 프로젝트 매핑
        if hasattr(obj, 'forum') and hasattr(obj.forum, 'project'):
            return obj.forum.project
        if hasattr(obj, 'post') and hasattr(obj.post, 'forum') and hasattr(obj.post.forum, 'project'):
            return obj.post.forum.project
        # 문서(Document) 및 첨부물 관련 프로젝트 매핑
        if hasattr(obj, 'docs') and hasattr(obj.docs, 'issue_project'):
            return obj.docs.issue_project
        return None

    def has_permission(self, request, view):
        # 인증 여부 우선 체크
        if not request.user or not request.user.is_authenticated:
            return False

        # 잠금보관('9') 및 닫힘('2') 프로젝트 선제 차단 (슈퍼유저/관리자라도 제한)
        project_slug = self.get_project_slug(view, request.data, request.query_params)
        is_project_view = view.__class__.__name__ == 'IssueProjectViewSet'
        action = getattr(view, 'action', None)
        if project_slug == '__invalid__':
            return False
        if project_slug:
            project = self.find_project(project_slug, request)
            if project and project.status == '9':
                is_allowed_action = action in [
                    'retrieve', 'update', 'partial_update', 'toggle_lock', 'destroy'
                ]
                is_admin = request.user.is_superuser or getattr(request.user, 'work_manager', False)
                if not (is_project_view and is_allowed_action and is_admin):
                    return False
            if project and project.status == '2' and request.method not in permissions.SAFE_METHODS:
                allowed_closed_actions = ('toggle_close', 'toggle_lock', 'destroy')
                if not (is_project_view and action in allowed_closed_actions):
                    return False

        # 슈퍼유저/관리자 예외 처리
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return True

        # ai_summarize 커스텀 액션: 활성 워크스페이스에서 meeting.create 권한 보유 시 허용
        if action == 'ai_summarize':
            if project_slug:
                project = self.find_project(project_slug, request)
                if not project or project.status != '1':
                    return False
                return 'meeting.create' in project.get_user_permissions(request.user)
            from work.models.project import Member
            return Member.objects.filter(
                user=request.user,
                project__status='1',
                roles__permissions__code='meeting.create',
            ).exists()

        # create 액션의 경우, 선제 검증 필요
        if action == 'create':
            required_perm = getattr(view, 'required_permission', None)

            # 1. 최상위 프로젝트 생성인 경우 ('project.create') — 닫힘/잠금 워크스페이스 멤버십 제외
            if required_perm == 'project.create':
                from work.models.project import Member
                return Member.objects.filter(
                    user=request.user,
                    roles__permissions__code='project.create',
                ).exclude(project__status__in=('2', '9')).exists()

            # 2. 리소스 생성 시 프로젝트 식별자 추출 (하위 프로젝트, 회의록, 업무 등)
            project_slug = self.get_project_slug(view, request.data, request.query_params)

            if not project_slug or project_slug == '__invalid__':
                return False

            project = self.find_project(project_slug, request)

            if not project:
                return False

            # [잠금보관(9) 또는 닫힘(2) 프로젝트 제한]
            if project.status in ['2', '9']:
                return False

            user_perms = project.get_user_permissions(request.user)

            if not required_perm:
                return False
            if isinstance(required_perm, (tuple, list, set)):
                return any(perm in user_perms for perm in required_perm)
            return required_perm in user_perms

        # list 또는 커스텀 컬렉션 GET 액션에 대한 선제 검증
        if action == 'list' or (request.method in permissions.SAFE_METHODS and not getattr(view, 'detail', False)):
            project_slug = self.get_project_slug(view, request.query_params)

            if project_slug:
                project = self.find_project(project_slug, request)

                if not project:
                    return False

                # [잠금보관(9)] 프로젝트는 목록 조회조차 허용 안 함
                if project.status == '9':
                    return False

                if project.is_public:
                    return True

                user_perms = project.get_user_permissions(request.user)
                required_perm = getattr(view, 'required_permission', 'issue.read')
                if not required_perm:
                    return False
                if isinstance(required_perm, (tuple, list, set)):
                    return any(p in user_perms for p in required_perm)
                return required_perm in user_perms
            else:
                return True

        # 개별 객체 조회 및 수정/삭제 액션의 경우, has_object_permission으로 검증을 넘기기 위해 True 반환
        if action in ['retrieve', 'update', 'partial_update', 'destroy'] or getattr(view, 'detail', False):
            return True

        return False

    def has_object_permission(self, request, view, obj):
        project = self.extract_project(obj)

        # 글로벌 MeetingCategory(project=None): 읽기는 인증자 허용, 쓰기는 관리자만 허용
        if project is None:
            from work.models.meeting import MeetingCategory
            if isinstance(obj, MeetingCategory):
                if request.method in permissions.SAFE_METHODS:
                    return True
                return bool(request.user.is_superuser or getattr(request.user, 'work_manager', False))
            return False

        from work.models.project import IssueProject
        is_project_instance = isinstance(obj, IssueProject)
        action = getattr(view, 'action', None)

        if project:
            # [잠금보관(9)] 조회/수정 모두 차단 (슈퍼유저/관리자라도 프로젝트 자체 수정/조회/잠금해제 외에는 차단)
            if project.status == '9':
                is_allowed_action = action in [
                    'retrieve', 'update', 'partial_update', 'toggle_lock', 'destroy'
                ]
                is_admin = request.user.is_superuser or getattr(request.user, 'work_manager', False)
                if not (is_project_instance and is_allowed_action and is_admin):
                    return False

            # [닫힘(2)] 읽기 전용: toggle_close/toggle_lock/destroy 외 모든 쓰기 차단
            if project.status == '2' and request.method not in permissions.SAFE_METHODS:
                if not (is_project_instance and action in ('toggle_close', 'toggle_lock', 'destroy')):
                    return False

        # 슈퍼유저/관리자 예외 처리
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return True

        # 공개 프로젝트이고 단순 조회(SAFE_METHODS) 요청인 경우 즉시 허용 (목록/상세 조회 정합성 유지)
        if project.is_public and request.method in permissions.SAFE_METHODS:
            return True

        # 모델의 권한 계산 로직 사용
        user_perms = project.get_user_permissions(request.user)

        # View에서 정의한 '필요한 권한 코드'와 비교
        required_perm = getattr(view, 'required_permission', None)

        if not required_perm:
            # 설정되지 않았을 경우, 기본적으로 읽기 권한(read)만 허용하거나 접근 막기
            return request.method in permissions.SAFE_METHODS

        required_perms = (
            list(required_perm)
            if isinstance(required_perm, (tuple, list, set))
            else [required_perm]
        )

        for perm_code in required_perms:
            if perm_code in user_perms:
                return True

            # own_ 권한 확인 (작성자 본인 검증 등 세부 로직은 하위 Permission 클래스에서 처리)
            parts = perm_code.split('.')
            if len(parts) == 2:
                domain, action = parts
                if action in ['update', 'delete', 'private']:
                    if f"{domain}.own_{action}" in user_perms:
                        return True

                # comment_update -> comment_own_update 등 복합 액션 처리
                if '_' in action:
                    prefix, suffix = action.rsplit('_', 1)
                    if suffix in ['update', 'delete']:
                        if f"{domain}.{prefix}_own_{suffix}" in user_perms:
                            return True

        return False


class MeetingPermission(ProjectPermission):
    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        if view.action == 'create' and _get_view_model(view) is not None and _get_view_model(view).__name__ == 'MeetingFile':
            meeting_pk = _parse_bounded_int(request.data.get('meeting')) if isinstance(request.data, dict) else None
            if meeting_pk is None:
                return False
            from work.models.meeting import Meeting
            meeting_obj = Meeting.objects.select_related('project').filter(pk=meeting_pk).first()
            if not meeting_obj or meeting_obj.project.status in ('2', '9'):
                return False
            if meeting_obj.is_confirmed and not (
                request.user.is_superuser or getattr(request.user, 'work_manager', False)
            ):
                user_perms = meeting_obj.project.get_user_permissions(request.user)
                if 'meeting.edit_confirmed' not in user_perms:
                    return False
        return True

    def has_object_permission(self, request, view, obj):
        # 1. 기존 프로젝트 접근 권한 체크
        if not super().has_object_permission(request, view, obj):
            return False

        user = request.user
        if user.is_superuser or getattr(user, 'work_manager', False):
            return True

        # 2. 안전한 메서드(GET, HEAD, OPTIONS)는 통과
        if request.method in permissions.SAFE_METHODS:
            return True

        # 3. 수정 및 삭제 관련 로직
        if view.action in ['update', 'partial_update', 'destroy']:
            user = request.user
            project = self.extract_project(obj)
            if not project:
                return False

            user_perms = project.get_user_permissions(user)
            meeting_obj = obj.meeting if hasattr(obj, 'meeting') else obj

            # (A) 회의록이 확정(is_confirmed)된 상태인 경우 수정/삭제 제한
            if getattr(meeting_obj, 'is_confirmed', False):
                if user.is_superuser or getattr(user, 'work_manager', False) or 'meeting.edit_confirmed' in user_perms:
                    return True
                return False

            # (B) 일반 상태일 때의 권한 로직
            # 수정 권한 처리
            if view.action in ['update', 'partial_update']:
                if 'meeting.update' in user_perms:
                    return True
                if 'meeting.own_update' in user_perms:
                    # 개선: filter().exists()를 사용해 M2M 전체 인메모리 로드 방지
                    is_owner_or_attendee = (
                        user == getattr(obj, 'creator', None)
                        or user == getattr(meeting_obj, 'creator', None)
                        or (hasattr(meeting_obj, 'attendees') and meeting_obj.attendees.filter(pk=user.pk).exists())
                    )
                    if is_owner_or_attendee:
                        return True
                return False

            # 삭제 권한 처리 (일반 상태일 때)
            if view.action == 'destroy':
                return 'meeting.delete' in user_perms

        return True


class IssuePermission(ProjectPermission):
    def has_permission(self, request, view):
        # 1. 부모 클래스(ProjectPermission)의 기본 생성 검사 수행
        if not super().has_permission(request, view):
            return False

        # 2. 신규 생성 시의 업무 도메인 특화 검사
        if view.action == 'create':
            project_slug = self.get_project_slug(view, request.data)
            project = None

            # 부모(parent)가 있다면 역추적하여 프로젝트 가져오기 우선 시도
            parent_id = _parse_bounded_int(request.data.get('parent')) if isinstance(request.data, dict) else None
            if request.data.get('parent') not in (None, '', 'null') and parent_id is None:
                return False
            if parent_id and not project_slug:
                from work.models.issue import Issue
                try:
                    parent_issue = Issue.objects.select_related('project').get(pk=parent_id)
                    project = parent_issue.project
                except Issue.DoesNotExist:
                    return False
            elif project_slug:
                project = self.find_project(project_slug, request)

            if not project:
                return False

            if request.user.is_superuser or getattr(request.user, 'work_manager', False):
                return True

            user_perms = project.get_user_permissions(request.user)

            # IssueFile 직접 업로드는 issue.update/own_update/create 허용 + 대상 업무 비공개 가시성 검증
            model_cls = _get_view_model(view)
            if model_cls is not None and model_cls.__name__ == 'IssueFile':
                issue_pk = _parse_bounded_int(request.data.get('issue')) if isinstance(request.data, dict) else None
                if issue_pk is None:
                    return False
                from work.models.issue import Issue
                issue_obj = Issue.objects.select_related('project').filter(pk=issue_pk).first()
                if not issue_obj or issue_obj.project.status in ('2', '9'):
                    return False
                if issue_obj.is_private and not _can_read_private_issue(request.user, issue_obj):
                    return False
                is_own = issue_obj.creator_id == request.user.pk or issue_obj.assigned_to_id == request.user.pk
                return (
                    'issue.update' in user_perms
                    or ('issue.own_update' in user_perms and is_own)
                    or 'issue.create' in user_perms
                )

            if 'issue.create' not in user_perms and 'issue.copy' not in user_perms:
                return False

            # (B) 비공개 업무 생성 권한 체크 (Method D)
            # issue_visible='ALL' OR issue.private OR (issue.own_private AND is_own) OR is_own(creator/assignee)
            is_private_req = request.data.get('is_private', False)
            if isinstance(is_private_req, str):
                is_private_req = is_private_req.lower() in ['true', '1']
            else:
                is_private_req = bool(is_private_req)
            if is_private_req:
                if 'issue.private' not in user_perms and 'issue.own_private' not in user_perms:
                    return False

            # (C) 하위 업무로 생성하는 경우, sub_manage 권한이 추가로 필요한지 확인
            if parent_id:
                return 'issue.sub_manage' in user_perms

        return True

    def has_object_permission(self, request, view, obj):
        # 1. 기존 프로젝트 접근 권한 체크
        if not super().has_object_permission(request, view, obj):
            return False

        user = request.user
        if user.is_superuser or getattr(user, 'work_manager', False):
            return True

        project = self.extract_project(obj)
        if not project:
            return False
        issue_obj = obj.issue if hasattr(obj, 'issue') else obj

        # 비공개 업무 가시성 검사 (읽기/수정/삭제/watcher/toggle 모두 선행 필수)
        if issue_obj.is_private and not _can_read_private_issue(user, issue_obj):
            return False

        # 2. issue_visible에 의한 개별 업무 읽기 권한(SAFE_METHODS) 검사
        if request.method in permissions.SAFE_METHODS:
            user_perms = project.get_user_permissions(user)
            role_attrs = project.get_user_role_attributes(user)
            issue_visible = role_attrs.get('issue_visible', 'NOP')
            is_own = (issue_obj.creator_id == user.pk or issue_obj.assigned_to_id == user.pk)

            # 공개 프로젝트의 일반 업무는 비멤버라도 읽기(GET) 허용
            if project.is_public:
                return True

            if issue_visible in ('PRI', 'NOP') and not is_own:
                return False

            return True

        # 3. 수정 및 삭제 관련 로직
        if view.action in ['update', 'partial_update', 'destroy', 'toggle_private']:
            user_perms = project.get_user_permissions(user)
            is_own = (issue_obj.creator_id == user.pk) or (issue_obj.assigned_to_id == user.pk)

            if view.action in ['update', 'partial_update']:
                has_update = 'issue.update' in user_perms
                has_own_update = 'issue.own_update' in user_perms and is_own

                req_keys = set(request.data.keys()) if hasattr(request.data, 'keys') else set()
                if view.action == 'partial_update' and req_keys and req_keys <= {'watchers', 'add_watchers', 'del_watcher'}:
                    if 'del_watcher' in req_keys:
                        del_watcher = request.data.get('del_watcher')
                        if not (
                            str(del_watcher) == str(user.pk)
                            or 'issue.watcher_delete' in user_perms
                            or has_update
                            or has_own_update
                        ):
                            return False
                    if 'watchers' in req_keys or 'add_watchers' in req_keys:
                        if not (
                            is_own
                            or 'issue.watcher_create' in user_perms
                            or has_update
                            or has_own_update
                        ):
                            return False
                    return True

                if not (has_update or has_own_update):
                    return False

                parent_changed = False
                if 'parent' in request.data:
                    req_parent = request.data.get('parent')
                    req_parent_str = '' if req_parent in (None, '', 'null') else str(req_parent)
                    cur_parent_str = '' if issue_obj.parent_id is None else str(issue_obj.parent_id)
                    parent_changed = req_parent_str != cur_parent_str
                del_child_req = bool(request.data.get('del_child'))
                if issue_obj.parent_id is not None or parent_changed or del_child_req:
                    if 'issue.sub_manage' not in user_perms:
                        return False

                is_private_req = request.data.get('is_private', None)
                if is_private_req is not None:
                    is_private_req = _is_truthy(is_private_req)
                    if is_private_req != issue_obj.is_private:
                        has_write_private = (
                            'issue.private' in user_perms
                            or ('issue.own_private' in user_perms and is_own)
                        )
                        if not has_write_private:
                            return False
                return True

            if view.action == 'destroy':
                if hasattr(obj, 'issue'):
                    return 'issue.update' in user_perms or ('issue.own_update' in user_perms and is_own)
                if issue_obj.parent_id is not None:
                    return 'issue.sub_manage' in user_perms
                return 'issue.delete' in user_perms

            if view.action == 'toggle_private':
                if 'issue.private' in user_perms:
                    return True
                if 'issue.own_private' in user_perms and is_own:
                    return True
                return False

        return True


class IssueRelationPermission(ProjectPermission):
    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        return True

    def has_object_permission(self, request, view, obj):
        if not super().has_object_permission(request, view, obj):
            return False

        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return True

        if request.method in permissions.SAFE_METHODS:
            if obj.source.is_private and not _can_read_private_issue(request.user, obj.source):
                return False
            if obj.target.is_private and not _can_read_private_issue(request.user, obj.target):
                return False
            return True

        project = self.extract_project(obj)
        if not project:
            return False

        user_perms = project.get_user_permissions(request.user)
        required_perm = getattr(view, 'required_permission', None)
        if not required_perm:
            return False
        return required_perm in user_perms


class IssueCommentPermission(ProjectPermission):
    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        if view.action == 'create':
            issue_pk = _parse_bounded_int(request.data.get('issue')) if isinstance(request.data, dict) else None
            if issue_pk is None:
                return False
            from work.models.issue import Issue
            issue_obj = Issue.objects.select_related('project').filter(pk=issue_pk).first()
            if not issue_obj or issue_obj.project.status in ('2', '9'):
                return False
            if issue_obj.is_private and not _can_read_private_issue(request.user, issue_obj):
                return False
        return True

    def has_object_permission(self, request, view, obj):
        if not super().has_object_permission(request, view, obj):
            return False

        user = request.user
        if user.is_superuser or getattr(user, 'work_manager', False):
            return True

        issue_obj = getattr(obj, 'issue', None)
        project = getattr(issue_obj, 'project', None) if issue_obj else None
        if not project:
            return False

        # 상위 업무가 비공개이면 열람 권한 없는 사용자는 댓글 접근 전면 차단
        if issue_obj.is_private and not _can_read_private_issue(user, issue_obj):
            return False

        user_perms = project.get_user_permissions(user)

        if obj.is_private and obj.creator != user:
            if 'issue.private_comment_read' not in user_perms:
                return False

        if request.method in permissions.SAFE_METHODS:
            return True

        if view.action in ['update', 'partial_update', 'destroy']:
            if view.action in ['update', 'partial_update']:
                if 'is_private' in request.data:
                    req_private = _is_truthy(request.data.get('is_private'))
                    if req_private != obj.is_private:
                        if 'issue.private_comment_set' not in user_perms:
                            return False

                if 'issue.comment_update' in user_perms:
                    return True
                if 'issue.comment_own_update' in user_perms and obj.creator == user:
                    return True
                return False

            if view.action == 'destroy':
                if 'issue.comment_update' in user_perms:
                    return True
                if 'issue.comment_own_update' in user_perms and obj.creator == user:
                    return True
                return False

        return True


class NewsPermission(ProjectPermission):
    def has_object_permission(self, request, view, obj):
        # 1. 상위 클래스를 통한 프로젝트 접근 제한 (상태 체크 등)
        if not super().has_object_permission(request, view, obj):
            return False

        user = request.user
        if user.is_superuser or getattr(user, 'work_manager', False):
            return True

        # 3. 액션 기반 권한 제어
        project = self.extract_project(obj)
        if not project:
            return False
        user_perms = project.get_user_permissions(request.user)

        # 2. 안전한 메서드(GET, HEAD, OPTIONS)는 읽기 권한 확인
        if request.method in permissions.SAFE_METHODS:
            if project.is_public:
                return True
            return 'news.read' in user_perms

        # 수정 및 삭제 로직
        if view.action in ['update', 'partial_update', 'destroy', 'create']:
            from work.models import News, NewsFile, NewsComment  # 모델 임포트

            if isinstance(obj, (News, NewsFile)):
                return 'news.manage' in user_perms
            elif isinstance(obj, NewsComment):
                if view.action in ['update', 'partial_update', 'destroy']:
                    return 'news.manage' in user_perms or (
                        'news.comment' in user_perms and obj.creator == request.user
                    )
                return 'news.comment' in user_perms

        return False


class DocumentPermission(ProjectPermission):
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False

        action = getattr(view, 'action', None)
        is_admin = request.user.is_superuser or getattr(request.user, 'work_manager', False)

        # 모델별 권위 있는 대상 식별자(issue_project vs docs)로 미끼 'project' 키 스푸핑 차단
        model = None
        qs = getattr(view, 'queryset', None)
        if qs is not None and hasattr(qs, 'model'):
            model = qs.model

        from docs.models import Document, Link, File, Image, LawsuitCase
        if action == 'create' and getattr(view, 'basename', None) == 'docs-trash-can':
            return True
        if action == 'create' and model in (Document, LawsuitCase):
            target = request.data.get('issue_project') if isinstance(request.data, dict) else None
            if not target:
                return False
            project = self.find_project(target, request)
            if not project or project.status in ('2', '9'):
                return False
            if is_admin:
                return True
            required_perm = getattr(view, 'required_permission', 'docs.create')
            user_perms = project.get_user_permissions(request.user)
            return required_perm in user_perms if required_perm else False

        if action == 'create' and model in (Link, File, Image):
            raw_docs = request.data.get('docs') if isinstance(request.data, dict) else None
            try:
                docs_id = int(raw_docs)
            except (TypeError, ValueError):
                return False
            doc = Document.all_objects.select_related('issue_project').filter(pk=docs_id).first()
            if not doc or doc.deleted is not None or not doc.issue_project or doc.issue_project.status in ('2', '9'):
                return False
            if not doc.is_visible_to(request.user):
                return False
            if is_admin:
                return True
            user_perms = doc.issue_project.get_user_permissions(request.user)
            if 'docs.create' not in user_perms:
                return False
            is_doc_owner = doc.creator_id == request.user.pk
            return ('docs.update' in user_perms) or (is_doc_owner and ('docs.own_update' in user_perms or 'docs.create' in user_perms))

        return super().has_permission(request, view)

    def has_object_permission(self, request, view, obj):
        # 1. 대상 문서 객체 추출 (Document 본인이거나 첨부파일의 상위 docs)
        doc = obj if hasattr(obj, 'is_visible_to') else getattr(obj, 'docs', None)

        # 2. 문서 레벨 보안 검증 (4단계 등급, allowed_users, is_blind 등)
        if doc and hasattr(doc, 'is_visible_to'):
            include_deleted = getattr(view, 'basename', None) == 'docs-trash-can'
            if not doc.is_visible_to(request.user, include_deleted=include_deleted):
                return False

        # 3. 기본 프로젝트 레벨 권한 검증 (공개 여부, 멤버십, required_permission)
        if not super().has_object_permission(request, view, obj):
            return False

        # 4. 조회 요청(SAFE_METHODS)은 1, 2, 3단계를 통과했으므로 허용
        if request.method in permissions.SAFE_METHODS:
            return True

        # 5. 슈퍼유저 / work_manager 예외 처리
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return True

        # 6. 수정/삭제 요청인 경우: 전체 권한(docs.update/delete) 또는 본인 작성 권한(docs.own_update/own_delete) 확인
        if view.action in ['update', 'partial_update', 'destroy']:
            project = self.extract_project(obj)
            if not project:
                return False
            user_perms = project.get_user_permissions(request.user)
            is_owner = (
                getattr(obj, 'creator', None) == request.user
                or (doc is not None and getattr(doc, 'creator', None) == request.user)
            )
            if view.action in ['update', 'partial_update']:
                if 'docs.update' in user_perms:
                    return True
                if 'docs.own_update' in user_perms and is_owner:
                    return True
                return False
            if view.action == 'destroy':
                if 'docs.delete' in user_perms:
                    return True
                if 'docs.own_delete' in user_perms and is_owner:
                    return True
                return False

        return True


class ForumPermission(ProjectPermission):
    @staticmethod
    def _is_forum_manager(forum, user) -> bool:
        if not forum or not user or not user.is_authenticated:
            return False
        if hasattr(forum, '_prefetched_objects_cache') and 'manager' in forum._prefetched_objects_cache:
            return any(m.pk == user.pk for m in forum.manager.all())
        return forum.manager.filter(pk=user.pk).exists()

    def _resolve_target_for_list(self, request):
        from forum.models import Forum, Post
        qp = getattr(request, 'query_params', {})
        projects = []
        for key in ('project__slug', 'project', 'forum__project__slug', 'forum__project'):
            val = qp.get(key)
            if val is not None and str(val).strip() != '':
                proj = self.find_project(val, request)
                projects.append((val, proj))
        forum_val = qp.get('forum')
        if forum_val is not None and str(forum_val).strip() != '':
            try:
                forum_pk = int(forum_val)
            except (TypeError, ValueError):
                forum_pk = None
            forum_obj = Forum.objects.select_related('project').filter(pk=forum_pk).first() if forum_pk else None
            projects.append((forum_val, forum_obj.project if forum_obj else None))
        post_val = qp.get('post')
        if post_val is not None and str(post_val).strip() != '':
            try:
                post_pk = int(post_val)
            except (TypeError, ValueError):
                post_pk = None
            post_obj = Post.objects.select_related('forum__project').filter(pk=post_pk).first() if post_pk else None
            projects.append((post_val, post_obj.forum.project if post_obj and post_obj.forum else None))
        return projects

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False

        action = getattr(view, 'action', None)
        if action == 'create' and getattr(view, 'basename', None) == 'forum-post-trash-can':
            return True

        from forum.models import Forum, PostCategory, Post, PostFile, PostImage, Comment, Tag
        model = None
        qs = getattr(view, 'queryset', None)
        if qs is not None and hasattr(qs, 'model'):
            model = qs.model

        # 1. 생성(create): 모델별 권위 있는 대상 외래키만 단독 해석하여 미끼 키 스푸핑 차단
        if action == 'create':
            data = request.data if isinstance(request.data, dict) else {}
            target_forum = None
            target_post = None
            target_project = None

            if model is Forum:
                raw_proj = data.get('project')
                if not raw_proj:
                    return False
                target_project = self.find_project(raw_proj, request)
            elif model in (PostCategory, Tag, Post):
                raw_forum = data.get('forum')
                try:
                    forum_pk = int(raw_forum)
                except (TypeError, ValueError):
                    return False
                target_forum = Forum.objects.select_related('project').prefetch_related('manager').filter(pk=forum_pk).first()
                target_project = target_forum.project if target_forum else None
            elif model in (PostFile, PostImage, Comment):
                raw_post = data.get('post')
                try:
                    post_pk = int(raw_post)
                except (TypeError, ValueError):
                    return False
                target_post = (
                    Post.objects.filter(deleted__isnull=True)
                    .select_related('forum__project')
                    .prefetch_related('forum__manager')
                    .filter(pk=post_pk)
                    .first()
                )
                target_forum = target_post.forum if target_post else None
                target_project = target_forum.project if target_forum else None
            else:
                return False

            if not target_project or target_project.status in ('2', '9'):
                return False
            if user.is_superuser:
                return True

            user_perms = target_project.get_user_permissions(user)
            required_perm = getattr(view, 'required_permission', None)
            if not required_perm or required_perm not in user_perms:
                return False

            is_mgr = self._is_forum_manager(target_forum, user)
            if model in (Post, Comment, PostFile, PostImage) and target_forum and target_forum.manager_only and not is_mgr:
                return False

            if model in (PostFile, PostImage) and target_post:
                if not target_post.can_view_content(user):
                    return False
                if 'forum.update' not in user_perms and not is_mgr and target_post.creator_id != user.pk:
                    return False

            return True

        # 2. 목록 및 비-상세 SAFE_METHODS 조회
        if action == 'list' or (request.method in permissions.SAFE_METHODS and not getattr(view, 'detail', False)):
            resolved = self._resolve_target_for_list(request)
            for raw_val, proj in resolved:
                if proj is None:
                    # 잘못된 정수/존재하지 않는 ID는 DjangoFilterBackend/get_queryset에서 처리하거나 400/빈 목록 반환
                    if str(raw_val).isdigit():
                        return False
                    continue
                if proj.status == '9':
                    return False
                if user.is_superuser or proj.is_public:
                    continue
                if 'forum.read' not in proj.get_user_permissions(user):
                    return False
            return True

        # 3. 상세 액션(retrieve/update/partial_update/destroy/hit/copy_and_create 등)은 has_object_permission에서 검증
        if action in ('retrieve', 'update', 'partial_update', 'destroy', 'hit', 'copy_and_create') or getattr(view, 'detail', False):
            return True

        return False

    def has_object_permission(self, request, view, obj):
        user = request.user
        if not user or not user.is_authenticated:
            return False

        from forum.models import Forum, PostCategory, Tag, PostFile, PostImage, Comment
        post_obj = obj if hasattr(obj, 'is_secret') and hasattr(obj, 'forum') else getattr(obj, 'post', None)
        forum = getattr(obj, 'forum', None) or (getattr(post_obj, 'forum', None) if post_obj is not None else None)
        if isinstance(obj, Forum):
            forum = obj

        project = self.extract_project(obj)
        if not project:
            return False

        action = getattr(view, 'action', None)
        # 1. 잠금보관(9) 워크스페이스는 슈퍼유저 포함 접근 전면 차단
        if project.status == '9':
            return False

        # 2. 닫힘(2) 워크스페이스는 읽기 및 복사 원본 조회만 허용 (수정/삭제/좋아요/신고/조회수 차단)
        if project.status == '2' and request.method not in permissions.SAFE_METHODS and action != 'copy_and_create':
            return False

        if user.is_superuser:
            return True

        user_perms = project.get_user_permissions(user)
        is_forum_manager = self._is_forum_manager(forum, user)
        is_like_blame_view = 'like' in view.__class__.__name__.lower() or 'blame' in view.__class__.__name__.lower()

        # 3. 조회 및 읽기 기반 액션 (SAFE_METHODS, hit, copy_and_create 원본조회, Like/Blame)
        if (
            request.method in permissions.SAFE_METHODS
            or action in ('hit', 'copy_and_create')
            or (is_like_blame_view and action in ('update', 'partial_update'))
        ):
            if not (project.is_public or 'forum.read' in user_perms):
                return False
            if isinstance(obj, (PostFile, PostImage)) and post_obj is not None:
                if not post_obj.can_view_content(user):
                    return False
            if is_like_blame_view:
                if post_obj is not None and isinstance(obj, Comment):
                    return obj.can_view_content(user)
                if hasattr(obj, 'can_view_content'):
                    return obj.can_view_content(user)
            return True

        # 4. 게시판 메타데이터(Forum/PostCategory/Tag) 수정/삭제는 forum.manage 권한 허용
        if isinstance(obj, (Forum, PostCategory, Tag)):
            return 'forum.manage' in user_perms

        # 5. manager_only 포럼인 경우 포럼 매니저만 수정/삭제 가능
        if forum and getattr(forum, 'manager_only', False) and not is_forum_manager:
            return False

        # 6. 비밀/블라인드 게시글 및 첨부/댓글 비인가 수정/삭제 차단
        if post_obj is not None and not isinstance(obj, Comment):
            if post_obj.is_blind and not is_forum_manager:
                return False
            if post_obj.is_secret and not (is_forum_manager or post_obj.creator_id == user.pk):
                return False

        creator_id = (
            getattr(obj, 'creator_id', None)
            or getattr(getattr(obj, 'author', None), 'pk', None)
            or (getattr(post_obj, 'creator_id', None) if post_obj is not None else None)
        )

        # 7. 수정 권한 제어
        if action in ('update', 'partial_update'):
            if is_forum_manager or 'forum.update' in user_perms:
                return True
            if 'forum.own_update' in user_perms and creator_id == user.pk:
                return True
            return False

        # 8. 삭제 권한 제어
        if action == 'destroy':
            if is_forum_manager or 'forum.delete' in user_perms:
                return True
            if 'forum.own_delete' in user_perms and creator_id == user.pk:
                return True
            return False

        return False


class QueryPermission(ProjectPermission):
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False

        action = getattr(view, 'action', None)
        if action == 'create':
            project_slug = self.get_project_slug(view, request.data, request.query_params)
            if project_slug:
                project = self.find_project(project_slug, request)
                if not project or project.status in ['2', '9']:
                    return False
                if request.user.is_superuser or getattr(request.user, 'work_manager', False):
                    return True
                user_perms = project.get_user_permissions(request.user)
                return 'project.save_query' in user_perms

            if request.user.is_superuser or getattr(request.user, 'work_manager', False):
                return True
            from work.models.project import Role
            return Role.objects.filter(
                member__user=request.user,
                member__project__status='1',
                permissions__code='project.save_query',
            ).exists()

        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return True

        return super().has_permission(request, view)

    def has_object_permission(self, request, view, obj):
        user = request.user
        project = self.extract_project(obj)
        # 잠금보관('9') 및 닫힘('2') 쓰기 차단을 관리자 예외보다 선행 적용
        if project:
            if project.status == '9':
                return False
            if project.status == '2' and request.method not in permissions.SAFE_METHODS:
                return False

        if user.is_superuser or getattr(user, 'work_manager', False):
            return True

        if project:
            user_perms = set(project.get_user_permissions(user))
            if request.method in permissions.SAFE_METHODS:
                if not obj.is_public and obj.user_id != user.pk:
                    return False
                if obj.is_public and not project.is_public:
                    return bool(user_perms) or project.members.filter(user=user).exists()
                return True
            if obj.is_public:
                return obj.user_id == user.pk or 'project.pub_query' in user_perms
            # 개인(비공개) 쿼리는 오직 작성자 본인만 수정/삭제 가능
            return obj.user_id == user.pk

        # 글로벌 쿼리 (project=None)
        if request.method in permissions.SAFE_METHODS:
            return obj.is_public or obj.user_id == user.pk
        return obj.user_id == user.pk
