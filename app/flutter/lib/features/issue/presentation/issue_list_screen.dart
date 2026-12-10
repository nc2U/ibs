import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import '../../../core/constants/app_text_styles.dart';
import '../../../core/constants/permissions.dart';
import '../../../core/providers/auth_provider.dart';
import '../../../core/providers/permission_provider.dart';
import '../../../core/providers/project_provider.dart';
import '../../../core/theme/app_colors_extension.dart';
import '../../../core/widgets/error_view.dart';
import '../../../core/widgets/loading_shimmer.dart';
import '../../project/providers/project_provider.dart';
import '../data/models/issue_model.dart';
import '../providers/issue_provider.dart';
import 'widgets/done_ratio_bottom_sheet.dart';
import 'widgets/issue_card.dart';
import 'widgets/issue_calendar_view.dart';
import 'widgets/issue_gantt_view.dart';

/// 뷰 모드 열거형: 목록 뷰, 캘린더 뷰, 간트(타임라인) 뷰
enum _ViewMode { list, calendar, gantt }

/// 업무 목록 화면
/// - 상단 필터 칩: 내 업무 / 전체 / 완료 포함
/// - 상단 우측 뷰 모드 토글: [목록 뷰 ↔ 캘린더 뷰 ↔ 간트차트 뷰]
/// - 프로젝트 선택 시 자동 project 필터 적용
/// - 무한 스크롤 페이지네이션 (목록 뷰)
class IssueListScreen extends ConsumerStatefulWidget {
  const IssueListScreen({super.key});

  @override
  ConsumerState<IssueListScreen> createState() => _IssueListScreenState();
}

class _IssueListScreenState extends ConsumerState<IssueListScreen>
    with AutomaticKeepAliveClientMixin {
  final ScrollController _scrollController = ScrollController();
  _FilterMode _filterMode = _FilterMode.mine;
  _ViewMode _viewMode = _ViewMode.list;

  @override
  bool get wantKeepAlive => true;

  @override
  void initState() {
    super.initState();
    _scrollController.addListener(_onScroll);
    // 초기 필터 적용
    WidgetsBinding.instance.addPostFrameCallback((_) => _applyFilter());
  }

  @override
  void dispose() {
    _scrollController.dispose();
    super.dispose();
  }

  void _onScroll() {
    if (!_scrollController.hasClients) return;
    if (_viewMode == _ViewMode.list &&
        _scrollController.position.pixels >=
            _scrollController.position.maxScrollExtent - 200) {
      ref.read(issueListProvider.notifier).loadMore();
    }
  }

  void _applyFilter() {
    final project = ref.read(selectedProjectProvider);
    final pageSize = _viewMode == _ViewMode.list ? 20 : 100;
    IssueFilterModel filter;

    switch (_filterMode) {
      case _FilterMode.mine:
        // 내 업무 중 진행 중인 업무 (my_issue=true: 담당자=나 OR (작성자=나 AND 담당자 미지정))
        filter = IssueFilterModel(
          myIssue: true,
          statusClosed: false,
          projectSlug: project?.slug,
          ordering: '-updated',
          pageSize: pageSize,
        );
        break;
      case _FilterMode.inProgress:
        // 전체 업무 중 진행 중인 업무 (status__closed=false)
        filter = IssueFilterModel(
          statusClosed: false,
          projectSlug: project?.slug,
          ordering: '-updated',
          pageSize: pageSize,
        );
        break;
      case _FilterMode.completed:
        // 전체 업무 중 완료된 업무 (status__closed=true)
        filter = IssueFilterModel(
          statusClosed: true,
          projectSlug: project?.slug,
          ordering: '-updated',
          pageSize: pageSize,
        );
        break;
    }

    ref.read(issueFilterProvider.notifier).state = filter;
  }

  void _onFilterChanged(_FilterMode mode) {
    setState(() => _filterMode = mode);
    _applyFilter();
  }

  void _onViewModeChanged(_ViewMode mode) {
    if (_viewMode == mode) return;
    setState(() => _viewMode = mode);
    _applyFilter();
  }

  void _navigateToDetail(IssueModel issue) {
    context.push('/work/issues/${issue.pk}');
  }

  void _openDoneRatioSheet(IssueModel issue) {
    final currentUser = ref.read(currentUserProvider).valueOrNull;
    final isCreator = currentUser != null && currentUser.pk == issue.creator?.pk;
    final isAssignee = currentUser != null && currentUser.pk == issue.assignedTo?.pk;
    final canUpdate = ref.canOnce(Perm.issueUpdate, projectSlug: issue.project.slug) ||
        (ref.canOnce(Perm.issueOwnUpdate, projectSlug: issue.project.slug) && (isCreator || isAssignee));

    if (!canUpdate) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('업무 진척률을 수정할 권한이 없습니다.'),
          behavior: SnackBarBehavior.floating,
        ),
      );
      return;
    }

    showDoneRatioBottomSheet(
      context: context,
      issueId: issue.pk,
      currentRatio: issue.doneRatio,
    );
  }

  @override
  Widget build(BuildContext context) {
    super.build(context);
    ref.listen(selectedProjectProvider, (previous, next) {
      _applyFilter();
    });

    final selectedProject = ref.watch(selectedProjectProvider);
    if (selectedProject != null) {
      final allProjects = ref.watch(projectListProvider).valueOrNull ?? [];
      final currentProj = allProjects
          .where((p) => p.slug == selectedProject.slug)
          .firstOrNull;
      final isIssueModuleEnabled =
          (selectedProject.module ?? currentProj?.module)?.issue ?? true;

      if (!isIssueModuleEnabled) {
        return Center(
          child: Padding(
            padding: const EdgeInsets.all(24.0),
            child: ErrorView.empty(
              message: '업무 모듈이 비활성화되어 있습니다.',
              subMessage:
                  '${selectedProject.name} 워크스페이스는 업무 기능을 사용하지 않습니다.',
            ),
          ),
        );
      }
    }

    final canRead = ref.can(Perm.issueRead, projectSlug: selectedProject?.slug);
    if (!canRead) {
      final isLoadingPerms =
          (!ref.watch(currentUserProvider).hasValue &&
              ref.watch(currentUserProvider).isLoading) ||
          (!ref.watch(myProjectsProvider).hasValue &&
              ref.watch(myProjectsProvider).isLoading);
      if (isLoadingPerms) {
        return const LoadingShimmer(itemCount: 4, itemHeight: 110);
      }
      return const Center(
        child: Padding(
          padding: EdgeInsets.all(24.0),
          child: ErrorView.empty(
            message: '업무 목록을 조회할 권한이 없습니다.',
            subMessage: '관리자에게 [업무 열람] 권한을 요청해 주세요.',
          ),
        ),
      );
    }

    final issueState = ref.watch(issueListProvider);

    return Column(
      children: [
        // ── 필터 칩 & 뷰 모드 토글 바 ──────────────────────────────────────────
        Container(
          color: context.colors.bgSurface,
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
          child: Row(
            children: [
              // 필터 칩 영역
              Expanded(
                child: SingleChildScrollView(
                  scrollDirection: Axis.horizontal,
                  child: Row(
                    children: [
                      _FilterChip(
                        label: '내 업무',
                        selected: _filterMode == _FilterMode.mine,
                        onTap: () => _onFilterChanged(_FilterMode.mine),
                      ),
                      const SizedBox(width: 6),
                      _FilterChip(
                        label: '전체 진행',
                        selected: _filterMode == _FilterMode.inProgress,
                        onTap: () => _onFilterChanged(_FilterMode.inProgress),
                      ),
                      const SizedBox(width: 6),
                      _FilterChip(
                        label: '전체 완료',
                        selected: _filterMode == _FilterMode.completed,
                        onTap: () => _onFilterChanged(_FilterMode.completed),
                      ),
                    ],
                  ),
                ),
              ),
              const SizedBox(width: 8),

              // 뷰 모드 전환 버튼 그룹 (목록 / 캘린더 / 간트)
              Container(
                decoration: BoxDecoration(
                  color: context.colors.bgCard,
                  borderRadius: BorderRadius.zero,
                  border: Border.all(color: context.colors.border, width: 0.8),
                ),
                padding: const EdgeInsets.all(2),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    _ViewModeButton(
                      icon: Icons.view_list_rounded,
                      tooltip: '목록 뷰',
                      selected: _viewMode == _ViewMode.list,
                      onTap: () => _onViewModeChanged(_ViewMode.list),
                    ),
                    _ViewModeButton(
                      icon: Icons.calendar_month_rounded,
                      tooltip: '캘린더 뷰',
                      selected: _viewMode == _ViewMode.calendar,
                      onTap: () => _onViewModeChanged(_ViewMode.calendar),
                    ),
                    _ViewModeButton(
                      icon: Icons.waterfall_chart_rounded,
                      tooltip: '간트 뷰',
                      selected: _viewMode == _ViewMode.gantt,
                      onTap: () => _onViewModeChanged(_ViewMode.gantt),
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),

        // ── 메인 뷰 영역 (목록 뷰 / 캘린더 뷰 / 간트 뷰) ───────────────────────────
        Expanded(
          child: issueState.when(
            loading: () => const LoadingShimmer(),
            error: (e, _) => ErrorView.network(
              subMessage: e.toString(),
              onRetry: () => ref.invalidate(issueListProvider),
            ),
            data: (state) {
              if (state.items.isEmpty) {
                final emptyMsg = _filterMode == _FilterMode.mine
                    ? '진행 중인 내 업무가 없습니다.'
                    : (_filterMode == _FilterMode.inProgress
                        ? '진행 중인 전체 업무가 없습니다.'
                        : '완료된 전체 업무가 없습니다.');
                return RefreshIndicator(
                  color: context.colors.accentWork,
                  backgroundColor: context.colors.bgCard,
                  onRefresh: () =>
                      ref.read(issueListProvider.notifier).refresh(),
                  child: LayoutBuilder(
                    builder: (context, constraints) => SingleChildScrollView(
                      physics: const AlwaysScrollableScrollPhysics(),
                      child: ConstrainedBox(
                        constraints: BoxConstraints(
                          minHeight: constraints.maxHeight,
                        ),
                        child: Center(
                          child: ErrorView.empty(
                            message: emptyMsg,
                            subMessage: '워크스페이스를 선택하거나 필터를 변경해 보세요.',
                          ),
                        ),
                      ),
                    ),
                  ),
                );
              }

              // 1) 캘린더 뷰 / 2) 간트 타임라인 뷰
              if (_viewMode == _ViewMode.calendar ||
                  _viewMode == _ViewMode.gantt) {
                final viewChild = _viewMode == _ViewMode.calendar
                    ? IssueCalendarView(
                        issues: state.items,
                        onIssueTap: _navigateToDetail,
                        onDoneRatioTap: _openDoneRatioSheet,
                      )
                    : IssueGanttView(
                        issues: state.items,
                        onIssueTap: _navigateToDetail,
                        onDoneRatioTap: _openDoneRatioSheet,
                      );

                if (!state.hasMore) return viewChild;

                return Column(
                  children: [
                    Container(
                      width: double.infinity,
                      padding: const EdgeInsets.symmetric(
                        horizontal: 16,
                        vertical: 6,
                      ),
                      decoration: BoxDecoration(
                        color: context.colors.accentWork.withAlpha(20),
                        border: Border(
                          bottom: BorderSide(
                            color: context.colors.border,
                            width: 0.8,
                          ),
                        ),
                      ),
                      child: Row(
                        children: [
                          Icon(
                            Icons.info_outline_rounded,
                            size: 14,
                            color: context.colors.accentWork,
                          ),
                          const SizedBox(width: 6),
                          Expanded(
                            child: Text(
                              '전체 ${state.totalCount}건 중 최근 ${state.items.length}건이 표시되고 있습니다.',
                              style: AppTextStyles.caption.copyWith(
                                color: context.colors.textSecond,
                              ),
                            ),
                          ),
                          if (state.isLoadingMore)
                            SizedBox(
                              width: 14,
                              height: 14,
                              child: CircularProgressIndicator(
                                strokeWidth: 2,
                                color: context.colors.accentWork,
                              ),
                            )
                          else
                            InkWell(
                              onTap: () => ref
                                  .read(issueListProvider.notifier)
                                  .loadMore(),
                              child: Padding(
                                padding: const EdgeInsets.symmetric(
                                  horizontal: 6,
                                  vertical: 2,
                                ),
                                child: Text(
                                  '더 불러오기',
                                  style: AppTextStyles.caption.copyWith(
                                    color: context.colors.accentWork,
                                    fontWeight: FontWeight.bold,
                                  ),
                                ),
                              ),
                            ),
                        ],
                      ),
                    ),
                    Expanded(child: viewChild),
                  ],
                );
              }

              // 3) 기본 목록 뷰 (List View)
              final hasBottomIndicator = state.hasMore || state.loadMoreFailed;
              return RefreshIndicator(
                color: context.colors.accentWork,
                backgroundColor: context.colors.bgCard,
                onRefresh: () =>
                    ref.read(issueListProvider.notifier).refresh(),
                child: ListView.separated(
                  controller: _scrollController,
                  padding: const EdgeInsets.symmetric(
                      horizontal: 16, vertical: 12),
                  itemCount:
                      state.items.length + (hasBottomIndicator ? 1 : 0),
                  separatorBuilder: (_, __) => const SizedBox(height: 8),
                  itemBuilder: (ctx, index) {
                    if (index >= state.items.length) {
                      if (state.loadMoreFailed) {
                        return Center(
                          child: Padding(
                            padding: const EdgeInsets.symmetric(vertical: 12),
                            child: TextButton.icon(
                              onPressed: () => ref
                                  .read(issueListProvider.notifier)
                                  .loadMore(),
                              icon: const Icon(Icons.refresh_rounded, size: 16),
                              label: const Text('불러오기 실패 - 다시 시도'),
                            ),
                          ),
                        );
                      }
                      return Padding(
                        padding: const EdgeInsets.symmetric(vertical: 16),
                        child: Center(
                          child: CircularProgressIndicator(
                              color: context.colors.accentWork),
                        ),
                      );
                    }
                    final issue = state.items[index];
                    return IssueCard(
                      issue: issue,
                      onTap: () => _navigateToDetail(issue),
                      onDoneRatioTap: () => _openDoneRatioSheet(issue),
                    );
                  },
                ),
              );
            },
          ),
        ),
      ],
    );
  }
}

// ── 필터 모드 ──────────────────────────────────────────────────────────────────
enum _FilterMode { mine, inProgress, completed }

// ── 필터 칩 위젯 ───────────────────────────────────────────────────────────────
class _FilterChip extends StatelessWidget {
  final String label;
  final bool selected;
  final VoidCallback onTap;

  const _FilterChip({
    required this.label,
    required this.selected,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return GestureDetector(
      onTap: onTap,
      child: AnimatedContainer(
        duration: const Duration(milliseconds: 150),
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
        decoration: BoxDecoration(
          color: selected
              ? context.colors.accentWork.withAlpha(40)
              : context.colors.bgCard,
          borderRadius: BorderRadius.zero,
          border: Border.all(
            color: selected ? context.colors.accentWork : context.colors.border,
            width: selected ? 1.4 : 0.8,
          ),
        ),
        child: Text(
          label,
          style: AppTextStyles.label.copyWith(
            color: selected ? context.colors.accentWork : context.colors.textMuted,
            fontWeight: selected ? FontWeight.bold : FontWeight.normal,
            fontSize: 12,
          ),
        ),
      ),
    );
  }
}

// ── 뷰 모드 전환 버튼 ─────────────────────────────────────────────────────────
class _ViewModeButton extends StatelessWidget {
  final IconData icon;
  final String tooltip;
  final bool selected;
  final VoidCallback onTap;

  const _ViewModeButton({
    required this.icon,
    required this.tooltip,
    required this.selected,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.zero,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 5),
        decoration: BoxDecoration(
          color: selected
              ? context.colors.accentWork.withAlpha(40)
              : Colors.transparent,
          borderRadius: BorderRadius.zero,
        ),
        child: Icon(
          icon,
          size: 17,
          color: selected ? context.colors.accentWork : context.colors.textMuted,
        ),
      ),
    );
  }
}
