import 'dart:async';
import 'package:cached_network_image/cached_network_image.dart';
import 'package:file_picker/file_picker.dart';
import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:material_ui/material_ui.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:image_picker/image_picker.dart';
import 'package:intl/intl.dart';
import '../../../../core/api/api_client.dart';
import '../../../../core/constants/app_text_styles.dart';
import '../../../../core/providers/auth_provider.dart';
import '../../../../core/services/network_monitor.dart';
import '../../../../core/theme/app_colors_extension.dart';
import '../../../../core/utils/url_utils.dart';
import '../../../../core/widgets/error_view.dart';
import '../../../../core/widgets/loading_shimmer.dart';
import '../data/chat_repository.dart';
import '../data/models/chat_model.dart';
import '../providers/chat_provider.dart';
import 'widgets/chat_files_sheet.dart';

/// 실시간 대화방 화면 (채팅창)
class ChatRoomScreen extends ConsumerStatefulWidget {
  final int roomId;
  final ChatRoomModel? initialRoom;

  /// 검색 결과/보관함 등에서 진입 시 바로 이동할 대상 메시지 ID
  final int? initialMessageId;

  const ChatRoomScreen({
    super.key,
    required this.roomId,
    this.initialRoom,
    this.initialMessageId,
  });

  @override
  ConsumerState<ChatRoomScreen> createState() => _ChatRoomScreenState();
}

class _ChatRoomScreenState extends ConsumerState<ChatRoomScreen>
    with WidgetsBindingObserver {
  final _textController = TextEditingController();
  final _scrollController = ScrollController();
  final _picker = ImagePicker();

  ChatMessageModel? _replyTarget;
  bool _isUploading = false;
  int _lastMessageCount = 0;
  bool _showScrollToBottomBtn = false;
  Timer? _typingTimer;

  // 🔍 인앱 검색 및 하이라이트 상태
  bool _isSearching = false;
  final _searchController = TextEditingController();
  List<int> _matchedMessageIds = []; // 오래된 순 → 최신 순 (서버 전체 이력 검색 결과)
  bool _matchHasMore = false;
  int _currentMatchIndex = -1;
  bool _isSearchLoading = false;
  Timer? _searchDebounce;
  int _searchSeq = 0;
  int? _highlightedMessageId;
  Timer? _highlightTimer;

  // 🎯 메시지 위치 점프용 키 / 점프 진행 상태
  final Map<int, GlobalKey> _messageKeys = {};
  bool _isJumping = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _scrollController.addListener(_onScroll);
    _textController.addListener(_onInputTextChanged);

    // 대화방 진입 시 점프 대상 메시지 이동 (기본 읽음/최신 동기화는 ChatRoomNotifier 초기화에서 수행)
    WidgetsBinding.instance.addPostFrameCallback((_) async {
      if (!mounted) return;
      if (widget.initialMessageId != null) {
        await _jumpToTargetMessage(widget.initialMessageId!);
        try {
          await ref.read(chatRepositoryProvider).markAsRead(widget.roomId);
          if (mounted) {
            ref.invalidate(totalUnreadChatCountProvider);
            ref.invalidate(chatRoomsProvider);
          }
        } catch (_) {}
      }
    });
  }

  void _onScroll() {
    if (!_scrollController.hasClients) return;
    final pos = _scrollController.position;
    final currentScroll = pos.pixels;
    final isNearBottom = currentScroll >= pos.maxScrollExtent - 150;
    final notifier = ref.read(chatRoomNotifierProvider(widget.roomId).notifier);

    // 과거 구간(window)을 보는 중에는 항상 '최신 대화로' 버튼을 노출
    final showBtn = !isNearBottom || !notifier.atLatest;
    if (_showScrollToBottomBtn != showBtn) {
      setState(() => _showScrollToBottomBtn = showBtn);
    }

    if (_isJumping) return;
    // ⬆️ 상단 근처: 더 오래된 대화 자동 로드 (영구 보존 이력 무한 스크롤)
    if (currentScroll <= 200 && notifier.hasMoreOlder && !notifier.isLoadingOlder) {
      _loadOlderPreservingScroll();
    }
    // ⬇️ 과거 구간 하단: 이어지는 최근 대화 로드
    if (isNearBottom && !notifier.atLatest) {
      notifier.loadNewer();
    }
  }

  Future<void> _loadOlderPreservingScroll() async {
    if (!_scrollController.hasClients) return;
    final pos = _scrollController.position;
    final oldMax = pos.maxScrollExtent;
    final oldPixels = pos.pixels;
    final loaded = await ref.read(chatRoomNotifierProvider(widget.roomId).notifier).loadOlder();
    if (!loaded || !mounted) return;
    // 위쪽에 메시지가 추가된 만큼 오프셋을 보정하여 보던 위치 유지
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted || !_scrollController.hasClients) return;
      final newMax = _scrollController.position.maxScrollExtent;
      _scrollController.jumpTo(oldPixels + (newMax - oldMax));
    });
  }

  void _onInputTextChanged() {
    final text = _textController.text;
    final notifier = ref.read(chatRoomNotifierProvider(widget.roomId).notifier);
    if (text.isNotEmpty) {
      notifier.sendTyping(true);
      _typingTimer?.cancel();
      _typingTimer = Timer(const Duration(seconds: 2), () {
        notifier.sendTyping(false);
      });
    } else {
      _typingTimer?.cancel();
      notifier.sendTyping(false);
    }
  }

  /// 🔍 대화방 내 검색 - 로드된 50개가 아닌 서버의 전체 영구 이력을 대상으로 한다.
  void _onSearchQueryChanged(String query) {
    _searchDebounce?.cancel();
    final q = query.trim();
    final seq = ++_searchSeq;
    if (q.isEmpty) {
      setState(() {
        _matchedMessageIds = [];
        _matchHasMore = false;
        _currentMatchIndex = -1;
        _isSearchLoading = false;
      });
      return;
    }
    setState(() => _isSearchLoading = true);
    _searchDebounce = Timer(const Duration(milliseconds: 350), () async {
      try {
        final res = await ref.read(chatRepositoryProvider).searchMessages(
              query: q,
              roomId: widget.roomId,
              pageSize: 100,
            );
        // 늦게 도착한 이전 검색어 응답 무시
        if (!mounted || seq != _searchSeq) return;
        final results = res['results'] as List<ChatMessageModel>;
        final ids = results.map((m) => m.id).toList().reversed.toList();
        setState(() {
          _matchedMessageIds = ids;
          _matchHasMore = res['has_more'] as bool? ?? false;
          _isSearchLoading = false;
          _currentMatchIndex = ids.isEmpty ? -1 : ids.length - 1;
        });
        if (ids.isNotEmpty) _jumpToTargetMessage(ids.last);
      } catch (_) {
        if (!mounted || seq != _searchSeq) return;
        setState(() => _isSearchLoading = false);
      }
    });
  }

  void _navigateMatch(bool next) {
    final len = _matchedMessageIds.length;
    if (len == 0) return;
    final newIdx = next
        ? (_currentMatchIndex + 1) % len
        : (_currentMatchIndex - 1 + len) % len;
    setState(() => _currentMatchIndex = newIdx);
    _jumpToTargetMessage(_matchedMessageIds[newIdx]);
  }

  void _highlightMessage(int messageId) {
    setState(() => _highlightedMessageId = messageId);
    _highlightTimer?.cancel();
    _highlightTimer = Timer(const Duration(seconds: 3), () {
      if (mounted) setState(() => _highlightedMessageId = null);
    });
  }

  /// 🎯 대상 메시지로 이동 (로드되지 않은 과거 메시지는 전후 맥락 API로 불러온 뒤 이동)
  Future<void> _jumpToTargetMessage(int messageId) async {
    if (_isJumping) return;
    _isJumping = true;
    try {
      final notifier = ref.read(chatRoomNotifierProvider(widget.roomId).notifier);
      final ok = await notifier.loadAround(messageId);
      if (!mounted) return;
      if (!ok) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('해당 메시지를 불러오지 못했습니다.')),
        );
        return;
      }
      _highlightMessage(messageId);
      await _ensureMessageVisible(messageId);
    } finally {
      _isJumping = false;
    }
  }

  /// 메시지 높이가 제각각이어도 정확히 이동하도록 GlobalKey + ensureVisible 사용.
  /// 아직 빌드되지 않은 항목은 인덱스 비율로 근사 위치로 이동해 빌드시킨 뒤 재시도한다.
  Future<void> _ensureMessageVisible(int messageId) async {
    for (var attempt = 0; attempt < 6; attempt++) {
      await WidgetsBinding.instance.endOfFrame;
      if (!mounted || !_scrollController.hasClients) return;

      final ctx = _messageKeys[messageId]?.currentContext;
      if (ctx != null && ctx.mounted) {
        await Scrollable.ensureVisible(
          ctx,
          alignment: 0.4,
          duration: const Duration(milliseconds: 300),
          curve: Curves.easeInOut,
        );
        return;
      }

      final msgs = ref.read(chatRoomNotifierProvider(widget.roomId)).valueOrNull ?? [];
      final idx = msgs.indexWhere((m) => m.id == messageId);
      if (idx < 0) return;
      final maxScroll = _scrollController.position.maxScrollExtent;
      final ratio = msgs.length > 1 ? idx / (msgs.length - 1) : 0.0;
      _scrollController.jumpTo((maxScroll * ratio).clamp(0.0, maxScroll));
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      ref.read(chatRoomNotifierProvider(widget.roomId).notifier).reconnectIfNeeded();
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _typingTimer?.cancel();
    _highlightTimer?.cancel();
    _searchDebounce?.cancel();
    _searchController.dispose();
    _textController.removeListener(_onInputTextChanged);
    _scrollController.removeListener(_onScroll);
    _textController.dispose();
    _scrollController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    ref.listen<bool>(isOfflineProvider, (prev, isOffline) {
      if (prev == true && !isOffline) {
        ref
            .read(chatRoomNotifierProvider(widget.roomId).notifier)
            .reconnectIfNeeded();
      }
    });

    final messagesAsync = ref.watch(chatRoomNotifierProvider(widget.roomId));
    final currentUser = ref.watch(currentUserProvider).valueOrNull;
    final currentUserId = currentUser?.pk ?? 0;
    final currentUsername = currentUser?.username ?? '';

    final rooms = ref.watch(chatRoomsProvider).valueOrNull;
    final activeRoom = rooms?.where((r) => r.id == widget.roomId).firstOrNull ??
        widget.initialRoom;
    final roomTitle =
        activeRoom?.getDisplayName(currentUserId) ?? '대화방 #${widget.roomId}';

    return Scaffold(
      backgroundColor: context.colors.bgPrimary,
      appBar: _isSearching
          ? AppBar(
              backgroundColor: context.colors.bgSurface,
              elevation: 0,
              leading: IconButton(
                icon: Icon(Icons.arrow_back_rounded, color: context.colors.textPrimary, size: 20),
                onPressed: () {
                  _searchDebounce?.cancel();
                  _searchSeq++;
                  setState(() {
                    _isSearching = false;
                    _isSearchLoading = false;
                    _searchController.clear();
                    _matchedMessageIds = [];
                    _matchHasMore = false;
                    _currentMatchIndex = -1;
                    _highlightedMessageId = null;
                  });
                },
              ),
              title: TextField(
                controller: _searchController,
                autofocus: true,
                style: TextStyle(fontSize: 14, color: context.colors.textPrimary),
                decoration: InputDecoration(
                  hintText: '대화 내용 또는 파일명 검색...',
                  hintStyle: TextStyle(fontSize: 13, color: context.colors.textMuted),
                  border: InputBorder.none,
                  isDense: true,
                ),
                onChanged: _onSearchQueryChanged,
              ),
              actions: [
                if (_isSearchLoading)
                  const Center(
                    child: Padding(
                      padding: EdgeInsets.symmetric(horizontal: 8),
                      child: SizedBox(
                        width: 14,
                        height: 14,
                        child: CircularProgressIndicator(strokeWidth: 2),
                      ),
                    ),
                  ),
                if (_matchedMessageIds.isNotEmpty) ...[
                  Center(
                    child: Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 4),
                      child: Text(
                        '${_currentMatchIndex + 1}/${_matchedMessageIds.length}${_matchHasMore ? '+' : ''}',
                        style: TextStyle(
                          fontSize: 12,
                          fontWeight: FontWeight.bold,
                          color: context.colors.accentWork,
                        ),
                      ),
                    ),
                  ),
                  IconButton(
                    icon: Icon(Icons.keyboard_arrow_up_rounded, color: context.colors.textPrimary, size: 22),
                    tooltip: '이전 일치 항목',
                    onPressed: () => _navigateMatch(false),
                  ),
                  IconButton(
                    icon: Icon(Icons.keyboard_arrow_down_rounded, color: context.colors.textPrimary, size: 22),
                    tooltip: '다음 일치 항목',
                    onPressed: () => _navigateMatch(true),
                  ),
                ],
                if (_searchController.text.isNotEmpty)
                  IconButton(
                    icon: Icon(Icons.clear_rounded, color: context.colors.textMuted, size: 18),
                    onPressed: () {
                      _searchController.clear();
                      _onSearchQueryChanged('');
                    },
                  ),
              ],
            )
          : AppBar(
              backgroundColor: context.colors.bgSurface,
              elevation: 0,
              leading: IconButton(
                icon: Icon(Icons.arrow_back_ios_new_rounded, color: context.colors.textPrimary, size: 20),
                onPressed: () => context.canPop() ? context.pop() : context.go('/chat'),
              ),
              title: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                mainAxisSize: MainAxisSize.min,
                children: [
                  Text(
                    roomTitle,
                    style: AppTextStyles.titleSm.copyWith(
                      fontWeight: FontWeight.bold,
                      color: context.colors.textPrimary,
                    ),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                  ),
                  if (activeRoom?.projectName != null)
                    Text(
                      activeRoom!.projectName!,
                      style: AppTextStyles.caption.copyWith(color: context.colors.textMuted),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                    ),
                ],
              ),
              actions: [
                // 🔍 대화 내용 인앱 검색
                IconButton(
                  icon: Icon(Icons.search_rounded, color: context.colors.textPrimary, size: 22),
                  tooltip: '대화 내용 검색',
                  onPressed: () => setState(() => _isSearching = true),
                ),
                // 📂 영구 보존 파일/미디어 서랍 모아보기
                IconButton(
                  icon: Icon(Icons.folder_shared_outlined, color: context.colors.accentWork, size: 22),
                  tooltip: '대화방 보관함 (영구 보존 파일/미디어)',
                  onPressed: () {
                    ChatFilesSheet.show(
                      context,
                      roomId: widget.roomId,
                      roomTitle: roomTitle,
                      onJumpToMessage: _jumpToTargetMessage,
                    );
                  },
                ),
                if (activeRoom?.roomType != ChatRoomType.self)
                  IconButton(
                    icon: Stack(
                      clipBehavior: Clip.none,
                      children: [
                        Icon(Icons.people_alt_outlined, color: context.colors.textPrimary, size: 22),
                        if ((activeRoom?.members.length ?? 0) > 0)
                          Positioned(
                            top: -4,
                            right: -6,
                            child: Container(
                              padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 1),
                              decoration: BoxDecoration(
                                color: context.colors.accentWork,
                                borderRadius: BorderRadius.circular(8),
                              ),
                              child: Text(
                                '${activeRoom!.members.length}',
                                style: const TextStyle(
                                  fontSize: 9,
                                  fontWeight: FontWeight.bold,
                                  color: Colors.white,
                                  height: 1.1,
                                ),
                              ),
                            ),
                          ),
                      ],
                    ),
                    tooltip: '참여자 목록',
                    onPressed: () => _showMembersSheet(activeRoom, currentUserId),
                  ),
                if (activeRoom?.roomType == ChatRoomType.direct || activeRoom?.roomType == ChatRoomType.group)
                  IconButton(
                    icon: Icon(Icons.exit_to_app_rounded, color: context.colors.textMuted, size: 22),
                    tooltip: '대화방 나가기',
                    onPressed: () => _showLeaveRoomDialog(context, roomTitle),
                  ),
                const SizedBox(width: 4),
              ],
            ),
      body: Stack(
        children: [
          Column(
            children: [
              // ── 1. 메시지 목록 ─────────────────────────────────────────
              Expanded(
                child: messagesAsync.when(
                  loading: () => const Padding(
                    padding: EdgeInsets.all(16),
                    child: LoadingShimmer(itemHeight: 60, itemCount: 6),
                  ),
                  error: (err, _) => ErrorView(
                    message: '메시지를 불러오지 못했습니다.',
                    onRetry: () => ref.invalidate(chatRoomNotifierProvider(widget.roomId)),
                  ),
                  data: (messages) {
                    if (messages.length != _lastMessageCount) {
                      final isInitialLoad = _lastMessageCount == 0 && messages.isNotEmpty;
                      final isNew = messages.length > _lastMessageCount;
                      _lastMessageCount = messages.length;
                      // 점프 중이거나 과거 구간을 보는 중에는 자동 하단 이동 금지
                      final notifier =
                          ref.read(chatRoomNotifierProvider(widget.roomId).notifier);
                      if (isNew &&
                          !_isJumping &&
                          notifier.atLatest &&
                          !(isInitialLoad && widget.initialMessageId != null)) {
                        _scrollToBottom(
                          force: isInitialLoad,
                          instant: isInitialLoad,
                        );
                      }
                    }
                    // 더 이상 목록에 없는 메시지의 GlobalKey 정리
                    if (_messageKeys.length > messages.length + 50) {
                      final ids = messages.map((m) => m.id).toSet();
                      _messageKeys.removeWhere((id, _) => !ids.contains(id));
                    }

                if (messages.isEmpty) {
                  if (activeRoom?.roomType == ChatRoomType.self) {
                    return Align(
                      alignment: Alignment.topCenter,
                      child: SingleChildScrollView(
                        padding: const EdgeInsets.symmetric(horizontal: 16.0, vertical: 16.0),
                        child: Container(
                          padding: const EdgeInsets.all(16),
                          decoration: BoxDecoration(
                            color: Colors.blue.withAlpha(20),
                            borderRadius: BorderRadius.circular(12),
                            border: Border.all(color: Colors.blue.withAlpha(60)),
                          ),
                          child: Column(
                            mainAxisSize: MainAxisSize.min,
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Row(
                                children: [
                                  const Icon(Icons.lightbulb_outline_rounded, color: Colors.blueAccent, size: 20),
                                  const SizedBox(width: 8),
                                  Text(
                                    '나와의 채팅 활용 팁',
                                    style: AppTextStyles.titleSm.copyWith(
                                      fontWeight: FontWeight.bold,
                                      color: Colors.blueAccent,
                                    ),
                                  ),
                                ],
                              ),
                              const SizedBox(height: 12),
                              Text(
                                '• 도면/사진 보관: 모바일과 PC 웹 간 프로젝트 사진, 도면, 공문 파일을 자유롭게 전송·다운로드하세요.\n'
                                '• 리치 카드 확인: 결재 문서나 업무(Issue) 공유 카드를 미리 보내보고 형태를 사전 확인할 수 있습니다.\n'
                                '• 개인 메모장: 중요한 일정, To-Do, 아이디어를 빠르게 기록해 두세요.',
                                style: AppTextStyles.bodySm.copyWith(
                                  color: context.colors.textMuted,
                                  height: 1.5,
                                ),
                              ),
                            ],
                          ),
                        ),
                      ),
                    );
                  }
                  return Center(
                    child: Column(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        Icon(Icons.chat_bubble_outline_rounded, size: 48, color: context.colors.textMuted.withAlpha(120)),
                        const SizedBox(height: 12),
                        Text(
                          '첫 메시지를 보내 대화를 시작해보세요.',
                          style: AppTextStyles.bodyMd.copyWith(color: context.colors.textMuted),
                        ),
                      ],
                    ),
                  );
                }

                return ListView.builder(
                  controller: _scrollController,
                  padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
                  itemCount: messages.length,
                  itemBuilder: (context, index) {
                    final msg = messages[index];
                    final isMe = (msg.sender != null && currentUserId > 0 && msg.sender!.pk == currentUserId) ||
                                 (msg.sender != null && currentUsername.isNotEmpty && msg.sender!.username == currentUsername);
                    final showSender = !isMe && (index == 0 || messages[index - 1].sender?.pk != msg.sender?.pk);

                    return KeyedSubtree(
                      key: _messageKeys.putIfAbsent(msg.id, () => GlobalKey()),
                      child: _buildMessageItem(context, msg, isMe, showSender),
                    );
                  },
                );
              },
            ),
          ),

              // ── 2. 상대방 타이핑 인디케이터 ─────────────────────────
              _buildTypingIndicator(context),

              // ── 3. 업로드 인디케이터 ─────────────────────────────────
              if (_isUploading)
                LinearProgressIndicator(color: context.colors.accentWork, minHeight: 2),

              // ── 4. 답장 대상 프리뷰 바 ──────────────────────────────
              if (_replyTarget != null) _buildReplyTargetBar(context),

              // ── 5. 메시지 입력창 ────────────────────────────────────
              _buildInputBar(context),
            ],
          ),

          // ── 6. 하단 이동 플로팅 버튼 ───────────────────────────────
          if (_showScrollToBottomBtn)
            Positioned(
              bottom: 80,
              right: 16,
              child: FloatingActionButton.small(
                backgroundColor: context.colors.bgSurface,
                foregroundColor: context.colors.textPrimary,
                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(6)),
                elevation: 3,
                onPressed: () async {
                  final notifier =
                      ref.read(chatRoomNotifierProvider(widget.roomId).notifier);
                  // 과거 구간을 보는 중이면 최신 대화를 다시 불러온 뒤 하단으로 이동
                  if (!notifier.atLatest) await notifier.jumpToLatest();
                  _scrollToBottom(force: true);
                },
                child: const Icon(Icons.arrow_downward_rounded, size: 18),
              ),
            ),
        ],
      ),
    );
  }

  void _scrollToBottom({bool force = false, bool instant = false}) {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!_scrollController.hasClients) return;
      final maxScroll = _scrollController.position.maxScrollExtent;
      final currentScroll = _scrollController.position.pixels;
      final isNearBottom = currentScroll >= maxScroll - 150;

      if (force || isNearBottom) {
        if (instant) {
          _scrollController.jumpTo(maxScroll);
        } else {
          _scrollController.animateTo(
            maxScroll,
            duration: const Duration(milliseconds: 200),
            curve: Curves.easeOut,
          );
        }
      }
    });
  }

  Future<void> _onSend() async {
    final text = _textController.text.trim();
    if (text.isEmpty) return;

    final replyTarget = _replyTarget;
    _typingTimer?.cancel();
    final notifier = ref.read(chatRoomNotifierProvider(widget.roomId).notifier);
    notifier.sendTyping(false);

    _textController.clear();
    setState(() => _replyTarget = null);
    _scrollToBottom(force: true);

    try {
      await notifier.sendMessage(
        content: text,
        type: ChatMessageType.text,
        replyToId: replyTarget?.id,
      );
    } catch (e) {
      if (!mounted) return;
      if (_textController.text.isEmpty) {
        _textController.text = text;
        _textController.selection =
            TextSelection.collapsed(offset: text.length);
      }
      if (_replyTarget == null && replyTarget != null) {
        setState(() => _replyTarget = replyTarget);
      }
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('메시지 전송 실패: ${getDioErrorMessage(e)}'),
          backgroundColor: context.colors.error,
        ),
      );
    }
  }

  // 📷 카메라 / 갤러리 사진 전송 (Web & 모바일 100% 호환)
  Future<void> _pickImage(ImageSource source) async {
    try {
      final picked = await _picker.pickImage(source: source, imageQuality: 85);
      if (!mounted || picked == null) return;

      setState(() => _isUploading = true);

      await ref.read(chatRoomNotifierProvider(widget.roomId).notifier).sendFile(
        file: picked,
        messageType: 'image',
        replyToId: _replyTarget?.id,
      );

      if (mounted) {
        setState(() {
          _replyTarget = null;
          _isUploading = false;
        });
        _scrollToBottom(force: true);
      }
    } catch (e) {
      if (mounted) {
        setState(() => _isUploading = false);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('사진 전송 실패: $e'), backgroundColor: Colors.redAccent),
        );
      }
    }
  }

  // 📎 일반 문서 / 도면 / PDF 파일 전송 (Web & 모바일 100% 호환)
  Future<void> _pickDocument() async {
    try {
      final result = await FilePicker.platform.pickFiles(withData: kIsWeb);
      if (!mounted || result == null || result.files.isEmpty) return;

      final pickedFile = result.files.single;
      XFile xFile;
      if (!kIsWeb && pickedFile.path != null) {
        xFile = XFile(pickedFile.path!, name: pickedFile.name);
      } else if (pickedFile.bytes != null) {
        xFile = XFile.fromData(pickedFile.bytes!, name: pickedFile.name);
      } else if (pickedFile.path != null) {
        xFile = XFile(pickedFile.path!, name: pickedFile.name);
      } else {
        return;
      }

      if (!mounted) return;
      setState(() => _isUploading = true);

      await ref.read(chatRoomNotifierProvider(widget.roomId).notifier).sendFile(
        file: xFile,
        messageType: 'file',
        replyToId: _replyTarget?.id,
      );

      if (mounted) {
        setState(() {
          _replyTarget = null;
          _isUploading = false;
        });
        _scrollToBottom(force: true);
      }
    } catch (e) {
      if (mounted) {
        setState(() => _isUploading = false);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('파일 전송 실패: $e'), backgroundColor: Colors.redAccent),
        );
      }
    }
  }

  Widget _buildTypingIndicator(BuildContext context) {
    final typingUser = ref.watch(chatTypingUserProvider(widget.roomId));
    if (typingUser == null) return const SizedBox.shrink();

    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
      color: context.colors.bgSurface,
      alignment: Alignment.centerLeft,
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          const SizedBox(
            width: 12,
            height: 12,
            child: CircularProgressIndicator(strokeWidth: 1.5),
          ),
          const SizedBox(width: 8),
          Text(
            '$typingUser님이 입력 중입니다...',
            style: AppTextStyles.caption.copyWith(
              color: context.colors.textMuted,
              fontStyle: FontStyle.italic,
            ),
          ),
        ],
      ),
    );
  }

  // ➕ 하단 첨부 메뉴 바텀시트
  void _showAttachmentSheet() {
    showModalBottomSheet(
      context: context,
      backgroundColor: context.colors.bgSurface,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(16)),
      ),
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.symmetric(vertical: 16, horizontal: 8),
          child: Row(
            mainAxisAlignment: MainAxisAlignment.spaceEvenly,
            children: [
              _buildAttachOption(
                icon: Icons.photo_library_rounded,
                label: '사진 보관함',
                color: Colors.purpleAccent,
                onTap: () {
                  Navigator.pop(ctx);
                  _pickImage(ImageSource.gallery);
                },
              ),
              _buildAttachOption(
                icon: Icons.camera_alt_rounded,
                label: '카메라',
                color: Colors.blueAccent,
                onTap: () {
                  Navigator.pop(ctx);
                  _pickImage(ImageSource.camera);
                },
              ),
              _buildAttachOption(
                icon: Icons.attach_file_rounded,
                label: '파일 / 도면',
                color: Colors.amber.shade800,
                onTap: () {
                  Navigator.pop(ctx);
                  _pickDocument();
                },
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildAttachOption({
    required IconData icon,
    required String label,
    required Color color,
    required VoidCallback onTap,
  }) {
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(12),
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            CircleAvatar(
              radius: 26,
              backgroundColor: color.withAlpha(30),
              child: Icon(icon, color: color, size: 28),
            ),
            const SizedBox(height: 8),
            Text(label, style: AppTextStyles.caption.copyWith(fontWeight: FontWeight.w600)),
          ],
        ),
      ),
    );
  }

  // 💬 말풍선 롱프레스 메뉴 (답장 / 복사 / 전달 / 삭제)
  void _showMessageActionMenu(ChatMessageModel msg) {
    final currentUser = ref.read(currentUserProvider).valueOrNull;
    final currentUserId = currentUser?.pk ?? 0;
    final currentUsername = currentUser?.username ?? '';
    final isMe = (msg.sender != null && currentUserId > 0 && msg.sender!.pk == currentUserId) ||
        (msg.sender != null &&
            currentUsername.isNotEmpty &&
            msg.sender!.username == currentUsername);
    final canDelete = isMe;

    showModalBottomSheet(
      context: context,
      backgroundColor: context.colors.bgSurface,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(16)),
      ),
      builder: (ctx) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            ListTile(
              leading: const Icon(Icons.reply_rounded, color: Colors.blueAccent),
              title: const Text('답장하기'),
              onTap: () {
                Navigator.pop(ctx);
                setState(() => _replyTarget = msg);
              },
            ),
            ListTile(
              leading: const Icon(Icons.content_copy_rounded),
              title: const Text('텍스트 복사'),
              onTap: () {
                Navigator.pop(ctx);
                final text = msg.content.isNotEmpty
                    ? msg.content
                    : (msg.fileName.isNotEmpty ? msg.fileName : msg.fileUrl);
                if (text.isNotEmpty) {
                  Clipboard.setData(ClipboardData(text: text));
                  ScaffoldMessenger.of(context).showSnackBar(
                    const SnackBar(
                      content: Text('클립보드에 복사되었습니다.'),
                      duration: Duration(seconds: 1),
                      behavior: SnackBarBehavior.floating,
                    ),
                  );
                }
              },
            ),
            ListTile(
              leading: const Icon(Icons.forward_rounded, color: Colors.teal),
              title: const Text('다른 대화방으로 전달'),
              onTap: () {
                Navigator.pop(ctx);
                _showForwardRoomDialog(msg);
              },
            ),
            if (canDelete) ...[
              const Divider(height: 1),
              ListTile(
                leading: const Icon(Icons.delete_outline_rounded, color: Colors.redAccent),
                title: const Text('삭제하기', style: TextStyle(color: Colors.redAccent, fontWeight: FontWeight.w600)),
                onTap: () {
                  Navigator.pop(ctx);
                  _showDeleteConfirmDialog(msg);
                },
              ),
            ],
          ],
        ),
      ),
    );
  }

  // 🗑️ 메시지 삭제 확인 다이얼로그
  void _showDeleteConfirmDialog(ChatMessageModel msg) {
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: context.colors.bgSurface,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
        title: Text(
          '메시지 삭제',
          style: AppTextStyles.titleSm.copyWith(
            fontWeight: FontWeight.bold,
            color: context.colors.textPrimary,
          ),
        ),
        content: Text(
          '이 메시지를 삭제하시겠습니까?\n삭제된 메시지는 대화방 참여자 모두에게서 삭제되며 복구할 수 없습니다.',
          style: AppTextStyles.bodyMd.copyWith(
            color: context.colors.textSecond,
            height: 1.4,
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: Text(
              '취소',
              style: TextStyle(color: context.colors.textMuted),
            ),
          ),
          TextButton(
            onPressed: () async {
              Navigator.pop(ctx);
              try {
                await ref.read(chatRoomNotifierProvider(widget.roomId).notifier).deleteMessage(msg.id);
                if (mounted) {
                  ScaffoldMessenger.of(context).showSnackBar(
                    const SnackBar(
                      content: Text('메시지가 삭제되었습니다.'),
                      duration: Duration(seconds: 1),
                    ),
                  );
                }
              } catch (e) {
                if (mounted) {
                  ScaffoldMessenger.of(context).showSnackBar(
                    SnackBar(
                      content: Text('메시지 삭제에 실패했습니다: $e'),
                      backgroundColor: Colors.redAccent,
                    ),
                  );
                }
              }
            },
            child: const Text(
              '삭제',
              style: TextStyle(color: Colors.redAccent, fontWeight: FontWeight.bold),
            ),
          ),
        ],
      ),
    );
  }

  // 🔗 다른 대화방으로 메시지 전달 모달
  void _showForwardRoomDialog(ChatMessageModel msg) {
    final rooms = ref.read(chatRoomsProvider).valueOrNull ?? [];
    final otherRooms = rooms.where((r) => r.id != widget.roomId).toList();

    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: context.colors.bgSurface,
        title: const Text('전달할 대화방 선택', style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold)),
        content: SizedBox(
          width: double.maxFinite,
          height: 300,
          child: otherRooms.isEmpty
            ? const Center(child: Text('전달 가능한 다른 대화방이 없습니다.'))
            : ListView.separated(
                itemCount: otherRooms.length,
                separatorBuilder: (_, __) => const Divider(height: 1),
                itemBuilder: (c, idx) {
                  final room = otherRooms[idx];
                  final currentUserId = ref.read(currentUserProvider).valueOrNull?.pk ?? 0;
                  return ListTile(
                    leading: CircleAvatar(
                      backgroundColor: context.colors.accentWork.withAlpha(30),
                      child: Icon(
                        room.roomType == ChatRoomType.channel ? Icons.tag_rounded : Icons.person_rounded,
                        color: context.colors.accentWork,
                        size: 18,
                      ),
                    ),
                    title: Text(room.getDisplayName(currentUserId), style: const TextStyle(fontSize: 14)),
                    onTap: () async {
                      Navigator.pop(ctx);
                      try {
                        final repo = ref.read(chatRepositoryProvider);
                        final isRichCard = msg.messageType == ChatMessageType.issue ||
                            msg.messageType == ChatMessageType.meeting ||
                            msg.messageType == ChatMessageType.approval;
                        final forwardType = isRichCard ? msg.messageType.name : 'text';
                        String forwardContent = msg.content;
                        if (msg.hasFile && msg.fileUrl.isNotEmpty) {
                          final fileInfo = '📎 ${msg.fileName.isNotEmpty ? msg.fileName : "첨부파일"}\n${msg.fileUrl}';
                          forwardContent = forwardContent.isNotEmpty
                              ? '$forwardContent\n$fileInfo'
                              : fileInfo;
                        } else if (forwardContent.isEmpty) {
                          forwardContent = msg.refTitle.isNotEmpty ? msg.refTitle : '전달된 메시지';
                        }

                        await repo.sendTextMessage(
                          roomId: room.id,
                          content: forwardContent,
                          messageType: forwardType,
                          refId: msg.refId,
                          refTitle: msg.refTitle,
                          refSub: msg.refSub,
                        );
                        ref.invalidate(chatRoomsProvider);
                        if (mounted) {
                          ScaffoldMessenger.of(context).showSnackBar(
                            SnackBar(content: Text('${room.getDisplayName(currentUserId)} 방으로 전달했습니다.')),
                          );
                        }
                      } catch (e) {
                        if (mounted) {
                          ScaffoldMessenger.of(context).showSnackBar(
                            SnackBar(
                              content: Text('전달 실패: $e'),
                              backgroundColor: Colors.redAccent,
                            ),
                          );
                        }
                      }
                    },
                  );
                },
              ),
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('취소')),
        ],
      ),
    );
  }

  // 👥 참여 멤버 목록 바텀시트
  void _showMembersSheet(ChatRoomModel? room, int currentUserId) {
    final members = room?.members ?? [];
    final isChannel = room?.roomType == ChatRoomType.channel;

    showModalBottomSheet(
      context: context,
      backgroundColor: context.colors.bgSurface,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(16)),
      ),
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.symmetric(vertical: 12),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              // ── 헤더 ─────────────────────────────────────────────
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 8),
                child: Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Row(
                      children: [
                        Icon(
                          isChannel ? Icons.group_rounded : Icons.people_alt_rounded,
                          color: context.colors.accentWork,
                          size: 20,
                        ),
                        const SizedBox(width: 8),
                        Text(
                          isChannel ? '채널 참여 멤버' : '대화방 참여자',
                          style: AppTextStyles.titleSm.copyWith(
                            fontWeight: FontWeight.bold,
                            color: context.colors.textPrimary,
                          ),
                        ),
                        const SizedBox(width: 6),
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                          decoration: BoxDecoration(
                            color: context.colors.accentWork.withAlpha(30),
                            borderRadius: BorderRadius.circular(10),
                          ),
                          child: Text(
                            '${members.length}명',
                            style: TextStyle(
                              fontSize: 11,
                              fontWeight: FontWeight.bold,
                              color: context.colors.accentWork,
                            ),
                          ),
                        ),
                      ],
                    ),
                    IconButton(
                      icon: const Icon(Icons.close_rounded, size: 20),
                      onPressed: () => Navigator.pop(ctx),
                      visualDensity: VisualDensity.compact,
                    ),
                  ],
                ),
              ),
              const Divider(height: 1),

              // ── 멤버 리스트 ─────────────────────────────────────────
              if (members.isEmpty)
                Padding(
                  padding: const EdgeInsets.all(24.0),
                  child: Center(
                    child: Text(
                      '참여 멤버 정보를 불러오는 중입니다.',
                      style: TextStyle(color: context.colors.textMuted),
                    ),
                  ),
                )
              else
                Flexible(
                  child: ListView.separated(
                    shrinkWrap: true,
                    itemCount: members.length,
                    separatorBuilder: (_, __) => Divider(color: context.colors.border, height: 1, indent: 64),
                    itemBuilder: (context, index) {
                      final member = members[index];
                      final isMe = member.pk == currentUserId;
                      final displayName = member.name.isNotEmpty
                          ? '${member.name} (${member.username})'
                          : member.username;

                      final memberNameLabel = member.name.isNotEmpty
                          ? member.name
                          : member.username;
                      return ListTile(
                        leading: CircleAvatar(
                          radius: 18,
                          backgroundColor: isMe
                              ? context.colors.accentWork.withAlpha(40)
                              : context.colors.accentCorp.withAlpha(40),
                          child: Text(
                            memberNameLabel.isNotEmpty
                                ? memberNameLabel.substring(0, 1).toUpperCase()
                                : '?',
                            style: TextStyle(
                              fontSize: 13,
                              fontWeight: FontWeight.bold,
                              color: isMe ? context.colors.accentWork : context.colors.accentCorp,
                            ),
                          ),
                        ),
                        title: Row(
                          children: [
                            Flexible(
                              child: Text(
                                displayName,
                                style: TextStyle(
                                  fontSize: 14,
                                  fontWeight: isMe ? FontWeight.bold : FontWeight.w500,
                                  color: context.colors.textPrimary,
                                ),
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                              ),
                            ),
                            if (isMe) ...[
                              const SizedBox(width: 6),
                              Container(
                                padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 1.5),
                                decoration: BoxDecoration(
                                  color: Colors.blueAccent.withAlpha(30),
                                  borderRadius: BorderRadius.circular(4),
                                ),
                                child: const Text(
                                  '나',
                                  style: TextStyle(fontSize: 10, color: Colors.blueAccent, fontWeight: FontWeight.bold),
                                ),
                              ),
                            ],
                          ],
                        ),
                        subtitle: member.email != null && member.email!.isNotEmpty
                            ? Text(
                                member.email!,
                                style: TextStyle(fontSize: 11.5, color: context.colors.textMuted),
                              )
                            : null,
                        trailing: (!isMe)
                            ? IconButton(
                                icon: const Icon(Icons.chat_outlined, size: 18),
                                color: context.colors.accentWork,
                                tooltip: '1:1 대화하기',
                                onPressed: () async {
                                  Navigator.pop(ctx);
                                  try {
                                    final newRoom = await ref.read(chatRepositoryProvider).getOrCreateDm(member.pk);
                                    ref.invalidate(chatRoomsProvider);
                                    if (!mounted) return;
                                    this.context.push('/chat/${newRoom.id}', extra: newRoom);
                                  } catch (e) {
                                    if (!mounted) return;
                                    ScaffoldMessenger.of(this.context).showSnackBar(
                                      SnackBar(content: Text('대화방 생성 실패: $e')),
                                    );
                                  }
                                },
                              )
                            : null,
                      );
                    },
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }

  void _showLeaveRoomDialog(BuildContext context, String roomTitle) {
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('대화방 나가기'),
        content: Text(
          "'$roomTitle' 대화방을 나가시겠습니까?\n\n(대화 목록에서 숨겨지며, 상대방이 메시지를 보내거나 다시 대화를 걸면 목록에 다시 나타납니다.)",
          style: const TextStyle(fontSize: 14),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('취소'),
          ),
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: Colors.redAccent,
              foregroundColor: Colors.white,
            ),
            onPressed: () async {
              Navigator.pop(ctx);
              try {
                await ref.read(chatRepositoryProvider).leaveRoom(widget.roomId);
                ref.invalidate(chatRoomsProvider);
                ref.invalidate(totalUnreadChatCountProvider);
                if (!mounted || !context.mounted) return;
                context.pop();
                ScaffoldMessenger.of(context).showSnackBar(
                  const SnackBar(content: Text('대화방을 나갔습니다.')),
                );
              } catch (e) {
                if (!mounted || !context.mounted) return;
                ScaffoldMessenger.of(context).showSnackBar(
                  SnackBar(content: Text('대화방 나가기 실패: $e')),
                );
              }
            },
            child: const Text('나가기'),
          ),
        ],
      ),
    );
  }

  Widget _buildReplyTargetBar(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
      color: context.isDarkMode ? const Color(0xFF1E2230) : const Color(0xFFF1F5F9),
      child: Row(
        children: [
          const Icon(Icons.reply_rounded, size: 16, color: Colors.blueAccent),
          const SizedBox(width: 8),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  '${(_replyTarget!.sender?.name.isNotEmpty == true ? _replyTarget!.sender!.name : _replyTarget!.sender?.username) ?? "상대방"}님에게 답장',
                  style: const TextStyle(fontSize: 11, fontWeight: FontWeight.bold, color: Colors.blueAccent),
                ),
                Text(
                  _replyTarget!.content.isNotEmpty ? _replyTarget!.content : (_replyTarget!.fileName.isNotEmpty ? _replyTarget!.fileName : '첨부 내용'),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 11, color: context.colors.textMuted),
                ),
              ],
            ),
          ),
          IconButton(
            icon: const Icon(Icons.close_rounded, size: 18),
            onPressed: () => setState(() => _replyTarget = null),
            visualDensity: VisualDensity.compact,
            padding: EdgeInsets.zero,
            constraints: const BoxConstraints(),
          ),
        ],
      ),
    );
  }

  Widget _buildMessageItem(BuildContext context, ChatMessageModel msg, bool isMe, bool showSender) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: Column(
        crossAxisAlignment: isMe ? CrossAxisAlignment.end : CrossAxisAlignment.start,
        children: [
          if (showSender && msg.sender != null)
            Padding(
              padding: const EdgeInsets.only(left: 4, bottom: 4),
              child: Text(
                msg.sender!.name.isNotEmpty
                    ? msg.sender!.name
                    : msg.sender!.username,
                style: AppTextStyles.caption.copyWith(
                  fontWeight: FontWeight.bold,
                  color: context.colors.textSecond,
                ),
              ),
            ),
          Row(
            mainAxisAlignment: isMe ? MainAxisAlignment.end : MainAxisAlignment.start,
            crossAxisAlignment: CrossAxisAlignment.end,
            children: [
              if (isMe) ...[
                Column(
                  crossAxisAlignment: CrossAxisAlignment.end,
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    if (!msg.isDeleted && msg.unreadCount > 0)
                      Padding(
                        padding: const EdgeInsets.only(bottom: 2),
                        child: Text(
                          '${msg.unreadCount}',
                          style: const TextStyle(
                            fontSize: 10,
                            fontWeight: FontWeight.bold,
                            color: Color(0xFFEAB308), // 카카오톡 스타일 옐로우
                          ),
                        ),
                      ),
                    Text(
                      _formatTime(msg.created),
                      style: TextStyle(fontSize: 10, color: context.colors.textMuted),
                    ),
                  ],
                ),
                const SizedBox(width: 6),
              ],
              Flexible(
                child: GestureDetector(
                  // 🎯 카카오톡 스타일 더블탭 시 답장 모드 진입 (삭제된 메시지는 제외)
                  onDoubleTap: msg.isDeleted ? null : () => setState(() => _replyTarget = msg),
                  // 🎯 롱프레스 시 복사 / 전달 / 답장 바텀시트 (삭제된 메시지는 제외)
                  onLongPress: msg.isDeleted ? null : () => _showMessageActionMenu(msg),
                  child: Container(
                    padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                    decoration: BoxDecoration(
                      color: msg.isDeleted
                          ? (context.isDarkMode ? Colors.white.withAlpha(12) : Colors.black.withAlpha(8))
                          : (isMe
                              ? (context.isDarkMode
                                  ? const Color(0xFF2B3A55) // 다크: 슬레이트 네이비
                                  : const Color(0xFFE2EEFC)) // 라이트: 소프트 파스텔 연청색
                              : context.colors.bgCard),
                      borderRadius: BorderRadius.only(
                        topLeft: const Radius.circular(14),
                        topRight: const Radius.circular(14),
                        bottomLeft: Radius.circular(isMe ? 14 : 2),
                        bottomRight: Radius.circular(isMe ? 2 : 14),
                      ),
                      border: _highlightedMessageId == msg.id
                          ? Border.all(color: Colors.amber, width: 2)
                          : (msg.isDeleted
                              ? Border.all(
                                  color: context.isDarkMode ? Colors.white12 : Colors.black12,
                                  width: 0.8,
                                )
                              : (isMe
                                  ? (context.isDarkMode
                                      ? Border.all(color: const Color(0xFF3D4F72), width: 0.8)
                                      : Border.all(color: const Color(0xFFC7DEFA), width: 0.8))
                                  : Border.all(color: context.colors.border, width: 0.8))),
                      boxShadow: [
                        if (_highlightedMessageId == msg.id)
                          BoxShadow(
                            color: Colors.amber.withAlpha(140),
                            blurRadius: 8,
                            spreadRadius: 2,
                          )
                        else
                          BoxShadow(
                            color: Colors.black.withAlpha(isMe ? 6 : 8),
                            blurRadius: 3,
                            offset: const Offset(0, 1),
                          ),
                      ],
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        // ↩️ 답장 원본 인용 프리뷰 박스 (탭 시 원본 메시지로 이동)
                        if (msg.replyToDetail != null && !msg.isDeleted) ...[
                          GestureDetector(
                            onTap: () => _jumpToTargetMessage(msg.replyToDetail!.id),
                            child: Container(
                              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                              margin: const EdgeInsets.only(bottom: 6),
                              decoration: BoxDecoration(
                                color: isMe
                                    ? (context.isDarkMode ? Colors.black26 : Colors.white.withAlpha(180))
                                    : (context.isDarkMode ? Colors.white10 : Colors.black.withAlpha(12)),
                                borderRadius: BorderRadius.circular(4),
                                border: Border(
                                  left: BorderSide(color: isMe ? Colors.blueAccent : context.colors.accentWork, width: 3),
                                ),
                              ),
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    msg.replyToDetail!.senderName,
                                    style: TextStyle(
                                      fontSize: 10.5,
                                      fontWeight: FontWeight.bold,
                                      color: isMe ? (context.isDarkMode ? Colors.lightBlueAccent : const Color(0xFF1D4ED8)) : context.colors.accentWork,
                                    ),
                                  ),
                                  Text(
                                    msg.replyToDetail!.content,
                                    maxLines: 1,
                                    overflow: TextOverflow.ellipsis,
                                    style: TextStyle(
                                      fontSize: 10.5,
                                      color: context.isDarkMode ? Colors.white70 : Colors.black87,
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ),
                        ],
                        _buildMessageContent(context, msg, isMe),
                      ],
                    ),
                  ),
                ),
              ),
              if (!isMe) ...[
                const SizedBox(width: 6),
                Text(
                  _formatTime(msg.created),
                  style: TextStyle(fontSize: 10, color: context.colors.textMuted),
                ),
              ],
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildMessageContent(BuildContext context, ChatMessageModel msg, bool isMe) {
    // 🚫 삭제된 메시지 렌더링
    if (msg.isDeleted) {
      return Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(
            Icons.block_rounded,
            size: 14,
            color: context.colors.textMuted,
          ),
          const SizedBox(width: 6),
          Text(
            '삭제된 메시지입니다.',
            style: TextStyle(
              fontSize: 13,
              fontStyle: FontStyle.italic,
              color: context.colors.textMuted,
            ),
          ),
        ],
      );
    }

    final myTextColor = context.isDarkMode ? Colors.white : const Color(0xFF0F2E5C);
    final mySubTextColor = context.isDarkMode ? Colors.white.withAlpha(200) : const Color(0xFF3B629B);

    // 📷 이미지 메시지 렌더링
    if (msg.messageType == ChatMessageType.image && msg.file != null) {
      final imgUrl = msg.fileUrl;
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: [
          ClipRRect(
            borderRadius: BorderRadius.circular(8),
            child: CachedNetworkImage(
              imageUrl: imgUrl,
              width: 200,
              fit: BoxFit.cover,
              placeholder: (_, __) => Container(
                height: 140,
                width: 200,
                color: Colors.black12,
                child: const Center(child: CircularProgressIndicator(strokeWidth: 2)),
              ),
              errorWidget: (_, __, ___) => const Icon(Icons.broken_image_rounded, size: 48),
            ),
          ),
          if (msg.content.isNotEmpty) ...[
            const SizedBox(height: 6),
            Text(
              msg.content,
              style: TextStyle(
                color: isMe
                    ? myTextColor
                    : (context.isDarkMode ? Colors.white : const Color(0xFF1E293B)),
                fontSize: 13.5,
                height: 1.35,
              ),
            ),
          ],
        ],
      );
    }

    // 📎 일반 파일 / 도면 첨부 렌더링
    if (msg.messageType == ChatMessageType.file) {
      final rawFileUrl = msg.fileUrl.trim();
      final resolvedFileUrl = rawFileUrl.startsWith('/')
          ? '$appBaseUrl$rawFileUrl'
          : rawFileUrl;
      return InkWell(
        onTap: () async {
          if (resolvedFileUrl.isEmpty) return;
          final uri = Uri.tryParse(resolvedFileUrl);
          if (!isAllowedExternalUri(uri)) {
            if (mounted) {
              ScaffoldMessenger.of(context).showSnackBar(
                const SnackBar(content: Text('허용되지 않은 첨부파일 URL 형식입니다.')),
              );
            }
            return;
          }
          try {
            await launchSafeExternalUri(uri);
          } catch (_) {}
        },
        onLongPress: () => _showMessageActionMenu(msg),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: [
            Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(Icons.insert_drive_file_rounded, size: 24, color: isMe ? myTextColor : context.colors.accentWork),
                const SizedBox(width: 8),
                Flexible(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        msg.fileName.isNotEmpty ? msg.fileName : '첨부파일',
                        style: TextStyle(fontWeight: FontWeight.bold, fontSize: 12.5, color: isMe ? myTextColor : context.colors.textPrimary),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                      ),
                      if (msg.fileSize > 0)
                        Text(
                          '${(msg.fileSize / 1024).toStringAsFixed(1)} KB',
                          style: TextStyle(fontSize: 10, color: isMe ? mySubTextColor : context.colors.textMuted),
                        ),
                    ],
                  ),
                ),
              ],
            ),
            if (msg.content.isNotEmpty) ...[
              const SizedBox(height: 6),
              Text(
                msg.content,
                style: TextStyle(
                  color: isMe
                      ? myTextColor
                      : (context.isDarkMode ? Colors.white : const Color(0xFF1E293B)),
                  fontSize: 13.5,
                  height: 1.35,
                ),
              ),
            ],
          ],
        ),
      );
    }

    // 📋 IBS 리치 링크 카드 렌더링 (탭 시 해당 업무/회의/결재 상세로 이동)
    if (msg.messageType == ChatMessageType.issue ||
        msg.messageType == ChatMessageType.meeting ||
        msg.messageType == ChatMessageType.approval) {
      return InkWell(
        onTap: (msg.refId != null && msg.refId! > 0)
            ? () {
                switch (msg.messageType) {
                  case ChatMessageType.issue:
                    context.push('/work/issues/${msg.refId}');
                    break;
                  case ChatMessageType.meeting:
                    context.push('/work/meetings/${msg.refId}');
                    break;
                  case ChatMessageType.approval:
                    context.push('/approval/${msg.refId}');
                    break;
                  default:
                    break;
                }
              }
            : null,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(
                  msg.messageType == ChatMessageType.issue
                      ? Icons.task_alt_rounded
                      : (msg.messageType == ChatMessageType.meeting
                          ? Icons.event_note_rounded
                          : Icons.fact_check_rounded),
                  size: 16,
                  color: isMe ? myTextColor : context.colors.accentWork,
                ),
                const SizedBox(width: 6),
                Flexible(
                  child: Text(
                    msg.refTitle.isNotEmpty ? msg.refTitle : msg.content,
                    style: TextStyle(
                      color: isMe ? myTextColor : context.colors.textPrimary,
                      fontWeight: FontWeight.bold,
                      fontSize: 13,
                    ),
                  ),
                ),
                if (msg.refId != null && msg.refId! > 0) ...[
                  const SizedBox(width: 4),
                  Icon(
                    Icons.open_in_new_rounded,
                    size: 13,
                    color: isMe ? mySubTextColor : context.colors.textMuted,
                  ),
                ],
              ],
            ),
            if (msg.refSub.isNotEmpty) ...[
              const SizedBox(height: 4),
              Text(
                msg.refSub,
                style: TextStyle(
                  color: isMe ? mySubTextColor : context.colors.textMuted,
                  fontSize: 11,
                ),
              ),
            ],
          ],
        ),
      );
    }

    // 일반 텍스트
    return Text(
      msg.content,
      style: TextStyle(
        color: isMe
            ? myTextColor
            : (context.isDarkMode ? Colors.white : const Color(0xFF1E293B)),
        fontSize: 14,
        height: 1.35,
      ),
    );
  }

  Widget _buildInputBar(BuildContext context) {
    return Container(
      color: context.colors.bgSurface,
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 8),
      child: SafeArea(
        top: false,
        child: Row(
          children: [
            IconButton(
              icon: Icon(Icons.add_circle_outline_rounded, color: context.colors.accentWork, size: 26),
              onPressed: _showAttachmentSheet,
            ),
            Expanded(
              child: Container(
                decoration: BoxDecoration(
                  color: context.colors.bgCard,
                  borderRadius: BorderRadius.circular(20),
                  border: Border.all(color: context.colors.border, width: 0.8),
                ),
                padding: const EdgeInsets.symmetric(horizontal: 14),
                child: TextField(
                  controller: _textController,
                  minLines: 1,
                  maxLines: 4,
                  textInputAction: TextInputAction.send,
                  onSubmitted: (_) => _onSend(),
                  style: AppTextStyles.bodySm.copyWith(color: context.colors.textPrimary),
                  decoration: InputDecoration(
                    hintText: _replyTarget != null ? '답장 입력 중...' : '메시지를 입력하세요...',
                    hintStyle: TextStyle(color: context.colors.textMuted, fontSize: 13),
                    border: InputBorder.none,
                    isDense: true,
                    contentPadding: const EdgeInsets.symmetric(vertical: 10),
                  ),
                ),
              ),
            ),
            const SizedBox(width: 6),
            IconButton(
              icon: Icon(Icons.send_rounded, color: context.colors.accentWork, size: 24),
              onPressed: _onSend,
            ),
          ],
        ),
      ),
    );
  }

  String _formatTime(DateTime time) {
    final local = time.toLocal();
    return DateFormat('a h:mm', 'ko').format(local);
  }
}
