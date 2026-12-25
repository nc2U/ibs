import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import '../../../core/api/api_client.dart';
import '../../../core/constants/app_text_styles.dart';
import '../../../core/constants/permissions.dart';
import '../../../core/providers/auth_provider.dart';
import '../../../core/providers/permission_provider.dart';
import '../../../core/providers/project_provider.dart';
import '../../../core/theme/app_colors_extension.dart';
import '../data/issue_repository.dart';
import '../data/models/issue_model.dart';
import '../providers/issue_provider.dart';
import '../../project/data/models/project_model.dart';
import '../../project/providers/project_provider.dart';

/// 예상 처리기간 선택 옵션 리스트 (웹과 100% 동일)
const _kDurationOptions = [
  {'value': '1', 'label': '당일 처리'},
  {'value': '2', 'label': '2일 이내'},
  {'value': '3', 'label': '3일 이내'},
  {'value': '5', 'label': '5일 이내'},
  {'value': '10', 'label': '10일 이내'},
  {'value': '30', 'label': '30일 이내'},
  {'value': '90', 'label': '3개월 이내'},
  {'value': '180', 'label': '6개월 이내'},
  {'value': '365', 'label': '1년 이내'},
  {'value': '366', 'label': '1년 이상'},
];

/// 업무 생성 및 수정 폼 화면
class IssueFormScreen extends ConsumerStatefulWidget {
  final IssueModel? initialIssue;
  final int? initialMeetingId;
  final String? initialProjectSlug;
  final String? initialSubject;
  final String? initialDescription;

  const IssueFormScreen({
    super.key,
    this.initialIssue,
    this.initialMeetingId,
    this.initialProjectSlug,
    this.initialSubject,
    this.initialDescription,
  });

  @override
  ConsumerState<IssueFormScreen> createState() => _IssueFormScreenState();
}

class _IssueFormScreenState extends ConsumerState<IssueFormScreen> {
  final _formKey = GlobalKey<FormState>();

  late TextEditingController _subjectController;
  late TextEditingController _descriptionController;
  late TextEditingController _startDateController;
  late TextEditingController _dueDateController;

  int _trackerId = 4; // 기본값: 기획일반(4)
  int _statusId = 1; // 기본값: 준비/신규(1)
  int _priorityId = 2; // 기본값: 보통(2)
  int _doneRatio = 0; // 진척도 (0~100)
  int? _assignedToId;
  int? _parentIssueId;
  int? _fixedVersionId;
  int? _categoryId;
  String? _expectedDuration;
  bool _isPrivate = false;

  String? _selectedProjectSlug;
  int? _meetingId;
  bool _isSaving = false;

  @override
  void initState() {
    super.initState();
    final issue = widget.initialIssue;

    _subjectController = TextEditingController(
      text: issue?.subject ?? widget.initialSubject ?? '',
    );
    _descriptionController = TextEditingController(
      text: issue?.description ?? widget.initialDescription ?? '',
    );
    _startDateController =
        TextEditingController(text: issue?.startDate ?? _todayStr());
    _dueDateController = TextEditingController(text: issue?.dueDate ?? '');

    if (issue != null) {
      _trackerId = issue.tracker.pk;
      _statusId = issue.status.pk;
      _priorityId = issue.priority.pk;
      _doneRatio = issue.doneRatio;
      _assignedToId = issue.assignedTo?.pk;
      _parentIssueId = issue.parent?.pk;
      _fixedVersionId = issue.fixedVersion?.pk;
      _categoryId = issue.category;
      _expectedDuration = issue.expectedDuration;
      _isPrivate = issue.isPrivate;
      _meetingId = issue.meeting ?? widget.initialMeetingId;
      _selectedProjectSlug = issue.project.slug;
    } else {
      _doneRatio = 0;
      _meetingId = widget.initialMeetingId;
      if (widget.initialProjectSlug != null) {
        _selectedProjectSlug = widget.initialProjectSlug;
      } else {
        final currentProj = ref.read(selectedProjectProvider);
        if (currentProj != null) {
          _selectedProjectSlug = currentProj.slug;
        }
      }
    }
  }

  /// 상태 변경 핸들러: 완료/종료 상태(closed == true 또는 pk >= 5)로 변경 시 진척도를 자동으로 100%로 설정
  void _onStatusChanged(int newStatusId, List<IssueStatusModel>? statuses) {
    setState(() {
      _statusId = newStatusId;
      final isClosed = statuses
              ?.where((s) => s.pk == newStatusId)
              .firstOrNull
              ?.closed ??
          (newStatusId >= 5);

      if (isClosed && _doneRatio != 100) {
        _doneRatio = 100;
      }
    });
  }

  /// 진척도 변경 핸들러: 진척도를 100%로 설정 시 미완료 상태인 경우 완료(closed == true) 상태로 자동 전환
  void _onDoneRatioChanged(int newRatio, List<IssueStatusModel>? statuses) {
    setState(() {
      _doneRatio = newRatio;
      if (_doneRatio == 100) {
        final isCurrentClosed = statuses
                ?.where((s) => s.pk == _statusId)
                .firstOrNull
                ?.closed ??
            (_statusId >= 5);

        if (!isCurrentClosed) {
          final closedStatus = statuses?.where((s) => s.closed).firstOrNull ??
              statuses?.where((s) => s.pk == 5).firstOrNull;
          if (closedStatus != null) {
            _statusId = closedStatus.pk;
          } else {
            _statusId = 5;
          }
        }
      }
    });
  }

  String _todayStr() {
    final now = DateTime.now();
    return "${now.year}-${now.month.toString().padLeft(2, '0')}-${now.day.toString().padLeft(2, '0')}";
  }

  @override
  void dispose() {
    _subjectController.dispose();
    _descriptionController.dispose();
    _startDateController.dispose();
    _dueDateController.dispose();
    super.dispose();
  }

  Future<void> _selectDate(TextEditingController controller) async {
    final now = DateTime.now();
    final firstDate = DateTime(2020);
    final lastDate = DateTime(2100);

    DateTime initial = now;
    if (controller.text.trim().isNotEmpty) {
      final parsed = DateTime.tryParse(controller.text.trim());
      if (parsed != null) initial = parsed;
    }
    if (initial.isBefore(firstDate)) initial = firstDate;
    if (initial.isAfter(lastDate)) initial = lastDate;

    final picked = await showDatePicker(
      context: context,
      initialDate: initial,
      firstDate: firstDate,
      lastDate: lastDate,
    );

    if (picked != null && mounted) {
      final str =
          "${picked.year}-${picked.month.toString().padLeft(2, '0')}-${picked.day.toString().padLeft(2, '0')}";
      setState(() => controller.text = str);
    }
  }

  Future<void> _submit() async {
    if (!_formKey.currentState!.validate()) return;

    if (_selectedProjectSlug == null || _selectedProjectSlug!.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: const Text('워크스페이스를 선택해 주세요.'),
          backgroundColor: context.colors.error,
        ),
      );
      return;
    }

    final startStr = _startDateController.text.trim();
    final dueStr = _dueDateController.text.trim();
    if (startStr.isNotEmpty && dueStr.isNotEmpty) {
      final sDate = DateTime.tryParse(startStr);
      final dDate = DateTime.tryParse(dueStr);
      if (sDate != null && dDate != null && sDate.isAfter(dDate)) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: const Text('시작일은 완료기한(마감일)보다 늦을 수 없습니다.'),
            backgroundColor: context.colors.error,
          ),
        );
        return;
      }
    }

    final isEdit = widget.initialIssue != null;
    final allProjects = ref.read(projectListProvider).valueOrNull ?? [];
    final targetProject = allProjects
        .where((p) => p.slug == _selectedProjectSlug)
        .firstOrNull;
    final targetStatus =
        targetProject?.status ?? widget.initialIssue?.project.status;
    if (targetStatus == '2' || targetStatus == '9') {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: const Text('닫혔거나 잠긴 워크스페이스에서는 업무를 등록/수정할 수 없습니다.'),
          backgroundColor: context.colors.error,
        ),
      );
      return;
    }

    final currentUser = ref.read(currentUserProvider).valueOrNull;
    final isOwner = !isEdit || currentUser?.pk == widget.initialIssue?.creator?.pk;
    final isAssignee = isEdit && currentUser?.pk == widget.initialIssue?.assignedTo?.pk;
    final canSubmit = isEdit
        ? (ref.canOnce(Perm.issueUpdate, projectSlug: _selectedProjectSlug) ||
            ((isOwner || isAssignee) &&
                ref.canOnce(Perm.issueOwnUpdate, projectSlug: _selectedProjectSlug)))
        : ref.canOnce(Perm.issueCreate, projectSlug: _selectedProjectSlug);
    if (!canSubmit) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: const Text('업무를 등록/수정할 권한이 없습니다.'),
          backgroundColor: context.colors.error,
        ),
      );
      return;
    }

    setState(() => _isSaving = true);
    final canSetPrivate = ref.canOnce(Perm.issuePrivate, projectSlug: _selectedProjectSlug) ||
        (isOwner && ref.canOnce(Perm.issueOwnPrivate, projectSlug: _selectedProjectSlug));

    final payload = <String, dynamic>{
      'subject': _subjectController.text.trim(),
      'description': _descriptionController.text.trim(),
      'tracker': _trackerId,
      'status': _statusId,
      'priority': _priorityId,
      'done_ratio': _doneRatio,
      if (canSetPrivate) 'is_private': _isPrivate,
      'start_date': _startDateController.text.trim().isNotEmpty
          ? _startDateController.text.trim()
          : null,
    };

    if (isEdit) {
      payload['assigned_to'] = _assignedToId;
      // 상위업무 변경 시에만 'parent' 전송 (미변경 시 issue.sub_manage 권한 오검출 403 방지)
      if (_parentIssueId != widget.initialIssue?.parent?.pk) {
        payload['parent'] = _parentIssueId;
      }
      payload['fixed_version'] = _fixedVersionId;
      payload['category'] = _categoryId;
      payload['expected_duration'] =
          (_expectedDuration != null && _expectedDuration!.isNotEmpty)
              ? _expectedDuration
              : null;
      payload['due_date'] = _dueDateController.text.trim().isNotEmpty
          ? _dueDateController.text.trim()
          : null;
      payload['meeting'] = _meetingId;
    } else {
      if (_assignedToId != null) payload['assigned_to'] = _assignedToId;
      if (_parentIssueId != null) payload['parent'] = _parentIssueId;
      if (_fixedVersionId != null) payload['fixed_version'] = _fixedVersionId;
      if (_categoryId != null) payload['category'] = _categoryId;
      if (_expectedDuration != null && _expectedDuration!.isNotEmpty) {
        payload['expected_duration'] = _expectedDuration;
      }
      if (_dueDateController.text.trim().isNotEmpty) {
        payload['due_date'] = _dueDateController.text.trim();
      }
      if (_meetingId != null) payload['meeting'] = _meetingId;
      if (_selectedProjectSlug != null) {
        payload['project'] = _selectedProjectSlug;
      }
    }

    try {
      if (widget.initialIssue != null) {
        await ref
            .read(issueRepositoryProvider)
            .updateIssue(widget.initialIssue!.pk, payload);
        if (!mounted) return;
        ref.invalidate(issueDetailProvider(widget.initialIssue!.pk));
      } else {
        await ref.read(issueRepositoryProvider).createIssue(payload);
        if (!mounted) return;
      }
      ref.invalidate(issueListProvider);
      if (_selectedProjectSlug != null && _selectedProjectSlug!.isNotEmpty) {
        ref.invalidate(projectIssuesProvider(_selectedProjectSlug!));
      }

      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(widget.initialIssue != null
                ? '업무가 수정되었습니다.'
                : '새 업무가 등록되었습니다.'),
            backgroundColor: context.colors.success,
          ),
        );
        context.pop();
      }
    } catch (e) {
      if (mounted) {
        final errorMsg = getDioErrorMessage(e);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('저장 실패: $errorMsg'),
            backgroundColor: context.colors.error,
          ),
        );
      }
    } finally {
      if (mounted) setState(() => _isSaving = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final isEdit = widget.initialIssue != null;
    final projectsAsync = ref.watch(issueFormProjectsProvider);

    final projectSlug = _selectedProjectSlug ??
        (projectsAsync.valueOrNull?.isNotEmpty == true
            ? projectsAsync.valueOrNull!.first.slug
            : '');
    final projectDetailAsync = projectSlug.isNotEmpty
        ? ref.watch(projectDetailProvider(projectSlug))
        : null;

    final projectIssuesAsync = projectSlug.isNotEmpty
        ? ref.watch(projectIssuesProvider(projectSlug))
        : null;

    final statusListAsync = ref.watch(issueStatusListProvider);
    final priorityListAsync = ref.watch(issuePriorityListProvider);
    final currentUser = ref.watch(currentUserProvider).valueOrNull;

    return Scaffold(
      backgroundColor: context.colors.bgPrimary,
      appBar: AppBar(
        backgroundColor: context.colors.bgPrimary,
        foregroundColor: context.colors.textPrimary,
        title: Text(isEdit ? '업무 수정' : '새 업무 등록', style: AppTextStyles.titleMd.copyWith(color: context.colors.textPrimary)),
        actions: [
          TextButton(
            onPressed: _isSaving ? null : _submit,
            child: _isSaving
                ? SizedBox(
                    width: 18,
                    height: 18,
                    child: CircularProgressIndicator(
                        strokeWidth: 2, color: context.colors.accentWork),
                  )
                : Text('저장',
                    style: AppTextStyles.titleSm
                        .copyWith(color: context.colors.accentWork)),
          ),
        ],
      ),
      body: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Form(
          key: _formKey,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              if (!isEdit) ...[
                Text('워크스페이스 *', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                const SizedBox(height: 6),
                projectsAsync.when(
                  loading: () => SizedBox(
                    height: 48,
                    child: Center(
                        child: CircularProgressIndicator(
                            strokeWidth: 2, color: context.colors.accentWork)),
                  ),
                  error: (e, _) => Text('워크스페이스 목록을 불러올 수 없습니다.',
                      style: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted)),
                  data: (projects) {
                    final validSlug = (_selectedProjectSlug != null &&
                            projects.any((p) => p.slug == _selectedProjectSlug))
                        ? _selectedProjectSlug
                        : (projects.isNotEmpty ? projects.first.slug : null);

                    // 만약 _selectedProjectSlug가 설정되지 않았고 유효한 워크스페이스가 존재하면 상태 변수에 명시적으로 바인딩
                    if (_selectedProjectSlug == null && validSlug != null) {
                      WidgetsBinding.instance.addPostFrameCallback((_) {
                        if (mounted && _selectedProjectSlug == null) {
                          setState(() => _selectedProjectSlug = validSlug);
                        }
                      });
                    }

                    return DropdownButtonFormField<String>(
                      key: ValueKey('project_$validSlug'),
                      initialValue: validSlug,
                      isExpanded: true,
                      style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                      dropdownColor: context.colors.bgCard,
                      decoration: _inputDecoration('워크스페이스 선택'),
                      items: projects
                          .map((p) => DropdownMenuItem(
                                value: p.slug,
                                child: Text(p.indentedLabel,
                                    overflow: TextOverflow.ellipsis),
                              ))
                          .toList(),
                      onChanged: (v) {
                        setState(() {
                          _selectedProjectSlug = v;
                          _assignedToId = null;
                          _parentIssueId = null;
                          _fixedVersionId = null;
                          _categoryId = null;
                        });
                      },
                      validator: (v) =>
                          (v == null || v.isEmpty) ? '워크스페이스를 선택해 주세요.' : null,
                    );
                  },
                ),
                const SizedBox(height: 16),
              ],

              Text('제목 *', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
              const SizedBox(height: 6),
              TextFormField(
                controller: _subjectController,
                style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                validator: (v) =>
                    (v == null || v.trim().isEmpty) ? '제목을 입력해 주세요.' : null,
                decoration: _inputDecoration('업무 제목을 입력하세요'),
              ),
              const SizedBox(height: 16),

              Text('설명', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
              const SizedBox(height: 6),
              TextFormField(
                controller: _descriptionController,
                maxLines: 5,
                style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                decoration:
                    _inputDecoration('상세 설명 및 안내 사항을 입력하세요 (마크다운 지원)'),
              ),
              const SizedBox(height: 20),

              Container(
                padding: const EdgeInsets.all(14),
                decoration: BoxDecoration(
                  color: context.colors.bgCard,
                  borderRadius: BorderRadius.circular(8),
                  border: Border.all(color: context.colors.border, width: 0.8),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text('기본 설정', style: AppTextStyles.titleMd.copyWith(color: context.colors.textPrimary)),
                    const SizedBox(height: 12),

                    Row(
                      children: [
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text('유형', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                              const SizedBox(height: 6),
                              projectDetailAsync?.when(
                                    loading: () => const SizedBox(height: 48),
                                    error: (_, __) =>
                                        DropdownButtonFormField<int>(
                                      key: ValueKey('tracker_err_$_trackerId'),
                                      initialValue: _trackerId,
                                      style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                      dropdownColor: context.colors.bgCard,
                                      decoration: _inputDecoration(''),
                                      items: const [
                                        DropdownMenuItem(value: 4, child: Text('기획일반')),
                                        DropdownMenuItem(value: 1, child: Text('결함')),
                                        DropdownMenuItem(value: 2, child: Text('기능')),
                                        DropdownMenuItem(value: 3, child: Text('지원')),
                                      ],
                                      onChanged: (v) =>
                                          setState(() => _trackerId = v ?? 4),
                                    ),
                                    data: (proj) {
                                      final trackers = proj.trackers;
                                      final uniqueTrackers = <int, ProjectTrackerModel>{};
                                      for (final t in trackers) {
                                        uniqueTrackers[t.pk] = t;
                                      }
                                      final trackerList = uniqueTrackers.values.toList();
                                      final hasTrackers = trackerList.isNotEmpty;

                                      final currentTrackerId = (hasTrackers &&
                                              !trackerList.any((t) => t.pk == _trackerId))
                                          ? trackerList.first.pk
                                          : _trackerId;
                                      if (hasTrackers && currentTrackerId != _trackerId) {
                                        WidgetsBinding.instance.addPostFrameCallback((_) {
                                          if (mounted) {
                                            setState(() => _trackerId = currentTrackerId);
                                          }
                                        });
                                      }

                                      return DropdownButtonFormField<int>(
                                        key: ValueKey('tracker_${_selectedProjectSlug}_$currentTrackerId'),
                                        initialValue: currentTrackerId,
                                        isExpanded: true,
                                        style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                        dropdownColor: context.colors.bgCard,
                                        decoration: _inputDecoration(''),
                                        items: hasTrackers
                                            ? trackerList
                                                .map((t) => DropdownMenuItem(
                                                      value: t.pk,
                                                      child: Text(t.name),
                                                    ))
                                                .toList()
                                            : const [
                                                DropdownMenuItem(value: 4, child: Text('기획일반')),
                                                DropdownMenuItem(value: 1, child: Text('결함')),
                                                DropdownMenuItem(value: 2, child: Text('기능')),
                                                DropdownMenuItem(value: 3, child: Text('지원')),
                                              ],
                                        onChanged: (v) =>
                                            setState(() => _trackerId = v ?? 4),
                                      );
                                    },
                                  ) ??
                                  DropdownButtonFormField<int>(
                                    key: ValueKey('tracker_fallback_$_trackerId'),
                                    initialValue: _trackerId,
                                    isExpanded: true,
                                    style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                    dropdownColor: context.colors.bgCard,
                                    decoration: _inputDecoration(''),
                                    items: const [
                                      DropdownMenuItem(value: 4, child: Text('기획일반')),
                                      DropdownMenuItem(value: 1, child: Text('결함')),
                                      DropdownMenuItem(value: 2, child: Text('기능')),
                                      DropdownMenuItem(value: 3, child: Text('지원')),
                                    ],
                                    onChanged: (v) =>
                                        setState(() => _trackerId = v ?? 4),
                                  ),
                            ],
                          ),
                        ),
                        const SizedBox(width: 12),
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text('우선순위', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                              const SizedBox(height: 6),
                              priorityListAsync.when(
                                loading: () => const SizedBox(height: 48),
                                error: (_, __) => DropdownButtonFormField<int>(
                                  key: ValueKey('priority_err_$_priorityId'),
                                  initialValue: _priorityId,
                                  isExpanded: true,
                                  style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                  dropdownColor: context.colors.bgCard,
                                  decoration: _inputDecoration(''),
                                  items: const [
                                    DropdownMenuItem(value: 1, child: Text('낮음')),
                                    DropdownMenuItem(value: 2, child: Text('보통')),
                                    DropdownMenuItem(value: 3, child: Text('높음')),
                                    DropdownMenuItem(value: 4, child: Text('긴급')),
                                    DropdownMenuItem(value: 5, child: Text('즉시')),
                                  ],
                                  onChanged: (v) =>
                                      setState(() => _priorityId = v ?? 2),
                                ),
                                data: (priorities) {
                                  final uniquePriorities = <int, IssuePriorityModel>{};
                                  for (final p in priorities) {
                                    uniquePriorities[p.pk] = p;
                                  }
                                  final priorityList = uniquePriorities.values.toList();
                                  final hasPriorities = priorityList.isNotEmpty;

                                  final currentPriorityId = (hasPriorities &&
                                          !priorityList.any((p) => p.pk == _priorityId))
                                      ? priorityList.first.pk
                                      : _priorityId;
                                  if (hasPriorities && currentPriorityId != _priorityId) {
                                    WidgetsBinding.instance.addPostFrameCallback((_) {
                                      if (mounted) {
                                        setState(() => _priorityId = currentPriorityId);
                                      }
                                    });
                                  }

                                  return DropdownButtonFormField<int>(
                                    key: ValueKey('priority_$currentPriorityId'),
                                    initialValue: currentPriorityId,
                                    isExpanded: true,
                                    style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                    dropdownColor: context.colors.bgCard,
                                    decoration: _inputDecoration(''),
                                    items: hasPriorities
                                        ? priorityList
                                            .map((p) => DropdownMenuItem(
                                                  value: p.pk,
                                                  child: Text(p.name),
                                                ))
                                            .toList()
                                        : const [
                                            DropdownMenuItem(value: 1, child: Text('낮음')),
                                            DropdownMenuItem(value: 2, child: Text('보통')),
                                            DropdownMenuItem(value: 3, child: Text('높음')),
                                            DropdownMenuItem(value: 4, child: Text('긴급')),
                                            DropdownMenuItem(value: 5, child: Text('즉시')),
                                          ],
                                    onChanged: (v) =>
                                        setState(() => _priorityId = v ?? 2),
                                  );
                                },
                              ),
                            ],
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 14),

                    Row(
                      children: [
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Row(
                                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                                children: [
                                  Text('담당자', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                                  if (currentUser != null && _assignedToId != currentUser.pk)
                                    InkWell(
                                      borderRadius: BorderRadius.circular(4),
                                      onTap: () => setState(() => _assignedToId = currentUser.pk),
                                      child: Padding(
                                        padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 1),
                                        child: Text(
                                          '« 나에게',
                                          style: AppTextStyles.caption.copyWith(
                                            color: context.colors.accentWork,
                                            fontWeight: FontWeight.w600,
                                          ),
                                        ),
                                      ),
                                    ),
                                ],
                              ),
                              const SizedBox(height: 6),
                              projectDetailAsync?.when(
                                    loading: () => SizedBox(
                                      height: 48,
                                      child: Center(
                                          child: CircularProgressIndicator(
                                              strokeWidth: 2, color: context.colors.accentWork)),
                                    ),
                                    error: (_, __) =>
                                        DropdownButtonFormField<int?>(
                                      initialValue: null,
                                      isExpanded: true,
                                      style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                      dropdownColor: context.colors.bgCard,
                                      decoration: _inputDecoration('미배정'),
                                      items: const [
                                        DropdownMenuItem(value: null, child: Text('미배정')),
                                      ],
                                      onChanged: (v) => setState(() => _assignedToId = v),
                                    ),
                                    data: (proj) {
                                      final uniqueMembers = <int, ProjectMemberModel>{};
                                      for (final m in proj.members) {
                                        uniqueMembers[m.user.pk] = m;
                                      }
                                      final memberList = uniqueMembers.values.toList();
                                      final currentAssignedId = (_assignedToId != null &&
                                              !memberList.any((m) => m.user.pk == _assignedToId))
                                          ? null
                                          : _assignedToId;
                                      if (_assignedToId != null && currentAssignedId == null) {
                                        WidgetsBinding.instance.addPostFrameCallback((_) {
                                          if (mounted) {
                                            setState(() => _assignedToId = null);
                                          }
                                        });
                                      }

                                      return DropdownButtonFormField<int?>(
                                        key: ValueKey('assigned_${_selectedProjectSlug}_$currentAssignedId'),
                                        initialValue: currentAssignedId,
                                        isExpanded: true,
                                        style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                        dropdownColor: context.colors.bgCard,
                                        decoration: _inputDecoration('담당자 선택'),
                                        items: [
                                          const DropdownMenuItem(value: null, child: Text('미배정')),
                                          ...memberList.map((m) => DropdownMenuItem(
                                                value: m.user.pk,
                                                child: Text(m.user.username),
                                              )),
                                        ],
                                        onChanged: (v) => setState(() => _assignedToId = v),
                                      );
                                    },
                                  ) ??
                                  DropdownButtonFormField<int?>(
                                    initialValue: null,
                                    isExpanded: true,
                                    style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                    dropdownColor: context.colors.bgCard,
                                    decoration: _inputDecoration('미배정'),
                                    items: const [
                                      DropdownMenuItem(value: null, child: Text('미배정')),
                                    ],
                                    onChanged: (v) => setState(() => _assignedToId = v),
                                  ),
                            ],
                          ),
                        ),
                        const SizedBox(width: 12),
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Row(
                                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                                children: [
                                  Text('상태', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                                  if (_statusId == 1)
                                    InkWell(
                                      borderRadius: BorderRadius.circular(4),
                                      onTap: () => _onStatusChanged(2, statusListAsync.valueOrNull),
                                      child: Padding(
                                        padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 1),
                                        child: Text(
                                          '진행 »',
                                          style: AppTextStyles.caption.copyWith(
                                            color: context.colors.accentWork,
                                            fontWeight: FontWeight.w600,
                                          ),
                                        ),
                                      ),
                                    )
                                  else if (_statusId == 2)
                                    InkWell(
                                      borderRadius: BorderRadius.circular(4),
                                      onTap: () => _onStatusChanged(5, statusListAsync.valueOrNull),
                                      child: Padding(
                                        padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 1),
                                        child: Text(
                                          '완료 »',
                                          style: AppTextStyles.caption.copyWith(
                                            color: context.colors.success,
                                            fontWeight: FontWeight.w600,
                                          ),
                                        ),
                                      ),
                                    ),
                                ],
                              ),
                              const SizedBox(height: 6),
                              statusListAsync.when(
                                loading: () => const SizedBox(height: 48),
                                error: (_, __) => DropdownButtonFormField<int>(
                                  key: ValueKey('status_err_$_statusId'),
                                  initialValue: _statusId,
                                  isExpanded: true,
                                  style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                  dropdownColor: context.colors.bgCard,
                                  decoration: _inputDecoration(''),
                                  items: const [
                                    DropdownMenuItem(value: 1, child: Text('신규')),
                                    DropdownMenuItem(value: 2, child: Text('진행')),
                                    DropdownMenuItem(value: 3, child: Text('해결')),
                                    DropdownMenuItem(value: 4, child: Text('의견')),
                                    DropdownMenuItem(value: 5, child: Text('완료')),
                                  ],
                                  onChanged: (v) => _onStatusChanged(v ?? 2, null),
                                ),
                                data: (statuses) {
                                  final filtered = isEdit ? statuses : statuses.where((s) => s.pk <= 2).toList();
                                  final uniqueStatuses = <int, IssueStatusModel>{};
                                  for (final s in filtered) {
                                    uniqueStatuses[s.pk] = s;
                                  }
                                  final availableStatuses = uniqueStatuses.values.toList();
                                  final hasStatuses = availableStatuses.isNotEmpty;
                                  final currentStatusId = (hasStatuses &&
                                          !availableStatuses.any((s) => s.pk == _statusId))
                                      ? availableStatuses.first.pk
                                      : _statusId;
                                  if (hasStatuses && currentStatusId != _statusId) {
                                    WidgetsBinding.instance.addPostFrameCallback((_) {
                                      if (mounted) {
                                        setState(() => _statusId = currentStatusId);
                                      }
                                    });
                                  }

                                  return DropdownButtonFormField<int>(
                                    key: ValueKey('status_$currentStatusId'),
                                    initialValue: currentStatusId,
                                    isExpanded: true,
                                    style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                    dropdownColor: context.colors.bgCard,
                                    decoration: _inputDecoration(''),
                                    items: hasStatuses
                                        ? availableStatuses
                                            .map((s) => DropdownMenuItem(
                                                  value: s.pk,
                                                  child: Text(s.name),
                                                ))
                                            .toList()
                                        : const [
                                            DropdownMenuItem(value: 1, child: Text('준비')),
                                            DropdownMenuItem(value: 2, child: Text('진행')),
                                          ],
                                    onChanged: (v) => _onStatusChanged(v ?? 1, statuses),
                                  );
                                },
                              ),
                            ],
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 14),

                    Row(
                      children: [
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text('시작일 *', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                              const SizedBox(height: 6),
                              TextField(
                                controller: _startDateController,
                                readOnly: true,
                                style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                decoration:
                                    _inputDecoration('YYYY-MM-DD').copyWith(
                                  suffixIcon: IconButton(
                                    icon: Icon(Icons.calendar_today,
                                        size: 18, color: context.colors.textMuted),
                                    onPressed: () =>
                                        _selectDate(_startDateController),
                                  ),
                                ),
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(width: 12),
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                (_statusId == 1) ? '예상 처리기간' : '예상 처리기간 *',
                                style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary),
                              ),
                              const SizedBox(height: 6),
                              DropdownButtonFormField<String?>(
                                key: ValueKey('duration_${_statusId}_$_expectedDuration'),
                                initialValue: _expectedDuration,
                                isExpanded: true,
                                style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                dropdownColor: context.colors.bgCard,
                                decoration: _inputDecoration(
                                  (_statusId == 1) ? '선택 안함' : '처리기간 선택',
                                ),
                                items: [
                                  const DropdownMenuItem(
                                      value: null,
                                      child: Text('선택 안함',
                                          overflow: TextOverflow.ellipsis)),
                                  ..._kDurationOptions
                                      .map((opt) => DropdownMenuItem(
                                            value: opt['value'],
                                            child: Text(opt['label']!,
                                                overflow: TextOverflow.ellipsis),
                                          )),
                                ],
                                validator: (v) {
                                  // 준비(초기 단계, pk=1)를 벗어났을 때만 필수 유효성 검사 수행
                                  if (_statusId != 1 && (v == null || v.isEmpty)) {
                                    return '예상 처리기간을 선택해 주세요.';
                                  }
                                  return null;
                                },
                                onChanged: (v) =>
                                    setState(() => _expectedDuration = v),
                              ),
                            ],
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 14),

                    // ── 진척도 (0% ~ 100%) ──────────────────────────────
                    Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          mainAxisAlignment: MainAxisAlignment.spaceBetween,
                          children: [
                            Text(
                              '진척도',
                              style: AppTextStyles.titleSm.copyWith(
                                color: context.colors.textPrimary,
                              ),
                            ),
                            Container(
                              padding: const EdgeInsets.symmetric(
                                horizontal: 8,
                                vertical: 2,
                              ),
                              decoration: BoxDecoration(
                                color: _doneRatio == 100
                                    ? context.colors.success.withValues(alpha: 0.15)
                                    : context.colors.accentWork.withValues(alpha: 0.15),
                                borderRadius: BorderRadius.circular(12),
                              ),
                              child: Text(
                                '$_doneRatio%',
                                style: AppTextStyles.bodySm.copyWith(
                                  fontWeight: FontWeight.bold,
                                  color: _doneRatio == 100
                                      ? context.colors.success
                                      : context.colors.accentWork,
                                ),
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 4),
                        Row(
                          children: [
                            Expanded(
                              child: SliderTheme(
                                data: SliderTheme.of(context).copyWith(
                                  activeTrackColor: _doneRatio == 100
                                      ? context.colors.success
                                      : context.colors.accentWork,
                                  thumbColor: _doneRatio == 100
                                      ? context.colors.success
                                      : context.colors.accentWork,
                                  overlayColor: (_doneRatio == 100
                                          ? context.colors.success
                                          : context.colors.accentWork)
                                      .withValues(alpha: 0.2),
                                  inactiveTrackColor: context.colors.borderSubtle,
                                  trackHeight: 4,
                                ),
                                child: Slider(
                                  value: _doneRatio.toDouble(),
                                  min: 0,
                                  max: 100,
                                  divisions: 20, // 5% 단위
                                  label: '$_doneRatio%',
                                  onChanged: (v) => _onDoneRatioChanged(
                                    v.round(),
                                    statusListAsync.valueOrNull,
                                  ),
                                ),
                              ),
                            ),
                          ],
                        ),
                        // 빠른 선택 칩 (0%, 25%, 50%, 75%, 100%)
                        Row(
                          mainAxisAlignment: MainAxisAlignment.spaceBetween,
                          children: [0, 25, 50, 75, 100].map((ratio) {
                            final isSelected = _doneRatio == ratio;
                            return InkWell(
                              borderRadius: BorderRadius.circular(6),
                              onTap: () => _onDoneRatioChanged(
                                ratio,
                                statusListAsync.valueOrNull,
                              ),
                              child: Container(
                                padding: const EdgeInsets.symmetric(
                                  horizontal: 10,
                                  vertical: 4,
                                ),
                                decoration: BoxDecoration(
                                  color: isSelected
                                      ? (ratio == 100
                                          ? context.colors.success
                                          : context.colors.accentWork)
                                      : context.colors.bgInput,
                                  borderRadius: BorderRadius.circular(6),
                                  border: Border.all(
                                    color: isSelected
                                        ? Colors.transparent
                                        : context.colors.borderSubtle,
                                  ),
                                ),
                                child: Text(
                                  '$ratio%',
                                  style: TextStyle(
                                    fontSize: 11,
                                    fontWeight: isSelected
                                        ? FontWeight.bold
                                        : FontWeight.normal,
                                    color: isSelected
                                        ? Colors.white
                                        : context.colors.textMuted,
                                  ),
                                ),
                              ),
                            );
                          }).toList(),
                        ),
                      ],
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 16),

              // ══════════════════════════════════════════════════════════════
              // 3. 추가 메타정보 (접이식 ExpansionTile: 완료기한, 상위업무, 목표단계, 범주, 비공개)
              // ══════════════════════════════════════════════════════════════
              Container(
                decoration: BoxDecoration(
                  color: context.colors.bgCard,
                  borderRadius: BorderRadius.circular(8),
                  border: Border.all(color: context.colors.border, width: 0.8),
                ),
                child: Theme(
                  data: Theme.of(context)
                      .copyWith(dividerColor: Colors.transparent),
                  child: ExpansionTile(
                    initiallyExpanded: isEdit ||
                        _dueDateController.text.isNotEmpty ||
                        _parentIssueId != null ||
                        _fixedVersionId != null ||
                        _categoryId != null ||
                        _isPrivate,
                    tilePadding: const EdgeInsets.symmetric(horizontal: 14),
                    childrenPadding: const EdgeInsets.fromLTRB(14, 0, 14, 16),
                    leading: Icon(Icons.tune_rounded,
                        size: 20, color: context.colors.accentWork),
                    title: Text('추가 상세 항목',
                        style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                    subtitle: Text(
                      _dueDateController.text.isNotEmpty ||
                              _parentIssueId != null ||
                              _fixedVersionId != null ||
                              _categoryId != null ||
                              _isPrivate
                          ? '설정된 항목이 있습니다.'
                          : '필요 시 펼쳐서 설정할 수 있습니다.',
                      style: AppTextStyles.caption.copyWith(color: context.colors.textMuted),
                    ),
                    children: [
                      Divider(height: 16, color: context.colors.border),

                      // ── Row 1: 목표단계 (50%) & 범주 (50%) ───────────────
                      Row(
                        children: [
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text('목표단계 (버전)',
                                    style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                                const SizedBox(height: 6),
                                projectDetailAsync?.when(
                                      loading: () =>
                                          const SizedBox(height: 48),
                                      error: (_, __) =>
                                          DropdownButtonFormField<int?>(
                                        initialValue: null,
                                        isExpanded: true,
                                        style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                        dropdownColor: context.colors.bgCard,
                                        decoration: _inputDecoration('없음'),
                                        items: const [
                                          DropdownMenuItem(
                                              value: null, child: Text('없음')),
                                        ],
                                        onChanged: (v) =>
                                            setState(() => _fixedVersionId = v),
                                      ),
                                      data: (proj) {
                                        final uniqueVersions =
                                            <int, ProjectVersionModel>{};
                                        for (final ver in proj.versions) {
                                          uniqueVersions[ver.pk] = ver;
                                        }
                                        final versionList =
                                            uniqueVersions.values.toList();

                                        var selectedVerId = _fixedVersionId;
                                        if (!isEdit &&
                                            selectedVerId == null &&
                                            versionList.isNotEmpty) {
                                          final defaultVer = versionList
                                              .where((v) => v.isDefault)
                                              .firstOrNull;
                                          if (defaultVer != null) {
                                            selectedVerId = defaultVer.pk;
                                            WidgetsBinding.instance
                                                .addPostFrameCallback((_) {
                                              if (mounted &&
                                                  _fixedVersionId == null) {
                                                setState(() =>
                                                    _fixedVersionId =
                                                        defaultVer.pk);
                                              }
                                            });
                                          }
                                        }

                                        if (selectedVerId != null &&
                                            !versionList.any(
                                                (v) => v.pk == selectedVerId)) {
                                          selectedVerId = null;
                                        }

                                        return DropdownButtonFormField<int?>(
                                          key: ValueKey('version_${_selectedProjectSlug}_$selectedVerId'),
                                          initialValue: selectedVerId,
                                          isExpanded: true,
                                          style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                          dropdownColor: context.colors.bgCard,
                                          decoration:
                                              _inputDecoration('목표단계 선택'),
                                          items: [
                                            const DropdownMenuItem(
                                                value: null, child: Text('없음')),
                                            ...versionList
                                                .map((ver) => DropdownMenuItem(
                                                      value: ver.pk,
                                                      child: Text(
                                                          '${ver.name}${ver.isDefault ? ' (기본)' : ''}',
                                                          overflow:
                                                              TextOverflow
                                                                  .ellipsis),
                                                    )),
                                          ],
                                          onChanged: (v) => setState(
                                              () => _fixedVersionId = v),
                                        );
                                      },
                                    ) ??
                                    DropdownButtonFormField<int?>(
                                      initialValue: null,
                                      isExpanded: true,
                                      style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                      dropdownColor: context.colors.bgCard,
                                      decoration: _inputDecoration('없음'),
                                      items: const [
                                        DropdownMenuItem(
                                            value: null, child: Text('없음')),
                                      ],
                                      onChanged: (v) =>
                                          setState(() => _fixedVersionId = v),
                                    ),
                              ],
                            ),
                          ),
                          const SizedBox(width: 12),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text('범주', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                                const SizedBox(height: 6),
                                projectDetailAsync?.when(
                                      loading: () =>
                                          const SizedBox(height: 48),
                                      error: (_, __) =>
                                          DropdownButtonFormField<int?>(
                                        initialValue: null,
                                        isExpanded: true,
                                        style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                        dropdownColor: context.colors.bgCard,
                                        decoration: _inputDecoration('없음'),
                                        items: const [
                                          DropdownMenuItem(
                                              value: null, child: Text('없음')),
                                        ],
                                        onChanged: (v) =>
                                            setState(() => _categoryId = v),
                                      ),
                                      data: (proj) {
                                        final uniqueCategories =
                                            <int, ProjectCategoryModel>{};
                                        for (final cate in proj.categories) {
                                          uniqueCategories[cate.pk] = cate;
                                        }
                                        final categoryList =
                                            uniqueCategories.values.toList();

                                        final currentCategoryId =
                                            (_categoryId != null &&
                                                    !categoryList.any((c) =>
                                                        c.pk == _categoryId))
                                                ? null
                                                : _categoryId;

                                        return DropdownButtonFormField<int?>(
                                          key: ValueKey('category_${_selectedProjectSlug}_$currentCategoryId'),
                                          initialValue: currentCategoryId,
                                          isExpanded: true,
                                          style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                          dropdownColor: context.colors.bgCard,
                                          decoration: _inputDecoration('범주 선택'),
                                          items: [
                                            const DropdownMenuItem(
                                                value: null, child: Text('없음')),
                                            ...categoryList.map((cate) =>
                                                DropdownMenuItem(
                                                  value: cate.pk,
                                                  child: Text(cate.name,
                                                      overflow:
                                                          TextOverflow
                                                              .ellipsis),
                                                )),
                                          ],
                                          onChanged: (v) {
                                            setState(() {
                                              _categoryId = v;
                                              if (v != null) {
                                                final selectedCate =
                                                    categoryList
                                                        .where((c) => c.pk == v)
                                                        .firstOrNull;
                                                if (selectedCate?.assignedTo !=
                                                        null &&
                                                    _assignedToId == null) {
                                                  _assignedToId = selectedCate!
                                                      .assignedTo!.pk;
                                                }
                                              }
                                            });
                                          },
                                        );
                                      },
                                    ) ??
                                    DropdownButtonFormField<int?>(
                                      initialValue: null,
                                      isExpanded: true,
                                      style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                                      dropdownColor: context.colors.bgCard,
                                      decoration: _inputDecoration('없음'),
                                      items: const [
                                        DropdownMenuItem(
                                            value: null, child: Text('없음')),
                                      ],
                                      onChanged: (v) =>
                                          setState(() => _categoryId = v),
                                    ),
                              ],
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 14),

                      // ── Row 2: 완료기한 (100% 전체 폭) ─────────────────────
                      Text('완료기한', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                      const SizedBox(height: 6),
                      TextField(
                        controller: _dueDateController,
                        readOnly: true,
                        onTap: () => _selectDate(_dueDateController),
                        style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                        decoration: _inputDecoration('YYYY-MM-DD').copyWith(
                          suffixIcon: _dueDateController.text.isNotEmpty
                              ? IconButton(
                                  icon: Icon(Icons.clear_rounded,
                                      size: 18, color: context.colors.textMuted),
                                  tooltip: '기한 삭제',
                                  onPressed: () => setState(
                                      () => _dueDateController.clear()),
                                )
                              : IconButton(
                                  icon: Icon(Icons.calendar_today,
                                      size: 18, color: context.colors.textMuted),
                                  onPressed: () =>
                                      _selectDate(_dueDateController),
                                ),
                        ),
                      ),
                      const SizedBox(height: 14),

                      // ── Row 3: 상위업무 (100% 전체 폭) ───────────────────
                      Text('상위업무', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                      const SizedBox(height: 6),
                      projectIssuesAsync?.when(
                            loading: () => SizedBox(
                              height: 48,
                              child: Center(
                                  child: CircularProgressIndicator(
                                      strokeWidth: 2,
                                      color: context.colors.accentWork)),
                            ),
                            error: (_, __) =>
                                _buildParentIssueSelector(const []),
                            data: (issues) {
                              final candidateIssues = issues
                                  .where((i) =>
                                      widget.initialIssue == null ||
                                      i.pk != widget.initialIssue!.pk)
                                  .toList();

                              return _buildParentIssueSelector(candidateIssues);
                            },
                          ) ??
                          _buildParentIssueSelector(const []),
                      const SizedBox(height: 14),

                      // ── Row 4: 비공개 업무 토글 (권한 보유 시에만 표시) ──
                      if (ref.can(Perm.issuePrivate, projectSlug: _selectedProjectSlug) ||
                          ((widget.initialIssue == null ||
                                  ref.watch(currentUserProvider).valueOrNull?.pk ==
                                      widget.initialIssue?.creator?.pk) &&
                              ref.can(Perm.issueOwnPrivate,
                                  projectSlug: _selectedProjectSlug)))
                        SwitchListTile(
                          contentPadding: EdgeInsets.zero,
                          title: Text('비공개 업무', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                          subtitle: Text(
                            '본인 및 담당자, 권한 있는 관리자에게만 공개됩니다.',
                            style: AppTextStyles.caption.copyWith(color: context.colors.textMuted),
                          ),
                          value: _isPrivate,
                          activeThumbColor: context.colors.accentWork,
                          onChanged: (v) => setState(() => _isPrivate = v),
                        ),
                    ],
                  ),
                ),
              ),
              const SizedBox(height: 32),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildParentIssueSelector(List<IssueModel> candidateIssues) {
    // 현재 선택된 상위 업무 찾기
    String displayTitle = '상위업무 없음 (최상위 업무)';
    if (_parentIssueId != null) {
      final found = candidateIssues.where((i) => i.pk == _parentIssueId).firstOrNull;
      if (found != null) {
        displayTitle = '#${found.pk} ${found.subject}';
      } else if (widget.initialIssue?.parent != null &&
          widget.initialIssue!.parent!.pk == _parentIssueId) {
        displayTitle =
            '#${widget.initialIssue!.parent!.pk} ${widget.initialIssue!.parent!.subject}';
      } else {
        displayTitle = '#$_parentIssueId 번 업무';
      }
    }

    final isSelected = _parentIssueId != null;

    return InkWell(
      onTap: () => _showParentIssueSearchModal(candidateIssues),
      borderRadius: BorderRadius.circular(6),
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 13),
        decoration: BoxDecoration(
          color: context.colors.bgCard,
          borderRadius: BorderRadius.circular(6),
          border: Border.all(color: context.colors.border, width: 0.8),
        ),
        child: Row(
          children: [
            Icon(
              Icons.account_tree_outlined,
              size: 18,
              color: isSelected ? context.colors.accentWork : context.colors.textMuted,
            ),
            const SizedBox(width: 10),
            Expanded(
              child: Text(
                displayTitle,
                style: isSelected
                    ? AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary)
                    : AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
                overflow: TextOverflow.ellipsis,
              ),
            ),
            if (isSelected)
              GestureDetector(
                onTap: () => setState(() => _parentIssueId = null),
                child: Padding(
                  padding: const EdgeInsets.only(left: 8),
                  child: Icon(Icons.close_rounded,
                      size: 18, color: context.colors.textMuted),
                ),
              )
            else
              Icon(Icons.search_rounded,
                  size: 18, color: context.colors.textMuted),
          ],
        ),
      ),
    );
  }

  void _showParentIssueSearchModal(List<IssueModel> candidateIssues) {
    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: context.colors.bgCard,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(16)),
      ),
      builder: (ctx) {
        return _ParentIssueSearchModal(
          currentParentId: _parentIssueId,
          candidates: candidateIssues,
          onSelect: (selectedId) {
            setState(() => _parentIssueId = selectedId);
            Navigator.pop(ctx);
          },
        );
      },
    );
  }

  InputDecoration _inputDecoration(String hint) {
    return InputDecoration(
      hintText: hint,
      hintStyle: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
      filled: true,
      fillColor: context.colors.bgCard,
      contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
      border: OutlineInputBorder(
        borderRadius: BorderRadius.circular(6),
        borderSide: BorderSide(color: context.colors.border, width: 0.8),
      ),
      enabledBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(6),
        borderSide: BorderSide(color: context.colors.border, width: 0.8),
      ),
      focusedBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(6),
        borderSide: BorderSide(color: context.colors.accentWork, width: 1.5),
      ),
    );
  }
}

/// 상위 업무 검색 및 선택 바텀시트
class _ParentIssueSearchModal extends StatefulWidget {
  final int? currentParentId;
  final List<IssueModel> candidates;
  final ValueChanged<int?> onSelect;

  const _ParentIssueSearchModal({
    required this.currentParentId,
    required this.candidates,
    required this.onSelect,
  });

  @override
  State<_ParentIssueSearchModal> createState() =>
      _ParentIssueSearchModalState();
}

class _ParentIssueSearchModalState extends State<_ParentIssueSearchModal> {
  final _searchController = TextEditingController();
  String _query = '';

  @override
  void dispose() {
    _searchController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final filtered = widget.candidates.where((i) {
      if (_query.isEmpty) return true;
      final q = _query.toLowerCase();
      return i.subject.toLowerCase().contains(q) ||
          i.pk.toString().contains(q) ||
          i.tracker.name.toLowerCase().contains(q);
    }).toList();

    return DraggableScrollableSheet(
      initialChildSize: 0.75,
      minChildSize: 0.4,
      maxChildSize: 0.92,
      expand: false,
      builder: (context, scrollController) {
        final bottomInset = MediaQuery.of(context).viewInsets.bottom;
        return Container(
          padding: EdgeInsets.fromLTRB(16, 12, 16, 16 + bottomInset),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              // ── 드래그 핸들 ─────────────────────────────────────────────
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

              // ── 헤더 제목 ───────────────────────────────────────────────
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Text('상위업무 선택', style: AppTextStyles.titleLg.copyWith(color: context.colors.textPrimary)),
                  IconButton(
                    icon: Icon(Icons.close_rounded, size: 20, color: context.colors.textPrimary),
                    onPressed: () => Navigator.pop(context),
                  ),
                ],
              ),
              const SizedBox(height: 8),

              // ── 검색창 ──────────────────────────────────────────────────
              TextField(
                controller: _searchController,
                style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                decoration: InputDecoration(
                  hintText: '업무 번호(#ID) 또는 제목 검색',
                  hintStyle: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
                  prefixIcon: Icon(Icons.search_rounded, size: 20, color: context.colors.textMuted),
                  suffixIcon: _query.isNotEmpty
                      ? IconButton(
                          icon: Icon(Icons.clear_rounded, size: 18, color: context.colors.textMuted),
                          onPressed: () {
                            _searchController.clear();
                            setState(() => _query = '');
                          },
                        )
                      : null,
                  filled: true,
                  fillColor: context.colors.bgSurface,
                  contentPadding:
                      const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                  border: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(8),
                    borderSide: BorderSide.none,
                  ),
                ),
                onChanged: (v) => setState(() => _query = v.trim()),
              ),
              const SizedBox(height: 12),

              // ── 없음(최상위 업무) 선택 옵션 ─────────────────────────────
              ListTile(
                contentPadding:
                    const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(6)),
                tileColor: widget.currentParentId == null
                    ? context.colors.accentWork.withAlpha(25)
                    : null,
                leading: Icon(
                  Icons.block_rounded,
                  color: widget.currentParentId == null
                      ? context.colors.accentWork
                      : context.colors.textMuted,
                  size: 20,
                ),
                title: Text(
                  '없음 (최상위 업무로 설정)',
                  style: AppTextStyles.bodyMd.copyWith(
                    fontWeight: widget.currentParentId == null
                        ? FontWeight.bold
                        : FontWeight.normal,
                    color: widget.currentParentId == null
                        ? context.colors.accentWork
                        : context.colors.textPrimary,
                  ),
                ),
                trailing: widget.currentParentId == null
                    ? Icon(Icons.check_rounded,
                        color: context.colors.accentWork, size: 20)
                    : null,
                onTap: () => widget.onSelect(null),
              ),
              Divider(height: 12, color: context.colors.border),

              // ── 검색된 업무 목록 ─────────────────────────────────────────
              Expanded(
                child: filtered.isEmpty
                    ? Center(
                        child: Text(
                          _query.isEmpty
                              ? '선택 가능한 업무가 없습니다.'
                              : '검색 결과가 없습니다.',
                          style: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
                        ),
                      )
                    : ListView.separated(
                        controller: scrollController,
                        itemCount: filtered.length,
                        separatorBuilder: (_, __) =>
                            Divider(height: 1, color: context.colors.border),
                        itemBuilder: (context, index) {
                          final item = filtered[index];
                          final isCurrent = widget.currentParentId == item.pk;

                          return ListTile(
                            contentPadding: const EdgeInsets.symmetric(
                                horizontal: 8, vertical: 4),
                            tileColor: isCurrent
                                ? context.colors.accentWork.withAlpha(25)
                                : null,
                            shape: RoundedRectangleBorder(
                                borderRadius: BorderRadius.circular(6)),
                            leading: Container(
                              padding: const EdgeInsets.symmetric(
                                  horizontal: 6, vertical: 2),
                              decoration: BoxDecoration(
                                color: context.colors.bgSurface,
                                borderRadius: BorderRadius.circular(4),
                              ),
                              child: Text(
                                '#${item.pk}',
                                style: AppTextStyles.caption.copyWith(
                                  fontWeight: FontWeight.bold,
                                  color: context.colors.accentWork,
                                ),
                              ),
                            ),
                            title: Text(
                              item.subject,
                              style: AppTextStyles.bodyMd.copyWith(
                                color: context.colors.textPrimary,
                                fontWeight: isCurrent
                                    ? FontWeight.bold
                                    : FontWeight.normal,
                              ),
                              maxLines: 2,
                              overflow: TextOverflow.ellipsis,
                            ),
                            subtitle: Text(
                              '${item.tracker.name} • ${item.status.name} • 담당: ${item.assignedTo?.username ?? "미배정"}',
                              style: AppTextStyles.caption.copyWith(color: context.colors.textMuted),
                            ),
                            trailing: isCurrent
                                ? Icon(Icons.check_rounded,
                                    color: context.colors.accentWork, size: 20)
                                : null,
                            onTap: () => widget.onSelect(item.pk),
                          );
                        },
                      ),
              ),
            ],
          ),
        );
      },
    );
  }
}
