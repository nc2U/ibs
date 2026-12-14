# 목표 관리 아키텍처 설계 v3.3 (간결형 초기 도입 + 고도화 방안)

> 상태: 설계안 (구현 전) / 개정일: 2026-12-14
> v3 변경점: 조직 성숙도가 낮은 초기 환경을 전제로 **"쉬운 핵심(Core)"** 과 **"고도화(Advanced)"** 를 분리. 핵심은 최소 모델·최소 화면·최소 규칙으로 구성하고, 고도화 항목은 핵심 모델을 깨지 않고 얹을 수 있도록 확장 지점만 확보한다.
> v3.2 변경점: 코드베이스 정밀 점검 결과 반영 — 문서 내부 모순(B7/B11) 해소, `ibs_perms.py` 기반 본사 권한·경로·스케줄러 정합화, `start_value`/`start_date`/`end_date` 및 진행률·경고 계산식 명문화, `Issue`/`Meeting` ↔ `Goal` 양방향 RLS 보안 경계 추가, 부록 A 실사 결과 확정.
> v3.3 변경점: UI/UX 상세 설계 반영 — `_nav.ts` `본사 관리` 메뉴 배치, 기존 화면 3대 접점(대시보드 `MyGoalWidget`·`usePhilosophy` 배너·업무/회의 체크인), 핵심 4개 화면 레이아웃·드로어 패턴·경과율 눈금선 UX 구체화 및 B15/B18 확정.

## 1. 설계 철학

1. **한 가지 개념, 한 개의 트리**: 모든 목표는 "목표(Goal)" 하나로 통일한다. 회사/부서/개인은 소유자만 다르다.
2. **쓰는 사람이 적게 입력**: 필수 입력은 제목·소유자·기간·달성 기준 정도로 제한한다. 나머지는 자동(기본값) 처리한다.
3. **기존 흐름에 붙인다**: 회의와 업무(이미 사용 중인 기능)에 "목표 선택" 한 칸을 추가하는 방식으로 익숙하게 시작한다.
4. **규칙은 느슨하게 시작**: 승인·검증·자동 판정 등 통제 기능은 처음엔 끄거나 권고 수준으로 두고, 정착 후 강화한다.
5. **기존 모델 보호**: `company`(Department/Staff) 는 읽기 전용 참조, `work` 는 nullable 필드 추가만 한다.

## 2. 핵심(Core) 범위 — 초기 도입

### 2.1 사용자 관점 흐름 (3단계로 단순화)
```
① 경영진: 올해 전사 목표 등록 (필요 시 사명/중장기는 '설명 글'로만 기재)
② 부서장: 전사 목표 중 하나를 골라 "우리 부서 목표" 등록 (하위 부서도 같은 방식)
③ 구성원: 부서 목표 중 하나를 골라 "내 목표" 등록
→ 상위자는 '내 조직 목표' 화면에서 하위 목표 진행 상황을 한눈에 확인
```
- 초기에는 **연간 + 분기** 두 주기만 제공한다. 월간·중장기·사명 별도 계층은 고도화로 미룬다.
- 사명·비전은 `Company` 모델이나 더미 `Goal`을 추가하지 않고, 기존 `usePhilosophy()`(`CompanyPhilosophyWidget` / `CompanyPhilosophyModal`)를 전사 목표 상단 배너로 직접 재사용한다.

### 2.2 데이터 모델 (모델 2개)

**Goal**
| 필드 | 설명 |
|---|---|
| `company` | FK Company (`CASCADE` 또는 `PROTECT`) |
| `title`, `description` | 목표명, 설명 |
| `owner_type` | `company` / `department` / `staff` (3종) |
| `department` / `staff` | FK (`null`, `on_delete=PROTECT` 또는 `SET_NULL` + 스냅샷) — 아래 `CheckConstraint` 규칙 준수 |
| `owner_snapshot` | 소유자 스냅샷 문자열(부서명·직책·성명). 조직 개편·퇴사 후에도 이력 표시 보존 |
| `parent` | FK self (`null`, `on_delete=PROTECT`) — 상위 목표 선택. 전사 외 부서·개인 목표도 `null` 허용(미지정 시 "미정렬" 배지) |
| `period_type`, `year`, `quarter` | `annual` / `quarterly`, 연도, 분기(연간이면 null) |
| `start_date`, `end_date` | `year`/`quarter` 선택 시 자동 산출 저장 (기간 포함 검증·경과율 계산의 단일 기준, A1 확장 호환) |
| `start_value`, `target_value`, `current_value`, `unit` | `DecimalField(max_digits=18, decimal_places=2)` — `start_value`(기본 `0`, 기본 UI 숨김), `target_value`(선택; 비우면 "진행률 수동") |
| `progress` | 달성률(0~100). 입력값 또는 계산값 |
| `status` | `active` / `done` / `closed` (3종) |
| `creator`, `created`, `updated` | 기존 관례 |

- **소유자 제약 (`CheckConstraint`, B7 반영)**:
  - `company`: `department IS NULL AND staff IS NULL`
  - `department`: `department IS NOT NULL AND staff IS NULL`
  - `staff`: `staff IS NOT NULL` (`department` 함께 저장 — `Staff.primary_assignment.department`를 기본값으로 채우되 겸직자는 `StaffAssignment` 중 택1)
- **상위 목표(`parent`) 무결성 규칙**:
  - 동일 `company` 소속만 허용.
  - 소유자 계층 역전 금지: `company(0) <= department(1) <= staff(2)` 순서를 강제하고, `department` 목표의 상위 목표는 전사 목표 또는 상위 부서(`Department` 조상) 목표로 제한.
  - `status='closed'`인 목표는 신규 하위 목표의 `parent`로 지정 불가.
  - 자기 참조·순환 참조 금지.
- **트랜잭션 및 Replica Lag 대응**:
  - `GoalUpdate` 생성과 `Goal.current_value`/`progress`/`status` 갱신은 반드시 `work/services/goal.py`의 단일 `transaction.atomic()` 메서드로 처리(뷰·시그널 분산 금지).
  - K3s `_config/database_router.py`의 읽기 분산으로 인한 Replica Lag 방지를 위해, 갱신 직후 응답 직렬화는 트랜잭션 내부 객체 또는 `using('default')`를 사용한다.

**GoalUpdate (진행 기록)**
`goal` FK, `progress` 또는 `value`, `comment`, `author`, `created` — 체크인과 코멘트를 하나로 통합. 상태 변경 이력도 여기에 남긴다.

> 핵심 모델에서 제외(고도화 항목): `KeyResult`, `GoalReview`, `GoalCycle`, 가중치, 건강도 판정, 가시성 설정.

### 2.3 진행률 규칙 (단순)
1. 지표(`target_value`)가 있고 `target_value != start_value`이면 아래 식으로 계산하고, 없으면 담당자가 `progress` 직접 입력 (`target == start` 또는 `0` 나눗셈 방어; 초과 달성은 `current_value`로 표시):
   $$\text{progress} = \text{clamp}\left(\frac{\text{current\_value} - \text{start\_value}}{\text{target\_value} - \text{start\_value}} \times 100,\ 0,\ 100\right)$$
   (`start_value` 기본값 `0`으로 증감형 지표 모두 단일 공식 처리)
2. 하위 목표가 있는 상위 목표는 **`active`/`done` 상태 직계 하위 목표 진행률의 단순 평균**을 보조 지표로 함께 표시 (`closed` 상태는 제외, 자동 덮어쓰기 금지).
3. 상태 색상(주의/빨강)은 화면 표시용 계산이며 DB 저장은 하지 않는다:
   - `status != 'active'`, 시작 전(미래 기간), 기간 초반(`경과율 < 15%`)은 주의 표시 제외.
   - `경과율 >= 15%` 이고 `(경과율 - 진행률) >= 20%p` (또는 `진행률 / 경과율 < 0.7`)일 때 "주의"(빨강) 표시.

### 2.4 기존 기능 연결 (최소 변경 & 양방향 보안 경계)
- `work.Issue.goal` FK (null) — 업무 등록 시 "관련 목표" 선택(선택 항목)
- `work.Meeting.goals` M2M (blank) — 회의에 관련 목표 연결, 회의 상세에 진행률 표시
- 목표 상세 화면에서 연결된 업무·회의 목록 표시
- **`GoalSelect` 후보 노출 기본 규칙**: 당해 연도 + `active` 목표를 기본 필터로 두고 `[내 목표 / 내 소속 부서 목표 / 전사 목표]` 순으로 그룹핑.
- **양방향 행 단위 보안(RLS) 경계 (필수)**:
  - **목표 → 업무/회의 방향**: 개인 목표가 업무/회의에 연결된 경우, 열람 권한이 없는 타인에게는 마스킹(`"비공개 목표"` 또는 미노출) 처리하거나 연결 대상을 전사·부서 목표로 제한한다(미결정 4번에서 확정).
  - **업무/회의 → 목표 상세 방향**: 목표 상세 화면의 연결 업무·회의 목록은 반드시 기존 `Issue`/`Meeting` RLS 필터(`IssueProject` 접근 권한 및 `is_private`)를 통과한 항목만 반환한다.

### 2.5 권한 (본사 격리 기반 역할 3종)
| 대상 | 권한 |
|---|---|
| 경영진(지정 Role) | 전사 목표 등록·수정, 전체 조회 |
| 부서장(`Department.manager`) | 자기 부서·하위 부서 목표 조회·수정·진행 입력, 자기 부서 목표 등록 |
| 구성원 | 내 목표 등록·수정, 소속 부서 및 상위 목표 조회 |

- 조회 범위 기본값: **같은 회사 구성원에게 전사·부서 목표는 공개**, 개인 목표는 **본인 + 상위 부서장 체인**에게만 공개 (고정 규칙, 설정 UI 없음).
- 권한 클래스 및 코드:
  - 목표는 워크스페이스(`IssueProject` slug)가 아닌 회사·조직 단위 리소스이므로 `GoalPermission`은 `apiV1/permissions/ibs_perms.py`에 배치(`HqProjectModulePermission` 및 `CompanyDataFilterMixin` 패턴 준용). 본사 보안 격리 원칙에 따라 `work_manager` 자동 우회는 차단한다.
  - 권한 코드는 `hq.goal.read`, `hq.goal.write`, `hq.goal.manage`(경영진·관리자) 3개로 시작 (`work.Permission`에 `is_for_hq=True`, `MODULE_CHOICES`에 `'goal'` 추가, 프론트 `app/vue/src/store/constants/permissions.ts` 동기화).
- 행 단위 보안: `get_queryset()`에서 `company` 필터 + 위 공개 규칙 적용. 하위 부서 계산은 `django-tree-queries`(`TreeQuerySet` / Recursive CTE) 기반 후손 조회 서비스 1개로 공통 처리.

### 2.6 UI/UX 아키텍처 및 화면 (핵심 4개 + 기존 화면 3대 접점)

#### A. 메뉴 배치 및 기존 화면 접점
- **사이드바 메뉴 (`_nav.ts`)**: `본사 관리` (`auth: 'isStaff'`) 하위에 `목표 관리` 그룹 배치 (`내 목표` `/goals/my`, `조직 목표` `/goals/org`, `전사 목표` `/goals/company`). 사용 빈도·역할 범위 원칙(전 직원 고빈도 → 특정 보직 고빈도 → 저빈도 마스터)에 따라 `1. 전자 결재 관리 → 2. 목표 관리 → 3. 본사 회계 관리 → 4. 대외 공문 관리 → 5. 인사 조직 관리` 순으로 배치.
- **기존 화면 3대 접점**:
  1. **메인 대시보드 (`MyGoalWidget.vue`)**: `MyIssueWidget`과 동일 그리드에 내 활성 목표(1~3개)와 **"진행 업데이트" 퀵 버튼**을 노출해 로그인 직후 즉시 체크인 유도.
  2. **경영 철학 (`usePhilosophy`) 재활용**: 전사 목표 최상단에 `purpose_headline`/`mission_headline` 컴팩트 배너를 배치하고 클릭 시 `CompanyPhilosophyModal` 오픈.
  3. **업무(`Issue`)·회의(`Meeting`) 연결**: 업무 폼에 `GoalSelect` 1칸 추가, 회의 상세 화면에 연결 목표 진행률 카드 + **빠른 업데이트 버튼** 제공.

#### B. 핵심 4개 화면 레이아웃 (공통 상단: `ContentHeader` + 연도/분기 스위처 + `완료/종료 포함` 토글)
| 화면 | 라우트/형태 | 레이아웃 및 주요 요소 |
|---|---|---|
| **내 목표** | `/goals/my` (카드형) | 접이식 부서 목표 요약 스트립 + 개인 목표 카드(상위 브레드크럼/미정렬 배지, 경과율 눈금선 바, 인라인 10초 체크인) + 빈 상태 유도 및 3개 초과 시 권고 안내 배너 |
| **조직 목표** | `/goals/org` (스플릿 뷰) | 좌측 검색 가능 부서 트리(`col-md-3`, 활성 목표 수·주의 빨간 점 표시) + 우측 부서 KPI 요약 스트립·`주의 목표만 보기` 토글 + 접기/펼치기 `GoalTree`(자체 진행률과 직계 하위 평균 병기) |
| **전사 목표** | `/goals/company` (카드 그리드) | 상단 `usePhilosophy()` 목적·사명 배너 + 올해 전사 목표 대형 카드(하단에 연결된 본부/부서 목표 미니 진행 바 요약) + `hq.goal.manage` 전용 등록 버튼 |
| **목표 상세** | 우측 드로어 + `/goals/:id` | 목록·트리 클릭 시 우측 슬라이드 드로어(`COffcanvas` 또는 `v-navigation-drawer`, 560~640px) 기본 오픈, URL 공유·알림용 전체 페이지 병행. 헤더·인라인 입력, 하위 목표(`+ 하위 목표 추가` 시 `parent` 자동 지정), `GoalUpdate` 증감 타임라인, RLS 통과 업무·회의 목록 |

#### C. 핵심 UX 규칙
- **경과율 눈금선(Time-pace Marker)**: 진행률 바 위에 오늘 기준 경과율을 세로 눈금선으로 겹쳐 표시해 빨강 `주의` 배지 사유를 직관화한다.
- **최소 입력 폼 (`GoalForm` in `FormModal`)**: 기본 노출 필드를 4개(상위 목표 → 제목 → 기간 칩 → 달성 기준 토글)로 제한한다. `start_value`는 접이식 옵션으로 숨기고, 소속 부서 선택 드롭다운은 겸직자일 때만 노출(단일 소속은 `primary_assignment` 자동 적용)한다.
- **`GoalSelect` 그룹핑 & 마스킹**: 당해 연도 `active` 목표를 `[내 목표 / 내 소속 부서 목표 / 전사 목표]` 순으로 그룹핑하며, 비권한자에게 노출된 비공개 개인 목표는 `🔒 비공개 목표` 칩으로 마스킹한다.
- **알림 딥링크 체크인**: 월간 알림 클릭 시 `/goals/my?checkin=true`로 진입해 진행 입력창을 즉시 연다.
- 신규 입사자·비전문가도 쓰도록 용어는 "목표 / 진행 상황 / 상위 목표"로 통일하고 OKR 전문용어는 쓰지 않는다. 메뉴·용어는 '워크스페이스'/'본사 관리'/'프로젝트' 체계를 따른다.

### 2.7 백엔드/프론트 구성
| 영역 | 파일 |
|---|---|
| 모델 | `work/models/goal.py` (Goal, GoalUpdate) |
| 서비스 | `work/services/goal.py` — 후손 부서 조회, 상위 목표 후보 조회, 진행률 계산, 순환 참조·기간·소유 계층 검증, `atomic()` 업데이트 |
| 권한 | `apiV1/permissions/ibs_perms.py` (`GoalPermission`), `app/vue/src/store/constants/permissions.ts` |
| API | `apiV1/serializers/work/goal.py`, `apiV1/views/work/goal.py` — `GoalViewSet`(액션: `my`, `org_tree`, `candidates`), `GoalUpdateViewSet`; `DefaultRouter` 등록 `goal`, `goal-update` |
| 프론트 | `store/types/work_goal.ts`, `store/pinia/work_goal.ts`(`useGoal`), 페이지 3개+상세, 컴포넌트 `GoalTree`, `GoalForm`(FormModal), `GoalDetailDrawer`, `GoalProgressInput`, `GoalSelect`, 대시보드 `MyGoalWidget` |
| 알림(최소) | 월 1회 "내 목표 진행 업데이트" 알림 1종 — 현재 Compose/Helm에는 `celery worker`만 있고 `celery beat`가 없으므로 **Django management command + K8s `CronJob`**(`image-cleaner-cronjob.yaml` 패턴) 또는 `celery beat` 추가 중 택1. 발송은 기존 `accounts.Notification` + `_utils/push_service.py` `send_push_notification()` + 이메일 재사용 |

Vue 규칙: LF 개행, Bootstrap 5 클래스, 공통 모달, `isValidate`, `watch` 단일화, Props `PropType<T>`.

### 2.8 도입 절차 (운영 측면)
1. 경영진 워크숍에서 올해 전사 목표 3~5개 등록 (시스템 시연 겸용).
2. 본부장 → 부서장 순으로 조직 목표 등록 (주 단위 일정 안내).
3. 구성원은 개인 목표 1~3개만 등록 (많이 만들지 않도록 안내 문구 표시).
4. 월 1회 정기 회의에서 "관련 목표" 를 연결한 목표 점검 회의 진행.
5. 사용자 매뉴얼(`app/vue/docs/`)에 "5분 시작 가이드" 우선 작성.

### 2.9 테스트·검증
- 백엔드: 순환 참조, 소유자 계층 역전·타 회사 `parent` 차단, 상위 목표 기간(`start_date`/`end_date`) 포함, `start_value`/0 나눗셈/감소형 지표/`closed` 제외 평균 계산, 부서장의 하위 조직 조회, 타 부서 개인 목표 비공개, 회사 격리, `Issue`/`Meeting` ↔ `Goal` 양방향 RLS 마스킹·필터링.
- 프론트: Vitest — 스토어, 목표 트리 렌더.
- CI 게이트: `manage.py check`, `makemigrations --check --dry-run`, `pnpm lint:check`, `pnpm type-check`, `pnpm exec vitest run`.
- 마이그레이션: 신규 테이블 2개 + `Issue.goal`/`Meeting.goals` nullable 추가 (무중단).

### 2.10 핵심 단계 (총 3단계)
| 단계 | 범위 |
|---|---|
| C1 | Goal/GoalUpdate 모델·API·권한, 전사 목표(`usePhilosophy` 배너 포함) + 내 목표 카드 + `GoalDetailDrawer` + `GoalForm` + 대시보드 `MyGoalWidget` |
| C2 | 조직 목표 스플릿 뷰(부서 트리 + `GoalTree`), 주의 목표 필터, 상위 목표 정렬·후보 선택, 부서장 조회 권한 |
| C3 | `Issue`/`Meeting` 내 `GoalSelect`(양방향 RLS 포함), 회의 상세 원클릭 체크인, 월간 알림 딥링크, 사용자 가이드 |

## 3. 아키텍처 고도화 방안 (Advanced) — 정착 후 단계적 도입

핵심 모델에 **컬럼/모델을 추가하는 방식**으로 얹으며 기존 데이터·화면을 깨지 않는다. 도입 전제 조건(트리거)을 함께 기록한다.

| 고도화 항목 | 내용 | 핵심 모델 대비 변경 | 도입 트리거 |
|---|---|---|---|
| A1. 주기 계층 확장 | 사명 → 중장기 → 연간 → 분기 → 월간 `level` 도입, 기간 포함 검증 | `Goal.level` 컬럼 추가 (기본값은 기존 `period_type` 에서 매핑) | 경영진이 중장기 목표를 시스템에서 관리하고자 할 때 |
| A2. 핵심결과(KR) | 목표 하위에 측정 지표 여러 개, `numeric/issue_based/milestone/child_goals` 유형 | `KeyResult` 모델 추가, `Issue.goal` → `Issue.key_result` 확장 | 한 목표에 지표가 여러 개 필요해질 때 |
| A3. 승인·리뷰 워크플로우 | `draft→proposed→approved`, 상위 책임자 승인·피드백(`GoalReview`) | `Goal.status` 값 확장, `GoalReview` 모델 | 목표 품질 관리 필요, 정렬 불량이 확인될 때 |
| A4. 수립 캠페인 | 연초 수립 기간 관리, 미작성 조직 알림 (`GoalCycle`) | `GoalCycle` 모델 + 스케줄 알림 | 연간 수립 일정 관리 필요 시 |
| A5. 건강도·자동 롤업 | `on_track/at_risk/off_track` 저장, 개인→부서→본부→전사 가중 롤업, 시그널/Celery | `Goal.health`, `Goal.weight` 컬럼, 롤업 서비스 | 데이터가 충분히 쌓이고 수동 진행률 신뢰도가 확보될 때 |
| A6. 성과 대시보드 | 조직별 히트맵, 위험 목표 목록, 미정렬·미작성 현황, 경영진 요약 | 읽기 전용 API 추가 | 경영 보고 수요 발생 시 |
| A7. 회의 자동화 | 목표 리뷰 의제 자동 생성, 결정 사항→목표 수정, 액션 아이템→업무 시 목표 상속 | 회의 서비스 확장 | 목표 점검 회의가 정례화된 후 |
| A8. 가시성 설정 | `visibility` (전사/조직/비공개) 선택, 권한 코드 세분화(`hq.goal.approve/review/manage_cycle`) | 컬럼·권한 코드 추가 | 보안 요구가 구체화될 때 |
| A9. 조직 개편 대응 | 부서 이동·폐지 시 목표 이관/종료 관리 액션, 인사발령(`PersonnelOrder`) 연동 | 관리 액션·시그널 연동 (`owner_snapshot` 은 핵심에 선반영) | 조직 개편 시 목표 이력 이관 자동화 필요 시 |
| A10. 겸직·복수 소속 | 겸직별 목표 분리 필터·집계 고도화 | 조회·집계 로직 확장 (`Goal.department` 병행 저장은 핵심에 선반영) | 겸직 인원 증가 시 |
| A11. 인사평가 연동 | 개인 목표 달성률을 `StaffEvaluation` 참고 지표로 노출 (`eval_period` `yearly/1H/2H` ↔ `annual/quarterly` 매핑: `1H=Q1+Q2`, `2H=Q3+Q4`) | 읽기 연동만 우선 | 평가 정책 합의 후 |
| A12. 전자결재 연동 | 목표 승인을 `approval` 결재선으로 처리 | 연동 어댑터 | 공식 결재 필요 시 |
| A13. 모바일 | Flutter 내 목표·진행 입력·알림 | Riverpod provider, GoRouter 라우트 | 웹 정착 후 |
| A14. 알림 고도화 | 주간 체크인, 지연 목표, 승인 대기, 악화 알림 | 스케줄/Celery 확장 | 참여율 저조 시 |
| A15. 목표 템플릿·AI 보조 | 직무별 목표 예시, 상위 목표 기반 하위 목표 초안 제안 | 템플릿 모델/서비스 | 작성 부담이 크다는 피드백 시 |

### 3.1 확장 호환성 설계 (핵심에서 미리 확보하는 지점)
- `Goal` 에 `period_type`/`year`/`quarter` 및 `start_date`/`end_date` 를 두어 `level`·월간 확장 시 데이터 변환 없이 매핑.
- `owner_type` 을 Choice 로 두어 `workspace`/`project` 등 신규 소유자 유형 추가 가능.
- `status` 를 Choice 로 두어 승인 단계 값을 추가해도 기존 `active/done/closed` 유지.
- `GoalUpdate` 를 일반 이력 테이블로 설계해 KR 체크인·리뷰 기록으로 승격 가능.
- 후손 부서 조회·진행률 계산은 `services/goal.py` 에 집중해, 롤업·건강도가 추가되어도 뷰/시리얼라이저 변경을 최소화.
- 모든 쿼리는 `company` 필터를 선두에 둔다.

### 3.2 고도화 권장 순서
`A3(승인) → A2(KR) → A5(롤업·건강도) → A6(대시보드) → A7(회의 자동화) → A1/A4 → 나머지`
이유: 정렬 품질 확보 → 측정 정밀화 → 자동 집계 → 경영 보고 활용 순서가 도입 부담이 가장 낮다.

## 4. 미결정 사항 / 리스크
1. 경영진 Role 지정 방식(상근 `Executive` 기본 부여 + `hq.goal.manage` Role 조합 여부).
2. 초기 개인 목표 공개 범위 고정 규칙(본인 + 상위 부서장 체인)이 조직 문화에 적합한지, 그리고 `work_manager`에게 목표 조회·관리 예외를 허용할지(기본은 본사 격리 원칙에 따라 차단 권장).
3. 부서장 미지정 부서의 처리(상위 부서장 체인 대행 vs 경영진 대행).
4. `Issue`/`Meeting`에 개인 목표 연결 시 **연결 허용 + 비권한자 마스킹** vs **전사·부서 목표만 연결 허용** 정책 택1.
5. 월간 알림 실행 방식: **management command + K8s `CronJob`** vs **`celery beat` 인프라 추가**.
6. 구성원 참여율 저조 위험 → 경영진 주도 시연, 부서장 리뷰 회의 필수화, 간단한 입력 UX 로 완화.
7. 기존 `Version`(마일스톤)과의 역할 중복은 A2 도입 시 `milestone` KR 로 정리.

---

## 부록 A. 코드 현황 조사 결과 (2026-12-13~14 실사 반영)

| 항목 | 확인 내용 | 설계 영향 |
|---|---|---|
| User ↔ Staff | `Staff.user` = `OneToOneField('accounts.User', null=True, on_delete=DO_NOTHING)` | 계정 없는 `Staff` 존재 가능. 권한 판정은 `request.user.staff` 경유, 미매핑 계정은 목표 메뉴 숨김(관리자 제외) |
| 재직 상태 | `Staff.status`: `1` 재직 / `2` 휴직 / `3` 퇴직신청 / `4` 퇴직 | 퇴직(`4`) 시 개인 목표 자동 `closed` 트리거, 휴직(`2`)은 알림 제외 |
| 조직 트리 | `Department.upper_depart` = self FK, `SET_NULL`, 순환 검증 존재 | `django-tree-queries`(`TreeQuerySet`) 또는 Recursive CTE로 후손 조회 가능. 부서 삭제 시 하위 부서 승격 유의 |
| 부서장 | `Department.manager` = `Staff` FK, `SET_NULL`, null 허용 | 부서장 미지정 부서는 상위 부서장 체인 대행 규칙 필수 |
| 소속·겸직 | `StaffAssignment.is_primary` 존재, `Staff.primary_assignment`/`Staff.department` 프로퍼티 구현됨 | 개인 목표 작성 시 기본 부서는 `primary_assignment.department`, 겸직자는 `StaffAssignment` 중 선택하여 `Goal.department`에 병행 저장 |
| 인사발령 | `PersonnelOrder.save()` 가 부서이동 시 `primary_assign.department`를 덮어씀 | `Goal.department` + `owner_snapshot`을 목표에 직접 저장해 과거 부서 목표 이력 훼손 방지 |
| 임원 | `Executive.staff` = OneToOne(`null=True, blank=True`), `ExecutiveRank` | 계정 없는 사외이사·비상근 임원 존재 가능 → 경영진 기본 부여 시 `staff__user` 보유 상근 임원으로 제한 |
| 삭제 정책 | `Staff`는 물리 삭제 모델(논리 삭제 없음), 다수 모델이 `CASCADE`/`SET_NULL` | `Goal`은 `PROTECT` 또는 `SET_NULL` + `owner_snapshot`으로 이력 보호 필수 |
| 권한 인프라 | `apiV1/permissions/ibs_perms.py`의 `HqProjectModulePermission`이 본사(`type='1'`) 격리 담당 (`work_manager` 우회 차단) | `GoalPermission`은 `ibs_perms.py` 계열에 두고 `hq.goal.*` 네임스페이스 사용 |
| 알림·스케줄러 | `accounts.Notification` + `FCMDevice` + `_utils/push_service.py`(`send_push_notification()`), 이메일(`work/tasks.py`) 표준 존재. Compose/Helm에 `celery worker`만 있고 `celery beat` 없음 | `Notification.CATEGORY_CHOICES`에 `'goal'` 추가 후 기존 푸시·이메일 재사용. 월간 배치는 `CronJob` 또는 `celery beat` 도입 결정 필요 |
| 인사평가 주기 | `company/models/evaluation.py` `StaffEvaluation.eval_period` = `yearly` / `1H` / `2H` | A11 연동 시 분기 목표를 반기(`1H=Q1+Q2`, `2H=Q3+Q4`)로 매핑 |

## 부록 B. 개선 백로그 (v3.2 보완 및 구현 체크리스트)

우선순위: **P1** 핵심 모델/정책 확정 전 반드시 결정, **P2** 구현 직전까지 확정, **P3** 고도화 시 확정.

| ID | 우선 | 항목 | 현재 상태 / 제안 방향 |
|---|---|---|---|
| B1 | P1 | 소유자 스냅샷 | **[v3.2 Core 반영]** `Goal.owner_snapshot` 핵심 모델에 포함 |
| B2 | P1 | FK 삭제 정책 | **[v3.2 Core 반영]** `Goal.department/staff/parent` = `PROTECT` 권장 (또는 `SET_NULL` + `owner_snapshot`) |
| B3 | P1 | 퇴직·휴직 정책 | 퇴직(`status=4`) 시 개인 목표 자동 `closed` + 부서 목표는 부서장 이관 알림. 휴직 시 알림 제외 |
| B4 | P1 | User↔Staff 미매핑 처리 | 미매핑 계정은 목표 메뉴 숨김(관리자 제외). 목표 소유자는 항상 `Staff` 기준 |
| B5 | P1 | 경영진 판정 | `hq.goal.manage` Role 부여 + `staff__user` 보유 상근 `Executive` 초기 기본 부여 권장 (확정 필요) |
| B6 | P1 | 부서장 부재 대행 | `manager` null 이면 상위 부서장 체인에서 첫 책임자가 대행. 최상위도 없으면 경영진 |
| B7 | P1 | 겸직 및 부서 저장 | **[v3.2 Core 반영]** `staff` 목표도 `Goal.department` 병행 저장 (`primary_assignment` 기본값, 겸직자 선택) |
| B8 | P1 | 업무 연결 경로 | `Issue.goal` 로 시작, A2(KR) 도입 시 `Issue.key_result` 추가 후 `goal` 은 파생. 이관 스크립트를 고도화 항목에 명시 |
| B9 | P2 | 수정·삭제 정책 | 목표 삭제 금지(종료만 허용), 진행 기록(`GoalUpdate`) 수정·삭제 금지(정정은 새 기록). 분기 종료 후 해당 기간 목표 잠금(관리자 해제) |
| B10 | P2 | 진행률 세부 규칙 | **[v3.2 Core 반영]** `start_value` 포함 clamp(0~100) 공식·`DecimalField(18,2)`·`closed` 제외 평균 확정. `done` 전환 시 진행률 100 강제 여부는 구현 전 결정 |
| B11 | P2 | 목표 품질 가드 | **[v3.2 Core 반영]** `parent=None` 허용 + "미정렬" 배지 표시. 개인 목표 개수 권고(3개 초과 시 경고) |
| B12 | P2 | 연도 전환 | `carried_from` FK(자기 참조, null)로 이월 관계 기록, 연말 "미완료 목표 이월" 일괄 도구(경영진/부서장 단위) |
| B13 | P2 | 이력·감사 | `work.ActivityLogEntry`는 워크스페이스(`IssueProject`) 타임라인 전용이므로, 핵심 단계는 `GoalUpdate` 단일 이력(감사 로그 겸용)으로 분리 권장 |
| B14 | P2 | 알림 정책 | **[v3.2 일부 반영]** `accounts.Notification` + `send_push_notification()` + 이메일 사용. 대상 조건(월 1회, 재직 `status=1`, 활성 개인 목표 보유 및 최근 30일 미갱신)과 실행기(`CronJob` vs `celery beat`) 확정 |
| B15 | P2 | 메뉴·용어 | **[v3.3 반영]** `_nav.ts` `본사 관리` 순서 확정(`전자 결재 관리 → 목표 관리 → 본사 회계 관리 → 대외 공문 관리 → 인사 조직 관리`) + 대시보드 위젯 + 워크스페이스 업무/회의 연결 확정. UI 용어 사전 최종 검토 |
| B16 | P2 | 초기 이행 | 기존 업무·회의에 목표를 일괄 연결하는 관리 화면(미연결 목록 → 목표 선택) 필요 여부 결정 |
| B17 | P2 | 성능 기준 | 초기에는 `django-tree-queries`(Recursive CTE) 기반 1회 조회 우선 적용, 직원·부서 수 증가 시 `dept_descendants` 캐시·페이지네이션 기준 확정 |
| B18 | P2 | 사명·비전 표시 | **[v3.3 확정]** 기존 `usePhilosophy()` / `CompanyPhilosophyModal` 재사용으로 `Company` 모델 변경 없이 해소 |
| B19 | P3 | 권한 세분화 | A8과 함께 `hq.goal.approve/review/manage_cycle` 분리 |
| B20 | P3 | 모바일 UX | 진행 입력 3탭 이내, 오프라인 입력 불필요(온라인 전용) |
| B21 | P3 | 개인정보·평가 | 개인 목표를 인사평가에 사용 시 노무/정책 검토. 평가 연동 전 접근 로그 보존 |

## 부록 C. 변경 이력
| 버전 | 일자 | 내용 |
|---|---|---|
| v1 | 2026-12-13 | 워크스페이스 단위 Goal/KeyResult 초안 |
| v2 | 2026-12-13 | 경영 목표 캐스케이드·조직도·개인 목표 확장 |
| v3 | 2026-12-13 | 핵심/고도화 분리, 간결형 초기 도입안 |
| v3.1 | 2026-12-13 | 코드 현황 조사(부록 A) 및 개선 백로그(부록 B) 추가 |
| v3.2 | 2026-12-14 | 문서 모순(B7/B11) 해소, `ibs_perms.py`·경로·인프라 정합화, `start_value`/`start_date`/`end_date` 및 계산식·양방향 RLS 경계 명시, 부록 A/B 현행화 |
| v3.3 | 2026-12-14 | UI/UX 아키텍처 상세 반영(`_nav.ts` 배치, 기존 화면 3대 접점, 핵심 4화면 레이아웃·드로어·경과율 눈금선 UX, B15/B18 확정) |
