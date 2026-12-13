import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import '../../../core/constants/app_text_styles.dart';
import '../../hq/providers/hq_ledger_provider.dart';
import '../../../core/providers/auth_provider.dart';
import '../../../core/providers/notification_provider.dart';
import '../../../core/router/app_router.dart';
import '../../../core/theme/app_colors_extension.dart';
import '../../../core/widgets/notification_sheet.dart';
import '../../approval/providers/approval_providers.dart';
import '../../channel/data/models/company_philosophy_model.dart';
import '../../channel/providers/company_philosophy_provider.dart';
import '../../chat/providers/chat_provider.dart';
import '../../project/providers/project_provider.dart';
import '../../todo/presentation/providers/todo_provider.dart';

/// 홈 탭 — 3대 카테고리 히어로 카드 + 채널(공지/게시판) 퀵 카드
/// ── 당겨서 새로고침(Pull-to-Refresh) 및 반응형 오버플로우 방어 레이아웃 적용
class HomeTab extends ConsumerWidget {
  const HomeTab({super.key});

  Future<void> _handleRefresh(BuildContext context, WidgetRef ref) async {
    try {
      ref.invalidate(myProjectsProvider);
      ref.invalidate(companyPhilosophyProvider);
      ref.invalidate(totalUnreadChatCountProvider);
      ref.invalidate(chatRoomsProvider);
      await Future.wait([
        ref.refresh(pendingApprovalsProvider.future),
        ref.read(notificationListProvider.notifier).fetchNotifications(),
        ref.read(todoListProvider.notifier).refresh(),
      ]);
    } catch (e) {
      if (context.mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('새로고침 중 오류가 발생했습니다: $e'),
            backgroundColor: context.colors.error,
          ),
        );
      }
    }
  }

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final pendingCount = ref.watch(pendingApprovalCountProvider);
    final philosophy = ref.watch(activeCompanyPhilosophyProvider);
    final featured = philosophy.featuredCoreValue();

    return RefreshIndicator(
      onRefresh: () => _handleRefresh(context, ref),
      color: context.colors.accentWork,
      backgroundColor: context.colors.bgCard,
      child: CustomScrollView(
        physics: const AlwaysScrollableScrollPhysics(),
        slivers: [
          // ── 00. 사용자 인사 & 현황 브리핑 바 ────────────────────────────────
          SliverToBoxAdapter(
            child: _UserBriefingHeader(pendingCount: pendingCount),
          ),

          // ── 스크롤 시 상단에 고정되는 통합 검색 바 ─────────────────────────
          SliverPersistentHeader(
            pinned: true,
            delegate: _StickySearchBarDelegate(
              onTap: () => context.push(AppRoutes.search),
              bgColor: context.colors.bgPrimary,
              cardColor: context.colors.bgCard,
              borderColor: context.colors.border,
              accentColor: context.colors.accentWork,
              mutedColor: context.colors.textMuted,
            ),
          ),

          // ── 메인 대시보드 카드 & 채널 섹션 ────────────────────────────────
          SliverPadding(
            padding: const EdgeInsets.fromLTRB(16, 14, 16, 16),
            sliver: SliverList(
              delegate: SliverChildListDelegate([
                // ── 오늘의 핵심가치 슬림 스트립 (탭 시 전사라운지 회사소개) ────
                _DailyValueStrip(
                  missionLabel: philosophy.missionLabel,
                  featured: featured,
                  onTap: () =>
                      context.go('${AppRoutes.channel}?section=1&tab=0'),
                ),
                const SizedBox(height: 12),

                // ── 01. 업무 관리 (Work Core — Azure Blue) ────────────────────
                _HeroCard(
                  categoryNum: '01',
                  title: '업무 관리',
                  englishTitle: 'WORK CORE',
                  description: '워크스페이스 회의, 업무, 액션아이템 등 협업 관리',
                  icon: Icons.task_alt_rounded,
                  accentColor: context.colors.accentWork,
                  gradientColors: isDark
                      ? const [Color(0xFF232D42), Color(0xFF1B2334)]
                      : const [Color(0xFFFFFFFF), Color(0xFFF0F9FF)],
                  badgeText: '협업 시스템',
                  onTap: () => context.go(AppRoutes.work),
                ),
                const SizedBox(height: 12),

                // ── 02. 프로젝트 관리 (Project Core — Mint Emerald) ───────────
                _HeroCard(
                  categoryNum: '02',
                  title: '프로젝트 관리',
                  englishTitle: 'PROJECT CORE',
                  description: '프로젝트 계약, 수납, 입출금, 부지 및 사업지 데이터',
                  icon: Icons.business_center_rounded,
                  accentColor: context.colors.accentProject,
                  gradientColors: isDark
                      ? const [Color(0xFF1F332E), Color(0xFF182824)]
                      : const [Color(0xFFFFFFFF), Color(0xFFF0FDF4)],
                  badgeText: '데이터 관리',
                  onTap: () => context.go(AppRoutes.project),
                ),
                const SizedBox(height: 12),

                // ── 03. 전자 결재 (Approval Core — Midnight Navy) ───────────
                _HeroCard(
                  categoryNum: '03',
                  title: '전자결재',
                  englishTitle: 'APPROVAL CORE',
                  description: '기안/미결함, 승인/반려/위임, 모바일 전자서명 및 알림',
                  icon: Icons.draw_rounded,
                  accentColor: context.colors.accentApproval,
                  gradientColors: isDark
                      ? const [Color(0xFF1E2238), Color(0xFF171B2E)]
                      : const [Color(0xFFFFFFFF), Color(0xFFEFF6FF)],
                  badgeText: pendingCount > 0 ? '미결 $pendingCount건' : '결재 시스템',
                  onTap: () => context.go(AppRoutes.approval),
                ),
                const SizedBox(height: 24),

                // ── 채널 섹션 헤더 ───────────────────────────────────────────
                Padding(
                  padding: const EdgeInsets.only(bottom: 10),
                  child: Row(
                    children: [
                      Icon(
                        Icons.campaign_rounded,
                        size: 15,
                        color: context.colors.textMuted,
                      ),
                      const SizedBox(width: 6),
                      Text(
                        '채널',
                        style: AppTextStyles.label.copyWith(
                          color: context.colors.textMuted,
                          letterSpacing: 1.0,
                        ),
                      ),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Divider(
                          color: context.colors.border,
                          thickness: 0.8,
                          height: 1,
                        ),
                      ),
                    ],
                  ),
                ),

                // ── 채널 Quick Card 1: 소통 피드 ─────────────────────────────
                _ChannelQuickCard(
                  title: '소통 피드',
                  subtitle: '워크스페이스 공지사항 및 게시판 소통',
                  icon: Icons.forum_outlined,
                  accentColor: context.colors.accentChannel,
                  badgeText: '공지·게시판',
                  onTap: () => context.go('${AppRoutes.channel}?section=0&tab=0'),
                ),
                const SizedBox(height: 10),

                // ── 채널 Quick Card 2: 전사 라운지 & 온보딩 ────────────────
                _ChannelQuickCard(
                  title: '전사 라운지 & 온보딩',
                  subtitle: '기업 철학·사명, 온보딩 로드맵, FAQ·기술지원',
                  icon: Icons.domain_rounded,
                  accentColor: context.colors.accentChannel,
                  badgeText: '회사소개·가이드',
                  onTap: () => context.go('${AppRoutes.channel}?section=1&tab=0'),
                ),
              ]),
            ),
          ),
        ],
      ),
    );
  }
}

/// 오늘의(또는 이달의) 핵심가치 슬림 스트립
class _DailyValueStrip extends StatelessWidget {
  final String missionLabel;
  final ({CoreValueModel item, bool isPinned, String badge}) featured;
  final VoidCallback onTap;

  const _DailyValueStrip({
    required this.missionLabel,
    required this.featured,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    final c = context.colors;
    return Material(
      color: c.bgCard,
      child: InkWell(
        onTap: onTap,
        child: Container(
          decoration: BoxDecoration(
            border: Border.all(color: c.border, width: 0.8),
          ),
          child: IntrinsicHeight(
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Container(width: 3, color: c.accentCorp),
                Expanded(
                  child: Padding(
                    padding: const EdgeInsets.fromLTRB(12, 10, 10, 10),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Container(
                              padding: const EdgeInsets.symmetric(
                                  horizontal: 6, vertical: 2),
                              color: c.accentCorp.withAlpha(22),
                              child: Text(
                                featured.badge,
                                style: TextStyle(
                                  fontSize: 10,
                                  fontWeight: FontWeight.w700,
                                  color: c.accentCorp,
                                ),
                              ),
                            ),
                            const SizedBox(width: 6),
                            Text(
                              '${featured.item.no} ${featured.item.title}',
                              style: AppTextStyles.caption.copyWith(
                                color: c.textPrimary,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                            const Spacer(),
                            Text(
                              missionLabel,
                              style: TextStyle(
                                fontSize: 10,
                                fontWeight: FontWeight.w700,
                                letterSpacing: 0.8,
                                color: c.textMuted,
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 5),
                        Row(
                          children: [
                            Expanded(
                              child: Text(
                                featured.item.copy,
                                style: AppTextStyles.bodySm.copyWith(
                                  color: c.textPrimary,
                                  fontWeight: FontWeight.w700,
                                ),
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                              ),
                            ),
                            const SizedBox(width: 4),
                            Icon(
                              Icons.chevron_right_rounded,
                              size: 16,
                              color: c.textMuted,
                            ),
                          ],
                        ),
                      ],
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

// ── 스크롤 시 AppBar 바로 아래 고정되는 통합 검색 바 델리게이트 ─────────────────
class _StickySearchBarDelegate extends SliverPersistentHeaderDelegate {
  static const double _height = 67.0;

  final VoidCallback onTap;
  final Color bgColor;
  final Color cardColor;
  final Color borderColor;
  final Color accentColor;
  final Color mutedColor;

  const _StickySearchBarDelegate({
    required this.onTap,
    required this.bgColor,
    required this.cardColor,
    required this.borderColor,
    required this.accentColor,
    required this.mutedColor,
  });

  @override
  double get minExtent => _height;

  @override
  double get maxExtent => _height;

  @override
  Widget build(
    BuildContext context,
    double shrinkOffset,
    bool overlapsContent,
  ) {
    return SizedBox.expand(
      child: Container(
        decoration: BoxDecoration(
          color: bgColor,
          border: Border(
            bottom: BorderSide(color: borderColor, width: 1.0),
          ),
        ),
        padding: const EdgeInsets.fromLTRB(16, 10, 16, 12),
        child: Material(
          color: cardColor,
          child: InkWell(
            onTap: onTap,
            child: Container(
              padding: const EdgeInsets.symmetric(horizontal: 14),
              alignment: Alignment.centerLeft,
              decoration: BoxDecoration(
                border: Border.all(color: borderColor, width: 0.8),
              ),
              child: Row(
                children: [
                  Icon(
                    Icons.search_rounded,
                    size: 20,
                    color: accentColor,
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Text(
                      '통합 검색 (업무, 회의, 문서 등)...',
                      style: AppTextStyles.bodyMuted.copyWith(
                        color: mutedColor,
                      ),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                    ),
                  ),
                  Container(
                    padding: const EdgeInsets.symmetric(
                        horizontal: 7, vertical: 2.5),
                    decoration: BoxDecoration(
                      color: accentColor.withAlpha(25),
                      borderRadius: BorderRadius.circular(2),
                      border: Border.all(
                        color: accentColor.withAlpha(60),
                        width: 0.6,
                      ),
                    ),
                    child: Text(
                      'Search',
                      style: TextStyle(
                        fontSize: 10,
                        fontWeight: FontWeight.w700,
                        letterSpacing: 0.5,
                        color: accentColor,
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  @override
  bool shouldRebuild(covariant _StickySearchBarDelegate oldDelegate) {
    return bgColor != oldDelegate.bgColor ||
        cardColor != oldDelegate.cardColor ||
        borderColor != oldDelegate.borderColor ||
        accentColor != oldDelegate.accentColor ||
        mutedColor != oldDelegate.mutedColor;
  }
}

// ── 사용자 환영 및 업무/결재 요약 브리핑 헤더 ──────────────────────────────────
class _UserBriefingHeader extends ConsumerWidget {
  final int pendingCount;
  const _UserBriefingHeader({required this.pendingCount});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final user = ref.watch(currentUserProvider).valueOrNull;
    final displayName = user?.nameOrUsername ?? '사용자';
    final unreadNotif = ref.watch(unreadNotificationCountProvider);
    final pendingTodo = ref.watch(pendingTodoCountProvider);
    final unreadChat = ref.watch(totalUnreadChatCountProvider).valueOrNull ?? 0;
    final hasHqAccess = ref.watch(hqAccessProvider);

    return Container(
      color: context.colors.bgPrimary,
      padding: const EdgeInsets.fromLTRB(16, 6, 16, 4),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Expanded(
                child: Row(
                  children: [
                    Flexible(
                      child: Text(
                        displayName,
                        style: AppTextStyles.titleSm.copyWith(
                          color: context.colors.textPrimary,
                          fontWeight: FontWeight.bold,
                        ),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                      ),
                    ),
                    const SizedBox(width: 4),
                    Text(
                      '님, 환영합니다',
                      style: AppTextStyles.bodySm.copyWith(
                        color: context.colors.textSecond,
                      ),
                    ),
                  ],
                ),
              ),
              InkWell(
                onTap: () => context.push(AppRoutes.profile),
                child: Text(
                  '내 설정 >',
                  style: AppTextStyles.caption.copyWith(
                    color: context.colors.accentWork,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          Row(
            children: [
              Expanded(
                child: SingleChildScrollView(
                  scrollDirection: Axis.horizontal,
                  child: Row(
                    children: [
                      _BriefingChip(
                        label: '결재 대기',
                        count: pendingCount,
                        color: context.colors.accentApproval,
                        onTap: () => context.go(AppRoutes.approval),
                      ),
                      const SizedBox(width: 8),
                      _BriefingChip(
                        label: '새 알림',
                        count: unreadNotif,
                        color: context.colors.accentWork,
                        onTap: () => NotificationSheet.show(context),
                      ),
                      const SizedBox(width: 8),
                      _BriefingChip(
                        label: '할일',
                        count: pendingTodo,
                        color: context.colors.accentProject,
                        onTap: () => context.push(AppRoutes.todo),
                      ),
                      if (unreadChat > 0) ...[
                        const SizedBox(width: 8),
                        _BriefingChip(
                          label: '새 메시지',
                          count: unreadChat,
                          color: Colors.redAccent,
                          onTap: () => context.push(AppRoutes.chat),
                        ),
                      ],
                    ],
                  ),
                ),
              ),
              // 본사 관리 진입 버튼 (최고관리자 / 본사 회계 조회 권한자에게만 노출)
              if (hasHqAccess) ...[
                const SizedBox(width: 8),
                _HqEntryButton(onTap: () => context.push(AppRoutes.hq)),
              ],
            ],
          ),
        ],
      ),
    );
  }
}

/// 본사 관리 진입 버튼 — 브리핑 칩(건수 표시)과 구분되도록 채움 스타일의 고정 버튼
class _HqEntryButton extends StatelessWidget {
  final VoidCallback onTap;

  const _HqEntryButton({required this.onTap});

  @override
  Widget build(BuildContext context) {
    final color = context.colors.accentCorp;
    return Material(
      color: color,
      child: InkWell(
        onTap: onTap,
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
          decoration: BoxDecoration(
            border: Border.all(color: color, width: 0.6),
          ),
          child: const Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(Icons.account_balance_outlined, size: 12, color: Colors.white),
              SizedBox(width: 4),
              Text(
                '본사 관리',
                style: TextStyle(
                  fontSize: 11,
                  fontWeight: FontWeight.bold,
                  color: Colors.white,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _BriefingChip extends StatelessWidget {
  final String label;
  final int count;
  final Color color;
  final VoidCallback onTap;

  const _BriefingChip({
    required this.label,
    required this.count,
    required this.color,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    final hasItems = count > 0;
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.zero,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
        decoration: BoxDecoration(
          color: hasItems ? color.withAlpha(20) : context.colors.bgCard,
          borderRadius: BorderRadius.zero,
          border: Border.all(
            color: hasItems ? color.withAlpha(80) : context.colors.border,
            width: 0.6,
          ),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(
              label,
              style: TextStyle(
                fontSize: 11,
                color: hasItems ? color : context.colors.textMuted,
                fontWeight: hasItems ? FontWeight.bold : FontWeight.normal,
              ),
            ),
            const SizedBox(width: 4),
            Text(
              '$count',
              style: TextStyle(
                fontSize: 11,
                fontWeight: FontWeight.bold,
                color: hasItems ? color : context.colors.textMuted,
              ),
            ),
          ],
        ),
      ),
    );
  }
}

// ── 3대 카테고리 프리미엄 히어로 카드 (Left Accent Bar + 눈이 편안한 대비) ─────────
class _HeroCard extends StatelessWidget {
  final String categoryNum;
  final String title;
  final String englishTitle;
  final String description;
  final IconData icon;
  final Color accentColor;
  final List<Color> gradientColors;
  final String badgeText;
  final VoidCallback onTap;

  const _HeroCard({
    required this.categoryNum,
    required this.title,
    required this.englishTitle,
    required this.description,
    required this.icon,
    required this.accentColor,
    required this.gradientColors,
    required this.badgeText,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    final isDark = Theme.of(context).brightness == Brightness.dark;

    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.zero,
      child: Container(
        constraints: const BoxConstraints(minHeight: 136),
        decoration: BoxDecoration(
          gradient: LinearGradient(
            colors: gradientColors,
            begin: Alignment.topLeft,
            end: Alignment.bottomRight,
          ),
          borderRadius: BorderRadius.zero,
          border: Border.all(
            color: isDark
                ? accentColor.withAlpha(70)
                : context.colors.border,
            width: 1.0,
          ),
          boxShadow: [
            BoxShadow(
              color: isDark
                  ? Colors.black.withAlpha(45)
                  : accentColor.withAlpha(18),
              blurRadius: 10,
              offset: const Offset(0, 3),
            ),
          ],
        ),
        child: Stack(
          children: [
            // 1. 좌측 시그니처 액센트 인디케이터 바 (Left Indicator)
            Positioned(
              left: 0,
              top: 0,
              bottom: 0,
              child: Container(
                width: 3.5,
                color: accentColor,
              ),
            ),

            // 2. 배경 수치 워터마크 (우측 하단 - 터치 이벤트 무시)
            Positioned(
              right: -6,
              bottom: -22,
              child: IgnorePointer(
                child: Text(
                  categoryNum,
                  style: TextStyle(
                    fontSize: 90,
                    fontWeight: FontWeight.w900,
                    color: isDark
                        ? accentColor.withAlpha(20)
                        : accentColor.withAlpha(22),
                    letterSpacing: -4,
                  ),
                ),
              ),
            ),

            // 3. 카드 메인 컨텐츠
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 18, 18, 18),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    crossAxisAlignment: CrossAxisAlignment.center,
                    children: [
                      Expanded(
                        child: Row(
                          children: [
                            Container(
                              padding: const EdgeInsets.all(8.5),
                              decoration: BoxDecoration(
                                color: accentColor.withAlpha(28),
                                borderRadius: BorderRadius.circular(2),
                                border: Border.all(
                                  color: accentColor.withAlpha(65),
                                  width: 0.8,
                                ),
                              ),
                              child: Icon(icon, color: accentColor, size: 20),
                            ),
                            const SizedBox(width: 12),
                            Expanded(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  Text(
                                    englishTitle,
                                    style: AppTextStyles.label.copyWith(
                                      color: accentColor,
                                      letterSpacing: 1.4,
                                      fontWeight: FontWeight.w800,
                                      fontSize: 10.5,
                                    ),
                                    maxLines: 1,
                                    overflow: TextOverflow.ellipsis,
                                  ),
                                  const SizedBox(height: 2),
                                  Text(
                                    title,
                                    style: AppTextStyles.titleLg.copyWith(
                                      fontWeight: FontWeight.bold,
                                      color: context.colors.textPrimary,
                                      letterSpacing: -0.3,
                                    ),
                                    maxLines: 1,
                                    overflow: TextOverflow.ellipsis,
                                  ),
                                ],
                              ),
                            ),
                          ],
                        ),
                      ),
                      const SizedBox(width: 8),
                      Container(
                        padding: const EdgeInsets.symmetric(
                            horizontal: 8, vertical: 3.5),
                        decoration: BoxDecoration(
                          color: accentColor.withAlpha(22),
                          borderRadius: BorderRadius.circular(2),
                          border: Border.all(
                            color: accentColor.withAlpha(60),
                            width: 0.8,
                          ),
                        ),
                        child: Text(
                          badgeText,
                          style: AppTextStyles.caption.copyWith(
                            color: accentColor,
                            fontWeight: FontWeight.bold,
                            fontSize: 10.5,
                            letterSpacing: -0.2,
                          ),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 16),
                  Text(
                    description,
                    style: AppTextStyles.bodySecond.copyWith(
                      color: context.colors.textSecond,
                      fontSize: 12.5,
                      letterSpacing: -0.15,
                    ),
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

// ── 채널 Quick Card (소통 피드 / 전사 라운지 진입 행 카드) ──────────────────────
class _ChannelQuickCard extends StatelessWidget {
  final String title;
  final String subtitle;
  final IconData icon;
  final Color accentColor;
  final String? badgeText;
  final VoidCallback onTap;

  const _ChannelQuickCard({
    required this.title,
    required this.subtitle,
    required this.icon,
    required this.accentColor,
    this.badgeText,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.zero,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
        decoration: BoxDecoration(
          color: context.colors.bgCard,
          borderRadius: BorderRadius.zero,
          border: Border.all(color: context.colors.border, width: 0.8),
        ),
        child: Row(
          children: [
            Container(
              padding: const EdgeInsets.all(8),
              decoration: BoxDecoration(
                color: accentColor.withAlpha(20),
                borderRadius: BorderRadius.circular(2),
                border: Border.all(
                  color: accentColor.withAlpha(45),
                  width: 0.6,
                ),
              ),
              child: Icon(icon, color: accentColor, size: 20),
            ),
            const SizedBox(width: 14),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Flexible(
                        child: Text(
                          title,
                          style: AppTextStyles.titleSm.copyWith(
                            color: context.colors.textPrimary,
                          ),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                      if (badgeText != null) ...[
                        const SizedBox(width: 8),
                        Container(
                          padding: const EdgeInsets.symmetric(
                              horizontal: 6, vertical: 2),
                          decoration: BoxDecoration(
                            color: accentColor.withAlpha(20),
                            borderRadius: BorderRadius.circular(2),
                            border: Border.all(
                              color: accentColor.withAlpha(50),
                              width: 0.6,
                            ),
                          ),
                          child: Text(
                            badgeText!,
                            style: TextStyle(
                              fontSize: 10,
                              fontWeight: FontWeight.w600,
                              color: accentColor,
                              letterSpacing: -0.2,
                            ),
                          ),
                        ),
                      ],
                    ],
                  ),
                  const SizedBox(height: 2),
                  Text(
                    subtitle,
                    style: AppTextStyles.bodySm.copyWith(
                      color: context.colors.textMuted,
                    ),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                  ),
                ],
              ),
            ),
            Icon(
              Icons.arrow_forward_ios_rounded,
              size: 13,
              color: context.colors.textMuted,
            ),
          ],
        ),
      ),
    );
  }
}
