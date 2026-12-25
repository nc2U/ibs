import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../../core/constants/app_text_styles.dart';
import '../../../../core/constants/permissions.dart';
import '../../../../core/providers/auth_provider.dart';
import '../../../../core/providers/permission_provider.dart';
import '../../../../core/providers/project_provider.dart';
import '../../../../core/theme/app_colors_extension.dart';
import '../../../../core/widgets/error_view.dart';
import '../../../../core/widgets/loading_shimmer.dart';
import '../../../project/providers/project_provider.dart';
import '../../providers/notice_provider.dart';
import 'notice_card.dart';
import 'notice_detail_sheet.dart';

/// 공지사항 탭 뷰 (검색 + 목록 + 페이징 + 권한 제어)
class NoticeListView extends ConsumerStatefulWidget {
  const NoticeListView({super.key});

  @override
  ConsumerState<NoticeListView> createState() => _NoticeListViewState();
}

class _NoticeListViewState extends ConsumerState<NoticeListView> {
  final TextEditingController _searchController = TextEditingController();
  final ScrollController _scrollController = ScrollController();

  @override
  void initState() {
    super.initState();
    _scrollController.addListener(_onScroll);
  }

  @override
  void dispose() {
    _searchController.dispose();
    _scrollController.dispose();
    super.dispose();
  }

  void _onScroll() {
    if (!_scrollController.hasClients) return;
    if (_scrollController.position.pixels >=
        _scrollController.position.maxScrollExtent - 200) {
      ref.read(noticeListProvider.notifier).loadMore();
    }
  }

  void _onSearch(String query) {
    ref.read(noticeSearchProvider.notifier).state = query.trim();
  }

  @override
  Widget build(BuildContext context) {
    final selectedProject = ref.watch(selectedWorkspaceProvider);

    ref.listen(selectedWorkspaceProvider, (prev, next) {
      if (prev != next) {
        ref.read(noticeSearchProvider.notifier).state = '';
        _searchController.clear();
      }
    });

    final canRead = ref.can(
      Perm.newsRead,
      projectSlug: selectedProject?.slug,
      global: selectedProject == null,
    );
    if (!canRead) {
      final isLoadingPerms =
          (!ref.watch(currentUserProvider).hasValue &&
              ref.watch(currentUserProvider).isLoading) ||
          (!ref.watch(myProjectsProvider).hasValue &&
              ref.watch(myProjectsProvider).isLoading);
      if (isLoadingPerms) {
        return const LoadingShimmer();
      }
      return const Center(
        child: Padding(
          padding: EdgeInsets.all(24.0),
          child: ErrorView.empty(
            message: '공지사항을 조회할 권한이 없습니다.',
            subMessage: '관리자에게 [공지사항 열람] 권한(news.read)을 요청해 주세요.',
          ),
        ),
      );
    }

    final isNewsDisabled =
        selectedProject != null && (selectedProject.module?.news == false);
    if (isNewsDisabled) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(32.0),
          child: ErrorView.empty(
            message: '공지사항 모듈이 없는 워크스페이스입니다.',
            subMessage: '[${selectedProject.name}] 워크스페이스는 공지사항 기능을 사용하지 않습니다.',
            icon: Icons.campaign_outlined,
          ),
        ),
      );
    }

    final noticeListAsync = ref.watch(noticeListProvider);

    return Column(
      children: [
        // ── 1. 검색 바 ───────────────────────────────────────────────
        Container(
          color: context.colors.bgSurface,
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
          child: TextField(
            controller: _searchController,
            onSubmitted: _onSearch,
            textInputAction: TextInputAction.search,
            style: AppTextStyles.bodySm.copyWith(color: context.colors.textPrimary),
            decoration: InputDecoration(
              hintText: '공지 제목, 요약, 본문 내용 검색',
              hintStyle: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
              prefixIcon: Icon(Icons.search_rounded,
                  size: 18, color: context.colors.textMuted),
              suffixIcon: ValueListenableBuilder<TextEditingValue>(
                valueListenable: _searchController,
                builder: (context, value, _) {
                  if (value.text.isEmpty) return const SizedBox.shrink();
                  return IconButton(
                    icon: Icon(Icons.clear_rounded,
                        size: 16, color: context.colors.textMuted),
                    onPressed: () {
                      _searchController.clear();
                      _onSearch('');
                    },
                  );
                },
              ),
              filled: true,
              fillColor: context.colors.bgCard,
              isDense: true,
              contentPadding:
                  const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
              border: OutlineInputBorder(
                borderRadius: BorderRadius.zero,
                borderSide: BorderSide(color: context.colors.border),
              ),
              enabledBorder: OutlineInputBorder(
                borderRadius: BorderRadius.zero,
                borderSide: BorderSide(color: context.colors.border),
              ),
              focusedBorder: OutlineInputBorder(
                borderRadius: BorderRadius.zero,
                borderSide: BorderSide(color: context.colors.accentChannel),
              ),
            ),
          ),
        ),
        Divider(color: context.colors.border, height: 1),

        // ── 2. 공지 목록 본문 ─────────────────────────────────────────
        Expanded(
          child: noticeListAsync.when(
            data: (data) {
              if (data.results.isEmpty) {
                return const ErrorView.empty(
                  message: '등록된 공지사항이 없습니다.',
                  icon: Icons.campaign_outlined,
                );
              }

              return RefreshIndicator(
                onRefresh: () =>
                    ref.read(noticeListProvider.notifier).refresh(),
                child: ListView.separated(
                  controller: _scrollController,
                  padding: const EdgeInsets.all(16),
                  itemCount: data.results.length,
                  separatorBuilder: (_, __) => const SizedBox(height: 10),
                  itemBuilder: (ctx, index) {
                    final notice = data.results[index];
                    return NoticeCard(
                      notice: notice,
                      showWorkspaceBadge: selectedProject == null,
                      onTap: () {
                        final slug = notice.project?.slug ?? selectedProject?.slug;
                        if (!ref.canOnce(
                          Perm.newsRead,
                          projectSlug: slug,
                          global: slug == null,
                        )) {
                          return;
                        }
                        showModalBottomSheet(
                          context: context,
                          isScrollControlled: true,
                          backgroundColor: Colors.transparent,
                          builder: (bCtx) =>
                              NoticeDetailSheet(notice: notice),
                        );
                      },
                    );
                  },
                ),
              );
            },
            loading: () => const LoadingShimmer(),
            error: (err, stack) => ErrorView(
              message: '$err',
              onRetry: () => ref.read(noticeListProvider.notifier).refresh(),
            ),
          ),
        ),
      ],
    );
  }
}
