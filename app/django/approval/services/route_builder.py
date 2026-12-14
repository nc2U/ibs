from decimal import Decimal, InvalidOperation
from django.db.models import Q
from company.models import StaffAssignment, Staff, Department
from ..models import DocumentType


def _is_joint_representative(user) -> bool:
    """사용자가 공동대표(joint) 등기 임원인지 안전하게 확인.

    staff.executive는 OneToOne 역참조로 RelatedObjectDoesNotExist가 발생할 수 있으므로
    try/except로 방어 처리합니다.
    """
    try:
        staff = getattr(user, 'staff', None)
        if not staff:
            return False
        executive = getattr(staff, 'executive', None)
        if not executive:
            return False
        return executive.represent_type == 'joint'
    except Exception:
        return False


AMOUNT_CONTENT_KEYS = (
    'amount',
    'total_amount',
    'contract_amount',
    'advance_amount',
    'requested_amount',
    'approval_budget',
    'financial_impact',
    'dispute_amount',
    'action_budget',
    'total_cost',
    'total_budget',
    'settlement_amount',
    'budget',
    'congratulation_amount',
    'estimated_amount',
    'price',
    'cost',
    'expense_amount',
    'payment_amount',
)


def extract_amount_from_content(content: dict | None) -> Decimal | None:
    """기안 문서 내용에서 금액 성격의 필드 값을 안전하게 Decimal로 추출 (NaN/Inf 차단)"""
    if not content or not isinstance(content, dict):
        return None
    for key in AMOUNT_CONTENT_KEYS:
        val = content.get(key)
        if val is not None and val != '':
            try:
                clean_val = str(val).replace(',', '').replace(' ', '').replace('원', '')
                dec_val = Decimal(clean_val)
                if dec_val.is_finite():
                    return dec_val
            except (InvalidOperation, ValueError, TypeError):
                continue
    return None


def _get_department_manager(dept: Department, added_user_ids: set):
    """
    부서의 책임자를 다각도로 탐색:
    1. Department.manager 지정 직원
    2. 해당 부서의 직책(Duty) 보유 StaffAssignment (팀장, 본부장, 실장, 부서장 등)

    added_user_ids: 이미 결재선에 추가된 사용자 ID 집합 (읽기 전용 참조 — 내부에서 갱신하지 않음)
    """
    # 1. Department.manager 명시된 경우 (재직 중이고 활성 계정인 경우만 결재선 포함)
    if (
        dept.manager
        and dept.manager.status == '1'
        and dept.manager.user
        and dept.manager.user.is_active
        and dept.manager.user.id not in added_user_ids
    ):
        manager_staff = dept.manager
        # 해당 부서에서의 보직 또는 주보직에서 직책 추출
        dept_assignment = manager_staff.assignments.filter(department=dept).first()
        duty = dept_assignment.duty if dept_assignment and dept_assignment.duty else manager_staff.duty
        return manager_staff.user, duty

    # 2. StaffAssignment에서 해당 부서의 '관리자' 직책 보유자 탐색 (재직 직원 + 활성 계정 한정, 팀원/MEMBER 제외)
    dept_assignments = StaffAssignment.objects.filter(
        department=dept,
        duty__isnull=False,
        staff__status='1',
        staff__user__is_active=True,
    ).exclude(
        Q(duty__code__iexact='MEMBER') | Q(duty__name__icontains='팀원')
    ).select_related('staff__user', 'duty')

    for a in dept_assignments:
        if a.staff and a.staff.user and a.staff.user.id not in added_user_ids:
            return a.staff.user, a.duty

    return None, None


def _get_company_ceos(company, added_user_ids: set):
    """
    회사의 대표이사(CEO) 사용자 목록을 다각도로 조회:
    1. StaffAssignment (duty.code='CEO' 또는 duty.name에 '대표이사'/'대표' 포함)
    2. Executive (임원 등기 정보에서 represent_type이 sole, joint, each인 경우)
    3. Company.ceo 대표자명과 일치하는 재직 Staff (fallback)

    added_user_ids에 포함된 사용자는 결과에서 제외됩니다.
    """
    ceo_users = []
    seen_ids = set(added_user_ids)

    # 1. StaffAssignment 기준 (재직 + 활성 계정)
    ceo_assignments = StaffAssignment.objects.filter(
        Q(duty__code__iexact='CEO') | Q(duty__name__icontains='대표이사') | Q(duty__name__icontains='대표'),
        company=company,
        staff__status='1',
        staff__user__is_active=True,
    ).select_related('staff__user')

    for a in ceo_assignments:
        if a.staff and a.staff.user and a.staff.user.id not in seen_ids:
            ceo_users.append(a.staff.user)
            seen_ids.add(a.staff.user.id)

    # 2. Executive 등기 임원 기준 (재직 + 활성 계정)
    executives = company.executives.filter(
        represent_type__in=['sole', 'joint', 'each'],
        staff__status='1',
        staff__user__is_active=True,
    ).select_related('staff__user')

    for ex in executives:
        if ex.staff and ex.staff.user and ex.staff.user.id not in seen_ids:
            ceo_users.append(ex.staff.user)
            seen_ids.add(ex.staff.user.id)

    # 3. Company.ceo 이름 일치 기준 (공동대표 쉼표/세미콜론 분리 지원, fallback)
    if not ceo_users and company and company.ceo:
        ceo_names = [n.strip() for n in company.ceo.replace(';', ',').split(',') if n.strip()]
        if ceo_names:
            matched_staffs = Staff.objects.filter(
                company=company,
                name__in=ceo_names,
                status='1',
                user__is_active=True,
            ).select_related('user')
            for s in matched_staffs:
                if s.user and s.user.id not in seen_ids:
                    ceo_users.append(s.user)
                    seen_ids.add(s.user.id)

    return ceo_users


def _find_highest_role_label(user, current_dept_label: str, company, current_dept=None, ceo_users: list = None):
    """
    동일 결재자가 하위 직책(팀장 등)과 상위 직책(본부장, 대표이사 등)을 겸직하고 있는 경우,
    결재선 및 문서에 표기될 최상위 공식 직함 라벨을 산출합니다.
    (예: 경영지원팀장 + 대표이사 → '대표이사 최종 승인')
    (예: 프로젝트1팀장 + 사업운영본부장 → '사업운영본부 본부장')

    ceo_users: 호출 측에서 이미 조회한 CEO 목록을 재사용하여 중복 쿼리 방지 (None이면 내부 조회)
    """
    if not user:
        return current_dept_label

    # 1. 대표이사(CEO) 겸직 여부 확인 (최우선)
    if company:
        # 호출 측 CEO 목록을 재사용; 없으면 새로 조회
        _ceo_users = ceo_users if ceo_users is not None else _get_company_ceos(company, set())
        if any(u.id == user.id for u in _ceo_users):
            is_joint = any(_is_joint_representative(u) for u in _ceo_users if u.id == user.id)
            return '공동대표 최종 승인' if is_joint else '대표이사 최종 승인'

    # 2. 상위 부서(본부장, 실장 등) 겸직 여부 확인
    if current_dept and company:
        # 탐색 시작 부서를 기억해 두어 "승격이 실제로 발생했는지" 판단 기준으로 사용
        initial_dept = current_dept
        highest_dept = None
        highest_duty_str = None

        search_dept = current_dept
        while search_dept:
            mgr_user, mgr_duty = _get_department_manager(search_dept, set())
            if mgr_user and mgr_user.id == user.id:
                # 이 사용자가 책임자인 가장 상위 부서를 누적 갱신
                highest_dept = search_dept
                if mgr_duty:
                    highest_duty_str = mgr_duty.name
            search_dept = search_dept.upper_depart

        # 탐색 시작 부서보다 높은 부서에서 책임자로 확인된 경우에만 라벨 승격
        if highest_dept and highest_dept.id != initial_dept.id:
            duty_name = highest_duty_str or '책임자'
            return f'{highest_dept.name} {duty_name}'

    return current_dept_label


def resolve_effective_final_authority(doc_type: DocumentType, content: dict = None, seal=None):
    """
    문서 유형 기본값, 공문 인장(seal), 금액별 조건부 전결 정책(ApprovalPolicyRule)을 종합 평가하여
    실제 적용될 (effective_final_duty, effective_final_level)을 반환합니다.
    """
    amount = extract_amount_from_content(content)
    effective_final_duty = doc_type.final_approval_duty
    effective_final_level = doc_type.final_dept_level

    # 🌟 공문 인장(CompanySeal)에 설정된 전결 기준 적용 (인장에 전결 직책/레벨이 지정된 경우 문서 유형 기본값보다 우선)
    if seal:
        if getattr(seal, 'final_approval_duty', None):
            effective_final_duty = seal.final_approval_duty
        if getattr(seal, 'final_dept_level', None):
            effective_final_level = seal.final_dept_level

    if amount is not None:
        for rule in doc_type.policy_rules.order_by('priority'):
            if rule.is_matched(amount):
                # 금액 구간에 매칭되는 첫 번째 규칙(최고 우선순위)의 전결 기준을 그대로 채택
                # (고액 규칙이 duty=None, level=None이면 기존 하한 전결 기준을 해제해 대표이사까지 상신)
                effective_final_duty = rule.final_approval_duty
                effective_final_level = rule.final_dept_level
                break

    return effective_final_duty, effective_final_level


def check_drafter_auto_approval(
    doc_type: DocumentType,
    drafter_user,
    assignment: StaffAssignment = None,
    content: dict = None,
    seal=None,
):
    """
    기안자가 단독/각자 대표이사 또는 해당 문서(금액별 전결 정책 및 인장 포함)의 최종 전결권자 본인이어서
    상신 즉시 자동 최종 승인 대상인지 판별하고 (is_auto_approvable, role_label)을 반환합니다.
    """
    # 고정 템플릿 방식(또는 인장에 고정 템플릿 연동)인 경우 자동 전결 생략
    if (seal and getattr(seal, 'route_template', None)) or doc_type.route_type == DocumentType.ROUTE_TEMPLATE:
        return False, ''

    from company.models import Company
    company = assignment.company if assignment else Company.objects.filter(is_default=True).first()
    ceo_users = _get_company_ceos(company, set()) if company else []
    is_ceo = bool(drafter_user) and (
        drafter_user in ceo_users or any(u.id == drafter_user.id for u in ceo_users)
    )
    if not is_ceo and drafter_user:
        if assignment and assignment.duty and (
            (assignment.duty.code or '').upper() == 'CEO' or '대표이사' in assignment.duty.name
        ):
            is_ceo = True
        elif company and StaffAssignment.objects.filter(
            Q(duty__code__iexact='CEO') | Q(duty__name__icontains='대표이사'),
            company=company,
            staff__user=drafter_user,
            staff__status='1',
            staff__user__is_active=True,
        ).exists():
            is_ceo = True

    if is_ceo:
        # 공동대표 체제(다른 대표가 존재)라면 자동 승인 불가
        if any(u.id != drafter_user.id for u in ceo_users):
            return False, ''
        return True, '대표이사 승인'

    _drafter_staff = getattr(drafter_user, 'staff', None) if drafter_user else None
    drafter_duty = (
        assignment.duty if assignment and assignment.duty
        else getattr(_drafter_staff, 'duty', None)
    )
    effective_final_duty, effective_final_level = resolve_effective_final_authority(doc_type, content, seal)

    is_final_authority = False
    if effective_final_duty and drafter_duty and drafter_duty.id == effective_final_duty.id:
        is_final_authority = True
    elif effective_final_level and assignment and assignment.department and assignment.department.level <= effective_final_level:
        mgr_user, _ = _get_department_manager(assignment.department, set())
        if mgr_user and drafter_user and mgr_user.id == drafter_user.id:
            is_final_authority = True

    if is_final_authority:
        role_label = f'{drafter_duty.name} 승인' if drafter_duty else '전결권자 승인'
        return True, role_label

    return False, ''


def build_dynamic_approval_route(doc_type: DocumentType, drafter_user, drafter_assignment: StaffAssignment = None, content: dict = None, seal=None):
    """
    기안자의 보직(소속 부서), 문서 유형의 전결 규정 및 금액별 조건부 정책(ApprovalPolicyRule),
    그리고 공문 인장(CompanySeal)의 전결 자격 규정에 따라 결재 단계 목록을 동적으로 생성합니다.
    동일인이 하위 직책과 상위 직책을 겸직(예: 팀장 겸 대표이사, 팀장 겸 본부장)하는 경우,
    동일 결재선 내에서 최상위 직함(대표이사, 본부장)으로 자동 승격(Highest Role Promotion)하여 표기합니다.
    """
    # 0. 인장에 고정 결재선 템플릿(route_template)이 연동된 경우 최우선 적용
    if seal and getattr(seal, 'route_template', None):
        tmpl = seal.route_template
        # 만약 동일 doc_type 내에서 step_order가 있는 경우 해당 doc_type의 전체 템플릿 로드
        doc_type_target = tmpl.doc_type
        templates = doc_type_target.route_templates.order_by('step_order').prefetch_related('approvers')
        if templates.exists():
            return [
                {
                    'step_order': t.step_order,
                    'role_label': t.role_label,
                    'approvers': list(t.approvers.all()),
                    'approver_ids': list(t.approvers.values_list('id', flat=True)),
                    'condition': t.condition,
                }
                for t in templates
            ]
        else:
            return [
                {
                    'step_order': tmpl.step_order,
                    'role_label': tmpl.role_label,
                    'approvers': list(tmpl.approvers.all()),
                    'approver_ids': list(tmpl.approvers.values_list('id', flat=True)),
                    'condition': tmpl.condition,
                }
            ]

    # 1. 고정 템플릿 방식인 경우
    if doc_type.route_type == DocumentType.ROUTE_TEMPLATE:
        templates = doc_type.route_templates.order_by('step_order').prefetch_related('approvers')
        return [
            {
                'step_order': tmpl.step_order,
                'role_label': tmpl.role_label,
                'approvers': list(tmpl.approvers.all()),
                'approver_ids': list(tmpl.approvers.values_list('id', flat=True)),
                'condition': tmpl.condition,
            }
            for tmpl in templates
        ]

    # 2. 조직도 기반 자동 결재선 생성 방식
    # 기안 보직 확인
    assignment = drafter_assignment
    if not assignment and drafter_user:
        assignment = StaffAssignment.objects.filter(
            staff__user=drafter_user, is_primary=True
        ).select_related('company', 'department', 'staff__position', 'duty').first()

        if not assignment:
            assignment = StaffAssignment.objects.filter(
                staff__user=drafter_user
            ).select_related('company', 'department', 'staff__position', 'duty').first()

    steps = []
    step_order = 1
    reached_final = False
    added_user_ids = {drafter_user.id} if drafter_user else set()

    from company.models import Company
    company = assignment.company if assignment else Company.objects.filter(is_default=True).first()

    # 조건부 전결 정책(ApprovalPolicyRule) 및 인장(CompanySeal) 전결 기준 통합 산출
    effective_final_duty, effective_final_level = resolve_effective_final_authority(doc_type, content, seal)

    # 기안자의 직책(Duty) 확인 (셀프 승인 방지용)
    # hasattr 단독 검사는 OneToOne 역참조 DoesNotExist를 잡지 못하므로 getattr 방어 패턴 사용
    _drafter_staff = getattr(drafter_user, 'staff', None) if drafter_user else None
    drafter_duty = (
        assignment.duty if assignment and assignment.duty
        else getattr(_drafter_staff, 'duty', None)
    )

    # 🌟 기안자가 대표이사(CEO)인 경우:
    # 대표이사보다 상위 부서 결재선은 존재하지 않으므로, 부서 순회를 생략하고 다른 공동대표 유무만 확인.
    # 이후 부서 순회 루프에서도 재사용하도록 미리 조회해 둠 (중복 쿼리 방지)
    all_ceo_users = _get_company_ceos(company, set()) if company else []
    is_drafter_ceo = bool(drafter_user) and any(u.id == drafter_user.id for u in all_ceo_users)

    if is_drafter_ceo:
        other_ceos = [u for u in all_ceo_users if u.id != drafter_user.id]
        if other_ceos:
            # 다른 공동대표들이 존재하는 경우 (공동대표 체제)
            is_joint = any(_is_joint_representative(u) for u in other_ceos)
            return [{
                'step_order': 1,
                'role_label': '공동대표 최종 승인' if is_joint else '대표이사 최종 승인',
                'approvers': other_ceos,
                'approver_ids': [u.id for u in other_ceos],
                'condition': 'AND' if is_joint else 'OR',
            }]
        # 단독/각자 대표이사인 경우: 결재선 0개 반환 (상신 즉시 자동 승인 처리)
        return []

    # 🌟 기안자가 해당 문서/인장의 최종 전결권자(예: 현장소장, 본부장 등) 본인인 경우:
    # 이미 최종 전결 권한을 가진 자가 직접 기안했으므로 추가 상신 단계 없이 즉시 자동 종결(0단계)
    is_drafter_final_authority = False
    if effective_final_duty and drafter_duty and drafter_duty.id == effective_final_duty.id:
        is_drafter_final_authority = True
    elif effective_final_level and assignment and assignment.department and assignment.department.level <= effective_final_level:
        # 기안자 자신이 해당 전결 레벨 부서의 책임자인 경우
        mgr_user, _ = _get_department_manager(assignment.department, set())
        if mgr_user and mgr_user.id == drafter_user.id:
            is_drafter_final_authority = True

    if is_drafter_final_authority:
        return []

    # (1) 일반/중간관리자 기안 시 부서 트리 상향 순회 (직속 부서장 → 상위 부서장 → ...)
    if assignment and assignment.department:
        current_dept = assignment.department
        visited_dept_ids = set()
        while current_dept and current_dept.id not in visited_dept_ids:
            visited_dept_ids.add(current_dept.id)
            manager_user, manager_duty = _get_department_manager(current_dept, added_user_ids)

            # 부서 책임자가 존재하고 기안자 본인이 아닌 경우에만 결재 단계 추가 (셀프 승인 방지)
            if manager_user and manager_user.id not in added_user_ids:
                added_user_ids.add(manager_user.id)

                duty_str = manager_duty.name if manager_duty else '책임자'
                base_label = f'{current_dept.name} {duty_str}'

                # 🌟 겸직 시 최상위 직함(대표이사 / 상위 본부장)으로 라벨 승격 판정
                # all_ceo_users를 전달해 루프 내 중복 CEO 쿼리 방지
                promoted_label = _find_highest_role_label(
                    manager_user, base_label, company,
                    current_dept=current_dept, ceo_users=all_ceo_users,
                )

                steps.append({
                    'step_order': step_order,
                    'role_label': promoted_label,
                    'approvers': [manager_user],
                    'approver_ids': [manager_user.id],
                    'condition': 'AND',
                })
                step_order += 1

                # 해당 책임자가 대표이사라면 회사 최종 결재에 도달한 것 → 전결 처리
                # 루프 초기에 조회한 all_ceo_users를 재사용 (추가 쿼리 없음)
                if any(u.id == manager_user.id for u in all_ceo_users):
                    reached_final = True
                    break

                # 전결 규정 체크: 직책 전결 (예: 팀장 전결, 본부장 전결)
                # ⚠️ 기안자 본인의 직책과 동일한 전결권인 경우, 셀프 승인 방지를 위해 종결하지 않고 상위로 계속 순회
                if effective_final_duty and manager_duty and manager_duty.id == effective_final_duty.id:
                    if not drafter_duty or drafter_duty.id != effective_final_duty.id:
                        reached_final = True
                        break

                # 전결 규정 체크: 부서 레벨 전결
                # level이 낮을수록 상위 부서 (예: 1=본부, 2=팀). final_dept_level=1이면 본부장까지만 승인.
                if effective_final_level and current_dept.level <= effective_final_level:
                    reached_final = True
                    break

            current_dept = current_dept.upper_depart

    # (2) 대표이사 최종 결재 단계 (전결 규정에 도달하지 않았거나 아직 대표이사가 결재선에 미포함된 경우)
    if not reached_final and company:
        # added_user_ids 기준으로 이미 결재선에 포함된 사용자를 제외하고 CEO 재조회
        ceo_users = _get_company_ceos(company, added_user_ids)

        if ceo_users:
            is_joint = any(_is_joint_representative(u) for u in ceo_users)
            condition = 'AND' if is_joint else 'OR'
            label = '공동대표 최종 승인' if is_joint else '대표이사 최종 승인'

            steps.append({
                'step_order': step_order,
                'role_label': label,
                'approvers': ceo_users,
                'approver_ids': [u.id for u in ceo_users],
                'condition': condition,
            })

    return steps
