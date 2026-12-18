from work.models.project import IssueProject


_MAX_BIGINT = 9_223_372_036_854_775_807


def _parse_bounded_int(val):
    if val is None or isinstance(val, bool):
        return None
    try:
        parsed = int(val)
    except (TypeError, ValueError):
        return None
    if not (1 <= parsed <= _MAX_BIGINT):
        return None
    return parsed


def get_project_pk_from_request(request, view):
    """요청으로부터 프로젝트 PK(정수)를 안전하게 추출합니다."""
    method = getattr(request, 'method', 'GET')
    is_safe = method in ('GET', 'HEAD', 'OPTIONS')
    # SAFE_METHODS(GET/HEAD/OPTIONS)에서는 요청 본문(request.data)을 무시하여 쿼리-본문 불일치 IDOR 차단
    if is_safe:
        data = {}
    else:
        raw_data = getattr(request, 'data', {}) if hasattr(request, 'data') else {}
        data = raw_data if isinstance(raw_data, dict) else {}
    # 쓰기 요청에서는 타 프로젝트 키 스푸핑을 막기 위해 query_params 폴백을 사용하지 않음
    query_params = (getattr(request, 'query_params', {}) if is_safe and hasattr(request, 'query_params') else {}) or {}
    kwargs = getattr(view, 'kwargs', {}) or {}

    model = None
    qs = getattr(view, 'queryset', None)
    if qs is not None and hasattr(qs, 'model'):
        model = qs.model
    elif hasattr(view, 'serializer_class') and hasattr(getattr(view.serializer_class, 'Meta', None), 'model'):
        model = view.serializer_class.Meta.model

    model_field_names = None
    has_direct_project_field = True
    if model is not None:
        model_field_names = {f.name for f in model._meta.fields}
        has_direct_project_field = 'project' in model_field_names

    def _has_field(field_name: str) -> bool:
        return model_field_names is None or field_name in model_field_names

    pk = kwargs.get('project') or kwargs.get('project_id')
    if pk is None and has_direct_project_field:
        pk = (
            (data.get('project') if isinstance(data, dict) else None)
            or query_params.get('project')
        )
    if pk is None and is_safe:
        pk = (
            query_params.get('building_unit__project')
            or query_params.get('sales_price__project')
            or query_params.get('agency__project')
            or query_params.get('team__agency__project')
            or query_params.get('contract__project')
            or query_params.get('period__project')
            or query_params.get('sales_person__team__agency__project')
            or query_params.get('site__project')
            or query_params.get('site_owner__project')
        )
    if pk is None and (getattr(view, 'basename', None) == 'project' or view.__class__.__name__ == 'ProjectViewSet'):
        pk = kwargs.get('pk')

    if pk is not None:
        parsed_pk = _parse_bounded_int(pk)
        if parsed_pk is not None:
            return parsed_pk

    # building_unit 기반 프로젝트 ID 역추적 (items.HouseUnit 등)
    bldg_pk = _parse_bounded_int(
        (data.get('building_unit') if isinstance(data, dict) else None)
        or query_params.get('building_unit')
    ) if _has_field('building_unit') else None
    if bldg_pk is not None:
        try:
            from items.models import BuildingUnit
            return BuildingUnit.objects.filter(pk=bldg_pk).values_list('project_id', flat=True).first()
        except Exception:
            pass

    # unit_type 기반 프로젝트 ID 역추적
    ut_pk = _parse_bounded_int(
        (data.get('unit_type') if isinstance(data, dict) else None)
        or query_params.get('unit_type')
    ) if _has_field('unit_type') else None
    if ut_pk is not None:
        try:
            from items.models import UnitType
            return UnitType.objects.filter(pk=ut_pk).values_list('project_id', flat=True).first()
        except Exception:
            pass

    # contract 기반 프로젝트 ID 역추적
    contract_pk = _parse_bounded_int(
        (data.get('contract') if isinstance(data, dict) else None)
        or query_params.get('contract')
    ) if _has_field('contract') else None
    if contract_pk is not None:
        try:
            from contract.models import Contract
            return Contract.objects.filter(pk=contract_pk).values_list('project_id', flat=True).first()
        except Exception:
            pass

    # house_unit 기반 프로젝트 ID 역추적 (미계약 ContractPrice 등)
    hu_pk = _parse_bounded_int(
        (data.get('house_unit') if isinstance(data, dict) else None)
        or query_params.get('house_unit')
    ) if _has_field('house_unit') else None
    if hu_pk is not None:
        try:
            from items.models import HouseUnit
            return HouseUnit.objects.filter(pk=hu_pk).values_list('unit_type__project_id', flat=True).first()
        except Exception:
            pass

    # contractor 기반 프로젝트 ID 역추적 (ContractFile, ContractDocument, Address, Contact, ConsultationLogs 등)
    contractor_pk = _parse_bounded_int(
        view.kwargs.get('contractor_id')
        or (data.get('contractor') if isinstance(data, dict) else None)
        or query_params.get('contractor')
    ) if (_has_field('contractor') or 'contractor_id' in view.kwargs) else None
    if contractor_pk is not None:
        try:
            from contract.models import Contractor
            c_obj = Contractor.objects.select_related('contract', 'prev_contract').filter(pk=contractor_pk).first()
            if c_obj:
                if c_obj.contract_id and c_obj.contract:
                    return c_obj.contract.project_id
                if c_obj.prev_contract_id and c_obj.prev_contract:
                    return c_obj.prev_contract.project_id
        except Exception:
            pass

    # contract_document 기반 프로젝트 ID 역추적 (ContractDocumentFile 등)
    cd_pk = _parse_bounded_int(
        view.kwargs.get('contract_document_id')
        or (data.get('contract_document') if isinstance(data, dict) else None)
        or query_params.get('contract_document')
    ) if (_has_field('contract_document') or 'contract_document_id' in view.kwargs) else None
    if cd_pk is not None:
        try:
            from contract.models import ContractDocument
            cd_obj = ContractDocument.objects.select_related(
                'contractor__contract', 'contractor__prev_contract'
            ).filter(pk=cd_pk).first()
            if cd_obj and cd_obj.contractor:
                if cd_obj.contractor.contract_id and cd_obj.contractor.contract:
                    return cd_obj.contractor.contract.project_id
                if cd_obj.contractor.prev_contract_id and cd_obj.contractor.prev_contract:
                    return cd_obj.contractor.prev_contract.project_id
        except Exception:
            pass

    # sales.SalesAgency 기반 프로젝트 ID 역추적
    agency_pk = _parse_bounded_int(
        (data.get('agency') if isinstance(data, dict) else None)
        or query_params.get('agency')
    ) if _has_field('agency') else None
    if agency_pk is not None:
        try:
            from sales.models import SalesAgency
            return SalesAgency.objects.filter(pk=agency_pk).values_list('project_id', flat=True).first()
        except Exception:
            pass

    # sales.SalesTeam 기반 프로젝트 ID 역추적
    team_pk = _parse_bounded_int(
        (data.get('team') if isinstance(data, dict) else None)
        or query_params.get('team')
    ) if _has_field('team') else None
    if team_pk is not None:
        try:
            from sales.models import SalesTeam
            return SalesTeam.objects.filter(pk=team_pk).values_list('agency__project_id', flat=True).first()
        except Exception:
            pass

    # sales.SalesPerson 기반 프로젝트 ID 역추적
    sp_pk = _parse_bounded_int(
        (data.get('sales_person') if isinstance(data, dict) else None)
        or query_params.get('sales_person')
    ) if _has_field('sales_person') else None
    if sp_pk is not None:
        try:
            from sales.models import SalesPerson
            return SalesPerson.objects.filter(pk=sp_pk).values_list('team__agency__project_id', flat=True).first()
        except Exception:
            pass

    # sales.SettlementPeriod 기반 프로젝트 ID 역추적
    period_pk = _parse_bounded_int(
        (data.get('period') if isinstance(data, dict) else None)
        or query_params.get('period')
    ) if _has_field('period') else None
    if period_pk is not None:
        try:
            from sales.models import SettlementPeriod
            return SettlementPeriod.objects.filter(pk=period_pk).values_list('project_id', flat=True).first()
        except Exception:
            pass

    # project.Site 기반 프로젝트 ID 역추적 (SiteOwnshipRelationship 등)
    site_pk = _parse_bounded_int(
        (data.get('site') if isinstance(data, dict) else None)
        or query_params.get('site')
    ) if _has_field('site') else None
    if site_pk is not None:
        try:
            from project.models import Site
            return Site.objects.filter(pk=site_pk).values_list('project_id', flat=True).first()
        except Exception:
            pass

    # project.SiteOwner 기반 프로젝트 ID 역추적 (SiteOwnshipRelationship, SiteOwnerConsultationLogs 등)
    site_owner_pk = _parse_bounded_int(
        (data.get('site_owner') if isinstance(data, dict) and _has_field('site_owner') else None)
        or (data.get('owner') if isinstance(data, dict) and _has_field('owner') else None)
        or (query_params.get('site_owner') if _has_field('site_owner') else None)
        or (query_params.get('owner') if _has_field('owner') else None)
    )
    if site_owner_pk is not None:
        try:
            from project.models import SiteOwner
            return SiteOwner.objects.filter(pk=site_owner_pk).values_list('project_id', flat=True).first()
        except Exception:
            pass

    # payment.SalesPriceByGT 기반 프로젝트 ID 역추적 (PaymentPerInstallment 등)
    sp_price_pk = _parse_bounded_int(
        (data.get('sales_price') if isinstance(data, dict) else None)
        or query_params.get('sales_price')
    ) if _has_field('sales_price') else None
    if sp_price_pk is not None:
        try:
            from payment.models import SalesPriceByGT
            return SalesPriceByGT.objects.filter(pk=sp_price_pk).values_list('project_id', flat=True).first()
        except Exception:
            pass

    # payment.InstallmentPaymentOrder 기반 프로젝트 ID 역추적 (PaymentPerInstallment 등)
    pay_order_pk = _parse_bounded_int(
        (data.get('pay_order') if isinstance(data, dict) else None)
        or query_params.get('pay_order')
    ) if _has_field('pay_order') else None
    if pay_order_pk is not None:
        try:
            from payment.models import InstallmentPaymentOrder
            return InstallmentPaymentOrder.objects.filter(pk=pay_order_pk).values_list('project_id', flat=True).first()
        except Exception:
            pass

    # 직접 project 필드가 없는 모델의 안전한 목록 조회(GET/HEAD/OPTIONS, detail pk 없음) 시에만 ?project= 폴백
    if not has_direct_project_field and is_safe and 'pk' not in kwargs:
        parsed_q_proj = _parse_bounded_int(query_params.get('project'))
        if parsed_q_proj is not None:
            return parsed_q_proj

    return None


def resolve_issue_project(project_pk, request=None):
    """
    project_pk를 받아 IssueProject를 조회합니다.
    """
    if project_pk is None:
        return None

    # 요청 캐시 확인
    cache_key = f'_resolved_issue_project_{project_pk}'
    if request and hasattr(request, cache_key):
        return getattr(request, cache_key)

    try:
        issue_project = IssueProject.objects.get(pk=project_pk)
    except IssueProject.DoesNotExist:
        issue_project = None

    if request is not None:
        setattr(request, cache_key, issue_project)
    return issue_project


def is_project_locked(issue_project):
    """워크스페이스가 잠금보관(status='9') 상태인지 확인합니다."""
    return issue_project and issue_project.status == '9'


def is_project_closed(issue_project):
    """워크스페이스가 닫힘(status='2') 상태인지 확인합니다."""
    return issue_project and issue_project.status == '2'


def get_issue_project_ids_with_permission(user, required_perm: str):
    """
    사용자가 required_perm을 보유한 비잠금(status != '9') IssueProject PK 목록을 반환합니다.
    (직접 멤버십 + is_inherit_members=True 하위 워크스페이스 상속 포함)
    """
    if not user or not user.is_authenticated:
        return []

    from work.models.project import IssueProject as _IssueProject
    direct_ip_ids = set(
        _IssueProject.objects.filter(members__user=user).values_list('pk', flat=True)
    )
    if not direct_ip_ids:
        return []

    candidate_ip_ids = set(direct_ip_ids)
    frontier = list(direct_ip_ids)
    while frontier:
        child_ids = list(
            _IssueProject.objects.filter(
                parent_id__in=frontier,
                is_inherit_members=True,
            ).exclude(pk__in=candidate_ip_ids).values_list('pk', flat=True)
        )
        if not child_ids:
            break
        candidate_ip_ids.update(child_ids)
        frontier = child_ids

    candidate_ips = _IssueProject.objects.filter(
        pk__in=candidate_ip_ids,
    ).exclude(status='9').select_related('parent')

    allowed_ids = []
    for ip in candidate_ips:
        perms = set(ip.get_user_permissions(user))
        if required_perm in perms:
            allowed_ids.append(ip.pk)
    return allowed_ids


def get_project_ids_with_permission(user, required_perm: str):
    """
    [H-7] 사용자가 특정 required_perm을 실제로 보유한 IBS 프로젝트 ID 목록을 반환합니다.

    직접 멤버십뿐 아니라 상위 워크스페이스로부터의 멤버 상속(is_inherit_members=True)까지 포함하여
    IssueProject.get_user_permissions()를 통해 required_perm 보유 여부를 검증합니다.
    """
    if not user or not user.is_authenticated:
        return []

    from work.models.project import IssueProject as _IssueProject
    allowed_ip_ids = get_issue_project_ids_with_permission(user, required_perm)
    if not allowed_ip_ids:
        return []
    return list(
        _IssueProject.objects.filter(
            pk__in=allowed_ip_ids,
            project__isnull=False,
        ).values_list('project__id', flat=True)
    )


def get_member_project_ids(user):
    """사용자가 멤버십(상위 워크스페이스 상속 포함)을 보유한 비잠금(status != '9') IBS 프로젝트 PK 목록을 반환합니다."""
    if not user or not user.is_authenticated:
        return []

    from work.models.project import IssueProject as _IssueProject
    direct_ip_ids = set(
        _IssueProject.objects.filter(members__user=user).values_list('pk', flat=True)
    )
    if not direct_ip_ids:
        return []

    candidate_ip_ids = set(direct_ip_ids)
    frontier = list(direct_ip_ids)
    while frontier:
        child_ids = list(
            _IssueProject.objects.filter(
                parent_id__in=frontier,
                is_inherit_members=True,
            ).exclude(pk__in=candidate_ip_ids).values_list('pk', flat=True)
        )
        if not child_ids:
            break
        candidate_ip_ids.update(child_ids)
        frontier = child_ids

    return list(
        _IssueProject.objects.filter(
            pk__in=candidate_ip_ids,
            project__isnull=False,
        ).exclude(status='9').values_list('project__id', flat=True)
    )


def get_company_ids_with_permission(user, required_perm: str = None):
    """
    사용자가 접근 권한을 보유한 회사(Company) PK 목록을 반환합니다.
    1. 슈퍼유저: 잠금 보관(status='9') 본사 워크스페이스를 제외한 회사 ID 반환
       (work_manager는 본사 보안 격리 원칙에 따라 HQ 명시적 권한 필요)
    2. 본사 워크스페이스(IssueProject type='1', 비잠금) 멤버십 및 required_perm 보유 회사 ID
    3. required_perm 미지정 시에만 소속 Staff 회사 ID 보완 포함 (빈 이메일 매칭 금지)
    """
    if not user or not user.is_authenticated:
        return []

    from company.models import Company, Staff
    from work.models.project import IssueProject

    if user.is_superuser:
        locked_company_ids = IssueProject.objects.filter(
            type='1', status='9', company__isnull=False
        ).values_list('company_id', flat=True)
        return list(Company.objects.exclude(id__in=locked_company_ids).values_list('id', flat=True))

    from django.db.models import Q

    allowed_company_ids = set()

    # 1. 본사 워크스페이스(type='1', 비잠금) 멤버십 및 권한 검증
    hq_ips = IssueProject.objects.filter(
        type='1',
        members__user=user,
        company__isnull=False,
    ).exclude(status='9').select_related('company')

    for ip in hq_ips:
        if required_perm:
            perms = set(ip.get_user_permissions(user))
            if required_perm in perms:
                allowed_company_ids.add(ip.company_id)
        else:
            allowed_company_ids.add(ip.company_id)

    # 2. required_perm이 지정되지 않은 일반 소속 조회에서만 Staff 소속 보완 (퇴사자 및 잠금 HQ 제외)
    if not required_perm:
        locked_company_ids = set(get_locked_hq_company_ids())
        staff = getattr(user, 'staff', None)
        if staff and getattr(staff, 'status', None) != '4' and staff.company_id:
            if staff.company_id not in locked_company_ids:
                allowed_company_ids.add(staff.company_id)
        staff_q = Q(user=user)
        user_email = (getattr(user, 'email', '') or '').strip()
        if user_email:
            staff_q = staff_q | Q(email=user_email)
        for cid in Staff.objects.filter(
            staff_q,
            company__isnull=False,
        ).exclude(status='4').values_list('company_id', flat=True):
            if cid not in locked_company_ids:
                allowed_company_ids.add(cid)

    return list(allowed_company_ids)


def get_locked_hq_company_ids():
    """잠금 보관(status='9')된 본사 워크스페이스(type='1')를 가진 회사 ID 목록(서브쿼리 호환 QuerySet)을 반환합니다."""
    from work.models.project import IssueProject
    return IssueProject.objects.filter(
        type='1', status='9', company__isnull=False
    ).values_list('company_id', flat=True)


def has_company_ledger_manage_perm(user, company_id) -> bool:
    """
    특정 회사(company_id)에 대해 본사 원장 관리자('hq.ledger.manage') 권한이 있는지 검증합니다.
    - 본사 보안 격리 원칙: work_manager 전역 우회를 허용하지 않고 is_superuser만 예외 허용
    - 잠금 보관(status='9') 본사 워크스페이스는 슈퍼유저를 포함해 차단
    - 회사 스코프 고정: 타 회사의 hq.ledger.manage 권한이 전이되지 않음
    """
    if not user or not getattr(user, 'is_authenticated', False) or not company_id:
        return False

    from work.models.project import IssueProject
    hq_projects = list(
        IssueProject.objects.filter(type='1', company_id=company_id).order_by('id')
    )
    if any(is_project_locked(ip) for ip in hq_projects):
        # 잠금된 본사 워크스페이스가 있는 회사는 활성 본사 워크스페이스가 남지 않으면 차단
        if not [ip for ip in hq_projects if not is_project_locked(ip)]:
            return False

    if user.is_superuser:
        return True

    for ip in hq_projects:
        if is_project_locked(ip) or is_project_closed(ip):
            continue
        if 'hq.ledger.manage' in set(ip.get_user_permissions(user)):
            return True
    return False


def build_accessible_document_queryset(user, base_qs=None):
    """사용자 권한·회사·보안등급·블라인드·잠금 상태를 모두 반영한 열람 가능 Document 쿼리셋 반환"""
    from django.db.models import Q
    from company.models import Staff, StaffAssignment
    from docs.models import Document
    from work.models.project import Member

    qs = (base_qs if base_qs is not None else Document.objects.all()).exclude(issue_project__status='9')
    if not user or not user.is_authenticated:
        return qs.none()
    if user.is_superuser or getattr(user, 'work_manager', False):
        return qs

    readable_ip_ids = get_issue_project_ids_with_permission(user, 'docs.read')
    user_dept_ids = StaffAssignment.objects.filter(
        staff__user=user, department__isnull=False
    ).values_list('department_id', flat=True)

    user_company_ids = set(
        Staff.objects.filter(user=user, company__isnull=False).values_list('company_id', flat=True)
    ) | set(
        Member.objects.filter(user=user, project__company__isnull=False).values_list('project__company_id', flat=True)
    )
    user_email = (getattr(user, 'email', '') or '').strip()
    if user_email:
        user_company_ids |= set(
            Staff.objects.filter(email=user_email, company__isnull=False).values_list('company_id', flat=True)
        )

    company_scope_q = Q(issue_project__company__isnull=True) | Q(issue_project__company_id__in=user_company_ids)
    public_q = Q(issue_project__is_public=True) & company_scope_q
    workspace_q = Q(issue_project_id__in=readable_ip_ids) | public_q

    visibility_q = (
        (Q(security_level=Document.SECURITY_COMPANY) & company_scope_q)
        | (Q(security_level=Document.SECURITY_PROJECT) & Q(issue_project_id__in=readable_ip_ids))
        | (Q(security_level=Document.SECURITY_TEAM) & Q(creator_id__isnull=False) & Q(creator__staff__assignments__department_id__in=user_dept_ids))
        | Q(creator=user)
        | Q(allowed_users=user)
    )

    return qs.filter(workspace_q).filter(visibility_q).filter(is_blind=False).distinct()


def build_accessible_post_queryset(
    user,
    base_qs=None,
    include_secret_blind_placeholders: bool = False,
    require_module_enabled: bool = False,
    search_able_only: bool = False,
):
    """사용자 권한·공개범위·비밀/블라인드·잠금 상태를 반영한 Post 쿼리셋 반환"""
    from django.db.models import Q
    from forum.models import Post

    qs = (
        base_qs if base_qs is not None else Post.objects.all()
    ).filter(deleted__isnull=True).exclude(forum__project__status='9')

    if require_module_enabled:
        qs = qs.filter(Q(forum__project__module__isnull=True) | Q(forum__project__module__forum=True))
    if search_able_only:
        qs = qs.filter(forum__search_able=True)

    if not user or not user.is_authenticated:
        return qs.none()
    if user.is_superuser:
        return qs

    readable_ip_ids = get_issue_project_ids_with_permission(user, 'forum.read')
    workspace_q = Q(forum__project__is_public=True) | Q(forum__project_id__in=readable_ip_ids)
    qs = qs.filter(workspace_q)

    if not include_secret_blind_placeholders:
        qs = qs.filter(
            (Q(is_blind=False) | Q(forum__manager=user))
            & (Q(is_secret=False) | Q(creator=user) | Q(forum__manager=user))
        )

    return qs.distinct()


