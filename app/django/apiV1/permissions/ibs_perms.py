from django.db.utils import DataError
from rest_framework import permissions, exceptions

from apiV1.permissions._utils import (get_project_pk_from_request, resolve_issue_project,
                                      is_project_locked, is_project_closed,
                                      _parse_bounded_int, get_issue_project_ids_with_permission,
                                      get_member_project_ids)
from apiV1.permissions.work_perms import ProjectPermission


def _has_required_perm(required_perm, user_perms):
    """단일 권한 문자열 또는 복수 허용 권한 시퀀스를 통합 검사합니다."""
    if not required_perm:
        return True
    if isinstance(required_perm, (tuple, list, set, frozenset)):
        return any(perm in user_perms for perm in required_perm)
    return required_perm in user_perms


class HqProjectModulePermission(permissions.BasePermission):
    """
    본사 업무 워크스페이스(IssueProject type='1') 전용 권한 클래스.

    본사 IssueProject에 연결된 문서(docs), 자금/회계(ledger.com_*), 인사관리(hr_work) 등
    본사 관리(ibs_hq_manage) 권한을 IssueProject.get_user_permissions() 메커니즘을 통해 검사합니다.

    IssueProject.type='1' 은 project.Project 레코드를 갖지 않으므로,
    IssueProject를 직접 조회하여 사용합니다.

    ViewSet 에서 아래와 같이 선언합니다:
        permission_classes = (IsAuthenticated, HqProjectModulePermission)

        @property
        def required_permission(self):
            return {
                'list': 'hr_work.read',
                'retrieve': 'hr_work.read',
                'create': 'hr_work.create',
                'update': 'hr_work.update',
                'partial_update': 'hr_work.update',
                'destroy': 'hr_work.delete',
            }.get(self.action, 'hr_work.read')

    사용 대상:
        DepartmentViewSet, JobGradeViewSet, PositionViewSet,
        DutyTitleViewSet, StaffViewSet  (company.py)
        본사 문서 관련 ViewSet (docs.py 중 type='1' 컨텍스트)
        본사 회계/자금 관련 ViewSet (ledger.py 중 Company* ViewSets)
    """

    @classmethod
    def _is_hq_member_or_staff(cls, user):
        """사용자가 본사 워크스페이스(type='1', 비잠금)의 멤버이거나 재직 중인 소속 회사 Staff인지 확인"""
        staff = getattr(user, 'staff', None)
        if staff is not None and getattr(staff, 'status', None) != '4':
            return True
        from work.models.project import Member
        return Member.objects.filter(user=user, project__type='1').exclude(project__status='9').exists()

    @classmethod
    def _get_all_hq_user_permissions(cls, user, request=None):
        """모든 활성(비잠금) type='1' 본사업무 워크스페이스의 권한을 합집합으로 반환 (요청 단위 캐싱)"""
        if request is not None and hasattr(request, '_cached_all_hq_perms'):
            return request._cached_all_hq_perms

        from work.models.project import IssueProject
        all_hq_ips = IssueProject.objects.filter(type='1').exclude(status='9')

        all_perms = set()
        for hq_ip in all_hq_ips:
            # 각 워크스페이스의 권한을 수집
            all_perms.update(set(hq_ip.get_user_permissions(user)))

        if request is not None:
            request._cached_all_hq_perms = all_perms
        return all_perms

    @staticmethod
    def _resolve_company_from_request(request, view):
        req_company = None
        if hasattr(request, 'data') and isinstance(request.data, dict):
            req_company = request.data.get('company')
        if not req_company and hasattr(request, 'query_params'):
            req_company = request.query_params.get('company')
        if req_company:
            return req_company

        # 공문 첨부파일 등 letter FK 기반 회사 역추적
        letter_id = None
        if hasattr(request, 'data') and isinstance(request.data, dict):
            letter_id = request.data.get('letter')
        if not letter_id and hasattr(request, 'query_params'):
            letter_id = request.query_params.get('letter')
        if letter_id:
            try:
                lid = int(letter_id)
            except (TypeError, ValueError):
                lid = None
            if lid:
                model = None
                qs = getattr(view, 'queryset', None)
                if qs is not None and hasattr(qs, 'model'):
                    model = qs.model
                if model is not None:
                    letter_field = next((f for f in model._meta.fields if f.name == 'letter'), None)
                    if letter_field is not None and letter_field.related_model is not None:
                        return (
                            letter_field.related_model.objects.filter(pk=lid)
                            .values_list('company_id', flat=True)
                            .first()
                        )
        return None

    @staticmethod
    def _find_hq_issue_projects(company_ref):
        from work.models.project import IssueProject
        if not company_ref:
            return []
        filter_kwargs = {'type': '1'}
        if isinstance(company_ref, int) or str(company_ref).isdigit():
            filter_kwargs['company_id'] = int(company_ref)
        else:
            filter_kwargs['company__name'] = str(company_ref)
        return list(IssueProject.objects.filter(**filter_kwargs).order_by('id'))

    @classmethod
    def _find_hq_issue_project(cls, company_ref):
        projects = cls._find_hq_issue_projects(company_ref)
        return projects[0] if projects else None

    def has_permission(self, request, view) -> bool:
        # 1. 미인증 요청 차단
        if not request.user or not request.user.is_authenticated:
            return False

        req_company = self._resolve_company_from_request(request, view)
        hq_projects = self._find_hq_issue_projects(req_company) if req_company else []
        active_hq_projects = [ip for ip in hq_projects if not is_project_locked(ip)]

        # 1-A. 잠금보관(9) 및 닫힘(2) 본사 워크스페이스는 슈퍼유저를 포함하여 선제 차단
        if hq_projects:
            if not active_hq_projects:
                return False
            if request.method not in permissions.SAFE_METHODS and all(is_project_closed(ip) for ip in active_hq_projects):
                return False

        # 2. 슈퍼유저 전체 허용 (work_manager는 본사 보안 격리 원칙에 따라 HQ 명시적 권한 필요)
        if request.user.is_superuser:
            return True

        required_perm = getattr(view, 'required_permission', None)

        # 본사 사용자 권한 계산 (특정 회사 요청 시 해당 회사의 비잠금 type='1' HQ 워크스페이스 권한 합집합)
        if req_company:
            user_perms = set()
            for hq_ip in active_hq_projects:
                user_perms.update(hq_ip.get_user_permissions(request.user))
        else:
            user_perms = self._get_all_hq_user_permissions(request.user, request)

        # 3. 조회 요청 (SAFE_METHODS: GET, HEAD, OPTIONS)
        if request.method in permissions.SAFE_METHODS:
            if required_perm:
                return _has_required_perm(required_perm, user_perms)
            return self._is_hq_member_or_staff(request.user) or bool(user_perms)

        # 4. 쓰기 요청 (Write: POST, PUT, PATCH, DELETE) — 본사 기능 권한(Role/Permission) Fail-Closed 검증
        if not required_perm or not _has_required_perm(required_perm, user_perms):
            raise exceptions.PermissionDenied("해당 본사 업무를 수행할 수 있는 권한이 없습니다.")

        return True

    def has_object_permission(self, request, view, obj) -> bool:
        # 1. 미인증 요청 차단
        if not request.user or not request.user.is_authenticated:
            return False

        obj_company_id = getattr(obj, 'company_id', None)
        if obj_company_id is None and hasattr(obj, 'company'):
            obj_company = getattr(obj, 'company', None)
            if obj_company is not None:
                obj_company_id = getattr(obj_company, 'pk', None)
        if obj_company_id is None and hasattr(obj, 'letter'):
            letter = getattr(obj, 'letter', None)
            if letter is not None:
                obj_company_id = getattr(letter, 'company_id', None)

        hq_projects = self._find_hq_issue_projects(obj_company_id) if obj_company_id else []
        active_hq_projects = [ip for ip in hq_projects if not is_project_locked(ip)]

        # 1-A. 잠금보관(9) 및 닫힘(2) 본사 워크스페이스는 슈퍼유저 포함 제한
        if hq_projects:
            if not active_hq_projects:
                return False
            if request.method not in permissions.SAFE_METHODS and all(is_project_closed(ip) for ip in active_hq_projects):
                return False

        # 2. 슈퍼유저 전체 허용 (work_manager는 본사 보안 격리 원칙에 따라 HQ 명시적 권한 필요)
        if request.user.is_superuser:
            return True

        required_perm = getattr(view, 'required_permission', None)

        if obj_company_id:
            user_perms = set()
            for hq_ip in active_hq_projects:
                user_perms.update(hq_ip.get_user_permissions(request.user))
        else:
            user_perms = self._get_all_hq_user_permissions(request.user, request)

        # 3. 조회 요청 (SAFE_METHODS)
        # [M-5] required_perm이 명시된 경우 반드시 해당 객체 권한 보유 여부 검증
        if request.method in permissions.SAFE_METHODS:
            if required_perm:
                return _has_required_perm(required_perm, user_perms)
            return self._is_hq_member_or_staff(request.user) or bool(user_perms)

        # 4. 쓰기 요청 (Write) — 본사 기능 권한(Role/Permission) Fail-Closed 검증
        if not required_perm or not _has_required_perm(required_perm, user_perms):
            raise exceptions.PermissionDenied("해당 객체를 수정·삭제할 본사 권한이 없습니다.")

        return True


class IbsModulePermission(ProjectPermission):
    """
    IBS 비즈니스 도메인 Project 모델 (contract/payment/notice/ledger/site/hr_work 등) ViewSet용 권한 클래스.

    기존 work 시스템의 ProjectPermission과 달리, IBS 도메인 ViewSet은
    IssueProject slug가 아닌 project.Project PK(정수)로 프로젝트를 식별합니다.
    project.Project → work.IssueProject (OneToOneField) 역추적을 통해
    동일한 IssueProject.get_user_permissions() 메커니즘을 재사용합니다.

    ViewSet에서 아래 두 가지를 선언하면 동작합니다:
        permission_classes = (IsAuthenticated, IbsModulePermission)

        @property
        def required_permission(self):
            return {
                'list': 'contract.read',
                'retrieve': 'contract.read',
                'create': 'contract.create',
                ...
            }.get(self.action, 'contract.read')

    ※ 본사 자금(ledger) 관련 ViewSet은 HqFinancialOfficerPermission 을 사용합니다.
    * 기타 본사 모듈 관련 ViewSet 은 HqProjectModulePermission 을 사용합니다.
    """

    @staticmethod
    def _resolve_project_issue_project(project_pk, request=None):
        """
        project.Project PK → work.IssueProject 인스턴스를 반환합니다.
        (Project 전용 역추적 로직)
        """
        if project_pk is None:
            return None

        # 요청 캐시 확인
        cache_key = f'_ibs_issue_project_{project_pk}'
        if request and hasattr(request, cache_key):
            return getattr(request, cache_key)

        from project.models import Project

        try:
            issue_project = (
                Project.objects
                .select_related('issue_project')
                .get(pk=project_pk)
                .issue_project
            )
        except (Project.DoesNotExist, Project.issue_project.RelatedObjectDoesNotExist,
                AttributeError, ValueError, TypeError, DataError, OverflowError):
            issue_project = None

        if request is not None:
            setattr(request, cache_key, issue_project)
        return issue_project

    def has_permission(self, request, view):
        # 1. 미인증 요청 차단
        if not request.user or not request.user.is_authenticated:
            return False

        project_pk = get_project_pk_from_request(request, view)
        issue_project = self._resolve_project_issue_project(project_pk, request) if project_pk else None

        # 0. ProjectViewSet 생성 시 대상 issue_project 잠금/닫힘/HQ(type='1') 및 생성 권한 검증
        if (
            getattr(view, 'basename', None) == 'project' or view.__class__.__name__ == 'ProjectViewSet'
        ) and request.method == 'POST':
            raw_ip = request.data.get('issue_project') if isinstance(getattr(request, 'data', None), dict) else None
            if raw_ip not in (None, ''):
                ip_pk = _parse_bounded_int(raw_ip)
                if ip_pk is None:
                    return False
                from work.models.project import IssueProject as _IssueProject
                target_ip = _IssueProject.objects.filter(pk=ip_pk).first()
                if is_project_locked(target_ip) or is_project_closed(target_ip):
                    return False
                if target_ip and target_ip.type == '1' and not request.user.is_superuser:
                    return False
                if not (request.user.is_superuser or getattr(request.user, 'work_manager', False)):
                    if target_ip is None:
                        return False
                    if 'project.create' not in set(target_ip.get_user_permissions(request.user)):
                        return False

        # 1-A. 잠금보관(9) 워크스페이스는 슈퍼유저를 포함하여 비즈니스 데이터 접근 전면 차단
        if is_project_locked(issue_project):
            return False

        # 1-B. 닫힘(2) 워크스페이스 — 슈퍼유저 포함 쓰기 차단 (읽기만 허용)
        if is_project_closed(issue_project) and request.method not in permissions.SAFE_METHODS:
            return False

        # 2. 슈퍼유저 전체 허용
        if request.user.is_superuser:
            return True

        # 3. work_manager 허용
        if getattr(request.user, 'work_manager', False):
            return True

        required_perm = getattr(view, 'required_permission', None)

        # 4. required_permission 미선언 ViewSet은 기존 동작(인증만 확인) 유지
        if not required_perm:
            return True

        # 5. list 또는 단일 객체 액션(detail=True 포함) / 안전 메서드 + project 미지정 → has_object_permission 또는 Row-Level Security 에서 필터링 및 검증
        action = getattr(view, 'action', None)
        if not project_pk:
            if required_perm == 'project.create' and request.method == 'POST':
                from work.models.project import IssueProject as _IssueProject, Member as _Member
                has_direct = _Member.objects.filter(
                    user=request.user,
                    roles__permissions__code='project.create',
                ).exclude(project__status__in=('2', '9')).exists()
                if has_direct:
                    return True
                return bool(get_issue_project_ids_with_permission(request.user, 'project.create'))
            if (
                getattr(view, 'detail', False)
                or 'pk' in getattr(view, 'kwargs', {})
                or action in ('list', 'retrieve', 'update', 'partial_update', 'destroy')
                or request.method in permissions.SAFE_METHODS
            ):
                return True
            return False

        # 6. IssueProject 역추적 (앞에서 이미 resolve 했다면 캐시됨)
        if not issue_project:
            return False

        # 7. 멤버 전용 읽기 센티넬 또는 권한 코드 검사
        if required_perm == 'project.member_read':
            return issue_project.members.filter(user=request.user).exists() or (
                project_pk in get_member_project_ids(request.user)
            )
        user_perms = set(issue_project.get_user_permissions(request.user))
        return _has_required_perm(required_perm, user_perms)

    def has_object_permission(self, request, view, obj):
        if not request.user or not request.user.is_authenticated:
            return False

        issue_project = None
        project_pk = None

        # 0. obj 가 Project 모델 인스턴스이거나 IssueProject 인스턴스인 경우
        from project.models import Project
        from work.models.project import IssueProject
        if isinstance(obj, Project):
            project_pk = obj.pk
            try:
                issue_project = obj.issue_project
            except (Project.issue_project.RelatedObjectDoesNotExist, AttributeError):
                issue_project = None
        elif isinstance(obj, IssueProject):
            issue_project = obj
            project_pk = getattr(obj, 'project_id', None) or (
                obj.project.pk if hasattr(obj, 'project') and obj.project else None
            )
        elif hasattr(obj, 'issue_project') and obj.issue_project is not None:
            issue_project = obj.issue_project
            project_pk = getattr(issue_project, 'project_id', None) or getattr(obj, 'pk', None)
        else:
            # obj 에서 project.Project PK를 추출합니다.
            project_pk = getattr(obj, 'project_id', None)
            if project_pk is None:
                project_rel = getattr(obj, 'project', None)
                if project_rel is not None:
                    project_pk = getattr(project_rel, 'pk', None)

            # contract 관계를 경유하는 모델 (예: Succession 등) 역추적
            if project_pk is None and hasattr(obj, 'contract'):
                contract = getattr(obj, 'contract', None)
                if contract is not None:
                    project_pk = getattr(contract, 'project_id', None)
                    if project_pk is None and hasattr(contract, 'project'):
                        project_rel = getattr(contract, 'project', None)
                        if project_rel is not None:
                            project_pk = getattr(project_rel, 'pk', None)

            # prev_contract 관계를 경유하는 모델 (해지/승계된 Contractor 등) 역추적
            if project_pk is None and hasattr(obj, 'prev_contract'):
                prev_contract = getattr(obj, 'prev_contract', None)
                if prev_contract is not None:
                    project_pk = getattr(prev_contract, 'project_id', None)

            # curr_contractor 관계를 경유하는 모델 (승계 대기 양수인 Contractor 등) 역추적
            if project_pk is None and hasattr(obj, 'curr_contractor'):
                try:
                    curr_suc = getattr(obj, 'curr_contractor', None)
                    if curr_suc is not None and curr_suc.contract_id:
                        project_pk = curr_suc.contract.project_id
                except Exception:
                    pass

            # contractor 관계를 경유하는 모델 (ContractFile, ContractDocument, Address, Contact, ConsultationLogs 등) 역추적
            if project_pk is None and hasattr(obj, 'contractor'):
                contractor = getattr(obj, 'contractor', None)
                if contractor is not None:
                    c_rel = getattr(contractor, 'contract', None) or getattr(contractor, 'prev_contract', None)
                    if c_rel is not None:
                        project_pk = getattr(c_rel, 'project_id', None)

            # contract_document 관계를 경유하는 모델 (ContractDocumentFile 등) 역추적
            if project_pk is None and hasattr(obj, 'contract_document'):
                cd = getattr(obj, 'contract_document', None)
                if cd is not None:
                    contractor = getattr(cd, 'contractor', None)
                    if contractor is not None:
                        c_rel = getattr(contractor, 'contract', None) or getattr(contractor, 'prev_contract', None)
                        if c_rel is not None:
                            project_pk = getattr(c_rel, 'project_id', None)

            # house_unit 관계를 경유하는 모델 (미계약 ContractPrice 등) 역추적
            if project_pk is None and hasattr(obj, 'house_unit'):
                hu = getattr(obj, 'house_unit', None)
                if hu is not None:
                    ut = getattr(hu, 'unit_type', None)
                    if ut is not None:
                        project_pk = getattr(ut, 'project_id', None)

            # payment.SalesPriceByGT / InstallmentPaymentOrder 경유 모델 (PaymentPerInstallment 등) 역추적
            if project_pk is None and hasattr(obj, 'sales_price'):
                sp = getattr(obj, 'sales_price', None)
                if sp is not None:
                    project_pk = getattr(sp, 'project_id', None)

            if project_pk is None and hasattr(obj, 'pay_order'):
                po = getattr(obj, 'pay_order', None)
                if po is not None:
                    project_pk = getattr(po, 'project_id', None)

            # building_unit 관계를 경유하는 모델 (예: HouseUnit 등) 역추적
            if project_pk is None and hasattr(obj, 'building_unit'):
                bldg = getattr(obj, 'building_unit', None)
                if bldg is not None:
                    project_pk = getattr(bldg, 'project_id', None)

            # unit_type 관계를 경유하는 모델 역추적
            if project_pk is None and hasattr(obj, 'unit_type'):
                ut = getattr(obj, 'unit_type', None)
                if ut is not None:
                    project_pk = getattr(ut, 'project_id', None)

            # sales 모델 역추적 (agency, team, sales_person, period, payout)
            if project_pk is None and hasattr(obj, 'agency'):
                agency = getattr(obj, 'agency', None)
                if agency is not None:
                    project_pk = getattr(agency, 'project_id', None)

            if project_pk is None and hasattr(obj, 'team'):
                team = getattr(obj, 'team', None)
                if team is not None:
                    agency = getattr(team, 'agency', None)
                    if agency is not None:
                        project_pk = getattr(agency, 'project_id', None)

            if project_pk is None and hasattr(obj, 'sales_person'):
                sp = getattr(obj, 'sales_person', None)
                if sp is not None:
                    team = getattr(sp, 'team', None)
                    if team is not None:
                        agency = getattr(team, 'agency', None)
                        if agency is not None:
                            project_pk = getattr(agency, 'project_id', None)

            if project_pk is None and hasattr(obj, 'period'):
                period = getattr(obj, 'period', None)
                if period is not None:
                    project_pk = getattr(period, 'project_id', None)

            if project_pk is None and hasattr(obj, 'payout'):
                payout = getattr(obj, 'payout', None)
                if payout is not None:
                    period = getattr(payout, 'period', None)
                    if period is not None:
                        project_pk = getattr(period, 'project_id', None)

            # project.Site 및 SiteOwner 관계를 경유하는 모델 (SiteOwnshipRelationship, SiteOwnerConsultationLogs 등) 역추적
            if project_pk is None and hasattr(obj, 'site'):
                site = getattr(obj, 'site', None)
                if site is not None:
                    project_pk = getattr(site, 'project_id', None)

            if project_pk is None and hasattr(obj, 'site_owner'):
                so = getattr(obj, 'site_owner', None)
                if so is not None:
                    project_pk = getattr(so, 'project_id', None)

        if project_pk is not None:
            try:
                project_pk = int(project_pk)
            except (ValueError, TypeError):
                project_pk = None

        if issue_project is None and project_pk is not None:
            issue_project = self._resolve_project_issue_project(project_pk, request)

        # 1-A. 잠금보관(9) 워크스페이스는 슈퍼유저를 포함하여 비즈니스 데이터 접근 전면 차단
        if is_project_locked(issue_project):
            return False

        # 1-B. 닫힘(2) 워크스페이스 — 슈퍼유저 포함 쓰기 차단 (읽기만 허용)
        if is_project_closed(issue_project) and request.method not in permissions.SAFE_METHODS:
            return False

        # 2. 슈퍼유저 전체 허용
        if request.user.is_superuser:
            return True

        # 3. work_manager 허용
        if getattr(request.user, 'work_manager', False):
            return True

        required_perm = getattr(view, 'required_permission', None)

        if not issue_project:
            return False

        if not required_perm:
            return request.method in permissions.SAFE_METHODS

        if required_perm == 'project.member_read':
            return issue_project.members.filter(user=request.user).exists() or (
                project_pk is not None and project_pk in get_member_project_ids(request.user)
            )

        user_perms = set(issue_project.get_user_permissions(request.user))
        return _has_required_perm(required_perm, user_perms)
