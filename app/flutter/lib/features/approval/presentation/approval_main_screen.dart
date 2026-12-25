import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import '../../../../core/constants/app_text_styles.dart';
import '../../../../core/models/common_models.dart';
import '../../../../core/providers/auth_provider.dart';
import '../../../../core/router/app_router.dart';
import '../../../../core/services/biometric_service.dart';
import '../../../../core/theme/app_colors_extension.dart';
import '../../../../core/widgets/error_view.dart';
import '../../../../core/widgets/loading_shimmer.dart';
import '../data/approval_repository.dart';
import '../providers/approval_providers.dart';
import 'official_letter_tab_view.dart';
import 'widgets/approval_doc_card.dart';

class ApprovalMainScreen extends ConsumerStatefulWidget {
  final int initialTabIndex;

  const ApprovalMainScreen({
    super.key,
    this.initialTabIndex = 0,
  });

  @override
  ConsumerState<ApprovalMainScreen> createState() => _ApprovalMainScreenState();
}

class _ApprovalMainScreenState extends ConsumerState<ApprovalMainScreen>
    with TickerProviderStateMixin {
  int _mainCategoryMode = 0; // 0: 사내 결재, 1: 대외 공문
  late TabController _tabController;
  int _completedSubTab = 0; // 0: 승인완료, 1: 참조/공람

  // ── ⚡ 다건 일괄 승인(Batch Action) 상태 ──
  bool _isSelectionMode = false;
  final Set<int> _selectedDocIds = {};
  bool _isBatchProcessing = false;
  final TextEditingController _allSearchController = TextEditingController();

  @override
  void initState() {
    super.initState();
    final initialIdx = (widget.initialTabIndex >= 0 && widget.initialTabIndex < 4)
        ? widget.initialTabIndex
        : 0;
    _tabController = TabController(length: 4, vsync: this, initialIndex: initialIdx);
    _tabController.addListener(() {
      if (_tabController.indexIsChanging) return;
      if (mounted) {
        if (_tabController.index != 0 && _isSelectionMode) {
          setState(() {
            _isSelectionMode = false;
            _selectedDocIds.clear();
          });
        } else {
          setState(() {});
        }
      }
    });
  }

  @override
  void didUpdateWidget(covariant ApprovalMainScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.initialTabIndex != widget.initialTabIndex) {
      final targetIdx = (widget.initialTabIndex >= 0 && widget.initialTabIndex < 4)
          ? widget.initialTabIndex
          : 0;
      if (_tabController.index != targetIdx) {
        _tabController.animateTo(targetIdx);
      }
    }
  }

  @override
  void dispose() {
    _tabController.dispose();
    _allSearchController.dispose();
    super.dispose();
  }

  Future<void> _goDetail(int docId) async {
    await context.push('${AppRoutes.approval}/$docId');
    if (mounted) {
      ref.invalidate(pendingApprovalsProvider);
      ref.invalidate(draftedApprovalsProvider);
      ref.invalidate(approvedApprovalsProvider);
      ref.invalidate(observedApprovalsProvider);
      ref.invalidate(allApprovalsProvider);
    }
  }

  void _goDraft() {
    context.push('${AppRoutes.approval}/draft');
  }

  /// ⚡ 선택된 문서 일괄 승인 처리 (생체 인증 1회 수행 후 순차 처리)
  Future<void> _executeBatchApprove() async {
    if (_selectedDocIds.isEmpty) return;

    final selectedCount = _selectedDocIds.length;

    // 1. 확인 다이얼로그
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: context.colors.bgCard,
        shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
        title: Row(
          children: [
            Icon(Icons.checklist_rounded, size: 20, color: context.colors.accentApproval),
            const SizedBox(width: 8),
            Text(
              '일괄 승인 확인',
              style: AppTextStyles.titleSm.copyWith(
                fontWeight: FontWeight.bold,
                color: context.colors.textPrimary,
              ),
            ),
          ],
        ),
        content: Text(
          '선택하신 $selectedCount건의 결재 문서를 모두 승인 처리하시겠습니까?',
          style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: Text('취소', style: TextStyle(color: context.colors.textMuted)),
          ),
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: context.colors.success,
              foregroundColor: Colors.white,
              shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
            ),
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('일괄 승인 진행', style: TextStyle(fontWeight: FontWeight.bold)),
          ),
        ],
      ),
    );

    if (confirmed != true || !mounted) return;

    // 2. 생체 인증 확인
    final selectedIds = List<int>.from(_selectedDocIds);
    final bioResult = await BiometricService.authenticate(
      reason: '$selectedCount건의 결재 문서를 일괄 승인하기 위해 본인 인증을 진행합니다.',
    );
    if (!mounted) return;
    if (bioResult != BiometricAuthResult.success) {
      String errMsg;
      switch (bioResult) {
        case BiometricAuthResult.canceled:
          errMsg = '생체 인증이 취소되어 일괄 승인을 진행할 수 없습니다.';
          break;
        case BiometricAuthResult.lockedOut:
          errMsg = '생체 인증 시도 횟수를 초과했습니다. 잠시 후 다시 시도해 주세요.';
          break;
        case BiometricAuthResult.notAvailable:
          errMsg = '기기에서 생체 인증을 사용할 수 없어 일괄 승인을 진행할 수 없습니다.';
          break;
        default:
          errMsg = '본인 인증(생체 인증)에 실패했습니다.';
      }
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(errMsg),
          backgroundColor: context.colors.error,
          behavior: SnackBarBehavior.floating,
        ),
      );
      return;
    }

    // 3. 일괄 승인 API 실행
    final startSession = ref.read(authSessionVersionProvider);
    setState(() => _isBatchProcessing = true);

    int successCount = 0;
    int failCount = 0;
    final repo = ref.read(approvalRepositoryProvider);

    for (final docId in selectedIds) {
      if (!mounted || ref.read(authSessionVersionProvider) != startSession) {
        return;
      }
      try {
        await repo.actDocument(docId, action: 'approved');
        successCount++;
      } catch (_) {
        failCount++;
      }
    }

    if (mounted && ref.read(authSessionVersionProvider) == startSession) {
      setState(() {
        _isBatchProcessing = false;
        _isSelectionMode = false;
        _selectedDocIds.clear();
      });

      ref.invalidate(pendingApprovalsProvider);
      ref.invalidate(approvedApprovalsProvider);
      ref.invalidate(allApprovalsProvider);

      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            failCount == 0
                ? '$successCount건의 결재 문서가 모두 성공적으로 승인되었습니다.'
                : '$successCount건 승인 완료 (실패 $failCount건)',
          ),
          backgroundColor: failCount == 0 ? context.colors.success : context.colors.error,
          behavior: SnackBarBehavior.floating,
        ),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final pendingCount = ref.watch(pendingApprovalCountProvider);
    final isPendingTab = _tabController.index == 0;

    return Scaffold(
      backgroundColor: context.colors.bgPrimary,
      body: SafeArea(
        bottom: false,
        child: Column(
          children: [
            // ── 상단 고정 헤더 바 ──
            Container(
              color: context.colors.bgSurface,
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
              child: Row(
                children: [
                  Icon(
                    _mainCategoryMode == 0 ? Icons.draw_rounded : Icons.mark_email_read_outlined,
                    size: 18,
                    color: context.colors.accentApproval,
                  ),
                  const SizedBox(width: 8),
                  Text(
                    '전자결재',
                    style: AppTextStyles.titleSm.copyWith(
                      fontWeight: FontWeight.w700,
                      color: context.colors.textPrimary,
                    ),
                  ),
                  const Spacer(),
                  // ── [ 사내 결재 | 대외 공문 ] 컴팩트 세그먼트 토글 ──
                  Container(
                    decoration: BoxDecoration(
                      color: context.colors.bgCard,
                      border: Border.all(color: context.colors.border, width: 0.8),
                    ),
                    padding: const EdgeInsets.all(2),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        InkWell(
                          onTap: () {
                            if (_mainCategoryMode != 0) {
                              setState(() {
                                _mainCategoryMode = 0;
                              });
                            }
                          },
                          child: Container(
                            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                            color: _mainCategoryMode == 0
                                ? context.colors.accentApproval
                                : Colors.transparent,
                            child: Text(
                              '사내 결재',
                              style: TextStyle(
                                fontSize: 11.5,
                                fontWeight: _mainCategoryMode == 0 ? FontWeight.bold : FontWeight.normal,
                                color: _mainCategoryMode == 0
                                    ? Colors.white
                                    : context.colors.textMuted,
                              ),
                            ),
                          ),
                        ),
                        InkWell(
                          onTap: () {
                            if (_mainCategoryMode != 1) {
                              setState(() {
                                _mainCategoryMode = 1;
                                _isSelectionMode = false;
                                _selectedDocIds.clear();
                              });
                            }
                          },
                          child: Container(
                            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                            color: _mainCategoryMode == 1
                                ? context.colors.accentApproval
                                : Colors.transparent,
                            child: Text(
                              '대외 공문',
                              style: TextStyle(
                                fontSize: 11.5,
                                fontWeight: _mainCategoryMode == 1 ? FontWeight.bold : FontWeight.normal,
                                color: _mainCategoryMode == 1
                                    ? Colors.white
                                    : context.colors.textMuted,
                              ),
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                  // ⚡ 부재/대결 위임 설정 버튼
                  if (_mainCategoryMode == 0) ...[
                    const SizedBox(width: 6),
                    InkWell(
                      onTap: () => _showDelegationSheet(context),
                      child: Container(
                        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                        decoration: BoxDecoration(
                          color: context.colors.bgCard,
                          border: Border.all(color: context.colors.border, width: 0.8),
                        ),
                        child: Row(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            Icon(Icons.manage_accounts_outlined, size: 14, color: context.colors.textSecond),
                            const SizedBox(width: 4),
                            Text(
                              '대결설정',
                              style: TextStyle(
                                fontSize: 11.5,
                                fontWeight: FontWeight.bold,
                                color: context.colors.textSecond,
                              ),
                            ),
                          ],
                        ),
                      ),
                    ),
                  ],
                  // ⚡ 대기함 탭일 때만 [다중 선택 / 취소] 액션 버튼 노출 (사내 결재 모드일 때)
                  if (_mainCategoryMode == 0 && isPendingTab && pendingCount > 0) ...[
                    const SizedBox(width: 8),
                    InkWell(
                      onTap: () {
                        setState(() {
                          _isSelectionMode = !_isSelectionMode;
                          if (!_isSelectionMode) {
                            _selectedDocIds.clear();
                          }
                        });
                      },
                      child: Container(
                        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                        decoration: BoxDecoration(
                          color: _isSelectionMode
                              ? context.colors.accentApproval.withAlpha(25)
                              : context.colors.bgCard,
                          border: Border.all(
                            color: _isSelectionMode
                                ? context.colors.accentApproval
                                : context.colors.border,
                            width: 0.8,
                          ),
                        ),
                        child: Row(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            Icon(
                              _isSelectionMode ? Icons.close_rounded : Icons.checklist_rounded,
                              size: 14,
                              color: _isSelectionMode
                                  ? context.colors.accentApproval
                                  : context.colors.textSecond,
                            ),
                            const SizedBox(width: 4),
                            Text(
                              _isSelectionMode ? '선택 취소' : '다중 선택',
                              style: TextStyle(
                                fontSize: 11.5,
                                fontWeight: FontWeight.bold,
                                color: _isSelectionMode
                                    ? context.colors.accentApproval
                                    : context.colors.textSecond,
                              ),
                            ),
                          ],
                        ),
                      ),
                    ),
                  ],
                ],
              ),
            ),
            Divider(color: context.colors.border, height: 1),

            // ── 모드에 따른 본문 표시 (0: 사내 결재 탭바 + TabBarView, 1: 대외 공문 뷰) ──
            if (_mainCategoryMode == 0) ...[
              // ── 상단 탭바 (대기함 | 기안함 | 문서함 | [전체]) ───────────────
              Container(
                decoration: BoxDecoration(
                  color: context.colors.bgSurface,
                  border: Border(
                    bottom: BorderSide(
                      color: context.colors.border,
                      width: 0.8,
                    ),
                  ),
                ),
                child: TabBar(
                  controller: _tabController,
                  isScrollable: false,
                  indicatorSize: TabBarIndicatorSize.tab,
                  indicator: BoxDecoration(
                    color: context.colors.bgCard,
                    border: Border(
                      bottom: BorderSide(
                        color: context.colors.accentApproval,
                        width: 3.0,
                      ),
                    ),
                  ),
                  labelColor: context.colors.textPrimary,
                  unselectedLabelColor: context.colors.textMuted,
                  labelStyle: AppTextStyles.titleSm.copyWith(fontWeight: FontWeight.w700),
                  unselectedLabelStyle: AppTextStyles.bodyMd,
                  dividerColor: Colors.transparent,
                  tabs: [
                    Tab(
                      child: Row(
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                          const Text('대기함'),
                          if (pendingCount > 0) ...[
                            const SizedBox(width: 4),
                            Container(
                              padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 1),
                              decoration: BoxDecoration(
                                color: context.colors.error,
                                borderRadius: BorderRadius.circular(10),
                              ),
                              child: Text(
                                '$pendingCount',
                                style: const TextStyle(
                                  fontSize: 10,
                                  fontWeight: FontWeight.w800,
                                  color: Colors.white,
                                ),
                              ),
                            ),
                          ],
                        ],
                      ),
                    ),
                    const Tab(text: '기안함'),
                    const Tab(text: '문서함'),
                    const Tab(text: '전체'),
                  ],
                ),
              ),

              // ── 탭 뷰 본문 ─────────────────────────────────────────────
              Expanded(
                child: TabBarView(
                  controller: _tabController,
                  children: [
                    // ── 0. 결재 대기함 ──────────────────────────────────────────
                    _buildPendingTab(),

                    // ── 1. 내 기안함 ──────────────────────────────────────────
                    _buildDraftedTab(),

                    // ── 2. 결재 문서함 (완료 / 참조) ───────────────────────────
                    _buildApprovedTab(),

                    // ── 3. 전체 문서함 (보안등급 필터링 적용) ───────────────────
                    _buildAllDocumentsTab(),
                  ],
                ),
              ),
            ] else ...[
              // ── 1: 대외 공문 관리 뷰 ───────────────────────────────────
              const Expanded(
                child: OfficialLetterTabView(),
              ),
            ],
          ],
        ),
      ),
      // ⚡ 다중 선택 모드일 때는 [하단 일괄 승인 실행 바], 평시에는 [기안 작성 FAB] 노출
      bottomNavigationBar: (_isSelectionMode && isPendingTab)
          ? Container(
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
              decoration: BoxDecoration(
                color: context.colors.bgSurface,
                border: Border(top: BorderSide(color: context.colors.border, width: 0.8)),
                boxShadow: [
                  BoxShadow(
                    color: Colors.black.withAlpha(20),
                    offset: const Offset(0, -2),
                    blurRadius: 6,
                  ),
                ],
              ),
              child: SafeArea(
                child: Row(
                  children: [
                    Text(
                      '${_selectedDocIds.length}건 선택됨',
                      style: AppTextStyles.bodyMd.copyWith(
                        fontWeight: FontWeight.bold,
                        color: context.colors.textPrimary,
                      ),
                    ),
                    const Spacer(),
                    OutlinedButton(
                      style: OutlinedButton.styleFrom(
                        foregroundColor: context.colors.textMuted,
                        side: BorderSide(color: context.colors.border),
                        shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
                        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                      ),
                      onPressed: () {
                        setState(() {
                          _isSelectionMode = false;
                          _selectedDocIds.clear();
                        });
                      },
                      child: const Text('취소'),
                    ),
                    const SizedBox(width: 8),
                    ElevatedButton.icon(
                      style: ElevatedButton.styleFrom(
                        backgroundColor: context.colors.success,
                        foregroundColor: Colors.white,
                        shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
                        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
                      ),
                      onPressed: (_selectedDocIds.isEmpty || _isBatchProcessing)
                          ? null
                          : _executeBatchApprove,
                      icon: _isBatchProcessing
                          ? const SizedBox(
                              width: 14,
                              height: 14,
                              child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                            )
                          : const Icon(Icons.check_circle_outline_rounded, size: 16),
                      label: Text(
                        _isBatchProcessing
                            ? '승인 처리 중...'
                            : '${_selectedDocIds.length}건 일괄 승인',
                        style: const TextStyle(fontWeight: FontWeight.bold),
                      ),
                    ),
                  ],
                ),
              ),
            )
          : null,
      floatingActionButton: (_mainCategoryMode == 0 &&
              !_isSelectionMode &&
              (ref.watch(currentUserProvider).valueOrNull?.hasStaff == true ||
                  ref.watch(currentUserProvider).valueOrNull?.isStaff == true ||
                  ref.watch(currentUserProvider).valueOrNull?.isSuperuser == true))
          ? FloatingActionButton.extended(
              elevation: 4,
              highlightElevation: 8,
              backgroundColor: context.colors.accentApproval,
              foregroundColor: Colors.white,
              shape: const RoundedRectangleBorder(
                borderRadius: BorderRadius.zero,
              ),
              icon: const Icon(Icons.add_rounded, size: 20, color: Colors.white),
              label: const Text(
                '기안 작성',
                style: TextStyle(
                  fontWeight: FontWeight.bold,
                  color: Colors.white,
                  letterSpacing: 0.2,
                ),
              ),
              onPressed: _goDraft,
            )
          : null,
    );
  }

  // ── [Tab 0] 결재 대기함 ──────────────────────────────────────────────
  Widget _buildPendingTab() {
    final asyncList = ref.watch(pendingApprovalsProvider);

    return RefreshIndicator(
      onRefresh: () => ref.refresh(pendingApprovalsProvider.future),
      color: context.colors.accentApproval,
      child: asyncList.when(
        data: (list) {
          if (list.isEmpty) {
            return ListView(
              physics: const AlwaysScrollableScrollPhysics(),
              children: const [
                SizedBox(height: 80),
                ErrorView.empty(
                  message: '결재 대기 중인 문서가 없습니다.',
                  subMessage: '새로운 결재 요청이 도착하면 여기에 표시됩니다.',
                ),
              ],
            );
          }

          final allSelected = list.isNotEmpty && _selectedDocIds.length == list.length;

          return ListView.builder(
            padding: const EdgeInsets.all(14),
            itemCount: list.length + (_isSelectionMode ? 1 : 0),
            itemBuilder: (ctx, idx) {
              // 선택 모드일 때 상단 전체 선택 바
              if (_isSelectionMode && idx == 0) {
                return Container(
                  margin: const EdgeInsets.only(bottom: 10),
                  padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                  decoration: BoxDecoration(
                    color: context.colors.bgSurface,
                    border: Border.all(color: context.colors.border, width: 0.8),
                  ),
                  child: Row(
                    children: [
                      SizedBox(
                        width: 24,
                        height: 24,
                        child: Checkbox(
                          value: allSelected,
                          activeColor: context.colors.accentApproval,
                          checkColor: Colors.white,
                          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(2)),
                          side: BorderSide(color: context.colors.border, width: 1.2),
                          onChanged: (checked) {
                            setState(() {
                              if (checked == true) {
                                _selectedDocIds.addAll(list.map((d) => d.id));
                              } else {
                                _selectedDocIds.clear();
                              }
                            });
                          },
                        ),
                      ),
                      const SizedBox(width: 8),
                      Text(
                        '전체 선택 (${_selectedDocIds.length}/${list.length})',
                        style: AppTextStyles.bodySecond.copyWith(
                          fontWeight: FontWeight.bold,
                          color: context.colors.textPrimary,
                        ),
                      ),
                    ],
                  ),
                );
              }

              final doc = _isSelectionMode ? list[idx - 1] : list[idx];
              final isSelected = _selectedDocIds.contains(doc.id);

              return ApprovalDocCard(
                document: doc,
                isPendingBox: true,
                isSelectionMode: _isSelectionMode,
                isSelected: isSelected,
                onSelectChanged: (val) {
                  setState(() {
                    if (val == true) {
                      _selectedDocIds.add(doc.id);
                    } else {
                      _selectedDocIds.remove(doc.id);
                    }
                  });
                },
                onTap: () => _goDetail(doc.id),
              );
            },
          );
        },
        loading: () => const LoadingShimmer(),
        error: (err, _) => ErrorView(
          message: '결재 대기 목록을 불러오지 못했습니다.',
          subMessage: err.toString(),
          onRetry: () => ref.refresh(pendingApprovalsProvider),
        ),
      ),
    );
  }

  // ── [Tab 1] 내 기안함 ────────────────────────────────────────────────
  Widget _buildDraftedTab() {
    final asyncList = ref.watch(draftedApprovalsProvider);

    return RefreshIndicator(
      onRefresh: () => ref.refresh(draftedApprovalsProvider.future),
      color: context.colors.accentApproval,
      child: asyncList.when(
        data: (list) {
          if (list.isEmpty) {
            return const ErrorView.empty(
              message: '내가 기안한 문서가 없습니다.',
              subMessage: '우측 하단 "새 기안" 버튼을 눌러 결재를 요청해 보세요.',
            );
          }
          return ListView.builder(
            padding: const EdgeInsets.all(14),
            itemCount: list.length,
            itemBuilder: (ctx, i) => ApprovalDocCard(
              document: list[i],
              onTap: () => _goDetail(list[i].id),
            ),
          );
        },
        loading: () => const LoadingShimmer(),
        error: (err, _) => ErrorView(
          message: '기안 문서 목록을 불러오지 못했습니다.',
          subMessage: err.toString(),
          onRetry: () => ref.refresh(draftedApprovalsProvider),
        ),
      ),
    );
  }

  // ── [Tab 2] 결재 문서함 ──────────────────────────────────────────────
  Widget _buildApprovedTab() {
    final approvedAsync = ref.watch(approvedApprovalsProvider);
    final observedAsync = ref.watch(observedApprovalsProvider);

    final currentAsync = _completedSubTab == 0 ? approvedAsync : observedAsync;

    return Column(
      children: [
        // 서브 탭 필터 (완료 문서 vs 참조/공람 문서)
        Container(
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
          decoration: BoxDecoration(
            color: context.colors.bgCard,
            border: Border(bottom: BorderSide(color: context.colors.border, width: 0.6)),
          ),
          child: Row(
            children: [
              _buildSubPill(0, '결재 완료 문서', approvedAsync.valueOrNull?.length ?? 0),
              const SizedBox(width: 8),
              _buildSubPill(1, '참조 / 공람 문서', observedAsync.valueOrNull?.length ?? 0),
            ],
          ),
        ),
        Expanded(
          child: RefreshIndicator(
            onRefresh: () async {
              await Future.wait([
                ref.refresh(approvedApprovalsProvider.future),
                ref.refresh(observedApprovalsProvider.future),
              ]);
            },
            color: context.colors.accentApproval,
            child: currentAsync.when(
              data: (list) {
                if (list.isEmpty) {
                  return ErrorView.empty(
                    message: _completedSubTab == 0
                        ? '결재 완료된 문서가 없습니다.'
                        : '참조/공람된 문서가 없습니다.',
                  );
                }
                return ListView.builder(
                  padding: const EdgeInsets.all(14),
                  itemCount: list.length,
                  itemBuilder: (ctx, i) => ApprovalDocCard(
                    document: list[i],
                    onTap: () => _goDetail(list[i].id),
                  ),
                );
              },
              loading: () => const LoadingShimmer(),
              error: (err, _) => ErrorView(
                message: '문서 목록을 불러오지 못했습니다.',
                subMessage: err.toString(),
                onRetry: () {
                  ref.invalidate(approvedApprovalsProvider);
                  ref.invalidate(observedApprovalsProvider);
                },
              ),
            ),
          ),
        ),
      ],
    );
  }

  Widget _buildSubPill(int index, String label, int count) {
    final isSelected = _completedSubTab == index;
    return InkWell(
      onTap: () => setState(() => _completedSubTab = index),
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
        decoration: BoxDecoration(
          color: isSelected ? context.colors.accentApproval : context.colors.bgSurface,
          borderRadius: BorderRadius.zero,
          border: Border.all(
            color: isSelected ? context.colors.accentApproval : context.colors.border,
            width: 0.8,
          ),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(
              label,
              style: TextStyle(
                fontSize: 11.5,
                fontWeight: isSelected ? FontWeight.w700 : FontWeight.w500,
                color: isSelected ? Colors.white : context.colors.textSecond,
              ),
            ),
            if (count > 0) ...[
              const SizedBox(width: 5),
              Text(
                '($count)',
                style: TextStyle(
                  fontSize: 10.5,
                  fontWeight: FontWeight.w700,
                  color: isSelected ? Colors.white70 : context.colors.textMuted,
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  // ── [Tab 3] 전체 문서함 (관리자) ──────────────────────────────────────
  Widget _buildAllDocumentsTab() {
    final asyncResponse = ref.watch(allApprovalsProvider);
    final filter = ref.watch(allApprovalsFilterProvider);

    return Column(
      children: [
        // 검색 & 상태 필터 바
        Container(
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
          decoration: BoxDecoration(
            color: context.colors.bgCard,
            border: Border(bottom: BorderSide(color: context.colors.border, width: 0.6)),
          ),
          child: Row(
            children: [
              Expanded(
                child: SizedBox(
                  height: 36,
                  child: TextField(
                    controller: _allSearchController,
                    style: TextStyle(fontSize: 12.5, color: context.colors.textPrimary),
                    decoration: InputDecoration(
                      hintText: '문서번호, 제목, 기안자 검색...',
                      hintStyle: TextStyle(fontSize: 12, color: context.colors.textMuted),
                      prefixIcon: Icon(Icons.search, size: 18, color: context.colors.textMuted),
                      suffixIcon: ValueListenableBuilder<TextEditingValue>(
                        valueListenable: _allSearchController,
                        builder: (context, value, _) {
                          return value.text.isNotEmpty
                              ? IconButton(
                                  icon: const Icon(Icons.clear, size: 16),
                                  onPressed: () {
                                    _allSearchController.clear();
                                    ref.read(allApprovalsFilterProvider.notifier).state =
                                        filter.copyWith(clearSearch: true, page: 1);
                                  },
                                )
                              : const SizedBox.shrink();
                        },
                      ),
                      contentPadding: const EdgeInsets.symmetric(vertical: 8),
                      filled: true,
                      fillColor: context.colors.bgSurface,
                      border: OutlineInputBorder(
                        borderRadius: BorderRadius.zero,
                        borderSide: BorderSide(color: context.colors.border, width: 0.6),
                      ),
                      enabledBorder: OutlineInputBorder(
                        borderRadius: BorderRadius.zero,
                        borderSide: BorderSide(color: context.colors.border, width: 0.6),
                      ),
                    ),
                    onSubmitted: (val) {
                      final trimmed = val.trim();
                      ref.read(allApprovalsFilterProvider.notifier).state =
                          filter.copyWith(
                            search: trimmed.isNotEmpty ? trimmed : null,
                            clearSearch: trimmed.isEmpty,
                            page: 1,
                          );
                    },
                  ),
                ),
              ),
              const SizedBox(width: 8),
              PopupMenuButton<String>(
                icon: Icon(Icons.filter_list_rounded, color: context.colors.textSecond, size: 20),
                tooltip: '상태 필터',
                onSelected: (val) {
                  ref.read(allApprovalsFilterProvider.notifier).state =
                      filter.copyWith(
                        status: val == 'ALL' ? null : val,
                        clearStatus: val == 'ALL',
                        page: 1,
                      );
                },
                itemBuilder: (ctx) => [
                  const PopupMenuItem(value: 'ALL', child: Text('전체 상태')),
                  const PopupMenuItem(value: 'pending', child: Text('결재중')),
                  const PopupMenuItem(value: 'approved', child: Text('승인완료')),
                  const PopupMenuItem(value: 'rejected', child: Text('반려')),
                  const PopupMenuItem(value: 'draft', child: Text('임시저장')),
                ],
              ),
            ],
          ),
        ),

        // 목록 리스트 + 페이지네이션
        Expanded(
          child: RefreshIndicator(
            onRefresh: () => ref.refresh(allApprovalsProvider.future),
            color: context.colors.accentApproval,
            child: asyncResponse.when(
              data: (resp) {
                if (resp.results.isEmpty) {
                  return const ErrorView.empty(message: '조회된 결재 문서가 없습니다.');
                }
                final hasPagination = resp.previous != null || resp.next != null;
                return Column(
                  children: [
                    Expanded(
                      child: ListView.builder(
                        padding: const EdgeInsets.all(14),
                        itemCount: resp.results.length,
                        itemBuilder: (ctx, i) => ApprovalDocCard(
                          document: resp.results[i],
                          onTap: () => _goDetail(resp.results[i].id),
                        ),
                      ),
                    ),
                    if (hasPagination)
                      Container(
                        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
                        decoration: BoxDecoration(
                          color: context.colors.bgCard,
                          border: Border(top: BorderSide(color: context.colors.border, width: 0.6)),
                        ),
                        child: Row(
                          mainAxisAlignment: MainAxisAlignment.spaceBetween,
                          children: [
                            TextButton.icon(
                              onPressed: resp.previous != null && filter.page > 1
                                  ? () {
                                      ref.read(allApprovalsFilterProvider.notifier).state =
                                          filter.copyWith(page: filter.page - 1);
                                    }
                                  : null,
                              icon: const Icon(Icons.chevron_left, size: 18),
                              label: const Text('이전', style: TextStyle(fontSize: 12)),
                            ),
                            Text(
                              '${filter.page} 페이지 (총 ${resp.count}건)',
                              style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: context.colors.textSecond),
                            ),
                            TextButton.icon(
                              onPressed: resp.next != null
                                  ? () {
                                      ref.read(allApprovalsFilterProvider.notifier).state =
                                          filter.copyWith(page: filter.page + 1);
                                    }
                                  : null,
                              icon: const Icon(Icons.chevron_right, size: 18),
                              label: const Text('다음', style: TextStyle(fontSize: 12)),
                            ),
                          ],
                        ),
                      ),
                  ],
                );
              },
              loading: () => const LoadingShimmer(),
              error: (err, _) => ErrorView(
                message: '전사 결재 문서를 불러오지 못했습니다.',
                subMessage: err.toString(),
                onRetry: () => ref.refresh(allApprovalsProvider),
              ),
            ),
          ),
        ),
      ],
    );
  }

  Future<void> _showDelegationSheet(BuildContext context) async {
    SimpleUserModel? selectedDelegatee;
    DateTime startDate = DateTime.now();
    DateTime endDate = DateTime.now().add(const Duration(days: 3));
    final reasonCtrl = TextEditingController();
    bool showCreateForm = false;
    bool isSubmittingDelegation = false;

    String fmtDate(DateTime d) =>
        '${d.year}-${d.month.toString().padLeft(2, '0')}-${d.day.toString().padLeft(2, '0')}';

    final currentUserId = ref.read(currentUserIdProvider);

    try {
      await showModalBottomSheet(
        context: context,
        isScrollControlled: true,
        backgroundColor: context.colors.bgCard,
        shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
        builder: (sheetCtx) {
          return StatefulBuilder(
            builder: (ctx, setModalState) {
              return Consumer(
                builder: (ctx, modalRef, _) {
                  final delegationsAsync = modalRef.watch(delegationsProvider);
                  final usersAsync = modalRef.watch(activeUsersProvider);

                  return SafeArea(
                    child: Padding(
                      padding: EdgeInsets.only(
                        bottom: MediaQuery.of(ctx).viewInsets.bottom,
                      ),
                      child: SizedBox(
                        height: MediaQuery.of(ctx).size.height * 0.72,
                        child: Padding(
                          padding: const EdgeInsets.all(16),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            children: [
                            Row(
                              children: [
                                Icon(Icons.manage_accounts_outlined, size: 18, color: ctx.colors.accentApproval),
                                const SizedBox(width: 6),
                                Text(
                                  '부재 및 대결(권한 위임) 설정',
                                  style: AppTextStyles.titleSm.copyWith(fontWeight: FontWeight.w800),
                                ),
                                const Spacer(),
                                TextButton.icon(
                                  onPressed: () => setModalState(() => showCreateForm = !showCreateForm),
                                  icon: Icon(showCreateForm ? Icons.list : Icons.add, size: 16),
                                  label: Text(showCreateForm ? '목록보기' : '신규등록', style: const TextStyle(fontSize: 12)),
                                ),
                                IconButton(
                                  icon: const Icon(Icons.close, size: 20),
                                  onPressed: () => Navigator.of(sheetCtx).pop(),
                                ),
                              ],
                            ),
                            const Divider(),
                            if (showCreateForm) ...[
                              usersAsync.when(
                                data: (users) {
                                  final eligibleUsers = currentUserId == null
                                      ? users
                                      : users.where((u) => u.pk != currentUserId).toList();
                                  return DropdownButtonFormField<SimpleUserModel>(
                                    initialValue: eligibleUsers.contains(selectedDelegatee)
                                        ? selectedDelegatee
                                        : null,
                                    decoration: const InputDecoration(
                                      labelText: '대결 수임자 선택',
                                      isDense: true,
                                      border: OutlineInputBorder(borderRadius: BorderRadius.zero),
                                    ),
                                    items: eligibleUsers.map((u) {
                                      final label = (u.fullName != null && u.fullName!.isNotEmpty)
                                          ? '${u.fullName} (${u.username})'
                                          : (u.name.isNotEmpty ? '${u.name} (${u.username})' : u.username);
                                      return DropdownMenuItem(
                                        value: u,
                                        child: Text(label, style: const TextStyle(fontSize: 13)),
                                      );
                                    }).toList(),
                                    onChanged: (val) => setModalState(() => selectedDelegatee = val),
                                  );
                                },
                                loading: () => const LinearProgressIndicator(),
                                error: (e, _) => Text('사용자 목록 오류: $e'),
                              ),
                              const SizedBox(height: 10),
                              Row(
                                children: [
                                  Expanded(
                                    child: OutlinedButton(
                                      onPressed: () async {
                                        final picked = await showDatePicker(
                                          context: ctx,
                                          initialDate: startDate,
                                          firstDate: DateTime(2024),
                                          lastDate: DateTime(2035),
                                        );
                                        if (picked != null && ctx.mounted) {
                                          setModalState(() {
                                            startDate = picked;
                                            if (endDate.isBefore(startDate)) endDate = startDate;
                                          });
                                        }
                                      },
                                      child: Text('시작: ${fmtDate(startDate)}', style: const TextStyle(fontSize: 12)),
                                    ),
                                  ),
                                  const SizedBox(width: 8),
                                  Expanded(
                                    child: OutlinedButton(
                                      onPressed: () async {
                                        final picked = await showDatePicker(
                                          context: ctx,
                                          initialDate: endDate,
                                          firstDate: startDate,
                                          lastDate: DateTime(2035),
                                        );
                                        if (picked != null && ctx.mounted) {
                                          setModalState(() => endDate = picked);
                                        }
                                      },
                                      child: Text('종료: ${fmtDate(endDate)}', style: const TextStyle(fontSize: 12)),
                                    ),
                                  ),
                                ],
                              ),
                              const SizedBox(height: 10),
                              TextField(
                                controller: reasonCtrl,
                                decoration: const InputDecoration(
                                  labelText: '위임 사유 (예: 하계 휴가, 해외 출장)',
                                  isDense: true,
                                  border: OutlineInputBorder(borderRadius: BorderRadius.zero),
                                ),
                              ),
                              const SizedBox(height: 12),
                              ElevatedButton(
                                style: ElevatedButton.styleFrom(
                                  backgroundColor: ctx.colors.accentApproval,
                                  foregroundColor: Colors.white,
                                  shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
                                ),
                                onPressed: (selectedDelegatee == null || isSubmittingDelegation)
                                    ? null
                                    : () async {
                                        setModalState(() => isSubmittingDelegation = true);
                                        try {
                                          final repo = modalRef.read(approvalRepositoryProvider);
                                          await repo.createDelegation({
                                            'delegatee_id': selectedDelegatee!.pk,
                                            'start_date': fmtDate(startDate),
                                            'end_date': fmtDate(endDate),
                                            'reason': reasonCtrl.text.trim(),
                                            'is_active': true,
                                          });
                                          if (!ctx.mounted) return;
                                          modalRef.invalidate(delegationsProvider);
                                          modalRef.invalidate(pendingApprovalsProvider);
                                          setModalState(() => showCreateForm = false);
                                        } catch (e) {
                                          if (ctx.mounted) {
                                            ScaffoldMessenger.of(ctx).showSnackBar(
                                              SnackBar(content: Text('위임 등록 실패: $e')),
                                            );
                                          }
                                        } finally {
                                          if (ctx.mounted) {
                                            setModalState(() => isSubmittingDelegation = false);
                                          }
                                        }
                                      },
                                child: const Text('대결 위임 등록', style: TextStyle(fontWeight: FontWeight.bold)),
                              ),
                            ] else
                              Expanded(
                                child: delegationsAsync.when(
                                  data: (list) {
                                    if (list.isEmpty) {
                                      return Center(
                                        child: Text(
                                          '등록된 결재 위임(대결) 내역이 없습니다.',
                                          style: TextStyle(fontSize: 12.5, color: ctx.colors.textMuted),
                                        ),
                                      );
                                    }
                                    return ListView.separated(
                                      itemCount: list.length,
                                      separatorBuilder: (_, __) => const Divider(height: 1),
                                      itemBuilder: (ctx, i) {
                                        final d = list[i];
                                        final delegatorName = d.delegator?.fullName ?? d.delegator?.name ?? d.delegator?.username ?? '-';
                                        final delegateeName = d.delegatee?.fullName ?? d.delegatee?.name ?? d.delegatee?.username ?? '-';
                                        final isDelegator = currentUserId != null && d.delegator?.pk == currentUserId;
                                        return ListTile(
                                          contentPadding: EdgeInsets.zero,
                                          title: Text(
                                            '$delegatorName ➔ $delegateeName',
                                            style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w700),
                                          ),
                                          subtitle: Text(
                                            '${d.startDate} ~ ${d.endDate}${d.reason != null && d.reason!.isNotEmpty ? ' · ${d.reason}' : ''}',
                                            style: TextStyle(fontSize: 11.5, color: ctx.colors.textSecond),
                                          ),
                                          trailing: isDelegator
                                              ? Row(
                                                  mainAxisSize: MainAxisSize.min,
                                                  children: [
                                                    Switch(
                                                      value: d.isActive,
                                                      onChanged: (val) async {
                                                        try {
                                                          await modalRef
                                                              .read(approvalRepositoryProvider)
                                                              .updateDelegation(d.id, {'is_active': val});
                                                          if (!ctx.mounted) return;
                                                          modalRef.invalidate(delegationsProvider);
                                                          modalRef.invalidate(pendingApprovalsProvider);
                                                        } catch (e) {
                                                          if (ctx.mounted) {
                                                            ScaffoldMessenger.of(ctx).showSnackBar(
                                                              SnackBar(content: Text('위임 상태 변경 실패: $e')),
                                                            );
                                                          }
                                                        }
                                                      },
                                                    ),
                                                    IconButton(
                                                      icon: Icon(Icons.delete_outline, size: 18, color: ctx.colors.error),
                                                      onPressed: () async {
                                                        final confirmDelete = await showDialog<bool>(
                                                          context: ctx,
                                                          builder: (dCtx) => AlertDialog(
                                                            backgroundColor: dCtx.colors.bgCard,
                                                            shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
                                                            title: const Text('위임 삭제'),
                                                            content: const Text('이 결재 위임(대결) 설정을 삭제하시겠습니까?'),
                                                            actions: [
                                                              TextButton(
                                                                onPressed: () => Navigator.pop(dCtx, false),
                                                                child: const Text('취소'),
                                                              ),
                                                              FilledButton(
                                                                style: FilledButton.styleFrom(
                                                                  backgroundColor: dCtx.colors.error,
                                                                  shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
                                                                ),
                                                                onPressed: () => Navigator.pop(dCtx, true),
                                                                child: const Text('삭제'),
                                                              ),
                                                            ],
                                                          ),
                                                        );
                                                        if (confirmDelete != true || !ctx.mounted) return;
                                                        try {
                                                          await modalRef
                                                              .read(approvalRepositoryProvider)
                                                              .deleteDelegation(d.id);
                                                          if (!ctx.mounted) return;
                                                          modalRef.invalidate(delegationsProvider);
                                                          modalRef.invalidate(pendingApprovalsProvider);
                                                        } catch (e) {
                                                          if (ctx.mounted) {
                                                            ScaffoldMessenger.of(ctx).showSnackBar(
                                                              SnackBar(content: Text('위임 삭제 실패: $e')),
                                                            );
                                                          }
                                                        }
                                                      },
                                                    ),
                                                  ],
                                                )
                                              : null,
                                        );
                                      },
                                    );
                                  },
                                  loading: () => const Center(child: CircularProgressIndicator(strokeWidth: 2)),
                                  error: (e, _) => Center(child: Text('위임 내역 조회 실패: $e')),
                                ),
                              ),
                          ],
                        ),
                      ),
                    ),
                    ),
                  );
                },
              );
            },
          );
        },
      );
    } finally {
      reasonCtrl.dispose();
    }
  }
}
