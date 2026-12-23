"""
sales/services.py
-----------------
수수료 정산 자동 계산 서비스 모듈.

직영 대행사 (is_direct_managed=True)
    계약에 배정된 담당자(SalesPerson)의 duty에 따라 상담사/팀장/본부장에게
    계층별로 수수료를 분배하여 CommissionPayout + PayoutContractDetail 생성.

    duty 별 지급 규칙:
      '1' (상담사) : 상담사=agent_fee, 소속 팀장=leader_fee, 소속 본부장=director_fee
      '2' (팀장)   : 팀장=(agent_fee + leader_fee), 소속 본부장=director_fee
      '3','4' (본부장/총괄): 본부장=(agent_fee + leader_fee + director_fee)

외주 대행사 (is_direct_managed=False)
    시행사는 대행사에게 전체 수수료 일괄 정산
    (agent_fee + leader_fee + director_fee + agency_fee) × 건수, VAT 10% 별도 표시.
    대행사가 소속 영업 인력에게 내부 재정산하는 구조.
    AgencyPayout + AgencyPayoutContractDetail 생성.
"""
from __future__ import annotations

from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q, Sum

from sales.models import (
    CommissionClawback,
    CommissionPayout,
    CommissionPolicy,
    ContractSalesAgent,
    AgencyPayout,
    AgencyPayoutContractDetail,
    PayoutContractDetail,
    SalesPerson,
    SettlementPeriod,
)


# ─────────────────────────────────────────────
# 내부 헬퍼
# ─────────────────────────────────────────────


def _resolve_policy(
    mapping: ContractSalesAgent,
    cached_policies: list[CommissionPolicy],
) -> CommissionPolicy | None:
    """
    계약 매핑에 명시된 정책을 우선 사용.
    없으면 사전 로드된 정책 목록(cached_policies)에서 계약일·차수·유니트 타입 기준으로 탐색.

    탐색 우선순위 (start_date DESC 정렬 기준):
      1) 차수(order_group) 일치 + 유니트 타입(unit_type) 일치 정책
      2) 차수 미지정(공통) + 유니트 타입 일치 정책
      3) 차수 일치 + 유니트 타입 미지정(차수 공통) 정책
      4) 차수 미지정 + 유니트 타입 미지정(프로젝트 전체 공통) 정책

    N+1 방지: 루프 외부에서 미리 가져온 리스트를 메모리 탐색으로 처리.
    날짜 검증(C-2 수정): contract_date가 start_date~end_date 구간에 포함될 때만 적용.
    """
    if mapping.policy_id:
        return mapping.policy

    order_group_id = getattr(mapping.contract, 'order_group_id', None)
    unit_type_id = getattr(mapping.contract, 'unit_type_id', None)
    contract_date = mapping.contract_date

    # 계약일이 없으면 날짜 비교 불가 → 정책 미적용
    if not contract_date:
        return None

    valid_date_policies = [
        p for p in cached_policies
        if p.start_date <= contract_date and (not p.end_date or p.end_date >= contract_date)
    ]

    # 1차: 차수 일치 + 유니트 타입 일치
    if order_group_id is not None and unit_type_id is not None:
        for policy in valid_date_policies:
            if policy.order_group_id == order_group_id and policy.unit_type_id == unit_type_id:
                return policy

    # 2차: 차수 공통(None) + 유니트 타입 일치
    if unit_type_id is not None:
        for policy in valid_date_policies:
            if policy.order_group_id is None and policy.unit_type_id == unit_type_id:
                return policy

    # 3차: 차수 일치 + 유니트 타입 공통(None)
    if order_group_id is not None:
        for policy in valid_date_policies:
            if policy.order_group_id == order_group_id and policy.unit_type_id is None:
                return policy

    # 4차: 프로젝트 전체 공통 (차수 None + 유니트 타입 None)
    for policy in valid_date_policies:
        if policy.order_group_id is None and policy.unit_type_id is None:
            return policy

    return None


def _find_leader(team, leader_cache: dict[int, SalesPerson] | None = None) -> SalesPerson | None:
    """팀 내 재직 중인 팀장(duty='2') 첫 번째 반환"""
    team_id = getattr(team, 'pk', None)
    if leader_cache is not None and team_id is not None:
        return leader_cache.get(team_id)
    return (
        SalesPerson.objects.filter(team=team, duty='2', status='1')
        .order_by('name')
        .first()
    )


def _find_director(team, director_cache: dict[int, SalesPerson] | None = None) -> SalesPerson | None:
    """
    현재 팀 및 상위 조직(parent 체인 전체)을 순회하며 가장 가까운 재직 중 본부장(duty='3' or '4') 탐색.
    (다단계 조직 및 순환 참조 방어 포함)
    """
    if team is None:
        return None
    curr = team
    visited: set[int] = set()
    search_teams = []
    while curr is not None and curr.pk not in visited:
        visited.add(curr.pk)
        search_teams.append(curr)
        curr = getattr(curr, 'parent', None)

    # 하위 팀보다 상위 본부(parent)의 본부장을 우선 탐색하되,
    # 상위 조직이 없는 단일 팀이면 현재 팀에서 탐색
    ordered_teams = search_teams[1:] if len(search_teams) > 1 else search_teams
    for candidate in ordered_teams:
        cid = getattr(candidate, 'pk', None)
        if director_cache is not None and cid is not None:
            found = director_cache.get(cid)
            if found:
                return found
        elif cid is not None:
            found = (
                SalesPerson.objects.filter(team=candidate, duty__in=('3', '4'), status='1')
                .order_by('duty', 'name')
                .first()
            )
            if found:
                return found
    return None


def _build_direct_targets(
    person: SalesPerson,
    team,
    policy: CommissionPolicy,
    leader_cache: dict[int, SalesPerson] | None = None,
    director_cache: dict[int, SalesPerson] | None = None,
) -> tuple[list[tuple[SalesPerson, int, str]], int]:
    """
    직영 체제 수수료 수령자 목록 및 귀속 이익(미지급 fee) 계산.

    버블업(Bubble-Up) 규칙:
      - 팀장 없음 + 본부장 있음  → 본부장이 leader_fee + director_fee 합산 수령
      - 팀장 있음 + 본부장 없음  → 팀장은 leader_fee만 수령, director_fee → 귀속
      - 팀장 없음 + 본부장 없음  → leader_fee + director_fee 전액 → 귀속
      * 귀속(unallocated_fee): 직영 대행사에는 표시만, 외주는 합산 지급 대상

    Returns:
        targets: [(SalesPerson, fee, role_type), ...]
        unallocated_fee: 팀장/본부장 부재로 귀속된 fee 합계 (양수)
    """
    duty = person.duty
    leader = _find_leader(team, leader_cache=leader_cache)
    director = _find_director(team, director_cache=director_cache)
    targets: list[tuple[SalesPerson, int, str]] = []
    unallocated_fee = 0

    if duty == '1':  # 상담사가 담당자
        targets.append((person, policy.agent_fee, 'agent'))

        if leader and director:
            # 정상 구조: 팀장 + 본부장 모두 존재
            targets.append((leader, policy.leader_fee, 'leader'))
            targets.append((director, policy.director_fee, 'director'))
        elif not leader and director:
            # 팀장 없음 → 본부장이 leader_fee + director_fee 합산 수령
            targets.append((director, policy.leader_fee + policy.director_fee, 'director'))
        elif leader and not director:
            # 본부장 없음 → 팀장은 leader_fee만, director_fee → 귀속
            targets.append((leader, policy.leader_fee, 'leader'))
            unallocated_fee += policy.director_fee
        else:
            # 팀장도 본부장도 없음 → 전액 귀속
            unallocated_fee += policy.leader_fee + policy.director_fee

    elif duty == '2':  # 팀장이 직접 담당
        if director:
            targets.append((person, policy.agent_fee + policy.leader_fee, 'leader'))
            targets.append((director, policy.director_fee, 'director'))
        else:
            # 본부장 없음 → 팀장이 agent+leader 수령, director_fee → 귀속
            targets.append((person, policy.agent_fee + policy.leader_fee, 'leader'))
            unallocated_fee += policy.director_fee

    elif duty in ('3', '4'):  # 본부장/총괄이 직접 담당
        targets.append((person, policy.agent_fee + policy.leader_fee + policy.director_fee, 'director'))

    else:  # 지원/기타 → 상담사 기준 처리
        targets.append((person, policy.agent_fee, 'agent'))
        if leader and director:
            targets.append((leader, policy.leader_fee, 'leader'))
            targets.append((director, policy.director_fee, 'director'))
        elif not leader and director:
            targets.append((director, policy.leader_fee + policy.director_fee, 'director'))
        elif leader and not director:
            targets.append((leader, policy.leader_fee, 'leader'))
            unallocated_fee += policy.director_fee
        else:
            unallocated_fee += policy.leader_fee + policy.director_fee

    valid_targets = [(p, fee, role) for p, fee, role in targets if p is not None and fee > 0]
    return valid_targets, unallocated_fee


def validate_org_health(project) -> dict:
    """
    직영 영업 조직 무결성 검사.
    에러를 발생시키지 않고 문제 항목 목록을 반환한다.
    severity: 'error' (계약 정산 누락), 'warning' (fee 귀속 발생)

    N+1 수정: 팀마다 개별 COUNT/EXISTS를 호출하던 방식 →
             팀별 duty 분포를 한 번에 집계 후 메모리에서 판별.
    """
    from django.utils import timezone as tz
    from sales.models import SalesAgency, SalesTeam, SalesPerson, CommissionPolicy
    from items.models import UnitType

    items = []
    today = tz.localdate()

    direct_agencies = SalesAgency.objects.filter(
        project=project, is_direct_managed=True, is_active=True
    )

    for agency in direct_agencies:
        # 활성 하위 팀이 없는 최하위 활성 팀(leaf team)만 검사 (비활성 하위 팀만 가진 팀도 누락 없이 포함)
        active_child_exists = SalesTeam.objects.filter(parent=OuterRef('pk'), is_active=True)
        leaf_teams = list(
            SalesTeam.objects.filter(agency=agency, is_active=True)
            .annotate(has_active_child=Exists(active_child_exists))
            .filter(has_active_child=False)
            .select_related('parent')
        )

        if not leaf_teams:
            continue

        # 다단계 상위 본부 탐색을 위한 팀 parent 매핑 로드
        parent_map: dict[int, int | None] = dict(
            SalesTeam.objects.filter(agency=agency).values_list('pk', 'parent_id')
        )

        # ── N+1 제거: 팀별 duty 분포를 한 번에 집계 ──
        # 자신 팀 + 모든 상위 본부까지 한 번에 커버하기 위해 agency 전체 재직자 집계
        duty_counts = (
            SalesPerson.objects
            .filter(team__agency=agency, status='1')
            .values('team_id', 'duty')
            .annotate(cnt=Count('id'))
        )
        # {team_id: {duty: count}} 형태로 변환
        duty_map: dict[int, dict[str, int]] = {}
        for row in duty_counts:
            duty_map.setdefault(row['team_id'], {})[row['duty']] = row['cnt']

        for team in leaf_teams:
            # 상담사(duty='1')가 없는 팀은 검사 불필요
            if not duty_map.get(team.pk, {}).get('1', 0):
                continue

            has_leader = bool(duty_map.get(team.pk, {}).get('2', 0))
            ancestor_ids: list[int] = []
            curr_id = parent_map.get(team.pk)
            visited: set[int] = {team.pk}
            while curr_id is not None and curr_id not in visited:
                visited.add(curr_id)
                ancestor_ids.append(curr_id)
                curr_id = parent_map.get(curr_id)
            search_ids = ancestor_ids if ancestor_ids else [team.pk]
            has_director = any(
                duty_map.get(sid, {}).get('3', 0) or duty_map.get(sid, {}).get('4', 0)
                for sid in search_ids
            )

            if not has_leader and not has_director:
                items.append({
                    'type': 'NO_LEADER_NO_DIRECTOR',
                    'severity': 'warning',
                    'agency': agency.name,
                    'team': str(team),
                    'message': (
                        f'[{agency.name}] {team.name} 팀에 팀장·본부장이 모두 없습니다. '
                        f'leader_fee + director_fee가 대행사에 귀속됩니다.'
                    ),
                })
            elif not has_leader:
                items.append({
                    'type': 'NO_LEADER',
                    'severity': 'warning',
                    'agency': agency.name,
                    'team': str(team),
                    'message': (
                        f'[{agency.name}] {team.name} 팀에 팀장이 없습니다. '
                        f'본부장이 leader_fee + director_fee를 합산 수령합니다.'
                    ),
                })
            elif not has_director:
                items.append({
                    'type': 'NO_DIRECTOR',
                    'severity': 'warning',
                    'agency': agency.name,
                    'team': str(team),
                    'message': (
                        f'[{agency.name}] {team.name} 팀의 상위 본부에 본부장이 없습니다. '
                        f'director_fee가 대행사에 귀속됩니다.'
                    ),
                })

    # ── 수수료 정책 미등록 타입 확인 ──
    # 유니트 타입별 정책 존재 여부를 한 번에 확인
    active_policy_type_ids = set(
        CommissionPolicy.objects
        .filter(project=project, is_active=True, start_date__lte=today)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
        .values_list('unit_type_id', flat=True)
    )
    has_common_policy = None in active_policy_type_ids  # unit_type__isnull=True인 공통 정책

    for ut in UnitType.objects.filter(project=project):
        if ut.pk not in active_policy_type_ids and not has_common_policy:
            items.append({
                'type': 'NO_POLICY',
                'severity': 'error',
                'unit_type': ut.name,
                'message': (
                    f'[{ut.name}] 타입에 적용 가능한 활성 수수료 정책이 없습니다. '
                    f'해당 타입 계약 건은 정산에서 제외됩니다.'
                ),
            })

    errors = [i for i in items if i['severity'] == 'error']
    return {
        'is_healthy': len(errors) == 0,
        'error_count': len(errors),
        'warning_count': len(items) - len(errors),
        'items': items,
    }


# ─────────────────────────────────────────────
# 퍼블릭 서비스 함수
# ─────────────────────────────────────────────

@transaction.atomic
def generate_period_payouts(period: SettlementPeriod) -> dict:
    """
    정산 회차(period)에 해당하는 기간 내 계약 매핑을 조회하고,
    직영/외주 분기에 따라 CommissionPayout 또는 AgencyPayout을 자동 생성/갱신한다.

    @transaction.atomic: Celery/Management Command 등 View 외부에서 직접 호출 시에도
                         실패 시 전체 롤백을 보장한다. (H-3 수정)

    Returns:
        {
            'direct_person_count': int,  # 직영 정산 인원 수
            'agency_count':        int,  # 외주 대행사 수
            'total_contracts':     int,  # 총 계약 건수
            'total_gross_amount':  int,  # 직영 총 지급액
            'total_agency_amount': int,  # 외주 총 지급액 (VAT 포함)
        }
    """
    # ── H-1 수정: 정책 사전 캐싱 (루프 내 N+1 방지) ──
    # is_active인 정책을 모두 로드하여 메모리 탐색으로 처리.
    # start_date DESC 정렬로 가장 최신 정책이 먼저 매칭됨.
    cached_policies = list(
        CommissionPolicy.objects.filter(
            project=period.project, is_active=True
        ).order_by('-start_date', '-id').select_related('unit_type', 'order_group')
    )

    # ── N+1 방지: 프로젝트 내 재직 중인 팀장(2) 및 본부장(3, 4) 인력 사전 캐싱 ──
    active_supervisors = list(
        SalesPerson.objects.filter(
            team__agency__project=period.project,
            duty__in=('2', '3', '4'),
            status='1',
        ).select_related('team').order_by('duty', 'name')
    )
    leader_cache: dict[int, SalesPerson] = {}
    director_cache: dict[int, SalesPerson] = {}
    for sp in active_supervisors:
        if sp.duty == '2' and sp.team_id not in leader_cache:
            leader_cache[sp.team_id] = sp
        elif sp.duty in ('3', '4') and sp.team_id not in director_cache:
            director_cache[sp.team_id] = sp

    # 다단계 조직 상위 탐색을 위한 팀 맵 캐싱 (루프 내 parent lazy load N+1 방지)
    from sales.models import SalesTeam
    team_map: dict[int, SalesTeam] = {
        t.pk: t
        for t in SalesTeam.objects.filter(agency__project=period.project)
    }
    for t in team_map.values():
        t.parent = team_map.get(t.parent_id) if t.parent_id else None

    # ── 이중 정산 방지: 이미 다른 정산 회차에 포함된 계약건 제외 ──
    other_settled_contract_ids = set(
        PayoutContractDetail.objects.filter(
            payout__period__project=period.project,
        ).exclude(payout__period=period).values_list('contract_id', flat=True)
    ) | set(
        AgencyPayoutContractDetail.objects.filter(
            payout__period__project=period.project,
        ).exclude(payout__period=period).values_list('contract_id', flat=True)
    )

    # ── 정산 대상 계약 수집 ──
    # 1. 활성 계약(contract__is_active=True) 중 회차 마감일(end_date) 이전의 계약 (과거 미정산 소급건 포함)
    # 2. 관리자가 '정산 승인(is_settlement_approved=True)' 처리한 건만 포함 (서류 미비/분납 중인 보류건 자동 제외)
    # 3. 이미 다른 회차에 배정/정산 완료된 건은 절대 제외 (이중 정산 방지)
    mappings = ContractSalesAgent.objects.filter(
        contract__project=period.project,
        contract__is_active=True,
        contract_date__lte=period.end_date,
        is_settlement_approved=True,
    ).select_related(
        'contract__order_group',
        'contract__unit_type',
        'agency',
        'sales_person__team__agency',
        'team__agency',
        'policy',
    )

    if other_settled_contract_ids:
        mappings = mappings.exclude(contract_id__in=other_settled_contract_ids)

    # ── 재계산 시 기존 회차의 환수금 상계 및 미상계 이월 레코드 초기화 ──
    # 환수금 영구 유실 방지: 이전 실행에서 생성된 미상계 이월건을 삭제하고,
    # 기존 회차 Payout에 상계되었던 clawback들을 미상계로 복원한다.
    prev_clawback_person_ids = set(
        CommissionClawback.objects.filter(settled_payout__period=period)
        .values_list('sales_person_id', flat=True)
    )
    CommissionClawback.objects.filter(origin_payout__period=period, is_settled=False).delete()
    CommissionClawback.objects.filter(settled_payout__period=period).update(
        is_settled=False, settled_payout=None, settled_amount=0
    )

    # ── 직영 매핑: person_id → {person, [(contract, fee, role_type)]} ──
    direct_map: dict[int, dict] = {}
    # ── 대행사 매핑: agency_id → {agency, is_direct, [(contract, fee)], unallocated_fee} ──
    agency_map: dict[int, dict] = {}

    # 실제 계약 건수 (cascade 중복 제외한 원천 계약 수)
    direct_contract_count = 0
    agency_contract_count = 0
    direct_agency_fee_total = 0  # 직영 대행사 차지(agency_fee) 합계
    direct_supply_price = 0      # 직영 계약 총 분양수수료 공급가액 (인력 수수료 + 대행사 차지 + MGM)
    total_mgm_fee = 0            # 직영 + 외주 MGM 수수료 합계

    for m in mappings:
        agency = m.agency or (m.team.agency if m.team else None)
        if not agency:
            continue
        is_direct = agency.is_direct_managed
        policy = _resolve_policy(m, cached_policies)
        mgm_fee = int(m.mgm_fee or 0)
        total_mgm_fee += mgm_fee

        if is_direct:
            direct_contract_count += 1
            agency_fee = policy.agency_fee if policy else 0
            direct_agency_fee_total += agency_fee

            # 계약 건당 총 공급가액 (인력 수수료 + 대행사 수수료 + MGM 수수료)
            unit_total_fee = (
                (policy.agent_fee + policy.leader_fee + policy.director_fee + policy.agency_fee)
                if policy else 0
            ) + mgm_fee
            direct_supply_price += unit_total_fee

            # 직영 대행사 청구 집계용
            aid = agency.pk
            if aid not in agency_map:
                agency_map[aid] = {
                    'agency': agency,
                    'is_direct': True,
                    'contracts': [],
                    'unallocated_fee': 0,
                }
            agency_map[aid]['contracts'].append({
                'contract': m.contract,
                'fee': unit_total_fee,
            })

            if m.sales_person:
                resolved_team = team_map.get(m.team_id) or team_map.get(m.sales_person.team_id) or m.team or m.sales_person.team
                # 직영 운영인력 계층별 타깃 (bubble-up 로직 적용)
                if policy:
                    targets, unallocated = _build_direct_targets(
                        m.sales_person, resolved_team, policy,
                        leader_cache=leader_cache, director_cache=director_cache
                    )
                    # 귀속 fee를 직영 대행사에 누적
                    agency_map[aid]['unallocated_fee'] += unallocated
                else:
                    targets = []

                if mgm_fee > 0:
                    targets.append((m.sales_person, mgm_fee, 'mgm'))

                for person, fee, role in targets:
                    pid = person.pk
                    if pid not in direct_map:
                        direct_map[pid] = {
                            'person': person,
                            'contracts': [],
                        }
                    direct_map[pid]['contracts'].append({
                        'contract': m.contract,
                        'fee': fee,
                        'role_type': role,
                    })
            else:
                # 직영 대행사에 담당 영업직원이 미배정된 경우: 외주로 오분류하지 않고 귀속 이익으로 집계
                agency_map[aid]['unallocated_fee'] += max(0, unit_total_fee - agency_fee)
        else:
            # 외주: 대행사 단위 집계
            # 외주 대행사가 소속 영업 인력에게 재정산하므로,
            # 시행사는 (agent_fee + leader_fee + director_fee + agency_fee + mgm_fee) 전액을 대행사에 일괄 지급.
            agency_contract_count += 1
            aid = agency.pk
            total_policy_fee = (
                (policy.agent_fee + policy.leader_fee + policy.director_fee + policy.agency_fee)
                if policy else 0
            ) + mgm_fee
            if aid not in agency_map:
                agency_map[aid] = {
                    'agency': agency,
                    'is_direct': False,
                    'contracts': [],
                    'unallocated_fee': 0,
                }
            agency_map[aid]['contracts'].append({
                'contract': m.contract,
                'fee': total_policy_fee,
            })


    # ── 금회차 정산 대상에서 제외된 기존 명세만 선택 삭제 (수기 입력된 base_pay, bonus_amount, note 보존) ──
    period.payouts.exclude(sales_person_id__in=direct_map.keys()).delete()
    period.agency_payouts.exclude(agency_id__in=agency_map.keys()).delete()

    # ── 직영 CommissionPayout 생성/갱신 ──
    direct_person_count = 0

    for pid, data in direct_map.items():
        person: SalesPerson = data['person']
        c_list = data['contracts']
        comm_sum = sum(c['fee'] for c in c_list)
        # 동일 계약에 agent + mgm 등 복수 상세가 생성되더라도 계약 건수는 고유 계약 기준으로 산출
        c_count = len({c['contract'].pk for c in c_list})

        existing_payout = CommissionPayout.objects.filter(period=period, sales_person=person).first()
        existing_base = existing_payout.base_pay if existing_payout else 0
        existing_bonus = existing_payout.bonus_amount if existing_payout else 0
        available = existing_base + comm_sum + existing_bonus

        # 프로젝트 범위 내 미상계 환수금 FIFO 부분 상계 및 잔액 자동 이월
        clawbacks = list(
            CommissionClawback.objects.filter(
                sales_person=person,
                contract__project=period.project,
                is_settled=False,
            ).order_by('created_at', 'id')
        )
        remaining = available
        actual_deduction = 0
        full_settle: list[CommissionClawback] = []
        partial_settle: tuple[CommissionClawback, int, int] | None = None
        for cb in clawbacks:
            if remaining <= 0:
                break
            if cb.amount <= remaining:
                full_settle.append(cb)
                actual_deduction += cb.amount
                remaining -= cb.amount
            else:
                partial_settle = (cb, remaining, cb.amount - remaining)
                actual_deduction += remaining
                remaining = 0
                break

        if existing_payout is None:
            payout = CommissionPayout.objects.create(
                period=period,
                sales_person=person,
                contract_count=c_count,
                commission_amount=comm_sum,
                deduction_amount=actual_deduction,
                bank_name=person.bank_name,
                account_number=person.account_number,
                account_holder=person.account_holder,
            )
        else:
            payout = existing_payout
            payout.contract_count = c_count
            payout.commission_amount = comm_sum
            if clawbacks or pid in prev_clawback_person_ids:
                payout.deduction_amount = actual_deduction
            payout.save()

        payout.contract_details.all().delete()
        PayoutContractDetail.objects.bulk_create([
            PayoutContractDetail(
                payout=payout,
                contract=c['contract'],
                role_type=c['role_type'],
                unit_fee=c['fee'],
            )
            for c in c_list
        ])

        for cb in full_settle:
            cb.is_settled = True
            cb.settled_payout = payout
            cb.settled_amount = cb.amount
            cb.save(update_fields=['is_settled', 'settled_payout', 'settled_amount'])

        if partial_settle is not None:
            cb, settled_amt, rollover_amt = partial_settle
            cb.is_settled = True
            cb.settled_payout = payout
            cb.settled_amount = settled_amt
            cb.save(update_fields=['is_settled', 'settled_payout', 'settled_amount'])
            CommissionClawback.objects.create(
                contract=cb.contract,
                sales_person=cb.sales_person,
                amount=rollover_amt,
                reason=f'[잔액 이월] {cb.reason}'[:255],
                is_settled=False,
                parent_clawback=cb,
                origin_payout=payout,
            )

        direct_person_count += 1

    # ── 대행사 AgencyPayout 생성/갱신 (직영 청구 + 외주 정산) ──
    agency_count = 0

    for aid, data in agency_map.items():
        agency = data['agency']
        is_direct = data.get('is_direct', False)
        c_list = data['contracts']
        fee_sum = sum(c['fee'] for c in c_list)
        c_count = len(c_list)
        unallocated = data.get('unallocated_fee', 0)

        note_parts = [
            '[직영 대행 청구] 운영인력 인센티브 + 대행사 몫 포함 (VAT 10% 별도 가산)'
            if is_direct else '[외주 대행 정산]'
        ]
        if unallocated > 0:
            note_parts.append(f'귀속 이익 {unallocated:,}원 포함 (팀장/본부장 부재로 미지급)')
        note_text = ' | '.join(note_parts)

        ap, created = AgencyPayout.objects.get_or_create(
            period=period,
            agency=agency,
            defaults={
                'contract_count': c_count,
                'agency_fee_sum': fee_sum,
                'unallocated_fee': unallocated,
                'business_number': agency.business_number,
                'note': note_text,
            },
        )
        if not created:
            ap.contract_count = c_count
            ap.agency_fee_sum = fee_sum
            ap.unallocated_fee = unallocated
            if not ap.note or ap.note.startswith('[직영 대행 청구]') or ap.note.startswith('[외주 대행 정산]'):
                ap.note = note_text
            ap.save()  # calculate_vat() called in save()

        ap.contract_details.all().delete()
        AgencyPayoutContractDetail.objects.bulk_create([
            AgencyPayoutContractDetail(
                payout=ap,
                contract=c['contract'],
                unit_fee=c['fee'],
            )
            for c in c_list
        ])

        agency_count += 1

    # 실제 원천 계약 건수 (cascade 중복 제외)
    total_contracts = direct_contract_count + agency_contract_count

    # ── 회차 전체 집계 갱신 ──
    direct_payouts = period.payouts.all()
    period.total_contracts = total_contracts
    period.total_gross_amount = direct_payouts.aggregate(s=Sum('gross_amount'))['s'] or 0
    period.total_tax_amount = direct_payouts.aggregate(s=Sum('total_tax'))['s'] or 0
    period.total_net_amount = direct_payouts.aggregate(s=Sum('net_amount'))['s'] or 0

    # 대행사 몫 및 시행사 청구 금액 (직영 + 외주 + MGM)
    external_supply_price = sum(
        sum(c['fee'] for c in data['contracts'])
        for data in agency_map.values()
        if not data.get('is_direct', False)
    )
    period.agency_fee_total = direct_agency_fee_total
    period.mgm_fee_total = total_mgm_fee
    period.billing_supply_price = direct_supply_price + external_supply_price
    period.billing_vat = (period.billing_supply_price // 100) * 10
    period.billing_total_amount = period.billing_supply_price + period.billing_vat
    period.save()

    # ── 조직 건강 상태 검사 (경고 수집) ──
    org_health = validate_org_health(period.project)

    agency_payouts = period.agency_payouts.all()
    total_agency_amount = agency_payouts.aggregate(s=Sum('total_amount'))['s'] or 0
    total_unallocated_fee = sum(data.get('unallocated_fee', 0) for data in agency_map.values())

    return {
        'direct_person_count': direct_person_count,
        'agency_count': agency_count,
        'total_contracts': total_contracts,
        'total_gross_amount': period.total_gross_amount,
        'total_agency_amount': total_agency_amount,
        'agency_fee_total': period.agency_fee_total,
        'total_mgm_fee': total_mgm_fee,
        'billing_supply_price': period.billing_supply_price,
        'billing_vat': period.billing_vat,
        'billing_total_amount': period.billing_total_amount,
        # 귀속 이익: 팀장/본부장 부재로 미지급된 fee 합계 (직영 대행사 귀속, 표시 전용)
        'total_unallocated_fee': total_unallocated_fee,
        # 조직 건강 상태 경고 목록
        'org_warnings': org_health['items'],
        'org_is_healthy': org_health['is_healthy'],
    }


def recalculate_period_totals(period: SettlementPeriod) -> SettlementPeriod:
    """
    개별 지급 명세(CommissionPayout / AgencyPayout)의 수정·추가·삭제 시
    상위 정산 회차(SettlementPeriod)의 합계 금액 필드를 재집계하여 동기화한다.
    """
    direct_payouts = period.payouts.all()
    agency_payouts = period.agency_payouts.all()

    period.total_gross_amount = direct_payouts.aggregate(s=Sum('gross_amount'))['s'] or 0
    period.total_tax_amount = direct_payouts.aggregate(s=Sum('total_tax'))['s'] or 0
    period.total_net_amount = direct_payouts.aggregate(s=Sum('net_amount'))['s'] or 0

    direct_cids = set(
        PayoutContractDetail.objects.filter(payout__period=period)
        .values_list('contract_id', flat=True)
    )
    agency_cids = set(
        AgencyPayoutContractDetail.objects.filter(payout__period=period)
        .values_list('contract_id', flat=True)
    )
    if direct_cids or agency_cids:
        period.total_contracts = len(direct_cids | agency_cids)
        direct_mgm = (
            PayoutContractDetail.objects.filter(payout__period=period, role_type='mgm')
            .aggregate(s=Sum('unit_fee'))['s'] or 0
        )
        outsource_cids = set(
            AgencyPayoutContractDetail.objects.filter(
                payout__period=period, payout__agency__is_direct_managed=False
            ).values_list('contract_id', flat=True)
        )
        outsource_mgm = (
            ContractSalesAgent.objects.filter(contract_id__in=outsource_cids)
            .aggregate(s=Sum('mgm_fee'))['s'] or 0
            if outsource_cids else 0
        )
        period.mgm_fee_total = direct_mgm + outsource_mgm
    elif not direct_payouts.exists() and not agency_payouts.exists():
        period.total_contracts = 0
        period.agency_fee_total = 0
        period.mgm_fee_total = 0

    supply_sum = agency_payouts.aggregate(s=Sum('agency_fee_sum'))['s'] or 0
    period.billing_supply_price = supply_sum
    period.billing_vat = (period.billing_supply_price // 100) * 10
    period.billing_total_amount = period.billing_supply_price + period.billing_vat

    period.save(update_fields=[
        'total_contracts', 'total_gross_amount', 'total_tax_amount', 'total_net_amount',
        'agency_fee_total', 'mgm_fee_total',
        'billing_supply_price', 'billing_vat', 'billing_total_amount', 'updated_at',
    ])
    return period
