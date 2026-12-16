from rest_framework import permissions


class ProjectPermission(permissions.BasePermission):
    """
    프로젝트 slug를 기반으로 사용자의 권한을 체크하는 클래스
    """

    @staticmethod
    def get_project_slug(view, *sources):
        slug = view.kwargs.get('slug')
        if slug:
            return slug

        for source in sources:
            if isinstance(source, dict):
                slug = (source.get('project')
                        or source.get('issue_project')
                        or source.get('parent_slug'))
                if slug:
                    return slug

                # 이슈 ID를 기반으로 프로젝트 역추적
                issue_id = source.get('issue') or source.get('source')
                if issue_id:
                    from work.models.issue import Issue
                    try:
                        issue = Issue.objects.select_related('project').get(pk=issue_id)
                        project = issue.project
                        request = getattr(view, 'request', None)
                        if request and project:
                            request._cached_project = project
                        return project.slug
                    except (Issue.DoesNotExist, ValueError, TypeError):
                        pass

                # 회의록 ID를 기반으로 프로젝트 역추적
                meeting_id = source.get('meeting')
                if meeting_id:
                    from work.models.meeting import Meeting
                    try:
                        meeting = Meeting.objects.select_related('project').get(pk=meeting_id)
                        project = meeting.project
                        request = getattr(view, 'request', None)
                        if request and project:
                            request._cached_project = project
                        return project.slug
                    except (Meeting.DoesNotExist, ValueError, TypeError):
                        pass

                # 게시글/게시판 ID를 기반으로 프로젝트 역추적
                post_id = source.get('post')
                if post_id:
                    from forum.models import Post
                    try:
                        post = Post.objects.select_related('forum__project').get(pk=post_id)
                        project = post.forum.project
                        request = getattr(view, 'request', None)
                        if request and project:
                            request._cached_project = project
                        return project.slug
                    except (Post.DoesNotExist, ValueError, TypeError):
                        pass

                forum_id = source.get('forum')
                if forum_id:
                    from forum.models import Forum
                    try:
                        forum = Forum.objects.select_related('project').get(pk=forum_id)
                        project = forum.project
                        request = getattr(view, 'request', None)
                        if request and project:
                            request._cached_project = project
                        return project.slug
                    except (Forum.DoesNotExist, ValueError, TypeError):
                        pass

                # 공지/소식 ID를 기반으로 프로젝트 역추적
                news_id = source.get('news')
                if news_id:
                    from work.models.inform import News
                    try:
                        news = News.objects.select_related('project').get(pk=news_id)
                        project = news.project
                        request = getattr(view, 'request', None)
                        if request and project:
                            request._cached_project = project
                        return project.slug
                    except (News.DoesNotExist, ValueError, TypeError):
                        pass

                # 문서 ID를 기반으로 프로젝트 역추적
                docs_id = source.get('docs')
                if docs_id:
                    from docs.models import Document
                    try:
                        doc = Document.objects.select_related('issue_project').get(pk=docs_id)
                        project = doc.issue_project
                        request = getattr(view, 'request', None)
                        if request and project:
                            request._cached_project = project
                        return project.slug
                    except (Document.DoesNotExist, ValueError, TypeError):
                        pass

                # 상위 워크스페이스 또는 상위 업무(parent) ID를 기반으로 프로젝트 역추적
                parent_id = source.get('parent')
                if parent_id:
                    if view.__class__.__name__ == 'IssueProjectViewSet':
                        project = ProjectPermission.find_project(parent_id, getattr(view, 'request', None))
                        if project:
                            return project.slug
                    else:
                        from work.models.issue import Issue
                        try:
                            issue = Issue.objects.select_related('project').get(pk=parent_id)
                            project = issue.project
                            request = getattr(view, 'request', None)
                            if request and project:
                                request._cached_project = project
                            return project.slug
                        except (Issue.DoesNotExist, ValueError, TypeError):
                            pass
        return None

    @staticmethod
    def find_project(project_slug, request=None):
        if request and hasattr(request, '_cached_project'):
            cached = request._cached_project
            if cached and (
                    cached.slug == project_slug or cached.pk == project_slug or str(cached.pk) == str(project_slug)):
                return cached

        from work.models.project import IssueProject

        if isinstance(project_slug, int):
            project = IssueProject.objects.filter(pk=project_slug).first()
        elif isinstance(project_slug, str) and project_slug.isdigit():
            project = IssueProject.objects.filter(pk=int(project_slug)).first()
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
        if project_slug:
            project = self.find_project(project_slug, request)
            if project and project.status == '9':
                is_project_view = 'project' in view.__class__.__name__.lower()
                is_allowed_action = getattr(view, 'action', None) in [
                    'retrieve', 'update', 'partial_update', 'toggle_lock', 'destroy'
                ]
                is_admin = request.user.is_superuser or getattr(request.user, 'work_manager', False)
                if not (is_project_view and is_allowed_action and is_admin):
                    return False
            if project and project.status == '2' and request.method not in permissions.SAFE_METHODS:
                is_project_view = 'project' in view.__class__.__name__.lower()
                if not is_project_view:
                    return False

        # 슈퍼유저/관리자 예외 처리
        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return True

        action = getattr(view, 'action', None)
        # create 액션의 경우, 선제 검증 필요
        if action == 'create':
            required_perm = getattr(view, 'required_permission', None)

            # 1. 최상위 프로젝트 생성인 경우 ('project.create')
            if required_perm == 'project.create':
                from work.models.project import Member
                return Member.objects.filter(
                    user=request.user,
                    roles__permissions__code='project.create'
                ).exists()

            # 2. 리소스 생성 시 프로젝트 식별자 추출 (하위 프로젝트, 회의록, 업무 등)
            project_slug = self.get_project_slug(view, request.data, request.query_params)

            if not project_slug:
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
                return required_perm in user_perms
            else:
                # 전역 목록 조회 요청인 경우 허용 (get_queryset 등 Row-Level Security에서 데이터 필터링 처리)
                return True

        # 개별 객체 조회 및 수정/삭제 액션의 경우, has_object_permission으로 검증을 넘기기 위해 True 반환
        if action in ['retrieve', 'update', 'partial_update', 'destroy'] or getattr(view, 'detail', False):
            return True

        return False

    def has_object_permission(self, request, view, obj):
        # obj가 프로젝트 모델인지 확인 (혹은 프로젝트를 참조하는 모델인지 지능형 추적)
        project = self.extract_project(obj)

        if not project:
            return False

        from work.models.project import IssueProject
        is_project_instance = isinstance(obj, IssueProject)

        if project:
            # [잠금보관(9)] 조회/수정 모두 차단 (슈퍼유저/관리자라도 프로젝트 자체 수정/조회/잠금해제 외에는 차단)
            if project.status == '9':
                is_allowed_action = getattr(view, 'action', None) in [
                    'retrieve', 'update', 'partial_update', 'toggle_lock', 'destroy'
                ]
                is_admin = request.user.is_superuser or getattr(request.user, 'work_manager', False)
                if not (is_project_instance and is_allowed_action and is_admin):
                    return False

            # [닫힘(2)] 읽기 전용: 워크스페이스 자체 관리 액션이 아닌 하위 리소스의 수정/삭제는 차단
            if project.status == '2' and request.method not in permissions.SAFE_METHODS:
                if not is_project_instance:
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
            parent_id = request.data.get('parent')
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

            # (0) 슈퍼유저나 work_manager는 항상 업무 생성 허용
            if request.user.is_superuser or getattr(request.user, 'work_manager', False):
                return True

            user_perms = project.get_user_permissions(request.user)

            # (A) issue.create 혹은 issue.copy 권한 보유 여부 확인 (이전 캡슐화 완료)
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

        # 2. issue_visible에 의한 개별 업무 읽기 권한(SAFE_METHODS) 검사
        if request.method in permissions.SAFE_METHODS:
            project = getattr(obj, 'project', None)
            if not project:
                return False

            user_perms = project.get_user_permissions(user)
            role_attrs = project.get_user_role_attributes(user)
            issue_visible = role_attrs.get('issue_visible', 'NOP')
            is_own = (obj.creator == user or obj.assigned_to == user)

            # 비공개 업무 열람 권한 체크 (Method D)
            # issue_visible='ALL' OR issue.private OR (issue.own_private AND is_own) OR is_own(creator/assignee)
            if obj.is_private:
                can_read_private = (
                        issue_visible == 'ALL'
                        or 'issue.private' in user_perms
                        or ('issue.own_private' in user_perms and is_own)
                        or is_own
                )
                if not can_read_private:
                    return False

            # 공개 프로젝트의 일반 업무는 비멤버라도 읽기(GET) 허용 (목록과 상세 조회의 권한 정합성 보장)
            if project.is_public:
                return True

            # 일반 업무 가시성 체크
            if issue_visible == 'ALL':
                pass  # 모두 허용
            elif issue_visible == 'PUB':
                pass  # 공개 업무는 허용, 비공개는 위에서 처리됨
            elif issue_visible in ('PRI', 'NOP'):
                if not is_own:
                    return False

            return True

        # 3. 수정 및 삭제 관련 로직
        if view.action in ['update', 'partial_update', 'destroy', 'toggle_private']:
            project = getattr(obj, 'project', None)
            if not project:
                return False

            user_perms = project.get_user_permissions(user)

            # (A) 수정 권한 처리
            if view.action in ['update', 'partial_update']:
                is_own = (obj.creator == user) or (obj.assigned_to == user)
                has_update = 'issue.update' in user_perms
                has_own_update = 'issue.own_update' in user_perms and is_own

                # 지켜보는 사람(watchers) 전용 PATCH 요청 처리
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

                # 기본 수정 권한 확인 (소유권 검증은 상위/하위 업무 여부와 무관하게 필수)
                if not (has_update or has_own_update):
                    return False

                # 하위 업무 수정 혹은 상위/하위 관계 실제 변경 시 추가 sub_manage 권한 확인
                parent_changed = False
                if 'parent' in request.data:
                    req_parent = request.data.get('parent')
                    req_parent_str = '' if req_parent in (None, '', 'null') else str(req_parent)
                    cur_parent_str = '' if obj.parent_id is None else str(obj.parent_id)
                    parent_changed = req_parent_str != cur_parent_str
                del_child_req = bool(request.data.get('del_child'))
                if obj.parent_id is not None or parent_changed or del_child_req:
                    if 'issue.sub_manage' not in user_perms:
                        return False

                # is_private 변경 시 추가 쓰기 권한 검사 (Method D)
                is_private_req = request.data.get('is_private', None)
                if is_private_req is not None:
                    if isinstance(is_private_req, str):
                        is_private_req = is_private_req.lower() in ['true', '1']
                    else:
                        is_private_req = bool(is_private_req)
                    if is_private_req != obj.is_private:
                        has_write_private = (
                                'issue.private' in user_perms
                                or ('issue.own_private' in user_perms and is_own)
                        )
                        if not has_write_private:
                            return False
                return True

            # (B) 삭제 권한 처리
            if view.action == 'destroy':
                if obj.parent_id is not None:
                    return 'issue.sub_manage' in user_perms
                return 'issue.delete' in user_perms

            # (C) 공개/비공개 토글 권한 처리
            if view.action == 'toggle_private':
                if 'issue.private' in user_perms:
                    return True
                if 'issue.own_private' in user_perms:
                    if (obj.creator == user) or (obj.assigned_to == user):
                        return True
                return False

        return True


class IssueRelationPermission(ProjectPermission):
    def has_permission(self, request, view):
        # 1. 부모 클래스(ProjectPermission)의 기본 생성 검사 수행
        if not super().has_permission(request, view):
            return False
        return True

    def has_object_permission(self, request, view, obj):
        # 1. 기존 프로젝트 접근 권한 체크
        if not super().has_object_permission(request, view, obj):
            return False

        project = self.extract_project(obj)
        if not project:
            return False

        user_perms = project.get_user_permissions(request.user)
        required_perm = getattr(view, 'required_permission', None)

        if not required_perm:
            return False

        return required_perm in user_perms


class IssueCommentPermission(ProjectPermission):
    def has_object_permission(self, request, view, obj):
        # 1. 기본 프로젝트 레벨 권한 선제 검증
        if not super().has_object_permission(request, view, obj):
            return False

        user = request.user
        if user.is_superuser or getattr(user, 'work_manager', False):
            return True

        project = None
        if hasattr(obj, 'issue') and hasattr(obj.issue, 'project'):
            project = obj.issue.project

        if not project:
            return False

        user = request.user
        user_perms = project.get_user_permissions(user)

        # [비공개 댓글 가드] 작성자가 아니고 비공개 댓글 보기 권한이 없으면 접근 전면 차단
        if obj.is_private and obj.creator != user:
            if 'issue.private_comment_read' not in user_perms:
                return False

        # 2. 안전한 메서드(GET, HEAD, OPTIONS)는 통과
        if request.method in permissions.SAFE_METHODS:
            return True

        # 3. 수정 및 삭제 관련 로직
        if view.action in ['update', 'partial_update', 'destroy']:
            # (A) 댓글 수정 권한 처리
            if view.action in ['update', 'partial_update']:
                # 1) is_private 변경 시도 검증
                if 'is_private' in request.data:
                    req_private = request.data.get('is_private')
                    if isinstance(req_private, str):
                        req_private = req_private.lower() in ['true', '1']

                    if req_private != obj.is_private:
                        # 이미 관리자에 의해 잠긴 댓글(is_blocked=True)인 경우 권한 소유자만 설정 변경 가능
                        if obj.is_blocked and 'issue.private_comment_set' not in user_perms:
                            return False

                        is_own_comment = (obj.creator == user)
                        has_set_perm = 'issue.private_comment_set' in user_perms
                        if not (is_own_comment or has_set_perm):
                            return False

                # 2) 댓글 내용 수정 권한 검증
                if 'issue.comment_update' in user_perms:
                    return True
                if 'issue.comment_own_update' in user_perms:
                    if obj.creator == user:
                        return True
                return False

            # (B) 댓글 삭제 권한 처리
            if view.action == 'destroy':
                if 'issue.comment_update' in user_perms:
                    return True
                if 'issue.comment_own_update' in user_perms:
                    if obj.creator == user:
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

        if request.user.is_superuser or getattr(request.user, 'work_manager', False):
            return True

        action = getattr(view, 'action', None)
        if action == 'create':
            project_slug = self.get_project_slug(view, request.data, request.query_params)
            if project_slug:
                project = self.find_project(project_slug, request)
                if project:
                    if project.status in ['2', '9']:
                        return False
                    user_perms = project.get_user_permissions(request.user)
                    return 'project.save_query' in user_perms

            from work.models.project import Role
            has_save_query = Role.objects.filter(
                member__user=request.user,
                permissions__code='project.save_query'
            ).exists()
            if has_save_query:
                return True
            try:
                role2 = Role.objects.prefetch_related('permissions').get(pk=2)
                return role2.permissions.filter(code='project.save_query').exists()
            except Role.DoesNotExist:
                return False

        return super().has_permission(request, view)

    def has_object_permission(self, request, view, obj):
        user = request.user
        if user.is_superuser or getattr(user, 'work_manager', False):
            return True

        project = self.extract_project(obj)
        if project:
            if project.status == '9':
                return False
            if project.status == '2' and request.method not in permissions.SAFE_METHODS:
                return False
            user_perms = set(project.get_user_permissions(user))
        else:
            from work.models.project import Role
            user_perms = set(
                Role.objects.filter(
                    member__user=user
                ).filter(
                    permissions__code__in=['project.save_query', 'project.pub_query']
                ).values_list('permissions__code', flat=True)
            )
            try:
                role2 = Role.objects.prefetch_related('permissions').get(pk=2)
                user_perms.update(role2.permissions.values_list('code', flat=True))
            except Role.DoesNotExist:
                pass

        # 1. 조회 권한
        if request.method in permissions.SAFE_METHODS:
            if not obj.is_public and obj.user != user:
                return False
            return True

        # 2. 수정 / 삭제 권한 (작성자 본인이거나 해당 권한을 보유한 경우 허용)
        if obj.is_public:
            return obj.user == user or 'project.pub_query' in user_perms

        return obj.user == user or 'project.save_query' in user_perms
