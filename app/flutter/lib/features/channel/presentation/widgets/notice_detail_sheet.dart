import 'package:flutter/foundation.dart';
import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:open_filex/open_filex.dart';
import 'package:path_provider/path_provider.dart';
import 'package:flutter_widget_from_html/flutter_widget_from_html.dart';
import 'package:markdown/markdown.dart' as md;
import '../../../../core/api/api_client.dart';
import '../../../../core/utils/temp_file_utils.dart';
import '../../../../core/utils/url_utils.dart';
import '../../../../core/constants/app_text_styles.dart';
import '../../../../core/constants/permissions.dart';
import '../../../../core/providers/auth_provider.dart';
import '../../../../core/providers/dio_provider.dart';
import '../../../../core/providers/permission_provider.dart';
import '../../../../core/theme/app_colors_extension.dart';
import '../../data/models/notice_model.dart';
import '../../data/notice_repository.dart';
import '../../providers/notice_provider.dart';
import 'channel_ui_helpers.dart';
import 'notice_form_sheet.dart';

/// 공지사항 상세 보기 바텀시트 (radius = 0)
class NoticeDetailSheet extends ConsumerStatefulWidget {
  final NoticeModel notice;

  const NoticeDetailSheet({super.key, required this.notice});

  @override
  ConsumerState<NoticeDetailSheet> createState() => _NoticeDetailSheetState();
}

class _NoticeDetailSheetState extends ConsumerState<NoticeDetailSheet> {
  final TextEditingController _commentController = TextEditingController();
  bool _isSubmittingComment = false;
  bool _isDownloadingFile = false;

  @override
  void dispose() {
    _commentController.dispose();
    super.dispose();
  }

  Future<void> _handleDelete() async {
    final confirm = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: context.colors.bgCard,
        shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
        title: Text('공지사항 삭제', style: AppTextStyles.titleLg.copyWith(color: context.colors.textPrimary)),
        content: Text(
          '\'${widget.notice.title}\' 공지사항을 삭제하시겠습니까?',
          style: AppTextStyles.bodySecond.copyWith(color: context.colors.textPrimary),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: Text('취소', style: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted)),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(ctx, true),
            style: FilledButton.styleFrom(
              backgroundColor: context.colors.error,
              shape:
                  const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
            ),
            child: const Text('삭제'),
          ),
        ],
      ),
    );

    if (confirm != true || !mounted) return;

    try {
      final repo = ref.read(noticeRepositoryProvider);
      await repo.deleteNotice(widget.notice.pk);
      ref.read(noticeListProvider.notifier).refresh();
      if (mounted) {
        Navigator.pop(context);
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('공지사항이 삭제되었습니다.')),
        );
      }
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('삭제 실패: $e'),
            backgroundColor: context.colors.error,
          ),
        );
      }
    }
  }

  Future<void> _handleAddComment() async {
    final text = _commentController.text.trim();
    if (text.isEmpty) return;

    setState(() => _isSubmittingComment = true);
    try {
      final repo = ref.read(noticeRepositoryProvider);
      await repo.createComment(newsId: widget.notice.pk, content: text);
      _commentController.clear();
      // 공지 상세 및 목록 새로고침
      ref.invalidate(noticeDetailProvider(widget.notice.pk));
      ref.read(noticeListProvider.notifier).refresh();
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('댓글 등록 실패: $e'),
            backgroundColor: context.colors.error,
          ),
        );
      }
    } finally {
      if (mounted) setState(() => _isSubmittingComment = false);
    }
  }

  Future<void> _handleDeleteComment(int commentId) async {
    final confirm = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: context.colors.bgCard,
        shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
        title: Text('댓글 삭제', style: AppTextStyles.titleLg.copyWith(color: context.colors.textPrimary)),
        content: Text('댓글을 삭제하시겠습니까?', style: AppTextStyles.bodySecond.copyWith(color: context.colors.textPrimary)),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: Text('취소', style: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted)),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(ctx, true),
            style: FilledButton.styleFrom(
              backgroundColor: context.colors.error,
              shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
            ),
            child: const Text('삭제'),
          ),
        ],
      ),
    );

    if (confirm != true || !mounted) return;

    try {
      final repo = ref.read(noticeRepositoryProvider);
      await repo.deleteComment(commentId);
      ref.invalidate(noticeDetailProvider(widget.notice.pk));
      ref.read(noticeListProvider.notifier).refresh();
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('댓글 삭제 실패: $e'),
            backgroundColor: context.colors.error,
          ),
        );
      }
    }
  }

  Future<void> _downloadAndOpenFile(NoticeFileModel file) async {
    final url = file.fileUrl;
    if (url.isEmpty) return;

    if (kIsWeb) {
      final uri = Uri.tryParse(url);
      if (uri != null) {
        try {
          final launched = await launchSafeExternalUri(uri);
          if (!launched && mounted) {
            ScaffoldMessenger.of(context).showSnackBar(
              const SnackBar(
                content: Text('파일 URL을 열 수 없습니다.'),
                behavior: SnackBarBehavior.floating,
              ),
            );
          }
        } catch (_) {
          if (mounted) {
            ScaffoldMessenger.of(context).showSnackBar(
              const SnackBar(
                content: Text('파일 열기 중 오류가 발생했습니다.'),
                behavior: SnackBarBehavior.floating,
              ),
            );
          }
        }
      }
      return;
    }

    setState(() => _isDownloadingFile = true);
    try {
      final dio = ref.read(dioProvider);
      final dir = await getTemporaryDirectory();
      final safeName = sanitizeChannelFileName(file.fileName);
      final savePath = buildTempDocPath(dir, safeName);

      await dio.download(url, savePath);
      final result = await OpenFilex.open(savePath);
      if (result.type != ResultType.done && mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('파일 열기 상태: ${result.message}'),
            behavior: SnackBarBehavior.floating,
          ),
        );
      }
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('파일 열기 실패: $e'),
            backgroundColor: context.colors.error,
            behavior: SnackBarBehavior.floating,
          ),
        );
      }
    } finally {
      if (mounted) setState(() => _isDownloadingFile = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final detailAsync = ref.watch(noticeDetailProvider(widget.notice.pk));
    final notice = detailAsync.value ?? widget.notice;

    final canManage =
        ref.can(Perm.newsManage, projectSlug: notice.project?.slug);
    final canComment =
        ref.can(Perm.newsComment, projectSlug: notice.project?.slug);
    final currentUser = ref.watch(currentUserProvider).valueOrNull;

    return Padding(
      padding: EdgeInsets.only(bottom: MediaQuery.of(context).viewInsets.bottom),
      child: Container(
      constraints: BoxConstraints(
        maxHeight: MediaQuery.of(context).size.height * 0.88,
      ),
      decoration: BoxDecoration(
        color: context.colors.bgCard,
        borderRadius: BorderRadius.zero,
      ),
      child: Column(
        children: [
          // ── 상단 드래그 핸들 & 액션 바 ─────────────────────────────────
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
            decoration: BoxDecoration(
              border: Border(bottom: BorderSide(color: context.colors.border, width: 0.8)),
            ),
            child: Row(
              children: [
                if (notice.isImportant) ...[
                  Container(
                    padding:
                        const EdgeInsets.symmetric(horizontal: 7, vertical: 2.5),
                    decoration: BoxDecoration(
                      color: const Color(0xFFE5A93C).withAlpha(28),
                      borderRadius: BorderRadius.zero,
                      border: Border.all(
                          color: const Color(0xFFE5A93C).withAlpha(120), width: 0.8),
                    ),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        const Icon(Icons.campaign_rounded,
                            size: 13, color: Color(0xFFE5A93C)),
                        const SizedBox(width: 4),
                        Text(
                          '중요 공지',
                          style: AppTextStyles.caption.copyWith(
                            color: const Color(0xFFE5A93C),
                            fontWeight: FontWeight.bold,
                            fontSize: 11,
                          ),
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(width: 8),
                ],
                if (notice.project != null) ...[
                  Flexible(
                    child: Container(
                      padding:
                          const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                      decoration: BoxDecoration(
                        color: context.colors.accentWork.withAlpha(20),
                        borderRadius: BorderRadius.zero,
                        border:
                            Border.all(color: context.colors.accentWork, width: 0.8),
                      ),
                      child: Text(
                        notice.project!.name,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: AppTextStyles.caption.copyWith(
                          color: context.colors.accentWork,
                        ),
                      ),
                    ),
                  ),
                ],
                const Spacer(),
                if (canManage) ...[
                  IconButton(
                    icon: const Icon(Icons.edit_outlined, size: 20),
                    color: context.colors.textSecond,
                    onPressed: () {
                      final rootCtx =
                          Navigator.of(context, rootNavigator: true).context;
                      Navigator.pop(context);
                      showModalBottomSheet(
                        context: rootCtx,
                        isScrollControlled: true,
                        backgroundColor: Colors.transparent,
                        builder: (ctx) => NoticeFormSheet(notice: notice),
                      );
                    },
                  ),
                  IconButton(
                    icon: const Icon(Icons.delete_outline_rounded, size: 20),
                    color: context.colors.error,
                    onPressed: () => _handleDelete(),
                  ),
                ],
                IconButton(
                  icon: const Icon(Icons.close_rounded, size: 20),
                  color: context.colors.textPrimary,
                  onPressed: () => Navigator.pop(context),
                ),
              ],
            ),
          ),

          // ── 본문 스크롤 영역 ──────────────────────────────────────────
          Expanded(
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  // 1. 공지 제목
                  Text(notice.title, style: AppTextStyles.titleLg.copyWith(color: context.colors.textPrimary)),
                  const SizedBox(height: 8),

                  // 2. 작성자 및 작성일시
                  Row(
                    children: [
                      Icon(Icons.person_outline_rounded,
                          size: 14, color: context.colors.textMuted),
                      const SizedBox(width: 4),
                      Text(
                        resolveUserDisplayName(notice.author, fallback: '작성자 미상'),
                        style: AppTextStyles.caption
                            .copyWith(color: context.colors.textSecond),
                      ),
                      const SizedBox(width: 12),
                      Icon(Icons.access_time_rounded,
                          size: 14, color: context.colors.textMuted),
                      const SizedBox(width: 4),
                      Text(
                        formatChannelDateTime(notice.created),
                        style: AppTextStyles.caption
                            .copyWith(color: context.colors.textMuted),
                      ),
                    ],
                  ),
                  const SizedBox(height: 16),

                  // 3. 요약문 (있을 경우)
                  if (notice.summary.isNotEmpty) ...[
                    Container(
                      width: double.infinity,
                      padding: const EdgeInsets.all(12),
                      decoration: BoxDecoration(
                        color: context.colors.bgSurface,
                        borderRadius: BorderRadius.zero,
                        border: Border.all(color: context.colors.border, width: 0.8),
                      ),
                      child: Text(
                        notice.summary,
                        style: AppTextStyles.bodyMd.copyWith(
                          color: context.colors.textPrimary,
                          fontWeight: FontWeight.w500,
                        ),
                      ),
                    ),
                    const SizedBox(height: 16),
                  ],

                  // 4. 공지 본문 (마크다운 → HTML 변환 후 렌더링; 레거시 HTML 본문도 호환)
                  Container(
                    width: double.infinity,
                    padding: const EdgeInsets.all(14),
                    decoration: BoxDecoration(
                      color: context.colors.bgSurface,
                      borderRadius: BorderRadius.zero,
                      border: Border.all(color: context.colors.border, width: 0.8),
                    ),
                    child: notice.content.isNotEmpty
                        ? HtmlWidget(
                            md.markdownToHtml(
                              notice.content,
                              extensionSet: md.ExtensionSet.gitHubFlavored,
                            ),
                            baseUrl: Uri.tryParse(appBaseUrl),
                            onTapUrl: launchChannelHtmlUrl,
                            textStyle: AppTextStyles.bodyMd.copyWith(
                              color: context.colors.textPrimary,
                              height: 1.5,
                            ),
                            customStylesBuilder: (element) {
                              if (element.localName == 'table') {
                                return {
                                  'border-collapse': 'collapse',
                                  'width': '100%',
                                };
                              }
                              if (element.localName == 'th' ||
                                  element.localName == 'td') {
                                return {
                                  'border': '1px solid #888',
                                  'padding': '6px 8px',
                                };
                              }
                              if (element.localName == 'img') {
                                return {
                                  'max-width': '100%',
                                  'height': 'auto',
                                };
                              }
                              return null;
                            },
                          )
                        : Text(
                            '본문 내용이 없습니다.',
                            style: AppTextStyles.bodyMd.copyWith(
                              color: context.colors.textMuted,
                            ),
                          ),
                  ),
                  const SizedBox(height: 16),

                  // 5. 첨부파일 목록
                  if (notice.files.isNotEmpty) ...[
                    Text(
                      '첨부파일 (${notice.files.length})',
                      style: AppTextStyles.titleSm
                          .copyWith(color: context.colors.textPrimary),
                    ),
                    const SizedBox(height: 8),
                    ...notice.files.map((file) => Container(
                          margin: const EdgeInsets.only(bottom: 6),
                          padding: const EdgeInsets.symmetric(
                              horizontal: 12, vertical: 10),
                          decoration: BoxDecoration(
                            color: context.colors.bgSurface,
                            borderRadius: BorderRadius.zero,
                            border:
                                Border.all(color: context.colors.border, width: 0.8),
                          ),
                          child: Row(
                            children: [
                              Icon(Icons.attach_file_rounded,
                                  size: 16, color: context.colors.accentChannel),
                              const SizedBox(width: 8),
                              Expanded(
                                child: Text(
                                  file.fileName,
                                  style: AppTextStyles.bodySm.copyWith(color: context.colors.textPrimary),
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                              IconButton(
                                icon: Icon(Icons.download_rounded,
                                    size: 18, color: context.colors.accentChannel),
                                onPressed: _isDownloadingFile
                                    ? null
                                    : () => _downloadAndOpenFile(file),
                              ),
                            ],
                          ),
                        )),
                    const SizedBox(height: 16),
                  ],

                  // 6. 댓글 섹션
                  Row(
                    children: [
                      Icon(Icons.chat_bubble_outline_rounded,
                          size: 16, color: context.colors.accentChannel),
                      const SizedBox(width: 6),
                      Text(
                        '댓글 (${notice.comments.length})',
                        style: AppTextStyles.titleSm
                            .copyWith(color: context.colors.textPrimary),
                      ),
                    ],
                  ),
                  const SizedBox(height: 10),
                  if (notice.comments.isEmpty)
                    Container(
                      width: double.infinity,
                      padding: const EdgeInsets.symmetric(vertical: 20),
                      alignment: Alignment.center,
                      child: Text(
                        '등록된 댓글이 없습니다.',
                        style: AppTextStyles.caption
                            .copyWith(color: context.colors.textMuted),
                      ),
                    )
                  else
                    ...notice.comments.map(
                      (c) {
                        final isAuthor = currentUser != null &&
                            c.creator != null &&
                            (currentUser.pk == c.creator!.pk ||
                                currentUser.username == c.creator!.username);
                        final canDeleteComment = canManage || (canComment && isAuthor);

                        return Container(
                          margin: const EdgeInsets.only(bottom: 8),
                          padding: const EdgeInsets.all(12),
                          decoration: BoxDecoration(
                            color: context.colors.bgSurface,
                            borderRadius: BorderRadius.zero,
                            border:
                                Border.all(color: context.colors.border, width: 0.8),
                          ),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Row(
                                children: [
                                  Text(
                                    resolveUserDisplayName(c.creator, fallback: '사용자'),
                                    style: AppTextStyles.label.copyWith(
                                      fontWeight: FontWeight.bold,
                                      color: context.colors.textPrimary,
                                    ),
                                  ),
                                  const SizedBox(width: 8),
                                  Text(
                                    formatChannelDateTime(c.created),
                                    style: AppTextStyles.caption
                                        .copyWith(color: context.colors.textMuted),
                                  ),
                                  const Spacer(),
                                  if (canDeleteComment)
                                    IconButton(
                                      icon: Icon(Icons.close_rounded,
                                          size: 14, color: context.colors.textMuted),
                                      onPressed: () => _handleDeleteComment(c.pk),
                                      padding: EdgeInsets.zero,
                                      constraints: const BoxConstraints(),
                                    ),
                                ],
                              ),
                              const SizedBox(height: 6),
                              Text(
                                c.content,
                                style: AppTextStyles.bodySm
                                    .copyWith(color: context.colors.textPrimary),
                              ),
                            ],
                          ),
                        );
                      },
                    ),
                ],
              ),
            ),
          ),

          // ── 하단 댓글 입력 바 (news.comment 권한 체크) ───────────────────
          if (canComment)
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
              decoration: BoxDecoration(
                color: context.colors.bgSurface,
                border: Border(top: BorderSide(color: context.colors.border, width: 0.8)),
              ),
              child: SafeArea(
                top: false,
                child: Row(
                  children: [
                    Expanded(
                      child: TextField(
                        controller: _commentController,
                        style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                        decoration: InputDecoration(
                          hintText: '댓글을 입력해 주세요...',
                          hintStyle: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
                          filled: true,
                          fillColor: context.colors.bgCard,
                          isDense: true,
                          contentPadding: const EdgeInsets.symmetric(
                              horizontal: 12, vertical: 10),
                          border: OutlineInputBorder(
                            borderRadius: BorderRadius.zero,
                            borderSide:
                                BorderSide(color: context.colors.border),
                          ),
                          enabledBorder: OutlineInputBorder(
                            borderRadius: BorderRadius.zero,
                            borderSide:
                                BorderSide(color: context.colors.border),
                          ),
                          focusedBorder: OutlineInputBorder(
                            borderRadius: BorderRadius.zero,
                            borderSide:
                                BorderSide(color: context.colors.accentChannel),
                          ),
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    FilledButton(
                      onPressed:
                          _isSubmittingComment ? null : _handleAddComment,
                      style: FilledButton.styleFrom(
                        backgroundColor: context.colors.accentChannel,
                        shape: const RoundedRectangleBorder(
                            borderRadius: BorderRadius.zero),
                        padding: const EdgeInsets.symmetric(
                            horizontal: 16, vertical: 12),
                      ),
                      child: _isSubmittingComment
                          ? const SizedBox(
                              width: 16,
                              height: 16,
                              child: CircularProgressIndicator(
                                strokeWidth: 2,
                                color: Colors.white,
                              ),
                            )
                          : const Text('등록'),
                    ),
                  ],
                ),
              ),
            ),
        ],
      ),
    ),
    );
  }
}
