import 'package:dio/dio.dart';
import 'package:file_picker/file_picker.dart';
import 'package:material_ui/material_ui.dart';
import 'package:flutter_markdown_plus/flutter_markdown_plus.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:image_picker/image_picker.dart';
import '../../../core/constants/app_text_styles.dart';
import '../../../core/utils/url_utils.dart';
import '../../../core/constants/permissions.dart';
import '../../../core/providers/auth_provider.dart';
import '../../../core/providers/permission_provider.dart';
import '../../../core/providers/notification_provider.dart';
import '../../../core/theme/app_colors_extension.dart';
import '../../../core/widgets/error_view.dart';
import '../../../core/widgets/loading_shimmer.dart';
import '../../project/providers/project_provider.dart';
import '../data/issue_repository.dart';
import '../data/models/issue_model.dart';
import '../providers/issue_provider.dart';
import 'widgets/done_ratio_bottom_sheet.dart';
import 'widgets/issue_log_tile.dart';


/// 업무 상세 화면
class IssueDetailScreen extends ConsumerStatefulWidget {
  final int issueId;
  const IssueDetailScreen({super.key, required this.issueId});

  @override
  ConsumerState<IssueDetailScreen> createState() =>
      _IssueDetailScreenState();
}

class _IssueDetailScreenState extends ConsumerState<IssueDetailScreen> {
  final _commentController = TextEditingController();
  final _commentFocus = FocusNode();
  bool _isSendingComment = false;
  bool _isPrivateComment = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      ref
          .read(notificationListProvider.notifier)
          .markReadByTarget('issue', widget.issueId.toString());
    });
  }

  @override
  void dispose() {
    _commentController.dispose();
    _commentFocus.dispose();
    super.dispose();
  }

  Future<void> _sendComment() async {
    final content = _commentController.text.trim();
    if (content.isEmpty) return;

    setState(() => _isSendingComment = true);
    try {
      await ref
          .read(issueCommentProvider(widget.issueId).notifier)
          .addComment(content, isPrivate: _isPrivateComment);
      if (!mounted) return;
      ref.invalidate(issueLogProvider(widget.issueId));
      ref.invalidate(issueDetailProvider(widget.issueId));
      _commentController.clear();
      _commentFocus.unfocus();
      setState(() => _isPrivateComment = false);
    } catch (e) {
      if (mounted) {
        String msg = '댓글 등록에 실패했습니다.';
        if (e is DioException) {
          final res = e.response;
          if (res != null) {
            if (res.statusCode == 403) {
              msg = '댓글 작성 권한이 없습니다 (403 Forbidden).';
            } else if (res.data is Map) {
              final entries = (res.data as Map).entries;
              if (entries.isNotEmpty) {
                msg = '${entries.first.key}: ${entries.first.value}';
              }
            } else if (res.data is String && (res.data as String).isNotEmpty) {
              msg = res.data as String;
            }
          }
        }
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(msg),
            backgroundColor: context.colors.error,
            duration: const Duration(seconds: 4),
          ),
        );
      }
    } finally {
      if (mounted) setState(() => _isSendingComment = false);
    }
  }

  Future<void> _showAttachmentMenu() async {
    showModalBottomSheet(
      context: context,
      backgroundColor: context.colors.bgCard,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(16)),
      ),
      builder: (ctx) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Container(
              width: 36,
              height: 4,
              margin: const EdgeInsets.symmetric(vertical: 10),
              decoration: BoxDecoration(
                color: context.colors.border,
                borderRadius: BorderRadius.circular(2),
              ),
            ),
            ListTile(
              leading: Icon(Icons.camera_alt_outlined, color: context.colors.accentWork),
              title: Text('카메라로 촬영', style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary)),
              onTap: () {
                Navigator.pop(ctx);
                _pickAndUploadImage(ImageSource.camera);
              },
            ),
            ListTile(
              leading: Icon(Icons.photo_library_outlined, color: context.colors.accentWork),
              title: Text('사진 앨범에서 선택', style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary)),
              onTap: () {
                Navigator.pop(ctx);
                _pickAndUploadImage(ImageSource.gallery);
              },
            ),
            ListTile(
              leading: Icon(Icons.attach_file_rounded, color: context.colors.accentWork),
              title: Text('문서/파일 선택', style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary)),
              onTap: () {
                Navigator.pop(ctx);
                _pickAndUploadFile();
              },
            ),
            const SizedBox(height: 8),
          ],
        ),
      ),
    );
  }

  Future<void> _pickAndUploadImage(ImageSource source) async {
    try {
      final picker = ImagePicker();
      final picked = await picker.pickImage(source: source);
      if (picked == null) return;

      await ref
          .read(issueRepositoryProvider)
          .uploadFile(widget.issueId, picked);

      if (!mounted) return;
      ref.invalidate(issueDetailProvider(widget.issueId));
      ref.invalidate(issueLogProvider(widget.issueId));
      ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: const Text('사진이 첨부되었습니다.'),
            backgroundColor: context.colors.success,
          ),
        );
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: const Text('사진 업로드에 실패했습니다.'),
            backgroundColor: context.colors.error,
          ),
        );
      }
    }
  }

  Future<void> _pickAndUploadFile() async {
    try {
      final result = await FilePicker.platform.pickFiles(withData: true);
      if (result == null || result.files.isEmpty) return;

      final file = result.files.first;
      final bytes = file.bytes;
      if (bytes == null) {
        if (mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(
              content: const Text('파일 데이터를 읽어올 수 없습니다.'),
              backgroundColor: context.colors.error,
            ),
          );
        }
        return;
      }

      await ref
          .read(issueRepositoryProvider)
          .uploadFileBytes(widget.issueId, bytes, file.name);

      if (!mounted) return;
      ref.invalidate(issueDetailProvider(widget.issueId));
      ref.invalidate(issueLogProvider(widget.issueId));
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('${file.name} 파일이 첨부되었습니다.'),
          backgroundColor: context.colors.success,
        ),
      );
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: const Text('파일 업로드에 실패했습니다.'),
            backgroundColor: context.colors.error,
          ),
        );
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final detailState = ref.watch(issueDetailProvider(widget.issueId));

    return Scaffold(
      backgroundColor: context.colors.bgPrimary,
      appBar: AppBar(
        backgroundColor: context.colors.bgPrimary,
        foregroundColor: context.colors.textPrimary,
        elevation: 0,
        title: detailState.maybeWhen(
          data: (issue) => Row(
            children: [
              if (issue.isPrivate)
                Padding(
                  padding: const EdgeInsets.only(right: 6),
                  child: Icon(Icons.lock_outline_rounded,
                      size: 16, color: context.colors.textMuted),
                ),
              Expanded(
                child: Text(
                  '#${issue.pk} ${issue.subject}',
                  style: AppTextStyles.titleMd.copyWith(color: context.colors.textPrimary),
                  overflow: TextOverflow.ellipsis,
                ),
              ),
            ],
          ),
          orElse: () => Text('업무 상세', style: AppTextStyles.titleMd.copyWith(color: context.colors.textPrimary)),
        ),
        actions: [
          detailState.maybeWhen(
            data: (issue) {
              final allProjects = ref.watch(projectListProvider).valueOrNull ?? [];
              final project = allProjects
                  .where((p) => p.slug == issue.project.slug)
                  .firstOrNull;
              final isClosed = issue.project.status == '2' ||
                  issue.project.status == '9' ||
                  project?.status == '2' ||
                  project?.status == '9';

              final currentUser = ref.watch(currentUserProvider).valueOrNull;
              final isCreator =
                  currentUser != null && currentUser.pk == issue.creator?.pk;
              final isAssignee = currentUser != null &&
                  currentUser.pk == issue.assignedTo?.pk;

              final canUpdate = !isClosed &&
                  (ref.can(Perm.issueUpdate, projectSlug: issue.project.slug) ||
                      (ref.can(Perm.issueOwnUpdate,
                              projectSlug: issue.project.slug) &&
                          (isCreator || isAssignee)));

              final isMyWatching = currentUser != null &&
                  issue.watchers.any((w) => w.pk == currentUser.pk);
              final canWatch = !isClosed &&
                  ref.can(Perm.issueRead, projectSlug: issue.project.slug);

              return Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  if (canWatch)
                    IconButton(
                      icon: Icon(
                        isMyWatching
                            ? Icons.star_rounded
                            : Icons.star_outline_rounded,
                        color: isMyWatching
                            ? context.colors.warning
                            : context.colors.textMuted,
                        size: 24,
                      ),
                      tooltip: isMyWatching ? '관심끄기' : '지켜보기',
                      onPressed: () async {
                        try {
                          await ref
                              .read(issueDetailProvider(widget.issueId).notifier)
                              .toggleWatch();
                          if (context.mounted) {
                            final currentIssue = ref
                                .read(issueDetailProvider(widget.issueId))
                                .valueOrNull;
                            final nowWatching = currentUser != null &&
                                (currentIssue?.watchers
                                        .any((w) => w.pk == currentUser.pk) ??
                                    false);
                            ScaffoldMessenger.of(context).showSnackBar(
                              SnackBar(
                                content: Text(nowWatching
                                    ? '이 업무를 지켜봅니다.'
                                    : '관심을 껐습니다.'),
                                backgroundColor: context.colors.accentWork,
                                duration: const Duration(seconds: 2),
                              ),
                            );
                          }
                        } catch (_) {
                          if (context.mounted) {
                            ScaffoldMessenger.of(context).showSnackBar(
                              SnackBar(
                                content: const Text('지켜보기 설정 변경에 실패했습니다.'),
                                backgroundColor: context.colors.error,
                              ),
                            );
                          }
                        }
                      },
                    ),
                  if (canUpdate)
                    IconButton(
                      icon: const Icon(Icons.edit_outlined, size: 22),
                      tooltip: '수정',
                      onPressed: () => context.push(
                        '/work/issues/${issue.pk}/edit',
                        extra: issue,
                      ),
                    ),
                ],
              );
            },
            orElse: () => const SizedBox.shrink(),
          ),
          IconButton(
            icon: const Icon(Icons.refresh_rounded, size: 22),
            tooltip: '새로고침',
            onPressed: () => ref
                .read(issueDetailProvider(widget.issueId).notifier)
                .refresh(),
          ),
        ],
      ),
      body: detailState.when(
        loading: () => const LoadingShimmer(itemCount: 4, itemHeight: 120),
        error: (e, _) => ErrorView.network(
          onRetry: () => ref.invalidate(issueDetailProvider(widget.issueId)),
        ),
        data: (issue) => _buildBody(issue),
      ),
    );
  }

  Widget _buildBody(IssueModel issue) {
    final allProjects = ref.watch(projectListProvider).valueOrNull ?? [];
    final project = allProjects
        .where((p) => p.slug == issue.project.slug)
        .firstOrNull;
    final isClosed = issue.project.status == '2' ||
        issue.project.status == '9' ||
        project?.status == '2' ||
        project?.status == '9';

    return Column(
      children: [
        Expanded(
          child: SingleChildScrollView(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                if (isClosed)
                  Container(
                    width: double.infinity,
                    margin: const EdgeInsets.only(bottom: 12),
                    padding:
                        const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                    decoration: BoxDecoration(
                      color: context.colors.warning.withAlpha(25),
                      border: Border.all(
                          color: context.colors.warning.withAlpha(80), width: 0.8),
                      borderRadius: BorderRadius.circular(4),
                    ),
                    child: Row(
                      children: [
                        Icon(Icons.lock_clock_outlined,
                            size: 16, color: context.colors.warning),
                        const SizedBox(width: 8),
                        Expanded(
                          child: Text(
                            '닫힌 워크스페이스입니다. 모든 데이터는 읽기 전용으로 제공됩니다.',
                            style: AppTextStyles.caption
                                .copyWith(color: context.colors.warning),
                          ),
                        ),
                      ],
                    ),
                  ),

                // ── 핵심 정보 카드 ──────────────────────────────────────────
                _InfoSection(issue: issue, isClosed: isClosed),
                const SizedBox(height: 12),

                // ── 설명 ────────────────────────────────────────────────────
                if (issue.description.isNotEmpty) ...[
                  const _SectionLabel(label: '설명'),
                  _Card(
                    child: MarkdownBody(
                      data: issue.description,
                      selectable: true,
                      styleSheet: MarkdownStyleSheet(
                        p: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                        strong: AppTextStyles.bodyMd.copyWith(
                          fontWeight: FontWeight.bold,
                          color: context.colors.textPrimary,
                        ),
                        blockquote: AppTextStyles.bodyMd.copyWith(
                          color: context.colors.textMuted,
                        ),
                        blockquoteDecoration: BoxDecoration(
                          color: context.colors.bgSurface,
                          border: Border(
                            left: BorderSide(
                                color: context.colors.accentWork, width: 3),
                          ),
                        ),
                        code: TextStyle(
                          backgroundColor: context.colors.bgSurface,
                          color: context.colors.accentWork,
                          fontFamily: 'monospace',
                        ),
                      ),
                    ),
                  ),
                  const SizedBox(height: 12),
                ],

                // ── 하위 업무 ────────────────────────────────────────────────
                if (issue.subIssues.isNotEmpty) ...[
                  _SectionLabel(
                      label: '하위 업무', count: issue.subIssues.length),
                  ...issue.subIssues.map((sub) => Padding(
                        padding: const EdgeInsets.only(bottom: 6),
                        child: _SubIssueRow(sub: sub),
                      )),
                  const SizedBox(height: 12),
                ],

                // ── 연결 업무 ────────────────────────────────────────────────
                if (issue.outgoingRelations.isNotEmpty ||
                    issue.incomingRelation != null) ...[
                  const _SectionLabel(label: '연결 업무'),
                  if (issue.incomingRelation?.issue != null)
                    _RelationRow(
                      relation: issue.incomingRelation!,
                      direction: '선행',
                    ),
                  ...issue.outgoingRelations
                      .where((r) => r.issue != null)
                      .map((r) => _RelationRow(relation: r, direction: '후행')),
                  const SizedBox(height: 12),
                ],

                // ── 첨부 파일 ────────────────────────────────────────────────
                if (issue.files.isNotEmpty) ...[
                  _SectionLabel(label: '첨부 파일', count: issue.files.length),
                  ...issue.files
                      .map((f) => _FileRow(file: f)),
                  const SizedBox(height: 12),
                ],

                // ── 변경 이력 및 댓글 ───────────────────────────────────────
                const _SectionLabel(label: '이력 및 댓글'),
                _HistoryAndCommentSection(issueId: issue.pk),
                const SizedBox(height: 80), // 하단 입력창 여백
              ],
            ),
          ),
        ),

        // ── 하단 댓글 입력창 (고정, 닫힌 워크스페이스 제외) ────────────────────
        if (!isClosed &&
            ref.can(Perm.issueCommentCreate, projectSlug: issue.project.slug))
          _CommentInputBar(
            controller: _commentController,
            focusNode: _commentFocus,
            isSending: _isSendingComment,
            isPrivate: _isPrivateComment,
            canSetPrivate: ref.can(Perm.issuePrivateCommentSet,
                projectSlug: issue.project.slug),
            onTogglePrivate: () =>
                setState(() => _isPrivateComment = !_isPrivateComment),
            onSend: _sendComment,
            onAttachPhoto:
                ref.can(Perm.issueUpdate, projectSlug: issue.project.slug)
                    ? _showAttachmentMenu
                    : null,
          ),
      ],
    );
  }
}

// ── 핵심 정보 섹션 ──────────────────────────────────────────────────────────────
class _InfoSection extends ConsumerWidget {
  final IssueModel issue;
  final bool isClosed;
  const _InfoSection({required this.issue, required this.isClosed});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final currentUser = ref.watch(currentUserProvider).valueOrNull;
    final isCreator =
        currentUser != null && currentUser.pk == issue.creator?.pk;
    final isAssignee =
        currentUser != null && currentUser.pk == issue.assignedTo?.pk;
    final canUpdate = !isClosed &&
        (ref.can(Perm.issueUpdate, projectSlug: issue.project.slug) ||
            (ref.can(Perm.issueOwnUpdate, projectSlug: issue.project.slug) &&
                (isCreator || isAssignee)));

    final doneColor =
        issue.doneRatio == 100 ? context.colors.success : context.colors.accentWork;

    return _Card(
      child: Column(
        children: [
          _InfoRow(
            label: '워크스페이스',
            value: issue.project.name,
            icon: Icons.business_center_outlined,
          ),
          _InfoRow(
            label: '상태',
            value: issue.status.name,
            icon: Icons.flag_outlined,
            valueColor: issue.status.closed
                ? context.colors.textDisabled
                : context.colors.success,
          ),
          _InfoRow(
            label: '우선순위',
            value: issue.priority.name,
            icon: Icons.priority_high_rounded,
          ),
          _InfoRow(
            label: '담당자',
            value: issue.assignedTo?.username ?? '미배정',
            icon: Icons.person_outline_rounded,
          ),
          if (issue.expectedDurationDisplay.isNotEmpty)
            _InfoRow(
              label: '예상처리기간',
              value: issue.expectedDurationDisplay,
              icon: Icons.timer_outlined,
            ),
          if (issue.startDate.isNotEmpty)
            _InfoRow(
              label: '시작일',
              value: _fmt(issue.startDate),
              icon: Icons.calendar_today_outlined,
            ),
          if (issue.dueDate != null)
            _buildDueDateRow(context, issue.dueDate!, issue.status.closed),
          _InfoRow(
            label: '업무 관람자',
            value: issue.watchers.isNotEmpty
                ? '${issue.watchers.map((w) => w.username).join(', ')} (${issue.watchers.length}명)'
                : '없음',
            icon: Icons.visibility_outlined,
          ),
          // 진척률 (탭 → 바텀시트)
          Divider(height: 1, color: context.colors.border),
          const SizedBox(height: 10),
          GestureDetector(
            onTap: canUpdate
                ? () => showDoneRatioBottomSheet(
                      context: context,
                      issueId: issue.pk,
                      currentRatio: issue.doneRatio,
                    )
                : null,
            child: Row(
              children: [
                Icon(Icons.percent_rounded, size: 16, color: doneColor),
                const SizedBox(width: 8),
                Text('진척률', style: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted)),
                const Spacer(),
                Text(
                  '${issue.doneRatio}%',
                  style: AppTextStyles.titleSm.copyWith(color: doneColor),
                ),
                if (canUpdate) ...[
                  const SizedBox(width: 8),
                  Icon(Icons.edit_outlined, size: 14, color: doneColor),
                ],
              ],
            ),
          ),
          const SizedBox(height: 8),
          ClipRRect(
            borderRadius: BorderRadius.circular(3),
            child: LinearProgressIndicator(
              value: issue.doneRatio / 100.0,
              minHeight: 6,
              backgroundColor: context.colors.bgSurface,
              valueColor: AlwaysStoppedAnimation<Color>(doneColor),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildDueDateRow(BuildContext context, String dueDateStr, bool isClosed) {
    String formattedDate = _fmt(dueDateStr);
    String badgeText = '';
    Color statusColor = context.colors.textPrimary;
    Color badgeBgColor = Colors.transparent;
    Color badgeTextColor = Colors.transparent;
    bool hasBadge = false;

    if (!isClosed) {
      try {
        final now = DateTime.now();
        final today = DateTime(now.year, now.month, now.day);
        final due = DateTime.parse(dueDateStr);
        final dueDay = DateTime(due.year, due.month, due.day);
        final diffDays = dueDay.difference(today).inDays;

        if (diffDays < 0) {
          // 기한 초과 (Overdue) - Danger
          statusColor = context.colors.error;
          badgeText = '기한초과 (${-diffDays}일)';
          badgeBgColor = context.colors.error.withAlpha(30);
          badgeTextColor = context.colors.error;
          hasBadge = true;
        } else if (diffDays == 0) {
          // 오늘 마감 (D-Day) - Danger
          statusColor = context.colors.error;
          badgeText = '오늘 마감 (D-Day)';
          badgeBgColor = context.colors.error.withAlpha(30);
          badgeTextColor = context.colors.error;
          hasBadge = true;
        } else if (diffDays <= 3) {
          // 임박 (D-1 ~ D-3) - Warning
          statusColor = context.colors.warning;
          badgeText = 'D-$diffDays 임박';
          badgeBgColor = context.colors.warning.withAlpha(30);
          badgeTextColor = context.colors.warning;
          hasBadge = true;
        }
      } catch (_) {}
    }

    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 7),
      child: Row(
        children: [
          Icon(Icons.event_outlined, size: 16, color: context.colors.textMuted),
          const SizedBox(width: 10),
          SizedBox(
            width: 110,
            child: Text('완료기한', style: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted)),
          ),
          const Spacer(),
          if (hasBadge) ...[
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
              decoration: BoxDecoration(
                color: badgeBgColor,
                borderRadius: BorderRadius.circular(4),
                border: Border.all(color: badgeTextColor, width: 0.8),
              ),
              child: Text(
                badgeText,
                style: AppTextStyles.caption.copyWith(
                  color: badgeTextColor,
                  fontWeight: FontWeight.bold,
                  fontSize: 11,
                ),
              ),
            ),
            const SizedBox(width: 6),
          ],
          Text(
            formattedDate,
            style: AppTextStyles.bodyMd.copyWith(
              color: isClosed ? context.colors.textDisabled : statusColor,
              fontWeight: hasBadge ? FontWeight.bold : FontWeight.normal,
            ),
          ),
        ],
      ),
    );
  }

  String _fmt(String iso) {
    try {
      final dt = DateTime.parse(iso);
      return '${dt.year}.${dt.month.toString().padLeft(2, '0')}.${dt.day.toString().padLeft(2, '0')}';
    } catch (_) {
      return iso;
    }
  }
}

// ── 공통 카드 컨테이너 ─────────────────────────────────────────────────────────
class _Card extends StatelessWidget {
  final Widget child;
  const _Card({required this.child});

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: context.colors.bgCard,
        border: Border.all(color: context.colors.border, width: 0.8),
      ),
      child: child,
    );
  }
}

// ── 섹션 레이블 ────────────────────────────────────────────────────────────────
class _SectionLabel extends StatelessWidget {
  final String label;
  final int? count;
  const _SectionLabel({required this.label, this.count});

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Row(
        children: [
          Text(label, style: AppTextStyles.titleSm.copyWith(color: context.colors.textMuted)),
          if (count != null) ...[
            const SizedBox(width: 6),
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 1),
              decoration: BoxDecoration(
                color: context.colors.accentWork.withAlpha(40),
                borderRadius: BorderRadius.circular(10),
              ),
              child: Text('$count',
                  style: AppTextStyles.label.copyWith(
                      color: context.colors.accentWork)),
            ),
          ],
        ],
      ),
    );
  }
}

// ── 정보 행 ────────────────────────────────────────────────────────────────────
class _InfoRow extends StatelessWidget {
  final String label;
  final String value;
  final IconData icon;
  final Color? valueColor;
  const _InfoRow(
      {required this.label,
      required this.value,
      required this.icon,
      this.valueColor});

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 7),
      child: Row(
        children: [
          Icon(icon, size: 16, color: context.colors.textMuted),
          const SizedBox(width: 10),
          SizedBox(
            width: 110,
            child: Text(
              label,
              style: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
              maxLines: 1,
            ),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Text(
              value,
              style: AppTextStyles.bodyMd.copyWith(
                color: valueColor ?? context.colors.textPrimary,
              ),
              overflow: TextOverflow.ellipsis,
            ),
          ),
        ],
      ),
    );
  }
}

// ── 하위 업무 행 ───────────────────────────────────────────────────────────────
class _SubIssueRow extends StatelessWidget {
  final SubIssueModel sub;
  const _SubIssueRow({required this.sub});

  @override
  Widget build(BuildContext context) {
    return InkWell(
      onTap: () => context.push('/work/issues/${sub.pk}'),
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
        decoration: BoxDecoration(
          color: context.colors.bgCard,
          border: Border.all(color: context.colors.border, width: 0.8),
        ),
        child: Row(
          children: [
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
              decoration: BoxDecoration(
                color: context.colors.accentWork.withAlpha(30),
                borderRadius: BorderRadius.circular(3),
              ),
              child: Text(sub.tracker.name,
                  style: AppTextStyles.label
                      .copyWith(color: context.colors.accentWork)),
            ),
            const SizedBox(width: 8),
            Expanded(
              child: Text('#${sub.pk} ${sub.subject}',
                  style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                  overflow: TextOverflow.ellipsis),
            ),
            Text('${sub.doneRatio}%',
                style: AppTextStyles.caption.copyWith(
                    color: sub.doneRatio == 100
                        ? context.colors.success
                        : context.colors.textMuted)),
          ],
        ),
      ),
    );
  }
}

// ── 연결 업무 행 ───────────────────────────────────────────────────────────────
class _RelationRow extends StatelessWidget {
  final IssueRelationModel relation;
  final String direction;
  const _RelationRow({required this.relation, required this.direction});

  @override
  Widget build(BuildContext context) {
    final relIssue = relation.issue!;
    final isPrec = direction == '선행';
    final color = isPrec ? context.colors.accentApproval : context.colors.accentProject;

    return Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: InkWell(
        onTap: () => context.push('/work/issues/${relIssue.pk}'),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
          decoration: BoxDecoration(
            color: context.colors.bgCard,
            border: Border.all(color: color.withAlpha(80), width: 0.8),
          ),
          child: Row(
            children: [
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                decoration: BoxDecoration(
                  color: color.withAlpha(30),
                  borderRadius: BorderRadius.circular(3),
                ),
                child: Text(direction,
                    style:
                        AppTextStyles.label.copyWith(color: color)),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  '#${relIssue.pk} ${relIssue.subject}',
                  style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                  overflow: TextOverflow.ellipsis,
                ),
              ),
              if (relation.delay != null && relation.delay! > 0)
                Text('+${relation.delay}일',
                    style: AppTextStyles.caption.copyWith(color: context.colors.textMuted)),
            ],
          ),
        ),
      ),
    );
  }
}

// ── 첨부 파일 행 ───────────────────────────────────────────────────────────────
class _FileRow extends StatelessWidget {
  final IssueFileModel file;
  const _FileRow({required this.file});

  IconData _icon() {
    final t = file.fileType.toLowerCase();
    if (t.contains('image')) return Icons.image_outlined;
    if (t.contains('pdf')) return Icons.picture_as_pdf_outlined;
    return Icons.attach_file_rounded;
  }

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: InkWell(
        onTap: () async {
          final uri = Uri.tryParse(file.file);
          if (uri == null) {
            if (context.mounted) {
              ScaffoldMessenger.of(context).showSnackBar(
                const SnackBar(content: Text('유효하지 않은 파일 주소입니다.')),
              );
            }
            return;
          }
          final launched = await launchSafeExternalUri(uri);
          if (!launched && context.mounted) {
            ScaffoldMessenger.of(context).showSnackBar(
              const SnackBar(content: Text('첨부 파일을 열 수 있는 앱을 찾을 수 없습니다.')),
            );
          }
        },
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
          decoration: BoxDecoration(
            color: context.colors.bgCard,
            border: Border.all(color: context.colors.border, width: 0.8),
          ),
          child: Row(
            children: [
              Icon(_icon(), size: 20, color: context.colors.accentWork),
              const SizedBox(width: 10),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(file.fileName,
                        style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                        overflow: TextOverflow.ellipsis),
                    if (file.description.isNotEmpty)
                      Text(file.description, style: AppTextStyles.caption.copyWith(color: context.colors.textMuted)),
                  ],
                ),
              ),
              Icon(Icons.open_in_new_rounded,
                  size: 16, color: context.colors.textMuted),
            ],
          ),
        ),
      ),
    );
  }
}

// ── 변경 이력 & 댓글 통합 섹션 ──────────────────────────────────────────
class _HistoryAndCommentSection extends StatefulWidget {
  final int issueId;
  const _HistoryAndCommentSection({required this.issueId});

  @override
  State<_HistoryAndCommentSection> createState() =>
      _HistoryAndCommentSectionState();
}

class _HistoryAndCommentSectionState
    extends State<_HistoryAndCommentSection> {
  int _activeTab = 0; // 0: 전체 로그, 1: 댓글, 2: 항목 변경

  @override
  Widget build(BuildContext context) {
    return Consumer(
      builder: (context, ref, child) {
        final logsState = ref.watch(issueLogProvider(widget.issueId));

        return logsState.when(
          loading: () => const LoadingShimmer(itemCount: 2, itemHeight: 80),
          error: (e, _) => const ErrorView.empty(message: '이력을 불러오지 못했습니다.'),
          data: (logs) {
            final commentLogs = logs.where((l) => l.comment != null).toList();
            final historyLogs = logs.where((l) => l.comment == null).toList();

            if (logs.isEmpty) {
              return Padding(
                padding: const EdgeInsets.symmetric(vertical: 12),
                child: Text('등록된 변경 이력 및 댓글이 없습니다.',
                    style: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted)),
              );
            }

            List<IssueLogEntryModel> displayLogs;
            if (_activeTab == 1) {
              displayLogs = commentLogs;
            } else if (_activeTab == 2) {
              displayLogs = historyLogs;
            } else {
              displayLogs = logs;
            }

            return Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                // ── 탭 버튼 바 ───────────────────────────────────────────
                Container(
                  padding: const EdgeInsets.symmetric(vertical: 4),
                  child: Row(
                    children: [
                      _HistoryTabChip(
                        label: '전체 로그',
                        count: logs.length,
                        selected: _activeTab == 0,
                        onTap: () => setState(() => _activeTab = 0),
                      ),
                      const SizedBox(width: 6),
                      if (commentLogs.isNotEmpty) ...[
                        _HistoryTabChip(
                          label: '댓글',
                          count: commentLogs.length,
                          selected: _activeTab == 1,
                          onTap: () => setState(() => _activeTab = 1),
                        ),
                        const SizedBox(width: 6),
                      ],
                      if (historyLogs.isNotEmpty) ...[
                        _HistoryTabChip(
                          label: '변경 이력',
                          count: historyLogs.length,
                          selected: _activeTab == 2,
                          onTap: () => setState(() => _activeTab = 2),
                        ),
                      ],
                    ],
                  ),
                ),
                const SizedBox(height: 8),

                // ── 로그 타일 목록 ─────────────────────────────────────────
                if (displayLogs.isEmpty)
                  Padding(
                    padding: const EdgeInsets.symmetric(vertical: 16),
                    child: Center(
                      child: Text('해당 탭의 내역이 없습니다.',
                          style: AppTextStyles.caption.copyWith(color: context.colors.textMuted)),
                    ),
                  )
                else
                  ...displayLogs.map((log) => IssueLogTile(log: log)),
              ],
            );
          },
        );
      },
    );
  }
}

class _HistoryTabChip extends StatelessWidget {
  final String label;
  final int count;
  final bool selected;
  final VoidCallback onTap;

  const _HistoryTabChip({
    required this.label,
    required this.count,
    required this.selected,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return GestureDetector(
      onTap: onTap,
      child: AnimatedContainer(
        duration: const Duration(milliseconds: 150),
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
        decoration: BoxDecoration(
          color: selected
              ? context.colors.accentWork.withAlpha(35)
              : context.colors.bgCard,
          borderRadius: BorderRadius.zero,
          border: Border.all(
            color: selected ? context.colors.accentWork : context.colors.border,
            width: selected ? 1.2 : 0.8,
          ),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(
              label,
              style: AppTextStyles.label.copyWith(
                color: selected ? context.colors.accentWork : context.colors.textMuted,
                fontWeight: selected ? FontWeight.bold : FontWeight.normal,
              ),
            ),
            const SizedBox(width: 4),
            Text(
              '$count',
              style: AppTextStyles.caption.copyWith(
                color: selected ? context.colors.accentWork : context.colors.textDisabled,
                fontWeight: FontWeight.bold,
                fontSize: 10.5,
              ),
            ),
          ],
        ),
      ),
    );
  }
}

// ── 하단 댓글 입력창 ────────────────────────────────────────────────────────────
class _CommentInputBar extends StatelessWidget {
  final TextEditingController controller;
  final FocusNode focusNode;
  final bool isSending;
  final bool isPrivate;
  final bool canSetPrivate;
  final VoidCallback onTogglePrivate;
  final VoidCallback onSend;
  final VoidCallback? onAttachPhoto;

  const _CommentInputBar({
    required this.controller,
    required this.focusNode,
    required this.isSending,
    required this.isPrivate,
    required this.canSetPrivate,
    required this.onTogglePrivate,
    required this.onSend,
    required this.onAttachPhoto,
  });

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: EdgeInsets.only(
        left: 8,
        right: 10,
        top: 6,
        bottom: MediaQuery.of(context).padding.bottom + 8,
      ),
      decoration: BoxDecoration(
        color: context.colors.bgSurface,
        border: Border(top: BorderSide(color: context.colors.border, width: 0.8)),
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (isPrivate)
            Padding(
              padding: const EdgeInsets.only(left: 12, bottom: 4),
              child: Row(
                children: [
                  Icon(Icons.lock_rounded,
                      size: 13, color: context.colors.warning),
                  const SizedBox(width: 4),
                  Text('비밀 댓글로 등록됩니다 (관리자 및 작성자만 조회 가능)',
                      style: AppTextStyles.caption
                          .copyWith(color: context.colors.warning)),
                ],
              ),
            ),
          Row(
            children: [
              // 카메라/사진 첨부 버튼 (권한 있을 때만)
              if (onAttachPhoto != null)
                IconButton(
                  icon: Icon(Icons.attach_file_rounded,
                      color: context.colors.textMuted, size: 20),
                  tooltip: '파일/사진 첨부',
                  onPressed: onAttachPhoto,
                  padding: const EdgeInsets.all(8),
                  constraints: const BoxConstraints(),
                ),
              // 비밀 댓글 토글 (권한이 있는 경우)
              if (canSetPrivate)
                IconButton(
                  icon: Icon(
                    isPrivate
                        ? Icons.lock_rounded
                        : Icons.lock_open_outlined,
                    color:
                        isPrivate ? context.colors.warning : context.colors.textMuted,
                    size: 20,
                  ),
                  tooltip: isPrivate ? '비밀 댓글 해제' : '비밀 댓글 설정',
                  onPressed: onTogglePrivate,
                  padding: const EdgeInsets.all(8),
                  constraints: const BoxConstraints(),
                ),
              const SizedBox(width: 4),
              // 텍스트 입력
              Expanded(
                child: TextField(
                  controller: controller,
                  focusNode: focusNode,
                  style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                  maxLines: 4,
                  minLines: 1,
                  decoration: InputDecoration(
                    hintText: isPrivate ? '비밀 댓글을 입력하세요...' : '댓글을 입력하세요...',
                    hintStyle: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
                    filled: true,
                    fillColor: context.colors.bgCard,
                    contentPadding: const EdgeInsets.symmetric(
                        horizontal: 12, vertical: 8),
                    border: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(8),
                      borderSide:
                          BorderSide(color: context.colors.border, width: 0.8),
                    ),
                    enabledBorder: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(8),
                      borderSide:
                          BorderSide(color: context.colors.border, width: 0.8),
                    ),
                    focusedBorder: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(8),
                      borderSide:
                          BorderSide(color: context.colors.accentWork, width: 1.5),
                    ),
                  ),
                ),
              ),
              const SizedBox(width: 6),
              // 전송 버튼
              SizedBox(
                width: 40,
                height: 40,
                child: isSending
                    ? Center(
                        child: SizedBox(
                          width: 18,
                          height: 18,
                          child: CircularProgressIndicator(
                              strokeWidth: 2, color: context.colors.accentWork),
                        ),
                      )
                    : IconButton(
                        icon: Icon(Icons.send_rounded,
                            color: context.colors.accentWork, size: 20),
                        tooltip: '전송',
                        padding: EdgeInsets.zero,
                        onPressed: onSend,
                      ),
              ),
            ],
          ),
        ],
      ),
    );
  }
}
