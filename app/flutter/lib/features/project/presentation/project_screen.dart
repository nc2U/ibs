import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../../core/constants/app_text_styles.dart';
import '../../../../core/constants/permissions.dart';
import '../../../../core/models/common_models.dart';
import '../../../../core/providers/auth_provider.dart';
import '../../../../core/providers/docs_context_provider.dart';
import '../../../../core/providers/permission_provider.dart';
import '../../../../core/providers/project_provider.dart';
import '../../../../core/theme/app_colors_extension.dart';
import '../../../../core/widgets/project_selector_bottom_sheet.dart';
import '../../../../core/widgets/workspace_selector_bar.dart';
import '../../contract/presentation/contract_list_screen.dart';
import '../../docs/presentation/docs_screen.dart';
import '../../ledger/presentation/ledger_screen.dart';
import '../../payment/presentation/payment_list_screen.dart';
import '../../sales/presentation/sales_screen.dart';
import '../../site/presentation/site_screen.dart';
import '../providers/project_provider.dart';
import 'project_settings_screen.dart';

/// 활성화된 서브 모듈 구분
enum ProjectActiveModule { none, docs, contract, payment, ledger, site, settings, sales }

/// 전역 서브 모듈 활성화 상태 프로바이더 (세션 변경 시 자동 초기화)
final projectActiveModuleProvider =
    StateProvider<ProjectActiveModule>((ref) {
  ref.watch(authSessionVersionProvider);
  return ProjectActiveModule.none;
});

/// 프로젝트 관리 탭 메인 화면 (IBS Global - type == '2' 부동산 개발 프로젝트 전용)
/// 회계(Ledger) / 계약(Contract) / 수납(Payment) / 분양(Sales) / 부지(Site) 5대 모듈 접근 UI (radius = 0)
class ProjectScreen extends ConsumerStatefulWidget {
  const ProjectScreen({super.key});

  @override
  ConsumerState<ProjectScreen> createState() => _ProjectScreenState();
}

class _ProjectScreenState extends ConsumerState<ProjectScreen> {
  void _openSubModule(ProjectActiveModule module, [SelectedProject? project]) {
    final currentProj = project ?? ref.read(selectedRealEstateProjectProvider);
    if (module == ProjectActiveModule.docs && currentProj != null) {
      if (!ref.canOnce(Perm.docsRead, projectSlug: currentProj.slug)) {
        ScaffoldMessenger.of(context).hideCurrentSnackBar();
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('문서함 열람 권한(docs.read)이 없습니다.'),
            duration: Duration(seconds: 2),
            behavior: SnackBarBehavior.floating,
          ),
        );
        return;
      }
      ref.read(docsContextProvider.notifier).state = DocsContext.project(
        SimpleProjectModel(
          pk: currentProj.pk,
          name: currentProj.name,
          slug: currentProj.slug,
        ),
      );
    }
    if (module == ProjectActiveModule.contract &&
        !ref.canOnce(Perm.contractRead, projectSlug: currentProj?.slug)) {
      ScaffoldMessenger.of(context).hideCurrentSnackBar();
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('계약 정보 조회 권한(contract.read)이 없습니다.'),
          duration: Duration(seconds: 2),
          behavior: SnackBarBehavior.floating,
        ),
      );
      return;
    }
    if (module == ProjectActiveModule.payment &&
        !ref.canOnce(Perm.paymentRead, projectSlug: currentProj?.slug)) {
      ScaffoldMessenger.of(context).hideCurrentSnackBar();
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('대금 수납 조회 권한(payment.read)이 없습니다.'),
          duration: Duration(seconds: 2),
          behavior: SnackBarBehavior.floating,
        ),
      );
      return;
    }
    if (module == ProjectActiveModule.site &&
        !ref.canOnce(Perm.siteRead, projectSlug: currentProj?.slug)) {
      ScaffoldMessenger.of(context).hideCurrentSnackBar();
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('부지 정보 조회 권한(site.read)이 없습니다.'),
          duration: Duration(seconds: 2),
          behavior: SnackBarBehavior.floating,
        ),
      );
      return;
    }
    if (module == ProjectActiveModule.settings &&
        !ref.canOnce(Perm.projectUpdate, projectSlug: currentProj?.slug)) {
      ScaffoldMessenger.of(context).hideCurrentSnackBar();
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('프로젝트 설정 권한(project.update)이 없습니다.'),
          duration: Duration(seconds: 2),
          behavior: SnackBarBehavior.floating,
        ),
      );
      return;
    }
    if (module == ProjectActiveModule.ledger) {
      final canLedger = ref.canOnce(Perm.ledgerRead, projectSlug: currentProj?.slug);
      if (!canLedger) {
        ScaffoldMessenger.of(context).hideCurrentSnackBar();
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('회계 자금 조회 권한(ledger.read)이 없습니다.'),
            duration: Duration(seconds: 2),
            behavior: SnackBarBehavior.floating,
          ),
        );
        return;
      }
    }
    if (module == ProjectActiveModule.sales) {
      final canSales = ref.canAnyOnce([
        Perm.salesRead,
        Perm.salesManage,
        Perm.salesPolicy,
        Perm.salesSettle,
        Perm.salesPayout,
      ], projectSlug: currentProj?.slug);
      if (!canSales) {
        ScaffoldMessenger.of(context).hideCurrentSnackBar();
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('분양 대행 관리 권한(sales.*)이 없습니다.'),
            duration: Duration(seconds: 2),
            behavior: SnackBarBehavior.floating,
          ),
        );
        return;
      }
    }
    ref.read(projectActiveModuleProvider.notifier).state = module;
  }

  void _closeSubModule() {
    final currentModule = ref.read(projectActiveModuleProvider);
    if (currentModule == ProjectActiveModule.docs) {
      ref.read(docsContextProvider.notifier).state = DocsContext.all();
    }
    ref.read(projectActiveModuleProvider.notifier).state =
        ProjectActiveModule.none;
  }

  void _handleDisabledModuleTap(String moduleTitle) {
    ScaffoldMessenger.of(context).hideCurrentSnackBar();
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          '$moduleTitle을(를) 확인하려면 먼저 프로젝트를 선택해 주세요.',
          style: const TextStyle(fontSize: 13),
        ),
        duration: const Duration(seconds: 2),
        behavior: SnackBarBehavior.floating,
      ),
    );
    showProjectSelectorBottomSheet(context, onlyRealEstate: true);
  }

  @override
  Widget build(BuildContext context) {
    // ── 🔄 프로젝트 변경 감지 리스너: 프로젝트 변경 시 문서 컨텍스트 및 권한 동기화 ──
    ref.listen(selectedRealEstateProjectProvider, (previous, next) {
      final activeModule = ref.read(projectActiveModuleProvider);
      if (next == null) {
        if (activeModule != ProjectActiveModule.none) {
          ref.read(projectActiveModuleProvider.notifier).state =
              ProjectActiveModule.none;
        }
        ref.read(docsContextProvider.notifier).state = DocsContext.all();
        return;
      }
      if (activeModule == ProjectActiveModule.docs) {
        if (!ref.canOnce(Perm.docsRead, projectSlug: next.slug)) {
          ref.read(projectActiveModuleProvider.notifier).state =
              ProjectActiveModule.none;
          ref.read(docsContextProvider.notifier).state = DocsContext.all();
          return;
        }
        ref.read(docsContextProvider.notifier).state = DocsContext.project(
          SimpleProjectModel(
            pk: next.pk,
            name: next.name,
            slug: next.slug,
          ),
        );
      } else if (activeModule == ProjectActiveModule.contract) {
        if (!ref.canOnce(Perm.contractRead, projectSlug: next.slug)) {
          ref.read(projectActiveModuleProvider.notifier).state =
              ProjectActiveModule.none;
        }
      } else if (activeModule == ProjectActiveModule.payment) {
        if (!ref.canOnce(Perm.paymentRead, projectSlug: next.slug)) {
          ref.read(projectActiveModuleProvider.notifier).state =
              ProjectActiveModule.none;
        }
      } else if (activeModule == ProjectActiveModule.site) {
        if (!ref.canOnce(Perm.siteRead, projectSlug: next.slug)) {
          ref.read(projectActiveModuleProvider.notifier).state =
              ProjectActiveModule.none;
        }
      } else if (activeModule == ProjectActiveModule.settings) {
        if (!ref.canOnce(Perm.projectUpdate, projectSlug: next.slug)) {
          ref.read(projectActiveModuleProvider.notifier).state =
              ProjectActiveModule.none;
        }
      } else if (activeModule == ProjectActiveModule.ledger) {
        final hasLedgerPerm = ref.canOnce(Perm.ledgerRead, projectSlug: next.slug);
        if (!hasLedgerPerm) {
          ref.read(projectActiveModuleProvider.notifier).state =
              ProjectActiveModule.none;
        }
      } else if (activeModule == ProjectActiveModule.sales) {
        final hasSalesPerm = ref.canAnyOnce([
          Perm.salesRead,
          Perm.salesManage,
          Perm.salesPolicy,
          Perm.salesSettle,
          Perm.salesPayout,
        ], projectSlug: next.slug);
        if (!hasSalesPerm) {
          ref.read(projectActiveModuleProvider.notifier).state =
              ProjectActiveModule.none;
        }
      }
    });

    final selectedProject = ref.watch(selectedRealEstateProjectProvider);
    final isRealEstateProject =
        selectedProject != null && selectedProject.type == '2';
    final canLedger = isRealEstateProject &&
        ref.can(Perm.ledgerRead, projectSlug: selectedProject.slug);
    final canContract = isRealEstateProject &&
        ref.can(Perm.contractRead, projectSlug: selectedProject.slug);
    final canPayment = isRealEstateProject &&
        ref.can(Perm.paymentRead, projectSlug: selectedProject.slug);
    final canSite = isRealEstateProject &&
        ref.can(Perm.siteRead, projectSlug: selectedProject.slug);
    final canDocs = isRealEstateProject &&
        ref.can(Perm.docsRead, projectSlug: selectedProject.slug);
    final canSettings = isRealEstateProject &&
        ref.can(Perm.projectUpdate, projectSlug: selectedProject.slug);
    final canSales = isRealEstateProject &&
        ref.canAny([
          Perm.salesRead,
          Perm.salesManage,
          Perm.salesPolicy,
          Perm.salesSettle,
          Perm.salesPayout,
        ], projectSlug: selectedProject.slug);
    final activeModuleCount = [
      canLedger,
      canContract,
      canPayment,
      canSales,
      canSite,
    ].where((enabled) => enabled).length;

    final realEstateProjectsAsync = ref.watch(realEstateProjectsProvider);
    final realEstateProjects = realEstateProjectsAsync.valueOrNull ?? [];

    // ── 스마트 자동 선택: 소속된 부동산 개발 프로젝트가 1개만 있을 경우 즉시 자동 선택 ──
    if (selectedProject == null && realEstateProjects.length == 1) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (ref.read(selectedRealEstateProjectProvider) == null && mounted) {
          selectRealEstateProject(ref, realEstateProjects.first);
        }
      });
    }

    // ── 서브 모듈 내부 뷰 모드 (1줄 콤팩트 바 뷰) ──────────────────────
    final activeModule = ref.watch(projectActiveModuleProvider);
    if (activeModule != ProjectActiveModule.none && selectedProject != null) {
      Widget contentWidget;
      switch (activeModule) {
        case ProjectActiveModule.docs:
          contentWidget = const DocsScreen(isEmbedded: true);
          break;
        case ProjectActiveModule.contract:
          contentWidget = ContractListScreen(onBackToMain: _closeSubModule);
          break;
        case ProjectActiveModule.payment:
          contentWidget = PaymentListScreen(onBackToMain: _closeSubModule);
          break;
        case ProjectActiveModule.ledger:
          contentWidget = LedgerScreen(onBackToMain: _closeSubModule);
          break;
        case ProjectActiveModule.site:
          contentWidget = SiteScreen(onBackToMain: _closeSubModule);
          break;
        case ProjectActiveModule.sales:
          contentWidget = SalesScreen(onBackToMain: _closeSubModule);
          break;
        case ProjectActiveModule.settings:
          contentWidget = ProjectSettingsScreen(onBackToMain: _closeSubModule);
          break;
        case ProjectActiveModule.none:
          contentWidget = const SizedBox.shrink();
          break;
      }

      return PopScope(
        canPop: false,
        onPopInvokedWithResult: (didPop, _) {
          if (!didPop) {
            _closeSubModule();
          }
        },
        child: Scaffold(
          backgroundColor: context.colors.bgPrimary,
          body: Column(
            children: [
              // ── 서브모듈 전용 1줄 고정 프로젝트 선택 바 (공용 컴포넌트) ─────────
              WorkspaceSelectorBar(
                onlyRealEstate: true,
                trailing: Material(
                  color: Colors.transparent,
                  borderRadius: BorderRadius.zero,
                  child: InkWell(
                    onTap: _closeSubModule,
                    borderRadius: BorderRadius.zero,
                    child: Container(
                      padding: const EdgeInsets.symmetric(
                          horizontal: 10, vertical: 5),
                      decoration: BoxDecoration(
                        color: context.colors.accentProject,
                        borderRadius: BorderRadius.zero,
                      ),
                      child: const Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Icon(
                            Icons.arrow_back_rounded,
                            size: 14,
                            color: Colors.white,
                          ),
                          SizedBox(width: 4),
                          Text(
                            '메인으로',
                            style: TextStyle(
                              color: Colors.white,
                              fontSize: 11.5,
                              fontWeight: FontWeight.bold,
                              letterSpacing: -0.2,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
              ),
              Divider(color: context.colors.border, height: 1),

              // ── 활성화된 서브모듈 화면 ─────────────────────────────────────
              Expanded(child: contentWidget),
            ],
          ),
        ),
      );
    }

    // 기본 프로젝트 관리 메인 뷰 모드
    return Scaffold(
      backgroundColor: context.colors.bgPrimary,
      body: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            // ── 1. 메인 프로젝트 히어로 셀렉터 카드 (radius = 0) ───────────────────
            if (isRealEstateProject)
              // (1) 프로젝트가 선택된 상태
              Container(
                width: double.infinity,
                padding: const EdgeInsets.all(16),
                decoration: BoxDecoration(
                  color: context.colors.bgCard,
                  borderRadius: BorderRadius.zero,
                  border: Border.all(
                    color: context.colors.accentProject.withAlpha(80),
                    width: 1,
                  ),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    // 상단 행: 프로젝트 이름 + 프로젝트 전환 버튼
                    Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Expanded(
                          child: Row(
                            children: [
                              Icon(
                                Icons.business_rounded,
                                size: 18,
                                color: context.colors.accentProject,
                              ),
                              const SizedBox(width: 8),
                              Expanded(
                                child: Text(
                                  selectedProject.name,
                                  style: AppTextStyles.titleLg.copyWith(
                                    color: context.colors.textPrimary,
                                    fontSize: 17,
                                    fontWeight: FontWeight.bold,
                                    letterSpacing: -0.3,
                                  ),
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(width: 10),
                        Material(
                          color: context.colors.accentProject.withAlpha(20),
                          shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.zero,
                            side: BorderSide(
                              color: context.colors.accentProject.withAlpha(80),
                              width: 0.8,
                            ),
                          ),
                          child: InkWell(
                            onTap: () => showProjectSelectorBottomSheet(
                              context,
                              onlyRealEstate: true,
                            ),
                            child: Padding(
                              padding: const EdgeInsets.symmetric(
                                  horizontal: 10, vertical: 5),
                              child: Row(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  Icon(
                                    Icons.swap_horiz_rounded,
                                    size: 14,
                                    color: context.colors.accentProject,
                                  ),
                                  const SizedBox(width: 4),
                                  Text(
                                    '전환',
                                    style: AppTextStyles.label.copyWith(
                                      color: context.colors.accentProject,
                                      fontWeight: FontWeight.bold,
                                      fontSize: 11.5,
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 8),

                    // 프로젝트 설명
                    Text(
                      selectedProject.description != null &&
                              selectedProject.description!.isNotEmpty
                          ? selectedProject.description!
                          : '계약 정보, 대금 수납, 회계 자금(캐시플로우), 부지 정보 및 문서 통합 관리 사업지입니다.',
                      style: AppTextStyles.bodySecond.copyWith(
                        color: context.colors.textSecond,
                        fontSize: 12.5,
                        height: 1.4,
                      ),
                    ),

                    // 하단 행: [⚙️ 프로젝트 설정] + [📂 프로젝트 문서함] 퀵 액션
                    const SizedBox(height: 12),
                    Divider(color: context.colors.border, height: 1),
                    const SizedBox(height: 10),
                    Row(
                      children: [
                        // 좌측: 프로젝트 설정 바로가기
                        if (canSettings)
                          Material(
                            color: const Color(0xFF00695C),
                          shape: const RoundedRectangleBorder(
                            borderRadius: BorderRadius.zero,
                            side: BorderSide(
                              color: Color(0xFF26A69A),
                              width: 0.8,
                            ),
                          ),
                          child: InkWell(
                            onTap: () => _openSubModule(
                              ProjectActiveModule.settings,
                            ),
                            child: Padding(
                              padding: const EdgeInsets.symmetric(
                                  horizontal: 10, vertical: 5),
                              child: Row(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  const Icon(
                                    Icons.settings_outlined,
                                    size: 13,
                                    color: Colors.white,
                                  ),
                                  const SizedBox(width: 5),
                                  Text(
                                    '프로젝트 설정',
                                    style: AppTextStyles.label.copyWith(
                                      color: Colors.white,
                                      fontWeight: FontWeight.bold,
                                      fontSize: 11.5,
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ),
                        ),
                        const Spacer(),

                        // 우측: 프로젝트 문서함 바로가기
                        if (canDocs)
                          Material(
                            color: const Color(0xFF6A1B9A),
                          shape: const RoundedRectangleBorder(
                            borderRadius: BorderRadius.zero,
                            side: BorderSide(
                              color: Color(0xFFAB47BC),
                              width: 0.8,
                            ),
                          ),
                          child: InkWell(
                            onTap: () => _openSubModule(
                              ProjectActiveModule.docs,
                              selectedProject,
                            ),
                            child: Padding(
                              padding: const EdgeInsets.symmetric(
                                  horizontal: 10, vertical: 5),
                              child: Row(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  const Icon(
                                    Icons.folder_shared_outlined,
                                    size: 13,
                                    color: Colors.white,
                                  ),
                                  const SizedBox(width: 5),
                                  Text(
                                    '프로젝트 문서함',
                                    style: AppTextStyles.label.copyWith(
                                      color: Colors.white,
                                      fontWeight: FontWeight.bold,
                                      fontSize: 11.5,
                                    ),
                                  ),
                                  const SizedBox(width: 3),
                                  const Icon(
                                    Icons.arrow_forward_rounded,
                                    size: 12,
                                    color: Colors.white,
                                  ),
                                ],
                              ),
                            ),
                          ),
                        ),
                      ],
                    ),
                  ],
                ),
              )
            else
              // (2) 프로젝트가 선택되지 않은 상태
              realEstateProjectsAsync.when(
                loading: () => Container(
                  width: double.infinity,
                  padding: const EdgeInsets.all(20),
                  decoration: BoxDecoration(
                    color: context.colors.bgCard,
                    borderRadius: BorderRadius.zero,
                    border: Border.all(color: context.colors.border),
                  ),
                  child: Center(
                    child: SizedBox(
                      width: 24,
                      height: 24,
                      child: CircularProgressIndicator(
                        strokeWidth: 2,
                        color: context.colors.accentProject,
                      ),
                    ),
                  ),
                ),
                error: (err, _) => Container(
                  width: double.infinity,
                  padding: const EdgeInsets.all(16),
                  decoration: BoxDecoration(
                    color: context.colors.bgCard,
                    borderRadius: BorderRadius.zero,
                    border: Border.all(color: context.colors.error.withAlpha(80)),
                  ),
                  child: Row(
                    children: [
                      Icon(Icons.error_outline_rounded,
                          size: 18, color: context.colors.error),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text(
                          '프로젝트 목록 로드 실패: $err',
                          style: AppTextStyles.caption.copyWith(color: context.colors.error),
                        ),
                      ),
                    ],
                  ),
                ),
                data: (projects) {
                  // 소속된 프로젝트가 0개인 경우 (권한 없음 안내 뷰)
                  if (projects.isEmpty) {
                    return Container(
                      width: double.infinity,
                      padding: const EdgeInsets.all(20),
                      decoration: BoxDecoration(
                        color: context.colors.bgCard,
                        borderRadius: BorderRadius.zero,
                        border: Border.all(
                          color: context.colors.border,
                          width: 1,
                        ),
                      ),
                      child: Column(
                        children: [
                          Icon(
                            Icons.domain_disabled_rounded,
                            size: 32,
                            color: context.colors.textMuted,
                          ),
                          const SizedBox(height: 10),
                          Text(
                            '소속된 부동산 개발 프로젝트가 없습니다',
                            style: AppTextStyles.titleSm.copyWith(
                              color: context.colors.textPrimary,
                              fontWeight: FontWeight.bold,
                            ),
                          ),
                          const SizedBox(height: 6),
                          Text(
                            '계약, 수납, 회계자금, 부지 관리 기능은 부동산 개발(type: 2) 사업지 멤버 전용 기능입니다.\n관리자에게 프로젝트 멤버 등록을 요청해 주세요.',
                            textAlign: TextAlign.center,
                            style: AppTextStyles.caption.copyWith(
                              color: context.colors.textMuted,
                              height: 1.4,
                            ),
                          ),
                          const SizedBox(height: 12),
                          OutlinedButton.icon(
                            style: OutlinedButton.styleFrom(
                              foregroundColor: context.colors.textPrimary,
                              side: BorderSide(color: context.colors.border),
                              shape: const RoundedRectangleBorder(
                                borderRadius: BorderRadius.zero,
                              ),
                              padding: const EdgeInsets.symmetric(
                                  horizontal: 12, vertical: 8),
                            ),
                            onPressed: () => ref.invalidate(myProjectsProvider),
                            icon: const Icon(Icons.refresh_rounded, size: 14),
                            label: const Text('새로고침', style: TextStyle(fontSize: 12)),
                          ),
                        ],
                      ),
                    );
                  }

                  // 1개 이상의 프로젝트가 있는 경우 (빠른 선택 바 + 안내)
                  return Container(
                    width: double.infinity,
                    padding: const EdgeInsets.all(16),
                    decoration: BoxDecoration(
                      color: context.colors.bgCard,
                      borderRadius: BorderRadius.zero,
                      border: Border.all(
                        color: context.colors.accentProject.withAlpha(70),
                        width: 1,
                      ),
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        // 상단 행: 타이틀 + 전체 선택 버튼
                        Row(
                          children: [
                            Icon(
                              Icons.domain_rounded,
                              size: 18,
                              color: context.colors.accentProject,
                            ),
                            const SizedBox(width: 8),
                            Expanded(
                              child: Text(
                                '프로젝트 선택',
                                style: AppTextStyles.titleLg.copyWith(
                                  color: context.colors.textPrimary,
                                  fontSize: 16,
                                  fontWeight: FontWeight.bold,
                                  letterSpacing: -0.3,
                                ),
                              ),
                            ),
                            Material(
                              color: context.colors.accentProject.withAlpha(20),
                              shape: RoundedRectangleBorder(
                                borderRadius: BorderRadius.zero,
                                side: BorderSide(
                                  color: context.colors.accentProject.withAlpha(80),
                                  width: 0.8,
                                ),
                              ),
                              child: InkWell(
                                onTap: () => showProjectSelectorBottomSheet(
                                  context,
                                  onlyRealEstate: true,
                                ),
                                child: Padding(
                                  padding: const EdgeInsets.symmetric(
                                      horizontal: 10, vertical: 5),
                                  child: Row(
                                    mainAxisSize: MainAxisSize.min,
                                    children: [
                                      Icon(
                                        Icons.list_alt_rounded,
                                        size: 13,
                                        color: context.colors.accentProject,
                                      ),
                                      const SizedBox(width: 4),
                                      Text(
                                        '전체 목록 ▾',
                                        style: AppTextStyles.label.copyWith(
                                          color: context.colors.accentProject,
                                          fontWeight: FontWeight.bold,
                                          fontSize: 11.5,
                                        ),
                                      ),
                                    ],
                                  ),
                                ),
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 6),
                        Text(
                          '관리할 프로젝트를 선택하면 계약·수납·자금·부지 데이터가 활성화됩니다.',
                          style: AppTextStyles.caption.copyWith(
                            color: context.colors.textSecond,
                            height: 1.35,
                          ),
                        ),
                        const SizedBox(height: 12),
                        Divider(color: context.colors.border, height: 1),
                        const SizedBox(height: 10),

                        // 빠른 프로젝트 선택 칩 (가로 스크롤)
                        Row(
                          children: [
                            Text(
                              '빠른 선택',
                              style: AppTextStyles.caption.copyWith(
                                color: context.colors.textMuted,
                                fontWeight: FontWeight.bold,
                                fontSize: 11,
                              ),
                            ),
                            const SizedBox(width: 6),
                            Container(
                              padding: const EdgeInsets.symmetric(
                                  horizontal: 5, vertical: 1),
                              decoration: BoxDecoration(
                                color: context.colors.accentProject.withAlpha(15),
                                borderRadius: BorderRadius.zero,
                              ),
                              child: Text(
                                '${projects.length}',
                                style: AppTextStyles.caption.copyWith(
                                  color: context.colors.accentProject,
                                  fontSize: 10,
                                  fontWeight: FontWeight.bold,
                                ),
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 8),
                        SingleChildScrollView(
                          scrollDirection: Axis.horizontal,
                          child: Row(
                            children: projects.map((p) {
                              return Padding(
                                padding: const EdgeInsets.only(right: 8),
                                child: Material(
                                  color: context.colors.bgSurface,
                                  shape: RoundedRectangleBorder(
                                    borderRadius: BorderRadius.zero,
                                    side: BorderSide(
                                      color: context.colors.border,
                                      width: 0.8,
                                    ),
                                  ),
                                  child: InkWell(
                                    onTap: () => selectRealEstateProject(ref, p),
                                    child: Padding(
                                      padding: const EdgeInsets.symmetric(
                                          horizontal: 10, vertical: 6),
                                      child: Row(
                                        mainAxisSize: MainAxisSize.min,
                                        children: [
                                          Icon(
                                            Icons.apartment_rounded,
                                            size: 13,
                                            color: context.colors.accentProject,
                                          ),
                                          const SizedBox(width: 6),
                                          Text(
                                            p.name,
                                            style: AppTextStyles.bodySecond.copyWith(
                                              color: context.colors.textPrimary,
                                              fontSize: 12,
                                              fontWeight: FontWeight.w600,
                                            ),
                                          ),
                                        ],
                                      ),
                                    ),
                                  ),
                                ),
                              );
                            }).toList(),
                          ),
                        ),
                      ],
                    ),
                  );
                },
              ),
            const SizedBox(height: 20),

            // ── 2. 프로젝트 전용 5대 핵심 모듈 접근 섹션 (radius = 0) ───────────
            Row(
              children: [
                Container(
                  width: 3,
                  height: 14,
                  color: context.colors.accentProject,
                  margin: const EdgeInsets.only(right: 6),
                ),
                Text(
                  '핵심 관리 모듈',
                  style: AppTextStyles.titleSm.copyWith(
                    color: context.colors.textPrimary,
                    fontWeight: FontWeight.bold,
                  ),
                ),
                const SizedBox(width: 8),
                Text(
                  isRealEstateProject ? '$activeModuleCount개 모듈 활성' : '프로젝트 선택 필요',
                  style: AppTextStyles.caption.copyWith(
                    color: isRealEstateProject
                        ? context.colors.textMuted
                        : context.colors.warning,
                  ),
                ),
              ],
            ),
            const SizedBox(height: 12),

            // 1) 상단 와이드 히어로 카드: 회계 자금 관리 (Ledger) - 전 기간 최고 빈도
            _HeroModuleCard(
              title: '회계 자금 관리',
              badgeText: 'LEDGER',
              subtitle: '프로젝트 전용 계좌 거래 내역, 사업비/운영비 지출 정산 및 캐시플로우 자금 집행',
              tags: const ['계좌 거래', '사업비 정산', '캐시플로우', '자금 집행'],
              icon: Icons.account_balance_wallet_outlined,
              accentColor: const Color(0xFFFBBF24), // Amber Gold
              isEnabled: canLedger,
              onTap: () => _openSubModule(ProjectActiveModule.ledger, selectedProject),
              onDisabledTap: () {
                if (!isRealEstateProject) {
                  _handleDisabledModuleTap('회계 자금 관리');
                } else {
                  ScaffoldMessenger.of(context).hideCurrentSnackBar();
                  ScaffoldMessenger.of(context).showSnackBar(
                    const SnackBar(
                      content: Text('회계 자금 조회 권한(ledger.read)이 없습니다.'),
                      duration: Duration(seconds: 2),
                      behavior: SnackBarBehavior.floating,
                    ),
                  );
                }
              },
            ),
            const SizedBox(height: 10),

            // 2) 2×2 컴팩트 그리드 행 1: 계약 정보 관리(좌) + 대금 수납 관리(우) -> 가로 연계(계약 ➔ 수납)
            IntrinsicHeight(
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Expanded(
                    child: _GridModuleCard(
                      title: '계약 정보 관리',
                      badgeText: 'CONTRACT',
                      subtitle: '동·호수별 분양 계약, 계약자 정보 및 권리의무 승계·해지 이력',
                      icon: Icons.assignment_outlined,
                      accentColor: const Color(0xFF38BDF8), // Sky Blue
                      isEnabled: canContract,
                      onTap: () => _openSubModule(ProjectActiveModule.contract, selectedProject),
                      onDisabledTap: () {
                        if (!isRealEstateProject) {
                          _handleDisabledModuleTap('계약 정보 관리');
                        } else {
                          ScaffoldMessenger.of(context).hideCurrentSnackBar();
                          ScaffoldMessenger.of(context).showSnackBar(
                            const SnackBar(
                              content: Text('계약 정보 조회 권한(contract.read)이 없습니다.'),
                              duration: Duration(seconds: 2),
                              behavior: SnackBarBehavior.floating,
                            ),
                          );
                        }
                      },
                    ),
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: _GridModuleCard(
                      title: '대금 수납 관리',
                      badgeText: 'PAYMENT',
                      subtitle: '차수별 납부 내역, 건별 입금 등록 및 미납금 현황 분석',
                      icon: Icons.payments_outlined,
                      accentColor: const Color(0xFF34D399), // Emerald
                      isEnabled: canPayment,
                      onTap: () => _openSubModule(ProjectActiveModule.payment, selectedProject),
                      onDisabledTap: () {
                        if (!isRealEstateProject) {
                          _handleDisabledModuleTap('대금 수납 관리');
                        } else {
                          ScaffoldMessenger.of(context).hideCurrentSnackBar();
                          ScaffoldMessenger.of(context).showSnackBar(
                            const SnackBar(
                              content: Text('대금 수납 조회 권한(payment.read)이 없습니다.'),
                              duration: Duration(seconds: 2),
                              behavior: SnackBarBehavior.floating,
                            ),
                          );
                        }
                      },
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 10),

            // 3) 2×2 컴팩트 그리드 행 2: 분양 대행 관리(좌) + 부지 정보 관리(우) -> 세로 연계(계약 ➔ 분양대행 실적 연동)
            IntrinsicHeight(
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Expanded(
                    child: _GridModuleCard(
                      title: '분양 대행 관리',
                      badgeText: 'SALES',
                      subtitle: '영업 실적 매핑, 차수별 수수료 정산 및 지급 이력 관리',
                      icon: Icons.badge_outlined,
                      accentColor: const Color(0xFF8B5CF6), // Electric Violet
                      isEnabled: canSales,
                      onTap: () => _openSubModule(ProjectActiveModule.sales, selectedProject),
                      onDisabledTap: () {
                        if (!isRealEstateProject) {
                          _handleDisabledModuleTap('분양 대행 관리');
                        } else {
                          ScaffoldMessenger.of(context).hideCurrentSnackBar();
                          ScaffoldMessenger.of(context).showSnackBar(
                            const SnackBar(
                              content: Text('분양 대행 관리 권한(sales.*)이 없습니다.'),
                              duration: Duration(seconds: 2),
                              behavior: SnackBarBehavior.floating,
                            ),
                          );
                        }
                      },
                    ),
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: _GridModuleCard(
                      title: '부지 정보 관리',
                      badgeText: 'SITE',
                      subtitle: '사업 대상지 필지·지번 현황, 소유자 정보 및 매매계약 관리',
                      icon: Icons.map_outlined,
                      accentColor: const Color(0xFF0D9488), // Teal Green
                      isEnabled: canSite,
                      onTap: () => _openSubModule(ProjectActiveModule.site, selectedProject),
                      onDisabledTap: () {
                        if (!isRealEstateProject) {
                          _handleDisabledModuleTap('부지 정보 관리');
                        } else {
                          ScaffoldMessenger.of(context).hideCurrentSnackBar();
                          ScaffoldMessenger.of(context).showSnackBar(
                            const SnackBar(
                              content: Text('부지 정보 조회 권한(site.read)이 없습니다.'),
                              duration: Duration(seconds: 2),
                              behavior: SnackBarBehavior.floating,
                            ),
                          );
                        }
                      },
                    ),
                  ),
                ],
              ),
            ),

            const SizedBox(height: 32),
          ],
        ),
      ),
    );
  }
}

/// radius = 0 이 적용된 상단 와이드 히어로 모듈 카드 위젯 (회계 자금 관리용)
class _HeroModuleCard extends StatelessWidget {
  final String title;
  final String badgeText;
  final String subtitle;
  final List<String> tags;
  final IconData icon;
  final Color accentColor;
  final bool isEnabled;
  final VoidCallback onTap;
  final VoidCallback? onDisabledTap;

  const _HeroModuleCard({
    required this.title,
    required this.badgeText,
    required this.subtitle,
    required this.tags,
    required this.icon,
    required this.accentColor,
    required this.isEnabled,
    required this.onTap,
    this.onDisabledTap,
  });

  @override
  Widget build(BuildContext context) {
    final effectiveColor = isEnabled ? accentColor : context.colors.textDisabled;

    return Container(
      width: double.infinity,
      decoration: BoxDecoration(
        color: context.colors.bgCard,
        borderRadius: BorderRadius.zero,
        border: Border.all(
          color: isEnabled ? accentColor.withAlpha(65) : context.colors.border,
          width: 1,
        ),
      ),
      child: Material(
        color: Colors.transparent,
        borderRadius: BorderRadius.zero,
        child: InkWell(
          onTap: isEnabled ? onTap : onDisabledTap,
          borderRadius: BorderRadius.zero,
          child: Padding(
            padding: const EdgeInsets.all(15),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                // ── 상단 헤더: 아이콘 + 타이틀 + 영문 뱃지 + chevron ─────────────
                Row(
                  crossAxisAlignment: CrossAxisAlignment.center,
                  children: [
                    Container(
                      width: 38,
                      height: 38,
                      decoration: BoxDecoration(
                        color: effectiveColor.withAlpha(22),
                        borderRadius: BorderRadius.zero,
                        border: Border.all(
                          color: effectiveColor.withAlpha(60),
                          width: 0.8,
                        ),
                      ),
                      child: Icon(icon, size: 20, color: effectiveColor),
                    ),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Row(
                        children: [
                          Text(
                            title,
                            style: AppTextStyles.titleSm.copyWith(
                              color: isEnabled
                                  ? context.colors.textPrimary
                                  : context.colors.textDisabled,
                              fontWeight: FontWeight.bold,
                              fontSize: 15,
                            ),
                          ),
                          const SizedBox(width: 8),
                          Container(
                            padding: const EdgeInsets.symmetric(
                                horizontal: 6, vertical: 2),
                            decoration: BoxDecoration(
                              color: effectiveColor.withAlpha(20),
                              borderRadius: BorderRadius.zero,
                              border: Border.all(
                                color: effectiveColor.withAlpha(60),
                                width: 0.8,
                              ),
                            ),
                            child: Text(
                              badgeText,
                              style: AppTextStyles.caption.copyWith(
                                color: effectiveColor,
                                fontWeight: FontWeight.bold,
                                fontSize: 10,
                                letterSpacing: 0.5,
                              ),
                            ),
                          ),
                        ],
                      ),
                    ),
                    Icon(
                      Icons.chevron_right_rounded,
                      size: 20,
                      color: effectiveColor.withAlpha(150),
                    ),
                  ],
                ),
                const SizedBox(height: 10),

                // ── 설명 텍스트 ───────────────────────────────────────────────
                Text(
                  subtitle,
                  style: AppTextStyles.bodySecond.copyWith(
                    color: isEnabled
                        ? context.colors.textSecond
                        : context.colors.textDisabled,
                    fontSize: 12.5,
                    height: 1.38,
                  ),
                ),
                const SizedBox(height: 10),

                // ── 태그 칩스 목록 ────────────────────────────────────────────
                Wrap(
                  spacing: 6,
                  runSpacing: 6,
                  children: tags.map((tag) {
                    return Container(
                      padding: const EdgeInsets.symmetric(
                          horizontal: 7, vertical: 2.5),
                      decoration: BoxDecoration(
                        color: isEnabled
                            ? context.colors.bgSurface
                            : context.colors.bgSurface.withAlpha(100),
                        borderRadius: BorderRadius.zero,
                        border: Border.all(
                          color: isEnabled
                              ? context.colors.border
                              : context.colors.borderSubtle,
                          width: 0.8,
                        ),
                      ),
                      child: Text(
                        tag,
                        style: AppTextStyles.caption.copyWith(
                          color: isEnabled
                              ? context.colors.textMuted
                              : context.colors.textDisabled,
                          fontSize: 11,
                        ),
                      ),
                    );
                  }).toList(),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// radius = 0 이 적용된 2×2 그리드 모듈 카드 위젯
class _GridModuleCard extends StatelessWidget {
  final String title;
  final String badgeText;
  final String subtitle;
  final IconData icon;
  final Color accentColor;
  final bool isEnabled;
  final VoidCallback onTap;
  final VoidCallback? onDisabledTap;

  const _GridModuleCard({
    required this.title,
    required this.badgeText,
    required this.subtitle,
    required this.icon,
    required this.accentColor,
    required this.isEnabled,
    required this.onTap,
    this.onDisabledTap,
  });

  @override
  Widget build(BuildContext context) {
    final effectiveColor = isEnabled ? accentColor : context.colors.textDisabled;

    return Container(
      decoration: BoxDecoration(
        color: context.colors.bgCard,
        borderRadius: BorderRadius.zero,
        border: Border.all(
          color: isEnabled ? accentColor.withAlpha(65) : context.colors.border,
          width: 1,
        ),
      ),
      child: Material(
        color: Colors.transparent,
        borderRadius: BorderRadius.zero,
        child: InkWell(
          onTap: isEnabled ? onTap : onDisabledTap,
          borderRadius: BorderRadius.zero,
          child: Padding(
            padding: const EdgeInsets.all(13),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    // 상단 행: 아이콘 + 뱃지
                    Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      crossAxisAlignment: CrossAxisAlignment.center,
                      children: [
                        Container(
                          width: 34,
                          height: 34,
                          decoration: BoxDecoration(
                            color: effectiveColor.withAlpha(22),
                            borderRadius: BorderRadius.zero,
                            border: Border.all(
                              color: effectiveColor.withAlpha(60),
                              width: 0.8,
                            ),
                          ),
                          child: Icon(icon, size: 18, color: effectiveColor),
                        ),
                        Container(
                          padding: const EdgeInsets.symmetric(
                              horizontal: 5, vertical: 2),
                          decoration: BoxDecoration(
                            color: effectiveColor.withAlpha(20),
                            borderRadius: BorderRadius.zero,
                            border: Border.all(
                              color: effectiveColor.withAlpha(60),
                              width: 0.8,
                            ),
                          ),
                          child: Text(
                            badgeText,
                            style: AppTextStyles.caption.copyWith(
                              color: effectiveColor,
                              fontWeight: FontWeight.bold,
                              fontSize: 9.5,
                              letterSpacing: 0.5,
                            ),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 10),

                    // 모듈 타이틀 + 꺾쇠
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            title,
                            style: AppTextStyles.titleSm.copyWith(
                              color: isEnabled
                                  ? context.colors.textPrimary
                                  : context.colors.textDisabled,
                              fontWeight: FontWeight.bold,
                              fontSize: 13.5,
                              letterSpacing: -0.2,
                            ),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                          ),
                        ),
                        Icon(
                          Icons.chevron_right_rounded,
                          size: 16,
                          color: effectiveColor.withAlpha(150),
                        ),
                      ],
                    ),
                    const SizedBox(height: 6),

                    // 부가 설명
                    Text(
                      subtitle,
                      style: AppTextStyles.bodySecond.copyWith(
                        color: isEnabled
                            ? context.colors.textSecond
                            : context.colors.textDisabled,
                        fontSize: 11.5,
                        height: 1.35,
                      ),
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                    ),
                  ],
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}


