import 'package:file_picker/file_picker.dart';
import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../../core/constants/app_text_styles.dart';
import '../../../../core/constants/permissions.dart';
import '../../../../core/providers/auth_provider.dart';
import '../../../../core/providers/permission_provider.dart';
import '../../../../core/providers/project_provider.dart';
import '../../../../core/theme/app_colors_extension.dart';
import '../../../project/providers/project_provider.dart';
import '../../data/models/forum_model.dart';
import '../../data/forum_repository.dart';
import '../../providers/forum_provider.dart';

/// 게시글 등록 및 수정 바텀시트 (radius = 0)
class PostFormSheet extends ConsumerStatefulWidget {
  final PostModel? post;
  final int? initialForumId;

  const PostFormSheet({
    super.key,
    this.post,
    this.initialForumId,
  });

  @override
  ConsumerState<PostFormSheet> createState() => _PostFormSheetState();
}

class _PostFormSheetState extends ConsumerState<PostFormSheet> {
  final _formKey = GlobalKey<FormState>();
  late final TextEditingController _titleController;
  late final TextEditingController _contentController;

  int? _selectedForumPk;
  int? _selectedCategoryPk;
  bool _isNotice = false;
  bool _isFaq = false;
  bool _isSubmitting = false;
  bool _isLoadingCategories = false;

  List<PostCategoryModel> _availableCategories = [];

  final List<PlatformFile> _newFiles = [];
  final List<int> _deleteFilePks = [];

  @override
  void initState() {
    super.initState();
    final p = widget.post;
    _titleController = TextEditingController(text: p?.title ?? '');
    _contentController = TextEditingController(text: p?.content ?? '');
    _isNotice = p?.isNotice ?? false;
    _isFaq = p?.isFaq ?? false;
    _selectedForumPk = p?.forum ?? widget.initialForumId;
    _selectedCategoryPk = p?.category;

    if (_selectedForumPk != null) {
      _loadCategories(_selectedForumPk!);
    }
  }

  @override
  void dispose() {
    _titleController.dispose();
    _contentController.dispose();
    super.dispose();
  }

  Future<void> _loadCategories(int forumId) async {
    setState(() {
      _isLoadingCategories = true;
      _availableCategories = [];
    });
    try {
      final repo = ref.read(forumRepositoryProvider);
      final list = await repo.fetchCategories(forumId);

      final forums = ref.read(forumListProvider).valueOrNull ?? [];
      final currentForum =
          forums.where((f) => f.pk == forumId).firstOrNull;
      final currentUser = ref.read(currentUserProvider).valueOrNull;
      final isManager = (currentUser?.isSuperuser ?? false) ||
          (currentForum?.manager.contains(currentUser?.pk ?? -1) ?? false);

      final filteredList =
          list.where((c) => !c.isManagerOnly || isManager).toList();

      if (mounted) {
        setState(() {
          _availableCategories = filteredList;
          // 기존에 선택된 카테고리가 새 게시판의 카테고리 목록에 없으면 리셋
          if (_selectedCategoryPk != null &&
              !filteredList.any((c) => c.pk == _selectedCategoryPk)) {
            _selectedCategoryPk = null;
          }
        });
      }
    } catch (_) {
    } finally {
      if (mounted) {
        setState(() => _isLoadingCategories = false);
      }
    }
  }

  Color _parseCategoryColor(String? colorStr) {
    if (colorStr == null || colorStr.isEmpty) return context.colors.accentChannel;
    try {
      final hex = colorStr.replaceAll('#', '');
      if (hex.length == 6) {
        return Color(int.parse('FF$hex', radix: 16));
      }
    } catch (_) {}
    return context.colors.accentChannel;
  }

  Future<void> _pickFiles() async {
    try {
      final result = await FilePicker.platform.pickFiles(
        allowMultiple: true,
        type: FileType.any,
        withData: true,
      );
      if (result != null && result.files.isNotEmpty) {
        setState(() {
          _newFiles.addAll(result.files);
        });
      }
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('파일 선택 오류: $e')),
        );
      }
    }
  }

  Future<void> _submit() async {
    if (!_formKey.currentState!.validate()) return;

    final isEdit = widget.post != null;
    final allForums = ref.read(allForumsProvider).valueOrNull ??
        ref.read(forumListProvider).valueOrNull ??
        [];
    final targetForum =
        allForums.where((f) => f.pk == _selectedForumPk).firstOrNull;
    final allProjects = ref.read(projectListProvider).valueOrNull ?? [];
    final selectedProject = ref.read(selectedWorkspaceProvider);
    final targetProject = targetForum?.project != null
        ? allProjects.where((p) => p.pk == targetForum!.project).firstOrNull
        : null;
    final targetSlug = targetProject?.slug ?? selectedProject?.slug;
    final targetStatus = targetProject?.status ?? selectedProject?.status;
    final isLockedOrClosed = targetStatus == '2' || targetStatus == '9';

    final currentUser = ref.read(currentUserProvider).valueOrNull;
    final isAuthor = currentUser != null &&
        widget.post?.creator != null &&
        (currentUser.pk == widget.post!.creator!.pk ||
            currentUser.username == widget.post!.creator!.username);
    final isForumManager = !isLockedOrClosed &&
        ((currentUser?.isSuperuser ?? false) ||
            (targetForum?.manager.contains(currentUser?.pk ?? -1) ?? false));

    final canAction = isEdit
        ? (ref.canOnce(Perm.forumUpdate, projectSlug: targetSlug) ||
            (isAuthor &&
                ref.canOnce(Perm.forumOwnUpdate, projectSlug: targetSlug)) ||
            isForumManager)
        : ref.canOnce(Perm.forumCreate, projectSlug: targetSlug);

    if (!canAction) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: const Text('게시글 작성/수정 권한이 없습니다.'),
          backgroundColor: context.colors.error,
        ),
      );
      return;
    }

    if (_selectedForumPk == null) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: const Text('게시판을 선택해 주세요.'),
          backgroundColor: context.colors.error,
        ),
      );
      return;
    }

    setState(() => _isSubmitting = true);

    try {
      final repo = ref.read(forumRepositoryProvider);

      if (isEdit) {
        await repo.updatePost(
          id: widget.post!.pk,
          forumId: _selectedForumPk,
          categoryId: _selectedCategoryPk,
          title: _titleController.text.trim(),
          content: _contentController.text.trim(),
          isNotice: _isNotice,
          isFaq: _isFaq,
          newFiles: _newFiles,
          deleteFilePks: _deleteFilePks,
        );
        ref.invalidate(postDetailProvider(widget.post!.pk));
      } else {
        await repo.createPost(
          forumId: _selectedForumPk!,
          categoryId: _selectedCategoryPk,
          title: _titleController.text.trim(),
          content: _contentController.text.trim(),
          isNotice: _isNotice,
          isFaq: _isFaq,
          newFiles: _newFiles,
        );
      }

      ref.read(postListProvider.notifier).refresh();

      if (mounted) {
        Navigator.pop(context);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              isEdit ? '게시글이 수정되었습니다.' : '게시글이 등록되었습니다.',
            ),
          ),
        );
      }
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('저장 실패: $e'),
            backgroundColor: context.colors.error,
          ),
        );
      }
    } finally {
      if (mounted) setState(() => _isSubmitting = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final isEdit = widget.post != null;
    final forumsAsync = ref.watch(forumListProvider);
    final allForums = ref.watch(allForumsProvider).valueOrNull ??
        forumsAsync.valueOrNull ??
        [];
    final selectedForum =
        allForums.where((f) => f.pk == _selectedForumPk).firstOrNull;
    final allProjects = ref.watch(projectListProvider).valueOrNull ?? [];
    final selectedProject = ref.watch(selectedWorkspaceProvider);
    final selectedProjectObj = selectedForum?.project != null
        ? allProjects.where((p) => p.pk == selectedForum!.project).firstOrNull
        : null;
    final targetSlug = selectedProjectObj?.slug ?? selectedProject?.slug;
    final targetStatus = selectedProjectObj?.status ?? selectedProject?.status;
    final isLockedOrClosed = targetStatus == '2' || targetStatus == '9';
    final currentUser = ref.watch(currentUserProvider).valueOrNull;
    final isForumManager = !isLockedOrClosed &&
        ((currentUser?.isSuperuser ?? false) ||
            (selectedForum?.manager.contains(currentUser?.pk ?? -1) ?? false));
    final canManageForum =
        ref.can(Perm.forumManage, projectSlug: targetSlug) || isForumManager;

    return Padding(
      padding: EdgeInsets.only(bottom: MediaQuery.of(context).viewInsets.bottom),
      child: Container(
      constraints: BoxConstraints(
        maxHeight: MediaQuery.of(context).size.height * 0.9,
      ),
      decoration: BoxDecoration(
        color: context.colors.bgCard,
        borderRadius: BorderRadius.zero,
      ),
      child: Column(
        children: [
          // ── 상단 타이틀 바 ──────────────────────────────────────────
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
            decoration: BoxDecoration(
              border: Border(bottom: BorderSide(color: context.colors.border, width: 0.8)),
            ),
            child: Row(
              children: [
                Icon(
                  isEdit ? Icons.edit_note_rounded : Icons.post_add_rounded,
                  size: 20,
                  color: context.colors.accentChannel,
                ),
                const SizedBox(width: 8),
                Text(
                  isEdit ? '게시글 수정' : '새 게시글 작성',
                  style: AppTextStyles.titleMd.copyWith(color: context.colors.textPrimary),
                ),
                const Spacer(),
                IconButton(
                  icon: Icon(Icons.close_rounded, size: 20, color: context.colors.textPrimary),
                  onPressed: () => Navigator.pop(context),
                  padding: EdgeInsets.zero,
                  constraints: const BoxConstraints(),
                ),
              ],
            ),
          ),

          // ── 폼 본문 ────────────────────────────────────────────────
          Expanded(
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(16),
              child: Form(
                key: _formKey,
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    // 1. 게시판 선택
                    Text('게시판 *', style: AppTextStyles.label.copyWith(color: context.colors.textSecond)),
                    const SizedBox(height: 6),
                    forumsAsync.when(
                      data: (forums) {
                        final currentUser =
                            ref.watch(currentUserProvider).valueOrNull;
                        final isSuper = currentUser?.isSuperuser ?? false;
                        final userPk = currentUser?.pk ?? -1;

                        final availableForums = forums.where((f) {
                          if (!f.managerOnly) return true;
                          return isSuper || f.manager.contains(userPk);
                        }).toList();

                        if (availableForums.isEmpty) {
                          return Text(
                            '작성 가능한 게시판이 없습니다.',
                            style: TextStyle(color: context.colors.textMuted),
                          );
                        }
                        return DropdownButtonFormField<int>(
                          initialValue: availableForums
                                  .any((f) => f.pk == _selectedForumPk)
                              ? _selectedForumPk
                              : null,
                          dropdownColor: context.colors.bgCard,
                          style: AppTextStyles.bodySm.copyWith(color: context.colors.textPrimary),
                          decoration: InputDecoration(
                            filled: true,
                            fillColor: context.colors.bgSurface,
                            isDense: true,
                            contentPadding: const EdgeInsets.symmetric(
                                horizontal: 12, vertical: 10),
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
                          hint: Text('게시판을 선택해 주세요', style: TextStyle(color: context.colors.textMuted)),
                          items: availableForums.map((f) {
                            return DropdownMenuItem<int>(
                              value: f.pk,
                              child: Text(f.name, style: AppTextStyles.bodySm.copyWith(color: context.colors.textPrimary)),
                            );
                          }).toList(),
                          onChanged: (val) {
                            setState(() {
                              _selectedForumPk = val;
                              _selectedCategoryPk = null;
                            });
                            if (val != null) {
                              _loadCategories(val);
                            }
                          },
                          validator: (val) =>
                              val == null ? '게시판을 선택해 주세요.' : null,
                        );
                      },
                      loading: () => const LinearProgressIndicator(),
                      error: (e, _) => Text('게시판 로드 실패: $e', style: TextStyle(color: context.colors.error)),
                    ),
                    const SizedBox(height: 16),

                    // 2. 카테고리 선택 (Forum의 PostCategory 목록)
                    if (_isLoadingCategories) ...[
                      Text('카테고리', style: AppTextStyles.label.copyWith(color: context.colors.textSecond)),
                      const SizedBox(height: 6),
                      const SizedBox(
                        height: 36,
                        child: Align(
                          alignment: Alignment.centerLeft,
                          child: SizedBox(
                            width: 16,
                            height: 16,
                            child: CircularProgressIndicator(strokeWidth: 2),
                          ),
                        ),
                      ),
                      const SizedBox(height: 16),
                    ] else if (_availableCategories.isNotEmpty) ...[
                      Text('카테고리', style: AppTextStyles.label.copyWith(color: context.colors.textSecond)),
                      const SizedBox(height: 6),
                      DropdownButtonFormField<int?>(
                        key: ValueKey(
                          'post_cat_${_selectedForumPk}_${_selectedCategoryPk}_${_availableCategories.length}',
                        ),
                        initialValue: _availableCategories
                                .any((c) => c.pk == _selectedCategoryPk)
                            ? _selectedCategoryPk
                            : null,
                        dropdownColor: context.colors.bgCard,
                        style: AppTextStyles.bodySm.copyWith(color: context.colors.textPrimary),
                        decoration: InputDecoration(
                          filled: true,
                          fillColor: context.colors.bgSurface,
                          isDense: true,
                          contentPadding: const EdgeInsets.symmetric(
                              horizontal: 12, vertical: 10),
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
                        hint: Text('카테고리 선택 (선택 사항)', style: TextStyle(color: context.colors.textMuted)),
                        items: [
                          DropdownMenuItem<int?>(
                            value: null,
                            child: Text('카테고리 없음 (전체)',
                                style: TextStyle(color: context.colors.textMuted)),
                          ),
                          ..._availableCategories.map((c) {
                            return DropdownMenuItem<int?>(
                              value: c.pk,
                              child: Row(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  if (c.color != null && c.color!.isNotEmpty) ...[
                                    Container(
                                      width: 8,
                                      height: 8,
                                      margin: const EdgeInsets.only(right: 6),
                                      decoration: BoxDecoration(
                                        color: _parseCategoryColor(c.color),
                                        shape: BoxShape.circle,
                                      ),
                                    ),
                                  ],
                                  Text(c.name, style: AppTextStyles.bodySm.copyWith(color: context.colors.textPrimary)),
                                ],
                              ),
                            );
                          }),
                        ],
                        onChanged: (val) =>
                            setState(() => _selectedCategoryPk = val),
                      ),
                      const SizedBox(height: 16),
                    ],

                    // 3. 제목
                    Text('제목 *', style: AppTextStyles.label.copyWith(color: context.colors.textSecond)),
                    const SizedBox(height: 6),
                    TextFormField(
                      controller: _titleController,
                      style: AppTextStyles.bodySm.copyWith(color: context.colors.textPrimary),
                      decoration: InputDecoration(
                        hintText: '게시글 제목을 입력하세요',
                        hintStyle: TextStyle(color: context.colors.textMuted),
                        filled: true,
                        fillColor: context.colors.bgSurface,
                        isDense: true,
                        contentPadding: const EdgeInsets.symmetric(
                            horizontal: 12, vertical: 10),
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
                      validator: (val) {
                        if (val == null || val.trim().isEmpty) {
                          return '제목을 입력해 주세요.';
                        }
                        return null;
                      },
                    ),
                    const SizedBox(height: 16),

                    // 4. 공지 및 FAQ 여부 스위치 (게시판 관리자 전용)
                    if (canManageForum) ...[
                      Container(
                        padding: const EdgeInsets.symmetric(
                            horizontal: 12, vertical: 8),
                        decoration: BoxDecoration(
                          color: context.colors.bgSurface,
                          borderRadius: BorderRadius.zero,
                          border: Border.all(color: context.colors.border, width: 0.8),
                        ),
                        child: Row(
                          children: [
                            Icon(Icons.campaign_outlined,
                                size: 18, color: context.colors.error),
                            const SizedBox(width: 8),
                            Text('게시판 상단 공지로 등록',
                                style: AppTextStyles.bodySm.copyWith(
                                    fontWeight: FontWeight.w600, color: context.colors.textPrimary)),
                            const Spacer(),
                            Switch(
                              value: _isNotice,
                              activeThumbColor: context.colors.error,
                              onChanged: (v) => setState(() => _isNotice = v),
                            ),
                          ],
                        ),
                      ),
                      if (isForumManager) ...[
                        const SizedBox(height: 10),
                        Container(
                          padding: const EdgeInsets.symmetric(
                              horizontal: 12, vertical: 8),
                          decoration: BoxDecoration(
                            color: context.colors.bgSurface,
                            borderRadius: BorderRadius.zero,
                            border: Border.all(color: context.colors.border, width: 0.8),
                          ),
                          child: Row(
                            children: [
                              Icon(Icons.help_outline_rounded,
                                  size: 18, color: context.colors.accentApproval),
                              const SizedBox(width: 8),
                              Text('FAQ (자주 묻는 질문)으로 등록',
                                  style: AppTextStyles.bodySm.copyWith(
                                      fontWeight: FontWeight.w600, color: context.colors.textPrimary)),
                              const Spacer(),
                              Switch(
                                value: _isFaq,
                                activeThumbColor: context.colors.accentApproval,
                                onChanged: (v) => setState(() => _isFaq = v),
                              ),
                            ],
                          ),
                        ),
                      ],
                      const SizedBox(height: 16),
                    ],

                    // 5. 본문
                    Text('본문 내용', style: AppTextStyles.label.copyWith(color: context.colors.textSecond)),
                    const SizedBox(height: 6),
                    TextFormField(
                      controller: _contentController,
                      maxLines: 8,
                      style: AppTextStyles.bodySm.copyWith(color: context.colors.textPrimary),
                      decoration: InputDecoration(
                        hintText: '게시글 내용을 작성해 주세요...',
                        hintStyle: TextStyle(color: context.colors.textMuted),
                        filled: true,
                        fillColor: context.colors.bgSurface,
                        isDense: true,
                        contentPadding: const EdgeInsets.all(12),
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
                    const SizedBox(height: 20),

                    // 6. 파일 첨부
                    Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        Text('첨부파일', style: AppTextStyles.label.copyWith(color: context.colors.textSecond)),
                        TextButton.icon(
                          onPressed: _pickFiles,
                          icon: const Icon(Icons.attach_file_rounded, size: 16),
                          label: const Text('파일 추가'),
                          style: TextButton.styleFrom(
                            foregroundColor: context.colors.accentChannel,
                            padding: EdgeInsets.zero,
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 6),

                    // 기존 파일 목록 (수정 시)
                    if (widget.post != null &&
                        widget.post!.files.isNotEmpty) ...[
                      ...widget.post!.files.map((file) {
                        final isDeleted = _deleteFilePks.contains(file.pk);
                        return Container(
                          margin: const EdgeInsets.only(bottom: 6),
                          padding: const EdgeInsets.symmetric(
                              horizontal: 10, vertical: 8),
                          decoration: BoxDecoration(
                            color: isDeleted
                                ? context.colors.error.withAlpha(15)
                                : context.colors.bgSurface,
                            borderRadius: BorderRadius.zero,
                            border: Border.all(
                              color: isDeleted
                                  ? context.colors.error
                                  : context.colors.border,
                              width: 0.8,
                            ),
                          ),
                          child: Row(
                            children: [
                              Icon(Icons.insert_drive_file_outlined,
                                  size: 16,
                                  color: isDeleted
                                      ? context.colors.error
                                      : context.colors.textMuted),
                              const SizedBox(width: 8),
                              Expanded(
                                child: Text(
                                  file.fileName,
                                  style: AppTextStyles.bodySm.copyWith(
                                    decoration: isDeleted
                                        ? TextDecoration.lineThrough
                                        : null,
                                    color: isDeleted
                                        ? context.colors.error
                                        : context.colors.textPrimary,
                                  ),
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                              IconButton(
                                icon: Icon(
                                  isDeleted
                                      ? Icons.undo_rounded
                                      : Icons.delete_outline_rounded,
                                  size: 16,
                                  color: isDeleted
                                      ? context.colors.accentChannel
                                      : context.colors.error,
                                ),
                                onPressed: () {
                                  setState(() {
                                    if (isDeleted) {
                                      _deleteFilePks.remove(file.pk);
                                    } else {
                                      _deleteFilePks.add(file.pk);
                                    }
                                  });
                                },
                              ),
                            ],
                          ),
                        );
                      }),
                    ],

                    // 신규 첨부 파일 목록
                    if (_newFiles.isNotEmpty) ...[
                      ..._newFiles.asMap().entries.map((entry) {
                        final index = entry.key;
                        final file = entry.value;
                        return Container(
                          margin: const EdgeInsets.only(bottom: 6),
                          padding: const EdgeInsets.symmetric(
                              horizontal: 10, vertical: 8),
                          decoration: BoxDecoration(
                            color: context.colors.accentChannel.withAlpha(15),
                            borderRadius: BorderRadius.zero,
                            border: Border.all(
                              color: context.colors.accentChannel.withAlpha(50),
                              width: 0.8,
                            ),
                          ),
                          child: Row(
                            children: [
                              Icon(Icons.add_circle_outline_rounded,
                                  size: 16, color: context.colors.accentChannel),
                              const SizedBox(width: 8),
                              Expanded(
                                child: Text(
                                  file.name,
                                  style: AppTextStyles.bodySm.copyWith(color: context.colors.textPrimary),
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                              IconButton(
                                icon: Icon(Icons.close_rounded,
                                    size: 16, color: context.colors.error),
                                onPressed: () {
                                  setState(() => _newFiles.removeAt(index));
                                },
                              ),
                            ],
                          ),
                        );
                      }),
                    ],
                    const SizedBox(height: 24),

                    // ── 7. 저장 버튼 ───────────────────────────────────────
                    SizedBox(
                      width: double.infinity,
                      height: 46,
                      child: FilledButton(
                        onPressed: _isSubmitting ? null : _submit,
                        style: FilledButton.styleFrom(
                          backgroundColor: context.colors.accentChannel,
                          shape: const RoundedRectangleBorder(
                              borderRadius: BorderRadius.zero),
                        ),
                        child: _isSubmitting
                            ? const SizedBox(
                                width: 20,
                                height: 20,
                                child: CircularProgressIndicator(
                                  strokeWidth: 2,
                                  color: Colors.white,
                                ),
                              )
                            : Text(
                                isEdit ? '수정 완료' : '게시글 등록',
                                style: AppTextStyles.titleSm.copyWith(
                                  color: Colors.white,
                                  fontWeight: FontWeight.bold,
                                ),
                              ),
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ),
        ],
      ),
    ),
    );
  }
}
