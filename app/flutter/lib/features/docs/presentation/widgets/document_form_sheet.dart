import 'package:file_picker/file_picker.dart';
import 'package:material_ui/material_ui.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../../core/constants/app_text_styles.dart';
import '../../../../core/constants/permissions.dart';
import '../../../../core/providers/docs_context_provider.dart';
import '../../../../core/providers/auth_provider.dart';
import '../../../../core/providers/permission_provider.dart';
import '../../../../core/providers/project_provider.dart';
import '../../../../core/theme/app_colors_extension.dart';
import '../../../project/providers/project_provider.dart';

import '../../../../core/utils/url_utils.dart';
import '../../data/docs_repository.dart';
import '../../data/models/docs_model.dart';
import '../../providers/docs_provider.dart';

/// 문서 생성 및 수정 폼 바텀시트
class DocumentFormSheet extends ConsumerStatefulWidget {
  final DocumentModel? doc; // null이면 생성, 값이 있으면 수정
  final List<PlatformFile>? initialFiles;
  final List<String>? initialLinks;
  final String? initialTitle;

  const DocumentFormSheet({
    super.key,
    this.doc,
    this.initialFiles,
    this.initialLinks,
    this.initialTitle,
  });

  @override
  ConsumerState<DocumentFormSheet> createState() => _DocumentFormSheetState();
}

class _DocumentFormSheetState extends ConsumerState<DocumentFormSheet> {
  final _formKey = GlobalKey<FormState>();
  late TextEditingController _titleController;
  late TextEditingController _descController;
  late TextEditingController _dateController;
  final TextEditingController _linkInputController = TextEditingController();

  int? _selectedProjectPk;
  int? _selectedCategory;
  int? _selectedLawsuit;
  late String _selectedDocType;
  String _securityLevel = '3';
  bool _isSubmitting = false;

  // 신규 첨부 목록
  final List<PlatformFile> _newFiles = [];
  final List<String> _newLinks = [];

  // 수정 시 삭제할 기존 항목 PK
  final List<int> _deleteFilePks = [];
  final List<int> _deleteLinkPks = [];

  @override
  void initState() {
    super.initState();
    _titleController = TextEditingController(
        text: widget.doc?.title ?? widget.initialTitle ?? '');
    _descController =
        TextEditingController(text: widget.doc?.description ?? '');
    _dateController =
        TextEditingController(text: widget.doc?.executionDate ?? '');
    _selectedProjectPk =
        widget.doc?.project?.pk ?? ref.read(docsContextProvider).project?.pk;
    _selectedCategory = widget.doc?.category;
    _selectedLawsuit = widget.doc?.lawsuit;
    _selectedDocType = widget.doc?.docType ?? ref.read(docTypeFilterProvider) ?? '1';
    final rawSec = widget.doc?.securityLevel ?? '3';
    _securityLevel = const {'1', '2', '3', '4'}.contains(rawSec) ? rawSec : '3';

    if (widget.initialFiles != null) {
      _newFiles.addAll(widget.initialFiles!);
    }
    if (widget.initialLinks != null) {
      _newLinks.addAll(widget.initialLinks!);
    }
  }

  @override
  void dispose() {
    _titleController.dispose();
    _descController.dispose();
    _dateController.dispose();
    _linkInputController.dispose();
    super.dispose();
  }

  String _formatFileSize(int bytes) {
    if (bytes < 1024) return '$bytes B';
    if (bytes < 1024 * 1024) return '${(bytes / 1024).toStringAsFixed(1)} KB';
    return '${(bytes / (1024 * 1024)).toStringAsFixed(1)} MB';
  }

  Future<void> _pickDate() async {
    DateTime initialDate = DateTime.now();
    if (_dateController.text.isNotEmpty) {
      try {
        initialDate = DateTime.parse(_dateController.text);
      } catch (_) {}
    }
    final firstDate = DateTime(1990);
    final lastDate = DateTime(2100);
    if (initialDate.isBefore(firstDate)) initialDate = firstDate;
    if (initialDate.isAfter(lastDate)) initialDate = lastDate;

    final picked = await showDatePicker(
      context: context,
      initialDate: initialDate,
      firstDate: firstDate,
      lastDate: lastDate,
      builder: (context, child) {
        final isDark = Theme.of(context).brightness == Brightness.dark;
        return Theme(
          data: Theme.of(context).copyWith(
            colorScheme: (isDark ? ColorScheme.dark : ColorScheme.light)(
              primary: context.colors.accentWork,
              onPrimary: Colors.white,
              surface: context.colors.bgSurface,
              onSurface: context.colors.textPrimary,
            ),
          ),
          child: child!,
        );
      },
    );
    if (picked != null && mounted) {
      setState(() {
        _dateController.text =
            "${picked.year}-${picked.month.toString().padLeft(2, '0')}-${picked.day.toString().padLeft(2, '0')}";
      });
    }
  }

  Future<void> _pickFiles() async {
    try {
      final result = await FilePicker.platform.pickFiles(
        allowMultiple: true,
        type: FileType.any,
        withData: true,
      );
      if (result != null && result.files.isNotEmpty && mounted) {
        setState(() {
          _newFiles.addAll(result.files);
        });
      }
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('파일을 선택하지 못했습니다: $e'),
            backgroundColor: context.colors.error,
          ),
        );
      }
    }
  }

  void _showAddLinkDialog() {
    _linkInputController.clear();
    showDialog(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (context, setDialogState) => Dialog(
          insetPadding:
              const EdgeInsets.symmetric(horizontal: 16, vertical: 24),
          backgroundColor: context.colors.bgCard,
          shape:
              const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
          child: Container(
            width: double.infinity,
            padding: const EdgeInsets.all(20),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Row(
                      children: [
                        const Icon(Icons.link_rounded,
                            size: 22, color: Color(0xFF1565C0)),
                        const SizedBox(width: 8),
                        Text('관련 웹 링크 추가', style: AppTextStyles.titleLg.copyWith(color: context.colors.textPrimary)),
                      ],
                    ),
                    IconButton(
                      icon: const Icon(Icons.close_rounded, size: 20),
                      color: context.colors.textMuted,
                      onPressed: () => Navigator.pop(ctx),
                      padding: EdgeInsets.zero,
                      constraints: const BoxConstraints(),
                    ),
                  ],
                ),
                const SizedBox(height: 8),
                Text(
                  'Google Drive, Notion, 클라우드, 웹 페이지 등의 URL을 입력하세요.',
                  style: AppTextStyles.caption
                      .copyWith(color: context.colors.textMuted),
                ),
                const SizedBox(height: 14),
                // 입력창
                TextField(
                  controller: _linkInputController,
                  autofocus: true,
                  maxLines: 4,
                  minLines: 2,
                  keyboardType: TextInputType.url,
                  style:
                      AppTextStyles.bodyMd.copyWith(fontFamily: 'monospace', color: context.colors.textPrimary),
                  decoration: InputDecoration(
                    hintText: 'https://drive.google.com/... 또는 https://...',
                    hintStyle: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
                    alignLabelWithHint: true,
                    contentPadding: const EdgeInsets.all(12),
                    border: OutlineInputBorder(
                      borderRadius: BorderRadius.zero,
                      borderSide: BorderSide(color: context.colors.border),
                    ),
                  ),
                  onChanged: (_) => setDialogState(() {}),
                ),
                const SizedBox(height: 10),
                // 퀵 액션 (붙여넣기 / 지우기)
                Row(
                  children: [
                    OutlinedButton.icon(
                      onPressed: () async {
                        final data =
                            await Clipboard.getData(Clipboard.kTextPlain);
                        if (!ctx.mounted) return;
                        if (data?.text != null &&
                            data!.text!.trim().isNotEmpty) {
                          _linkInputController.text = data.text!.trim();
                          setDialogState(() {});
                        }
                      },
                      icon: const Icon(Icons.content_paste_rounded, size: 15),
                      label: const Text('클립보드 붙여넣기'),
                      style: OutlinedButton.styleFrom(
                        foregroundColor: context.colors.textPrimary,
                        side: BorderSide(color: context.colors.border),
                        shape: const RoundedRectangleBorder(
                            borderRadius: BorderRadius.zero),
                        padding: const EdgeInsets.symmetric(
                            horizontal: 10, vertical: 6),
                        minimumSize: Size.zero,
                        tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                      ),
                    ),
                    if (_linkInputController.text.isNotEmpty) ...[
                      const SizedBox(width: 8),
                      TextButton.icon(
                        onPressed: () {
                          _linkInputController.clear();
                          setDialogState(() {});
                        },
                        icon: const Icon(Icons.clear_rounded, size: 15),
                        label: const Text('지우기'),
                        style: TextButton.styleFrom(
                          foregroundColor: context.colors.textMuted,
                          padding: const EdgeInsets.symmetric(
                              horizontal: 8, vertical: 6),
                          minimumSize: Size.zero,
                          tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                        ),
                      ),
                    ],
                  ],
                ),
                const SizedBox(height: 20),
                // 액션 버튼
                Row(
                  children: [
                    Expanded(
                      flex: 1,
                      child: OutlinedButton(
                        onPressed: () => Navigator.pop(ctx),
                        style: OutlinedButton.styleFrom(
                          foregroundColor: context.colors.textSecond,
                          side: BorderSide(color: context.colors.border),
                          shape: const RoundedRectangleBorder(
                              borderRadius: BorderRadius.zero),
                          padding: const EdgeInsets.symmetric(vertical: 13),
                        ),
                        child: const Text('취소'),
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      flex: 2,
                      child: ElevatedButton(
                        style: ElevatedButton.styleFrom(
                          backgroundColor: const Color(0xFF1565C0),
                          foregroundColor: Colors.white,
                          padding: const EdgeInsets.symmetric(vertical: 13),
                          shape: const RoundedRectangleBorder(
                              borderRadius: BorderRadius.zero),
                        ),
                        onPressed: _linkInputController.text.trim().isEmpty
                            ? null
                            : () {
                                var text = _linkInputController.text.trim();
                                if (text.isNotEmpty) {
                                  if (!text.startsWith('http://') &&
                                      !text.startsWith('https://')) {
                                    text = 'https://$text';
                                  }
                                  if (!isAllowedExternalUri(Uri.tryParse(text))) {
                                    ScaffoldMessenger.maybeOf(ctx)?.showSnackBar(
                                      const SnackBar(
                                        content: Text('올바른 http/https 링크를 입력해 주세요.'),
                                      ),
                                    );
                                    return;
                                  }
                                  setState(() {
                                    _newLinks.add(text);
                                  });
                                }
                                Navigator.pop(ctx);
                              },
                        child: Text(
                          '링크 등록',
                          style: AppTextStyles.titleSm.copyWith(
                            color: Colors.white,
                            fontWeight: FontWeight.bold,
                          ),
                        ),
                      ),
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

  Future<void> _showSuitCasePickerModal(
      BuildContext context, List<SuitCaseOptionModel> cases) async {
    final selected = await showModalBottomSheet<SuitCaseOptionModel>(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (ctx) => _SuitCaseSearchSheet(
        cases: cases,
        initialSelectedPk: _selectedLawsuit,
      ),
    );
    if (selected != null && mounted) {
      setState(() {
        _selectedLawsuit = selected.pk;
      });
    }
  }

  Future<void> _submit(int? issueProjectId) async {
    if (!_formKey.currentState!.validate()) return;

    if (_selectedDocType == '2' && _selectedLawsuit == null) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: const Text('소송 문서는 소송 사건을 반드시 선택해야 합니다.'),
          backgroundColor: context.colors.error,
        ),
      );
      return;
    }

    final isEdit = widget.doc != null;
    String? targetSlug = widget.doc?.project?.slug;
    if (targetSlug == null && issueProjectId != null) {
      final docsCtx = ref.read(docsContextProvider);
      if (docsCtx.project?.pk == issueProjectId) {
        targetSlug = docsCtx.project?.slug;
      } else {
        final projects = ref.read(docFormProjectsProvider).valueOrNull;
        targetSlug = projects
            ?.where((p) => p.pk == issueProjectId)
            .firstOrNull
            ?.slug;
      }
    }
    final currentUserId = ref.read(currentUserIdProvider);
    final isOwner = currentUserId != null && currentUserId == widget.doc?.creator?.pk;
    final canPerform = isEdit
        ? (ref.canOnce(Perm.docsUpdate,
                projectSlug: targetSlug, global: targetSlug == null) ||
            (isOwner &&
                ref.canOnce(Perm.docsOwnUpdate,
                    projectSlug: targetSlug, global: targetSlug == null)))
        : ref.canOnce(Perm.docsCreate,
            projectSlug: targetSlug, global: targetSlug == null);
    if (!canPerform) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(isEdit
              ? '문서 수정 권한(docs.update)이 없습니다.'
              : '문서 등록 권한(docs.create)이 없습니다.'),
          backgroundColor: context.colors.error,
        ),
      );
      return;
    }

    if (widget.doc == null && issueProjectId == null) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
            content: Text('문서를 등록할 워크스페이스를 먼저 선택해 주세요.')),
      );
      return;
    }

    final repo = ref.read(docsRepositoryProvider);
    setState(() => _isSubmitting = true);

    try {
      if (widget.doc == null) {
        await repo.createDocument(
          issueProjectId: issueProjectId!,
          title: _titleController.text.trim(),
          docType: _selectedDocType,
          categoryId: _selectedCategory,
          lawsuitId: _selectedDocType == '2' ? _selectedLawsuit : null,
          executionDate: _dateController.text.trim(),
          description: _descController.text.trim(),
          securityLevel: _securityLevel,
          newFiles: _newFiles.isNotEmpty ? _newFiles : null,
          newLinks: _newLinks.isNotEmpty ? _newLinks : null,
        );
      } else {
        await repo.updateDocument(
          id: widget.doc!.pk,
          title: _titleController.text.trim(),
          docType: _selectedDocType,
          categoryId: _selectedCategory,
          lawsuitId: _selectedDocType == '2' ? _selectedLawsuit : null,
          executionDate: _dateController.text.trim(),
          description: _descController.text.trim(),
          securityLevel: _securityLevel,
          newFiles: _newFiles.isNotEmpty ? _newFiles : null,
          newLinks: _newLinks.isNotEmpty ? _newLinks : null,
          deleteFilePks: _deleteFilePks.isNotEmpty ? _deleteFilePks : null,
          deleteLinkPks: _deleteLinkPks.isNotEmpty ? _deleteLinkPks : null,
        );
      }

      if (mounted) {
        ref.read(docsListProvider.notifier).refresh();
      }
      if (mounted) {
        final messenger = ScaffoldMessenger.maybeOf(context);
        Navigator.pop(context);
        messenger?.showSnackBar(
          SnackBar(
            content: Text(
                widget.doc == null ? '문서가 등록되었습니다.' : '문서가 수정되었습니다.'),
            duration: const Duration(seconds: 2),
          ),
        );
      }
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('처리 실패: $e')),
        );
      }
    } finally {
      if (mounted) setState(() => _isSubmitting = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final isEdit = widget.doc != null;
    final docsContext = ref.watch(docsContextProvider);
    final currentRealEstateProj = ref.watch(selectedRealEstateProjectProvider);

    // 상단 프로젝트 변경 실시간 리스너 (소송 사건 자동 초기화)
    ref.listen<SelectedProject?>(selectedRealEstateProjectProvider, (prev, next) {
      if (next != null && !isEdit && docsContext.scopeType == DocsScopeType.project) {
        setState(() {
          _selectedProjectPk = next.pk;
          _selectedLawsuit = null;
        });
      }
    });

    final isProjectScope = docsContext.scopeType == DocsScopeType.project;
    final isWorkspaceScope = docsContext.scopeType == DocsScopeType.workspace && docsContext.project != null;
    final isFixedContext = isEdit || isProjectScope || isWorkspaceScope;

    final effectiveProjectPk = isEdit
        ? (widget.doc?.project?.pk ?? _selectedProjectPk)
        : (isProjectScope
            ? (docsContext.project?.pk ?? currentRealEstateProj?.pk ?? _selectedProjectPk)
            : (isWorkspaceScope
                ? (docsContext.project?.pk ?? _selectedProjectPk)
                : _selectedProjectPk));

    final fixedProjectName = isEdit
        ? widget.doc?.project?.name
        : (isProjectScope
            ? (docsContext.project?.name ?? currentRealEstateProj?.name)
            : (isWorkspaceScope ? docsContext.project?.name : null));

    final categoriesAsync = ref.watch(docCategoriesByTypeProvider(_selectedDocType));

    // 기존 파일 및 링크 중 아직 삭제 표시되지 않은 항목들
    final existingFiles = widget.doc?.files
            .where((f) => !_deleteFilePks.contains(f.pk))
            .toList() ??
        [];
    final existingLinks = widget.doc?.links
            .where((l) => !_deleteLinkPks.contains(l.pk))
            .toList() ??
        [];

    return Container(
      decoration: BoxDecoration(
        color: context.colors.bgCard,
        borderRadius: BorderRadius.zero,
      ),
      padding: EdgeInsets.only(
        left: 20,
        right: 20,
        top: 12,
        bottom: MediaQuery.of(context).viewInsets.bottom + 24,
      ),
      child: Form(
        key: _formKey,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              // ── 드래그 핸들 ──────────────────────────────────────────────
              Center(
                child: Container(
                  width: 36,
                  height: 4,
                  margin: const EdgeInsets.only(bottom: 12),
                  decoration: BoxDecoration(
                    color: context.colors.border,
                    borderRadius: BorderRadius.circular(2),
                  ),
                ),
              ),

              // ── 헤더 (타이틀 & 닫기) ───────────────────────────────────────
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Row(
                    children: [
                      Icon(
                        isEdit ? Icons.edit_note_rounded : Icons.note_add_rounded,
                        color: context.colors.accentWork,
                        size: 24,
                      ),
                      const SizedBox(width: 8),
                      Text(
                        isEdit ? '문서 수정' : '신규 문서 등록',
                        style: AppTextStyles.titleLg.copyWith(color: context.colors.textPrimary),
                      ),
                    ],
                  ),
                  IconButton(
                    icon: const Icon(Icons.close_rounded, size: 22),
                    color: context.colors.textMuted,
                    onPressed: () => Navigator.pop(context),
                    padding: EdgeInsets.zero,
                    constraints: const BoxConstraints(),
                  ),
                ],
              ),
              const SizedBox(height: 16),
              Divider(color: context.colors.border, height: 1),
              const SizedBox(height: 16),

              // ── 0. 문서 구분 선택 (일반 문서 vs 소송 기록) ───────────────────
              Row(
                children: [
                  Expanded(
                    child: InkWell(
                      onTap: isEdit
                          ? null
                          : () {
                              if (_selectedDocType != '1') {
                                setState(() {
                                  _selectedDocType = '1';
                                  _selectedCategory = null;
                                  _selectedLawsuit = null;
                                });
                              }
                            },
                      child: Container(
                        padding: const EdgeInsets.symmetric(vertical: 9),
                        decoration: BoxDecoration(
                          color: _selectedDocType == '1'
                              ? context.colors.accentWork.withAlpha(25)
                              : context.colors.bgSurface,
                          border: Border.all(
                            color: _selectedDocType == '1'
                                ? context.colors.accentWork
                                : context.colors.border,
                            width: 1,
                          ),
                        ),
                        child: Row(
                          mainAxisAlignment: MainAxisAlignment.center,
                          children: [
                            Icon(
                              Icons.description_outlined,
                              size: 15,
                              color: _selectedDocType == '1'
                                  ? context.colors.accentWork
                                  : context.colors.textMuted,
                            ),
                            const SizedBox(width: 6),
                            Text(
                              '일반 문서',
                              style: AppTextStyles.label.copyWith(
                                color: _selectedDocType == '1'
                                    ? context.colors.accentWork
                                    : context.colors.textMuted,
                                fontWeight: _selectedDocType == '1'
                                    ? FontWeight.bold
                                    : FontWeight.normal,
                              ),
                            ),
                          ],
                        ),
                      ),
                    ),
                  ),
                  const SizedBox(width: 8),
                  Expanded(
                    child: InkWell(
                      onTap: isEdit
                          ? null
                          : () {
                              if (_selectedDocType != '2') {
                                setState(() {
                                  _selectedDocType = '2';
                                  _selectedCategory = null;
                                  _selectedLawsuit = null;
                                });
                              }
                            },
                      child: Container(
                        padding: const EdgeInsets.symmetric(vertical: 9),
                        decoration: BoxDecoration(
                          color: _selectedDocType == '2'
                              ? const Color(0xFFBA68C8).withAlpha(25)
                              : context.colors.bgSurface,
                          border: Border.all(
                            color: _selectedDocType == '2'
                                ? const Color(0xFFBA68C8)
                                : context.colors.border,
                            width: 1,
                          ),
                        ),
                        child: Row(
                          mainAxisAlignment: MainAxisAlignment.center,
                          children: [
                            Icon(
                              Icons.gavel_rounded,
                              size: 15,
                              color: _selectedDocType == '2'
                                  ? const Color(0xFFCE93D8)
                                  : context.colors.textMuted,
                            ),
                            const SizedBox(width: 6),
                            Text(
                              '소송 기록 / 문서',
                              style: AppTextStyles.label.copyWith(
                                color: _selectedDocType == '2'
                                    ? const Color(0xFFCE93D8)
                                    : context.colors.textMuted,
                                fontWeight: _selectedDocType == '2'
                                    ? FontWeight.bold
                                    : FontWeight.normal,
                              ),
                            ),
                          ],
                        ),
                      ),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 14),

              // ── 1. 워크스페이스 / 프로젝트 소속 (컨텍스트 기반 자동 바인딩) ─────────
              if (isFixedContext && fixedProjectName != null) ...[
                Container(
                  padding: const EdgeInsets.symmetric(
                      horizontal: 12, vertical: 10),
                  decoration: BoxDecoration(
                    color: context.colors.bgSurface,
                    border: Border.all(
                      color: isProjectScope
                          ? context.colors.accentProject.withAlpha(60)
                          : context.colors.border,
                    ),
                  ),
                  child: Row(
                    children: [
                      Icon(
                        isProjectScope
                            ? Icons.business_rounded
                            : Icons.folder_open_rounded,
                        size: 18,
                        color: isProjectScope
                            ? context.colors.accentProject
                            : context.colors.accentWork,
                      ),
                      const SizedBox(width: 8),
                      Text(
                        isProjectScope
                            ? '소속 프로젝트: '
                            : '소속 워크스페이스: ',
                        style: AppTextStyles.caption
                            .copyWith(color: context.colors.textMuted),
                      ),
                      Expanded(
                        child: Text(
                          fixedProjectName,
                          style: AppTextStyles.titleSm.copyWith(
                            color: isProjectScope
                                ? context.colors.accentProject
                                : context.colors.accentWork,
                            fontWeight: FontWeight.bold,
                          ),
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 14),
              ] else ...[
                // 전체 문서함(DocsScopeType.all)에서 신규 등록 시에만 워크스페이스 선택 노출
                Text('워크스페이스 *',
                    style: AppTextStyles.caption
                        .copyWith(color: context.colors.textMuted)),
                const SizedBox(height: 6),
                ref.watch(docFormProjectsProvider).when(
                      loading: () => const LinearProgressIndicator(),
                      error: (_, __) => Text('프로젝트 목록 로드 실패',
                          style: AppTextStyles.caption
                              .copyWith(color: context.colors.error)),
                      data: (projects) {
                        final validPk = (_selectedProjectPk != null &&
                                projects.any((p) => p.pk == _selectedProjectPk))
                            ? _selectedProjectPk
                            : (projects.isNotEmpty ? projects.first.pk : null);

                        if (_selectedProjectPk == null && validPk != null) {
                          WidgetsBinding.instance.addPostFrameCallback((_) {
                            if (mounted && _selectedProjectPk == null) {
                              setState(() => _selectedProjectPk = validPk);
                            }
                          });
                        }

                        return DropdownButtonFormField<int>(
                          key: ValueKey('proj_${validPk ?? "none"}'),
                          initialValue: validPk,
                          isExpanded: true,
                          style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                          dropdownColor: context.colors.bgCard,
                          decoration: InputDecoration(
                            hintText: '워크스페이스 선택',
                            hintStyle: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
                            prefixIcon: Icon(Icons.folder_outlined,
                                size: 18, color: context.colors.accentWork),
                            contentPadding: const EdgeInsets.symmetric(
                                horizontal: 12, vertical: 10),
                            border: OutlineInputBorder(
                              borderRadius: BorderRadius.zero,
                              borderSide: BorderSide(color: context.colors.border),
                            ),
                          ),
                          items: projects
                              .map((p) => DropdownMenuItem<int>(
                                    value: p.pk,
                                    child: Text(p.indentedLabel,
                                        style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                        overflow: TextOverflow.ellipsis),
                                  ))
                              .toList(),
                          onChanged: (v) {
                            setState(() {
                              _selectedProjectPk = v;
                              _selectedLawsuit =
                                  null; // 워크스페이스 변경 시 기존 선택된 소송 사건 초기화
                            });
                          },
                          validator: (v) =>
                              v == null ? '워크스페이스를 선택해 주세요.' : null,
                        );
                      },
                    ),
                const SizedBox(height: 14),
              ],

              // ── 1-1. 소송 사건 선택 (소송 문서일 때 필수, 검색 가능한 모달 연동) ──────
              if (_selectedDocType == '2') ...[
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Text('소송 사건 *',
                        style: AppTextStyles.caption
                            .copyWith(color: context.colors.textMuted)),
                    if (_selectedLawsuit != null)
                      Text(
                        '사건 지정 완료',
                        style: AppTextStyles.caption.copyWith(
                          color: const Color(0xFFBA68C8),
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                  ],
                ),
                const SizedBox(height: 6),
                ref.watch(suitCaseOptionsProvider(effectiveProjectPk)).when(
                      loading: () => const LinearProgressIndicator(),
                      error: (e, _) => Container(
                        padding: const EdgeInsets.all(12),
                        decoration: BoxDecoration(
                          color: context.colors.bgSurface,
                          border: Border.all(color: context.colors.border),
                        ),
                        child: Text(
                          '소송 사건 목록을 불러오지 못했습니다.',
                          style: AppTextStyles.caption
                              .copyWith(color: context.colors.error),
                        ),
                      ),
                      data: (cases) {
                        if (cases.isEmpty) {
                          return Container(
                            padding: const EdgeInsets.all(12),
                            decoration: BoxDecoration(
                              color: context.colors.bgSurface,
                              border: Border.all(
                                color: context.colors.warning.withAlpha(80),
                              ),
                            ),
                            child: Row(
                              children: [
                                Icon(
                                  Icons.info_outline_rounded,
                                  size: 16,
                                  color: context.colors.warning,
                                ),
                                const SizedBox(width: 8),
                                Expanded(
                                  child: Text(
                                    '등록된 소송 사건이 없습니다. 신규 소송 사건은 PC 웹에서 등록해 주세요.',
                                    style: AppTextStyles.caption.copyWith(
                                      color: context.colors.warning,
                                      fontSize: 12,
                                    ),
                                  ),
                                ),
                              ],
                            ),
                          );
                        }

                        // 선택된 사건 객체 탐색
                        final selectedCase = cases
                            .where((c) => c.pk == _selectedLawsuit)
                            .firstOrNull;

                        if (selectedCase == null) {
                          // 사건 미선택 상태 -> 검색 선택 트리거 바
                          return Container(
                            decoration: BoxDecoration(
                              color: context.colors.bgSurface,
                              borderRadius: BorderRadius.zero,
                              border: Border.all(
                                color: const Color(0xFFBA68C8).withAlpha(80),
                                width: 1,
                              ),
                            ),
                            child: Material(
                              color: Colors.transparent,
                              child: InkWell(
                                onTap: () => _showSuitCasePickerModal(
                                    context, cases),
                                child: Padding(
                                  padding: const EdgeInsets.symmetric(
                                      horizontal: 12, vertical: 12),
                                  child: Row(
                                    children: [
                                      const Icon(
                                        Icons.search_rounded,
                                        size: 18,
                                        color: Color(0xFFBA68C8),
                                      ),
                                      const SizedBox(width: 8),
                                      Expanded(
                                        child: Text(
                                          '소송 사건 검색 및 선택 (총 ${cases.length}건)',
                                          style: AppTextStyles.bodyMd.copyWith(
                                            color: context.colors.textMuted,
                                          ),
                                        ),
                                      ),
                                      Icon(
                                        Icons.arrow_drop_down_rounded,
                                        size: 20,
                                        color: context.colors.textMuted,
                                      ),
                                    ],
                                  ),
                                ),
                              ),
                            ),
                          );
                        }

                        // 사건 선택 완료 카드 (변경 / 삭제 가능)
                        return Container(
                          padding: const EdgeInsets.all(12),
                          decoration: BoxDecoration(
                            color: const Color(0xFFBA68C8).withAlpha(15),
                            borderRadius: BorderRadius.zero,
                            border: Border.all(
                              color: const Color(0xFFBA68C8),
                              width: 1,
                            ),
                          ),
                          child: Row(
                            children: [
                              Container(
                                width: 32,
                                height: 32,
                                decoration: BoxDecoration(
                                  color: const Color(0xFFBA68C8).withAlpha(30),
                                  borderRadius: BorderRadius.zero,
                                ),
                                child: const Icon(
                                  Icons.gavel_rounded,
                                  size: 18,
                                  color: Color(0xFFCE93D8),
                                ),
                              ),
                              const SizedBox(width: 10),
                              Expanded(
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Text(
                                      selectedCase.label,
                                      style: AppTextStyles.label.copyWith(
                                        color: context.colors.textPrimary,
                                        fontWeight: FontWeight.bold,
                                        fontSize: 13,
                                      ),
                                      maxLines: 2,
                                      overflow: TextOverflow.ellipsis,
                                    ),
                                    if (selectedCase.caseNumber != null)
                                      Text(
                                        '사건번호: ${selectedCase.caseNumber}',
                                        style: AppTextStyles.caption.copyWith(
                                          color: const Color(0xFFCE93D8),
                                          fontSize: 11,
                                        ),
                                      ),
                                  ],
                                ),
                              ),
                              const SizedBox(width: 6),
                              // 변경 버튼
                              TextButton(
                                onPressed: () => _showSuitCasePickerModal(
                                    context, cases),
                                style: TextButton.styleFrom(
                                  padding: const EdgeInsets.symmetric(
                                      horizontal: 8, vertical: 4),
                                  minimumSize: Size.zero,
                                  tapTargetSize:
                                      MaterialTapTargetSize.shrinkWrap,
                                ),
                                child: Text(
                                  '변경',
                                  style: AppTextStyles.label.copyWith(
                                    color: const Color(0xFFCE93D8),
                                    fontWeight: FontWeight.bold,
                                    fontSize: 12,
                                  ),
                                ),
                              ),
                              // 취소 버튼
                              IconButton(
                                icon: Icon(Icons.close_rounded,
                                    size: 16, color: context.colors.textMuted),
                                onPressed: () =>
                                    setState(() => _selectedLawsuit = null),
                                padding: EdgeInsets.zero,
                                constraints: const BoxConstraints(),
                                tooltip: '선택 해제',
                              ),
                            ],
                          ),
                        );
                      },
                    ),
                const SizedBox(height: 14),
              ],

              // ── 2. 문서 제목 ─────────────────────────────────────────────
              Text('문서 제목 *', style: AppTextStyles.caption.copyWith(color: context.colors.textMuted)),
              const SizedBox(height: 6),
              TextFormField(
                controller: _titleController,
                style: AppTextStyles.bodyLg.copyWith(color: context.colors.textPrimary),
                decoration: InputDecoration(
                  hintText: '문서 제목을 입력하세요',
                  hintStyle: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
                  prefixIcon: Icon(Icons.title_rounded, size: 18, color: context.colors.textMuted),
                  contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
                ),
                validator: (v) => (v == null || v.trim().isEmpty) ? '제목을 입력해 주세요.' : null,
              ),
              const SizedBox(height: 14),

              // ── 3. 카테고리 & 시행일자 (2열 레이아웃) ──────────────────────
              Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  // 카테고리
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text('카테고리', style: AppTextStyles.caption.copyWith(color: context.colors.textMuted)),
                        const SizedBox(height: 6),
                        categoriesAsync.when(
                          data: (categories) {
                            final defaultCate = !isEdit && _selectedCategory == null
                                ? categories.where((c) => c.defaultVal).firstOrNull?.pk
                                : null;
                            if (defaultCate != null) {
                              WidgetsBinding.instance.addPostFrameCallback((_) {
                                if (mounted && _selectedCategory == null) {
                                  setState(() => _selectedCategory = defaultCate);
                                }
                              });
                            }
                            final validCate = (_selectedCategory != null &&
                                    categories.any((c) => c.pk == _selectedCategory))
                                ? _selectedCategory
                                : defaultCate;

                            return DropdownButtonFormField<int?>(
                              initialValue: validCate,
                              isExpanded: true,
                              style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                              dropdownColor: context.colors.bgCard,
                              decoration: InputDecoration(
                                prefixIcon: Icon(Icons.label_outline_rounded, size: 18, color: context.colors.textMuted),
                                contentPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 10),
                              ),
                              items: [
                                DropdownMenuItem<int?>(
                                  value: null,
                                  child: Text('선택 안 함', style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary)),
                                ),
                                ...categories.map((c) => DropdownMenuItem<int?>(
                                      value: c.pk,
                                      child: Text(c.name, style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary), overflow: TextOverflow.ellipsis),
                                    )),
                              ],
                              onChanged: (v) => setState(() => _selectedCategory = v),
                            );
                          },
                          loading: () => const LinearProgressIndicator(),
                          error: (e, s) => Text('카테고리 로드 실패',
                              style: AppTextStyles.caption.copyWith(color: context.colors.error)),
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(width: 12),
                  // 시행일자 (탭 시 달력)
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text('시행일자', style: AppTextStyles.caption.copyWith(color: context.colors.textMuted)),
                        const SizedBox(height: 6),
                        TextFormField(
                          controller: _dateController,
                          readOnly: true,
                          onTap: _pickDate,
                          style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                          decoration: InputDecoration(
                            hintText: '날짜 선택',
                            hintStyle: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
                            prefixIcon: Icon(Icons.calendar_today_rounded, size: 18, color: context.colors.textMuted),
                            suffixIcon: _dateController.text.isNotEmpty
                                ? IconButton(
                                    icon: const Icon(Icons.clear_rounded, size: 16),
                                    onPressed: () => setState(() => _dateController.clear()),
                                  )
                                : null,
                            contentPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 10),
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 14),

              // ── 4. 설명 / 내용 ───────────────────────────────────────────
              Text('설명 / 비고', style: AppTextStyles.caption.copyWith(color: context.colors.textMuted)),
              const SizedBox(height: 6),
              TextFormField(
                controller: _descController,
                maxLines: 3,
                style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                decoration: InputDecoration(
                  hintText: '문서 관련 주요 설명이나 비고를 입력하세요',
                  hintStyle: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
                  contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                ),
              ),
              const SizedBox(height: 16),

              // ── 5. 첨부 파일 섹션 ─────────────────────────────────────────
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Row(
                    children: [
                      Icon(Icons.attach_file_rounded, size: 18, color: context.colors.accentWork),
                      const SizedBox(width: 6),
                      Text('첨부 파일 (${existingFiles.length + _newFiles.length})',
                          style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                    ],
                  ),
                  OutlinedButton.icon(
                    onPressed: _pickFiles,
                    icon: const Icon(Icons.add_rounded, size: 15),
                    label: const Text('파일 추가'),
                    style: OutlinedButton.styleFrom(
                      foregroundColor: context.colors.accentWork,
                      side: BorderSide(color: context.colors.accentWork),
                      shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
                      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                      minimumSize: Size.zero,
                      tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 8),
              if (existingFiles.isEmpty && _newFiles.isEmpty)
                Container(
                  width: double.infinity,
                  padding: const EdgeInsets.symmetric(vertical: 14),
                  decoration: BoxDecoration(
                    color: context.colors.bgSurface,
                    border: Border.all(color: context.colors.border),
                  ),
                  child: Center(
                    child: Text('첨부된 파일이 없습니다. (+ 파일 추가)',
                        style: AppTextStyles.caption.copyWith(color: context.colors.textMuted)),
                  ),
                )
              else
                Column(
                  children: [
                    // 기존 파일 목록
                    ...existingFiles.map((file) => Container(
                          margin: const EdgeInsets.only(bottom: 6),
                          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                          decoration: BoxDecoration(
                            color: context.colors.bgSurface,
                            border: Border.all(color: context.colors.border),
                          ),
                          child: Row(
                            children: [
                              Icon(Icons.insert_drive_file_outlined,
                                  size: 18, color: context.colors.accentWork),
                              const SizedBox(width: 8),
                              Expanded(
                                child: Text(
                                  file.fileName ?? (file.file?.split('/').last ?? '첨부파일'),
                                  style: AppTextStyles.bodySm.copyWith(color: context.colors.textPrimary),
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                              IconButton(
                                icon: Icon(Icons.close_rounded, size: 16, color: context.colors.error),
                                onPressed: () {
                                  setState(() {
                                    _deleteFilePks.add(file.pk);
                                  });
                                },
                                padding: EdgeInsets.zero,
                                constraints: const BoxConstraints(),
                                tooltip: '파일 삭제',
                              ),
                            ],
                          ),
                        )),
                    // 신규 추가 파일 목록
                    ..._newFiles.asMap().entries.map((entry) {
                      final idx = entry.key;
                      final file = entry.value;
                      return Container(
                        margin: const EdgeInsets.only(bottom: 6),
                        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                        decoration: BoxDecoration(
                          color: context.colors.accentWork.withAlpha(15),
                          border: Border.all(color: context.colors.accentWork.withAlpha(80)),
                        ),
                        child: Row(
                          children: [
                            Icon(Icons.upload_file_rounded, size: 18, color: context.colors.accentWork),
                            const SizedBox(width: 8),
                            Expanded(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    file.name,
                                    style: AppTextStyles.bodySm.copyWith(fontWeight: FontWeight.w600, color: context.colors.textPrimary),
                                    overflow: TextOverflow.ellipsis,
                                  ),
                                  Text(
                                    _formatFileSize(file.size),
                                    style: AppTextStyles.caption.copyWith(color: context.colors.textMuted),
                                  ),
                                ],
                              ),
                            ),
                            IconButton(
                              icon: Icon(Icons.close_rounded, size: 16, color: context.colors.textMuted),
                              onPressed: () {
                                setState(() {
                                  _newFiles.removeAt(idx);
                                });
                              },
                              padding: EdgeInsets.zero,
                              constraints: const BoxConstraints(),
                              tooltip: '취소',
                            ),
                          ],
                        ),
                      );
                    }),
                  ],
                ),
              const SizedBox(height: 16),

              // ── 6. 관련 웹 링크 섹션 ───────────────────────────────────────
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Row(
                    children: [
                      const Icon(Icons.link_rounded, size: 18, color: Color(0xFF1565C0)),
                      const SizedBox(width: 6),
                      Text('관련 링크 (${existingLinks.length + _newLinks.length})',
                          style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                    ],
                  ),
                  OutlinedButton.icon(
                    onPressed: _showAddLinkDialog,
                    icon: const Icon(Icons.add_rounded, size: 15),
                    label: const Text('링크 추가'),
                    style: OutlinedButton.styleFrom(
                      foregroundColor: const Color(0xFF1565C0),
                      side: const BorderSide(color: Color(0xFF1565C0)),
                      shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
                      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                      minimumSize: Size.zero,
                      tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 8),
              if (existingLinks.isEmpty && _newLinks.isEmpty)
                Container(
                  width: double.infinity,
                  padding: const EdgeInsets.symmetric(vertical: 14),
                  decoration: BoxDecoration(
                    color: context.colors.bgSurface,
                    border: Border.all(color: context.colors.border),
                  ),
                  child: Center(
                    child: Text('등록된 웹 링크가 없습니다. (+ 링크 추가)',
                        style: AppTextStyles.caption.copyWith(color: context.colors.textMuted)),
                  ),
                )
              else
                Column(
                  children: [
                    // 기존 링크 목록
                    ...existingLinks.map((link) => Container(
                          margin: const EdgeInsets.only(bottom: 6),
                          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                          decoration: BoxDecoration(
                            color: context.colors.bgSurface,
                            border: Border.all(color: context.colors.border),
                          ),
                          child: Row(
                            children: [
                              const Icon(Icons.language_rounded, size: 18, color: Color(0xFF1565C0)),
                              const SizedBox(width: 8),
                              Expanded(
                                child: Text(
                                  link.link,
                                  style: AppTextStyles.bodySm.copyWith(color: const Color(0xFF1565C0)),
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                              IconButton(
                                icon: Icon(Icons.close_rounded, size: 16, color: context.colors.error),
                                onPressed: () {
                                  setState(() {
                                    _deleteLinkPks.add(link.pk);
                                  });
                                },
                                padding: EdgeInsets.zero,
                                constraints: const BoxConstraints(),
                                tooltip: '링크 삭제',
                              ),
                            ],
                          ),
                        )),
                    // 신규 추가 링크 목록
                    ..._newLinks.asMap().entries.map((entry) {
                      final idx = entry.key;
                      final link = entry.value;
                      return Container(
                        margin: const EdgeInsets.only(bottom: 6),
                        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                        decoration: BoxDecoration(
                          color: const Color(0xFF1565C0).withAlpha(15),
                          border: Border.all(color: const Color(0xFF1565C0).withAlpha(80)),
                        ),
                        child: Row(
                          children: [
                            const Icon(Icons.add_link_rounded, size: 18, color: Color(0xFF1565C0)),
                            const SizedBox(width: 8),
                            Expanded(
                              child: Text(
                                link,
                                style: AppTextStyles.bodySm.copyWith(color: const Color(0xFF1565C0)),
                                overflow: TextOverflow.ellipsis,
                              ),
                            ),
                            IconButton(
                              icon: Icon(Icons.close_rounded, size: 16, color: context.colors.textMuted),
                              onPressed: () {
                                setState(() {
                                  _newLinks.removeAt(idx);
                                });
                              },
                              padding: EdgeInsets.zero,
                              constraints: const BoxConstraints(),
                              tooltip: '취소',
                            ),
                          ],
                        ),
                      );
                    }),
                  ],
                ),
              const SizedBox(height: 16),

              // ── 7. 비밀글 설정 카드 ───────────────────────────────────────
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                decoration: BoxDecoration(
                  color: context.colors.bgSurface,
                  border: Border.all(
                    color: _securityLevel == '1' ? context.colors.warning.withAlpha(120) : context.colors.border,
                  ),
                ),
                child: Row(
                  children: [
                    Icon(
                      _securityLevel == '1' ? Icons.lock_rounded : Icons.lock_open_rounded,
                      size: 20,
                      color: _securityLevel == '1' ? context.colors.warning : context.colors.textMuted,
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text('보안 등급', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                          Text(
                            _securityLevel == '1'
                                ? '1등급: 비공개 (작성자/허가자)'
                                : _securityLevel == '2'
                                    ? '2등급: 팀 공개'
                                    : _securityLevel == '3'
                                        ? '3등급: 프로젝트 공개'
                                        : '4등급: 전사 공개',
                            style: AppTextStyles.caption.copyWith(color: context.colors.textMuted),
                          ),
                        ],
                      ),
                    ),
                    DropdownButton<String>(
                      value: const {'1', '2', '3', '4'}.contains(_securityLevel)
                          ? _securityLevel
                          : '3',
                      underline: const SizedBox(),
                      dropdownColor: context.colors.bgSurface,
                      items: const [
                        DropdownMenuItem(value: '4', child: Text('4등급 전사')),
                        DropdownMenuItem(value: '3', child: Text('3등급 프로젝트')),
                        DropdownMenuItem(value: '2', child: Text('2등급 팀')),
                        DropdownMenuItem(value: '1', child: Text('1등급 비공개')),
                      ],
                      onChanged: (v) {
                        if (v != null) {
                          setState(() => _securityLevel = v);
                        }
                      },
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 20),

              // ── 8. 저장 / 등록 액션 버튼 ──────────────────────────────────
              Row(
                children: [
                  Expanded(
                    flex: 1,
                    child: OutlinedButton(
                      onPressed: () => Navigator.pop(context),
                      style: OutlinedButton.styleFrom(
                        foregroundColor: context.colors.textSecond,
                        side: BorderSide(color: context.colors.border),
                        shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
                        padding: const EdgeInsets.symmetric(vertical: 13),
                      ),
                      child: const Text('취소'),
                    ),
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    flex: 2,
                    child: ElevatedButton(
                      onPressed: _isSubmitting
                          ? null
                          : () => _submit(effectiveProjectPk),
                      style: ElevatedButton.styleFrom(
                        backgroundColor: context.colors.accentWork,
                        foregroundColor: Colors.white,
                        padding: const EdgeInsets.symmetric(vertical: 13),
                        shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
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
                              isEdit ? '수정 사항 저장' : '문서 등록',
                              style: AppTextStyles.titleSm.copyWith(
                                color: Colors.white,
                                fontWeight: FontWeight.bold,
                              ),
                            ),
                    ),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// 소송 사건 실시간 검색 및 선택 바텀시트 위젯 (radius = 0)
class _SuitCaseSearchSheet extends StatefulWidget {
  final List<SuitCaseOptionModel> cases;
  final int? initialSelectedPk;

  const _SuitCaseSearchSheet({
    required this.cases,
    this.initialSelectedPk,
  });

  @override
  State<_SuitCaseSearchSheet> createState() => _SuitCaseSearchSheetState();
}

class _SuitCaseSearchSheetState extends State<_SuitCaseSearchSheet> {
  final TextEditingController _searchController = TextEditingController();
  String _query = '';

  @override
  void dispose() {
    _searchController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final filteredCases = widget.cases.where((c) {
      if (_query.isEmpty) return true;
      final q = _query.toLowerCase();
      final labelMatch = c.label.toLowerCase().contains(q);
      final numMatch = (c.caseNumber ?? '').toLowerCase().contains(q);
      final nameMatch = (c.caseName ?? '').toLowerCase().contains(q);
      return labelMatch || numMatch || nameMatch;
    }).toList();

    return Container(
      height: MediaQuery.of(context).size.height * 0.75,
      decoration: BoxDecoration(
        color: context.colors.bgCard,
        borderRadius: BorderRadius.zero,
      ),
      child: Column(
        children: [
          // ── 드래그 핸들 ───────────────────────────────────────────
          Center(
            child: Container(
              width: 36,
              height: 4,
              margin: const EdgeInsets.only(top: 12, bottom: 8),
              decoration: BoxDecoration(
                color: context.colors.border,
                borderRadius: BorderRadius.circular(2),
              ),
            ),
          ),

          // ── 헤더 (타이틀 & 닫기) ───────────────────────────────────
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
            child: Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Row(
                  children: [
                    const Icon(
                      Icons.gavel_rounded,
                      size: 20,
                      color: Color(0xFFBA68C8),
                    ),
                    const SizedBox(width: 8),
                    Text('소송 사건 선택', style: AppTextStyles.titleLg.copyWith(color: context.colors.textPrimary)),
                    const SizedBox(width: 6),
                    Text(
                      '(${widget.cases.length}건)',
                      style: AppTextStyles.caption.copyWith(
                        color: const Color(0xFFBA68C8),
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                  ],
                ),
                IconButton(
                  icon: const Icon(Icons.close_rounded, size: 20),
                  color: context.colors.textMuted,
                  onPressed: () => Navigator.pop(context),
                  padding: EdgeInsets.zero,
                  constraints: const BoxConstraints(),
                ),
              ],
            ),
          ),
          Divider(color: context.colors.border, height: 1),

          // ── 실시간 검색창 ─────────────────────────────────────────
          Padding(
            padding: const EdgeInsets.all(12),
            child: TextField(
              controller: _searchController,
              autofocus: true,
              style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
              decoration: InputDecoration(
                hintText: '사건번호, 사건명, 법원명으로 검색...',
                hintStyle: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
                prefixIcon: const Icon(Icons.search_rounded,
                    size: 18, color: Color(0xFFBA68C8)),
                suffixIcon: _query.isNotEmpty
                    ? IconButton(
                        icon: const Icon(Icons.clear_rounded, size: 16),
                        onPressed: () {
                          _searchController.clear();
                          setState(() => _query = '');
                        },
                      )
                    : null,
                contentPadding:
                    const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                filled: true,
                fillColor: context.colors.bgSurface,
                border: OutlineInputBorder(
                  borderRadius: BorderRadius.zero,
                  borderSide: BorderSide(color: context.colors.border),
                ),
                enabledBorder: OutlineInputBorder(
                  borderRadius: BorderRadius.zero,
                  borderSide: BorderSide(color: context.colors.border),
                ),
                focusedBorder: const OutlineInputBorder(
                  borderRadius: BorderRadius.zero,
                  borderSide: BorderSide(color: Color(0xFFBA68C8), width: 1.2),
                ),
              ),
              onChanged: (v) => setState(() => _query = v.trim()),
            ),
          ),

          // ── 사건 목록 리스트 ───────────────────────────────────────
          Expanded(
            child: filteredCases.isEmpty
                ? Center(
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Icon(Icons.search_off_rounded,
                            size: 36, color: context.colors.textMuted),
                        const SizedBox(height: 8),
                        Text(
                          '일치하는 소송 사건이 없습니다.',
                          style: AppTextStyles.bodySm
                              .copyWith(color: context.colors.textMuted),
                        ),
                      ],
                    ),
                  )
                : ListView.separated(
                    padding: const EdgeInsets.symmetric(
                        horizontal: 12, vertical: 6),
                    itemCount: filteredCases.length,
                    separatorBuilder: (_, __) => const SizedBox(height: 6),
                    itemBuilder: (context, idx) {
                      final item = filteredCases[idx];
                      final isSelected =
                          item.pk == widget.initialSelectedPk;

                      return Container(
                        decoration: BoxDecoration(
                          color: isSelected
                              ? const Color(0xFFBA68C8).withAlpha(20)
                              : context.colors.bgSurface,
                          borderRadius: BorderRadius.zero,
                          border: Border.all(
                            color: isSelected
                                ? const Color(0xFFBA68C8)
                                : context.colors.border,
                            width: isSelected ? 1.2 : 0.8,
                          ),
                        ),
                        child: Material(
                          color: Colors.transparent,
                          child: InkWell(
                            onTap: () => Navigator.pop(context, item),
                            child: Padding(
                              padding: const EdgeInsets.all(12),
                              child: Row(
                                children: [
                                  Container(
                                    width: 32,
                                    height: 32,
                                    decoration: BoxDecoration(
                                      color: isSelected
                                          ? const Color(0xFFBA68C8)
                                              .withAlpha(40)
                                          : const Color(0xFFBA68C8)
                                              .withAlpha(20),
                                      borderRadius: BorderRadius.zero,
                                    ),
                                    child: Icon(
                                      Icons.gavel_rounded,
                                      size: 16,
                                      color: isSelected
                                          ? Colors.white
                                          : const Color(0xFFCE93D8),
                                    ),
                                  ),
                                  const SizedBox(width: 12),
                                  Expanded(
                                    child: Column(
                                      crossAxisAlignment:
                                          CrossAxisAlignment.start,
                                      children: [
                                        Text(
                                          item.label,
                                          style: AppTextStyles.label.copyWith(
                                            fontWeight: isSelected
                                                ? FontWeight.bold
                                                : FontWeight.w600,
                                            color: isSelected
                                                ? (Theme.of(context).brightness == Brightness.dark ? Colors.white : const Color(0xFF6A1B9A))
                                                : context.colors.textPrimary,
                                            fontSize: 13,
                                          ),
                                          maxLines: 2,
                                          overflow: TextOverflow.ellipsis,
                                        ),
                                        if (item.caseNumber != null) ...[
                                          const SizedBox(height: 2),
                                          Text(
                                            '사건번호: ${item.caseNumber}',
                                            style: AppTextStyles.caption
                                                .copyWith(
                                              color: const Color(0xFFCE93D8),
                                              fontSize: 11,
                                            ),
                                          ),
                                        ],
                                      ],
                                    ),
                                  ),
                                  if (isSelected)
                                    const Icon(
                                      Icons.check_circle_rounded,
                                      size: 18,
                                      color: Color(0xFFBA68C8),
                                    ),
                                ],
                              ),
                            ),
                          ),
                        ),
                      );
                    },
                  ),
          ),
        ],
      ),
    );
  }
}
