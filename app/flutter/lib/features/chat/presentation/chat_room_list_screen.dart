import 'dart:async';
import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:intl/intl.dart';
import '../../../../core/constants/app_text_styles.dart';
import '../../../../core/providers/auth_provider.dart';
import '../../../../core/theme/app_colors_extension.dart';
import '../../../../core/widgets/error_view.dart';
import '../../../../core/widgets/loading_shimmer.dart';
import '../data/chat_repository.dart';
import '../data/models/chat_model.dart';
import '../providers/chat_provider.dart';
import 'widgets/user_select_sheet.dart';

/// 메신저 대화방 목록 화면
class ChatRoomListScreen extends ConsumerStatefulWidget {
  const ChatRoomListScreen({super.key});

  @override
  ConsumerState<ChatRoomListScreen> createState() => _ChatRoomListScreenState();
}

class _ChatRoomListScreenState extends ConsumerState<ChatRoomListScreen>
    with SingleTickerProviderStateMixin {
  late TabController _tabController;

  // 🔍 전역 통합 검색 상태
  bool _isSearching = false;
  final _searchController = TextEditingController();
  List<ChatMessageModel> _searchMessageResults = [];
  bool _isSearchingMessages = false;
  bool _searchError = false;
  Timer? _searchDebounce;
  int _searchSeq = 0;

  @override
  void initState() {
    super.initState();
    _tabController = TabController(length: 2, vsync: this);
  }

  @override
  void dispose() {
    _searchDebounce?.cancel();
    _searchController.dispose();
    _tabController.dispose();
    super.dispose();
  }

  void _onSearchQueryChanged(String query) {
    _searchDebounce?.cancel();
    final q = query.trim();
    final seq = ++_searchSeq;
    if (q.isEmpty) {
      setState(() {
        _searchMessageResults = [];
        _isSearchingMessages = false;
        _searchError = false;
      });
      return;
    }
    // 입력 즉시 로딩 상태 표시 (결과 영역/지우기 버튼 갱신 포함)
    setState(() {
      _isSearchingMessages = true;
      _searchError = false;
    });

    _searchDebounce = Timer(const Duration(milliseconds: 350), () async {
      try {
        final repo = ref.read(chatRepositoryProvider);
        final res = await repo.searchMessages(query: q, page: 1, pageSize: 30);
        // 늦게 도착한 이전 검색어의 응답이 최신 결과를 덮어쓰지 않도록 무시
        if (!mounted || seq != _searchSeq) return;
        setState(() {
          _searchMessageResults = res['results'] as List<ChatMessageModel>;
          _isSearchingMessages = false;
          _searchError = false;
        });
      } catch (_) {
        if (!mounted || seq != _searchSeq) return;
        setState(() {
          _searchMessageResults = [];
          _isSearchingMessages = false;
          _searchError = true;
        });
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final chatRoomsAsync = ref.watch(chatRoomsProvider);
    final currentUser = ref.watch(currentUserProvider).valueOrNull;
    final currentUserId = currentUser?.pk ?? 0;

    return Scaffold(
      backgroundColor: context.colors.bgPrimary,
      appBar: _isSearching
          ? AppBar(
              backgroundColor: context.colors.bgSurface,
              elevation: 0,
              leading: IconButton(
                icon: Icon(Icons.arrow_back_rounded, color: context.colors.textPrimary),
                onPressed: () {
                  _searchDebounce?.cancel();
                  _searchSeq++;
                  setState(() {
                    _isSearching = false;
                    _searchController.clear();
                    _searchMessageResults = [];
                    _isSearchingMessages = false;
                    _searchError = false;
                  });
                },
              ),
              title: TextField(
                controller: _searchController,
                autofocus: true,
                onChanged: _onSearchQueryChanged,
                decoration: InputDecoration(
                  hintText: '대화방, 참여자, 메시지 검색...',
                  hintStyle: AppTextStyles.bodyMd.copyWith(color: context.colors.textMuted),
                  border: InputBorder.none,
                ),
                style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
              ),
              actions: [
                if (_searchController.text.isNotEmpty)
                  IconButton(
                    icon: Icon(Icons.close_rounded, color: context.colors.textMuted, size: 20),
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
                onPressed: () => context.canPop() ? context.pop() : context.go('/'),
              ),
              title: Text(
                '실시간 메신저',
                style: AppTextStyles.titleMd.copyWith(
                  fontWeight: FontWeight.bold,
                  color: context.colors.textPrimary,
                ),
              ),
              actions: [
                IconButton(
                  icon: Icon(Icons.search_rounded, color: context.colors.textPrimary, size: 24),
                  tooltip: '통합 검색',
                  onPressed: () => setState(() => _isSearching = true),
                ),
                IconButton(
                  icon: Icon(Icons.person_add_alt_1_rounded, color: context.colors.accentWork, size: 22),
                  tooltip: '새 대화 상대 선택',
                  onPressed: () => UserSelectSheet.show(context),
                ),
              ],
              bottom: PreferredSize(
                preferredSize: const Size.fromHeight(48),
                child: Container(
                  decoration: BoxDecoration(
                    border: Border(bottom: BorderSide(color: context.colors.border, width: 0.8)),
                  ),
                  child: Builder(
                    builder: (context) {
                      final rooms = chatRoomsAsync.valueOrNull ?? [];
                      final channelUnread = rooms
                          .where((r) => r.roomType == ChatRoomType.channel)
                          .fold<int>(0, (sum, r) => sum + r.unreadCount);
                      final directUnread = rooms
                          .where((r) => r.roomType != ChatRoomType.channel)
                          .fold<int>(0, (sum, r) => sum + r.unreadCount);

                      return TabBar(
                        controller: _tabController,
                        indicatorColor: context.colors.accentWork,
                        indicatorWeight: 2.5,
                        labelColor: context.colors.accentWork,
                        unselectedLabelColor: context.colors.textMuted,
                        labelStyle: AppTextStyles.titleSm.copyWith(fontWeight: FontWeight.bold),
                        tabs: [
                          Tab(
                            child: Row(
                              mainAxisAlignment: MainAxisAlignment.center,
                              children: [
                                const Text('🏢 워크스페이스 채널'),
                                if (channelUnread > 0) ...[
                                  const SizedBox(width: 6),
                                  Container(
                                    padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                                    decoration: BoxDecoration(
                                      color: Colors.redAccent,
                                      borderRadius: BorderRadius.circular(10),
                                    ),
                                    child: Text(
                                      '$channelUnread',
                                      style: const TextStyle(
                                        fontSize: 10,
                                        fontWeight: FontWeight.bold,
                                        color: Colors.white,
                                      ),
                                    ),
                                  ),
                                ],
                              ],
                            ),
                          ),
                          Tab(
                            child: Row(
                              mainAxisAlignment: MainAxisAlignment.center,
                              children: [
                                const Text('🔒 1:1 다이렉트 (DM)'),
                                if (directUnread > 0) ...[
                                  const SizedBox(width: 6),
                                  Container(
                                    padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                                    decoration: BoxDecoration(
                                      color: Colors.redAccent,
                                      borderRadius: BorderRadius.circular(10),
                                    ),
                                    child: Text(
                                      '$directUnread',
                                      style: const TextStyle(
                                        fontSize: 10,
                                        fontWeight: FontWeight.bold,
                                        color: Colors.white,
                                      ),
                                    ),
                                  ),
                                ],
                              ],
                            ),
                          ),
                        ],
                      );
                    },
                  ),
                ),
              ),
            ),
      floatingActionButton: _isSearching
          ? null
          : FloatingActionButton.extended(
              onPressed: () => UserSelectSheet.show(context),
              backgroundColor: context.colors.accentWork,
              icon: const Icon(Icons.chat_bubble_outline_rounded, color: Colors.white, size: 18),
              label: const Text('1:1 대화 시작', style: TextStyle(color: Colors.white, fontWeight: FontWeight.bold)),
            ),
      body: _isSearching
          ? _buildGlobalSearchResults(context, chatRoomsAsync.valueOrNull ?? [], currentUserId)
          : RefreshIndicator(
              onRefresh: () async {
                try {
                  final _ = await ref.refresh(chatRoomsProvider.future);
                } catch (_) {}
              },
              child: chatRoomsAsync.when(
                loading: () => const Padding(
                  padding: EdgeInsets.all(16),
                  child: LoadingShimmer(itemHeight: 76, itemCount: 5),
                ),
                error: (err, _) => ErrorView(
                  message: '대화방 목록을 불러오지 못했습니다.',
                  onRetry: () => ref.invalidate(chatRoomsProvider),
                ),
                data: (rooms) {
                  final channelRooms = rooms.where((r) => r.roomType == ChatRoomType.channel).toList();
            final directRooms = rooms.where((r) => r.roomType == ChatRoomType.direct || r.roomType == ChatRoomType.group).toList();
            final selfRoom = rooms.where((r) => r.roomType == ChatRoomType.self).firstOrNull;

            return TabBarView(
              controller: _tabController,
              children: [
                _buildRoomList(context, channelRooms, currentUserId, isChannel: true),
                _buildDirectTab(context, selfRoom, directRooms, currentUserId),
              ],
            );
          },
        ),
      ),
    );
  }

  void _openChatRoom(BuildContext context, String location, {Object? extra}) {
    context.push(location, extra: extra).then((_) {
      if (!mounted) return;
      ref.invalidate(chatRoomsProvider);
      ref.invalidate(totalUnreadChatCountProvider);
    });
  }

  Future<void> _enterSelfChat(BuildContext context, ChatRoomModel? selfRoom) async {
    if (selfRoom != null) {
      _openChatRoom(context, '/chat/${selfRoom.id}', extra: selfRoom);
      return;
    }

    try {
      final repository = ref.read(chatRepositoryProvider);
      final room = await repository.getOrCreateSelf();
      if (!context.mounted) return;
      _openChatRoom(context, '/chat/${room.id}', extra: room);
    } catch (_) {
      if (!context.mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('나와의 채팅방을 불러오지 못했습니다.')),
      );
    }
  }

  Widget _buildDirectTab(
    BuildContext context,
    ChatRoomModel? selfRoom,
    List<ChatRoomModel> directRooms,
    int currentUserId,
  ) {
    return ListView(
      padding: const EdgeInsets.symmetric(vertical: 8),
      children: [
        // ── 나와의 채팅 (최상단 고정 카드) ──────────────────────
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
          child: InkWell(
            borderRadius: BorderRadius.circular(12),
            onTap: () => _enterSelfChat(context, selfRoom),
            child: Container(
              padding: const EdgeInsets.all(12),
              decoration: BoxDecoration(
                color: Colors.blue.withAlpha(20),
                borderRadius: BorderRadius.circular(12),
                border: Border.all(color: Colors.blue.withAlpha(60), width: 1),
              ),
              child: Row(
                children: [
                  Container(
                    width: 44,
                    height: 44,
                    decoration: BoxDecoration(
                      color: Colors.blueAccent,
                      borderRadius: BorderRadius.circular(12),
                    ),
                    child: const Icon(
                      Icons.bookmark_added_rounded,
                      color: Colors.white,
                      size: 22,
                    ),
                  ),
                  const SizedBox(width: 14),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Text(
                              '나와의 채팅',
                              style: AppTextStyles.titleSm.copyWith(
                                fontWeight: FontWeight.bold,
                                color: context.colors.textPrimary,
                              ),
                            ),
                            const SizedBox(width: 6),
                            Container(
                              padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 1),
                              decoration: BoxDecoration(
                                color: Colors.blueAccent,
                                borderRadius: BorderRadius.circular(6),
                              ),
                              child: const Text(
                                '나',
                                style: TextStyle(
                                  fontSize: 10,
                                  fontWeight: FontWeight.bold,
                                  color: Colors.white,
                                ),
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 3),
                        Text(
                          selfRoom?.lastMessage?.content ?? '나만의 메모, 사진, 도면 파일을 보관해보세요',
                          style: AppTextStyles.bodySm.copyWith(color: context.colors.textMuted),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(width: 8),
                  Column(
                    crossAxisAlignment: CrossAxisAlignment.end,
                    children: [
                      if (selfRoom?.lastMessage != null)
                        Text(
                          _formatTime(selfRoom!.lastMessage!.created),
                          style: TextStyle(fontSize: 11, color: context.colors.textMuted),
                        ),
                      const SizedBox(height: 4),
                      const Icon(Icons.push_pin_rounded, size: 14, color: Colors.blueAccent),
                    ],
                  ),
                ],
              ),
            ),
          ),
        ),

        // ── 1:1 대화 섹션 타이틀 ─────────────────────────────
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
          child: Row(
            children: [
              Text(
                '1:1 대화',
                style: AppTextStyles.caption.copyWith(
                  fontWeight: FontWeight.bold,
                  color: context.colors.textMuted,
                ),
              ),
              const SizedBox(width: 8),
              Expanded(child: Divider(color: context.colors.border, height: 1)),
            ],
          ),
        ),

        // ── 일반 1:1 대화 목록 ──────────────────────────────
        if (directRooms.isEmpty)
          Padding(
            padding: const EdgeInsets.symmetric(vertical: 36, horizontal: 32),
            child: Column(
              children: [
                Icon(Icons.forum_outlined, size: 40, color: context.colors.textMuted.withAlpha(120)),
                const SizedBox(height: 10),
                Text(
                  '진행 중인 1:1 대화가 없습니다.',
                  style: AppTextStyles.bodyMd.copyWith(color: context.colors.textMuted),
                ),
                const SizedBox(height: 14),
                ElevatedButton.icon(
                  onPressed: () => UserSelectSheet.show(context),
                  icon: const Icon(Icons.person_add_alt_1_rounded, size: 18),
                  label: const Text('대화 상대 선택하기'),
                  style: ElevatedButton.styleFrom(
                    backgroundColor: context.colors.accentWork,
                    foregroundColor: Colors.white,
                    padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                  ),
                ),
              ],
            ),
          )
        else
          ...directRooms.map((room) {
            final displayName = room.getDisplayName(currentUserId);
            return Column(
              children: [
                InkWell(
                  onTap: () {
                    _openChatRoom(context, '/chat/${room.id}', extra: room);
                  },
                  onLongPress: () => _showLeaveRoomDialog(context, room, displayName),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
                    child: Row(
                      children: [
                        Container(
                          width: 46,
                          height: 46,
                          decoration: BoxDecoration(
                            color: context.colors.accentCorp.withAlpha(25),
                            borderRadius: BorderRadius.circular(12),
                            border: Border.all(color: context.colors.accentCorp.withAlpha(50)),
                          ),
                          child: Icon(Icons.person_rounded, color: context.colors.accentCorp, size: 22),
                        ),
                        const SizedBox(width: 14),
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                displayName,
                                style: AppTextStyles.titleSm.copyWith(
                                  fontWeight: FontWeight.bold,
                                  color: context.colors.textPrimary,
                                ),
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                              ),
                              const SizedBox(height: 4),
                              Text(
                                room.lastMessage?.content ?? '대화를 시작해보세요',
                                style: AppTextStyles.bodySm.copyWith(color: context.colors.textMuted),
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(width: 8),
                        Column(
                          crossAxisAlignment: CrossAxisAlignment.end,
                          children: [
                            Text(
                              _formatTime(room.lastMessage?.created ?? room.updated),
                              style: TextStyle(fontSize: 11, color: context.colors.textMuted),
                            ),
                            if (room.unreadCount > 0) ...[
                              const SizedBox(height: 4),
                              Container(
                                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                                decoration: BoxDecoration(
                                  color: Colors.redAccent,
                                  borderRadius: BorderRadius.circular(10),
                                ),
                                child: Text(
                                  '${room.unreadCount}',
                                  style: const TextStyle(fontSize: 10, fontWeight: FontWeight.bold, color: Colors.white),
                                ),
                              ),
                            ],
                          ],
                        ),
                      ],
                    ),
                  ),
                ),
                Divider(color: context.colors.border, height: 1, indent: 76),
              ],
            );
          }),
      ],
    );
  }

  Widget _buildRoomList(
    BuildContext context,
    List<ChatRoomModel> rooms,
    int currentUserId, {
    required bool isChannel,
  }) {
    if (rooms.isEmpty) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(32.0),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Icon(
                isChannel ? Icons.tag_rounded : Icons.forum_outlined,
                size: 48,
                color: context.colors.textMuted.withAlpha(120),
              ),
              const SizedBox(height: 12),
              Text(
                isChannel ? '참여 중인 워크스페이스 채널이 없습니다.' : '진행 중인 1:1 대화가 없습니다.',
                style: AppTextStyles.bodyMd.copyWith(color: context.colors.textMuted),
              ),
              if (!isChannel) ...[
                const SizedBox(height: 16),
                ElevatedButton.icon(
                  onPressed: () => UserSelectSheet.show(context),
                  icon: const Icon(Icons.person_add_alt_1_rounded, size: 18),
                  label: const Text('대화 상대 선택하기'),
                  style: ElevatedButton.styleFrom(
                    backgroundColor: context.colors.accentWork,
                    foregroundColor: Colors.white,
                    padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 10),
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                  ),
                ),
              ],
            ],
          ),
        ),
      );
    }

    return ListView.separated(
      padding: const EdgeInsets.symmetric(vertical: 8),
      itemCount: rooms.length,
      separatorBuilder: (_, __) => Divider(color: context.colors.border, height: 1, indent: 68),
      itemBuilder: (context, index) {
        final room = rooms[index];
        final displayName = room.getDisplayName(currentUserId);
        final lastMsg = room.lastMessage;

        return InkWell(
          onTap: () {
            _openChatRoom(context, '/chat/${room.id}', extra: room);
          },
          onLongPress: !isChannel
              ? () => _showLeaveRoomDialog(context, room, displayName)
              : null,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
            child: Row(
              children: [
                // ── 아바타 / 채널 아이콘 ──────────────────────────────
                Container(
                  width: 46,
                  height: 46,
                  decoration: BoxDecoration(
                    color: isChannel
                        ? context.colors.accentWork.withAlpha(25)
                        : context.colors.accentCorp.withAlpha(25),
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(
                      color: isChannel
                          ? context.colors.accentWork.withAlpha(50)
                          : context.colors.accentCorp.withAlpha(50),
                    ),
                  ),
                  child: Icon(
                    isChannel ? Icons.tag_rounded : Icons.person_rounded,
                    color: isChannel ? context.colors.accentWork : context.colors.accentCorp,
                    size: 22,
                  ),
                ),
                const SizedBox(width: 14),

                // ── 방 정보 및 최근 메시지 ─────────────────────────
                Expanded(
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
                                      fontWeight: FontWeight.bold,
                                      color: context.colors.textPrimary,
                                    ),
                                    maxLines: 1,
                                    overflow: TextOverflow.ellipsis,
                                  ),
                                ),
                                if (isChannel && room.memberCount > 0) ...[
                                  const SizedBox(width: 4),
                                  Text(
                                    '${room.memberCount}',
                                    style: TextStyle(fontSize: 12, color: context.colors.textMuted),
                                  ),
                                ],
                              ],
                            ),
                          ),
                          if (lastMsg != null)
                            Text(
                              _formatTime(lastMsg.created),
                              style: AppTextStyles.caption.copyWith(color: context.colors.textMuted),
                            ),
                        ],
                      ),
                      const SizedBox(height: 4),
                      Row(
                        children: [
                          Expanded(
                            child: Text(
                              lastMsg != null
                                  ? '${lastMsg.senderName}: ${lastMsg.content}'
                                  : (room.description.isNotEmpty ? room.description : '대화를 시작해보세요.'),
                              style: AppTextStyles.bodySm.copyWith(
                                color: room.unreadCount > 0
                                    ? context.colors.textPrimary
                                    : context.colors.textMuted,
                                fontWeight: room.unreadCount > 0 ? FontWeight.w600 : FontWeight.normal,
                              ),
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                            ),
                          ),
                          if (room.unreadCount > 0) ...[
                            const SizedBox(width: 8),
                            Container(
                              padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                              decoration: BoxDecoration(
                                color: Colors.redAccent,
                                borderRadius: BorderRadius.circular(10),
                              ),
                              child: Text(
                                '${room.unreadCount > 99 ? '99+' : room.unreadCount}',
                                style: const TextStyle(
                                  color: Colors.white,
                                  fontSize: 11,
                                  fontWeight: FontWeight.bold,
                                ),
                              ),
                            ),
                          ],
                        ],
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
        );
      },
    );
  }

  void _showLeaveRoomDialog(BuildContext context, ChatRoomModel room, String displayName) {
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('대화방 나가기'),
        content: Text(
          "'$displayName' 대화방을 나가시겠습니까?\n\n(대화 목록에서 숨겨지며, 상대방이 메시지를 보내거나 다시 대화를 걸면 목록에 다시 나타납니다.)",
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
                await ref.read(chatRepositoryProvider).leaveRoom(room.id);
                ref.invalidate(chatRoomsProvider);
                ref.invalidate(totalUnreadChatCountProvider);
                if (context.mounted) {
                  ScaffoldMessenger.of(context).showSnackBar(
                    const SnackBar(content: Text('대화방을 나갔습니다.')),
                  );
                }
              } catch (e) {
                if (context.mounted) {
                  ScaffoldMessenger.of(context).showSnackBar(
                    SnackBar(content: Text('대화방 나가기 실패: $e')),
                  );
                }
              }
            },
            child: const Text('나가기'),
          ),
        ],
      ),
    );
  }

  String _formatTime(DateTime time) {
    final now = DateTime.now();
    final localTime = time.toLocal();
    if (localTime.year == now.year && localTime.month == now.month && localTime.day == now.day) {
      return DateFormat('a h:mm', 'ko').format(localTime);
    }
    return DateFormat('M월 d일', 'ko').format(localTime);
  }

  // 🔍 전역 통합 검색 결과 UI (대화방 매칭 + 메시지 매칭)
  Widget _buildGlobalSearchResults(
    BuildContext context,
    List<ChatRoomModel> allRooms,
    int currentUserId,
  ) {
    final query = _searchController.text.trim();
    if (query.isEmpty) {
      return Center(
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            Icon(Icons.search_rounded, size: 48, color: context.colors.textMuted.withAlpha(120)),
            const SizedBox(height: 12),
            Text(
              '대화방, 참여자 또는 대화 내용/파일명을 검색해보세요.',
              style: AppTextStyles.bodyMd.copyWith(color: context.colors.textMuted),
            ),
          ],
        ),
      );
    }

    final queryLower = query.toLowerCase();
    // 1. 대화방 / 참여자 매칭
    final matchedRooms = allRooms.where((room) {
      final name = room.getDisplayName(currentUserId).toLowerCase();
      final desc = room.description.toLowerCase();
      final memberMatches = room.members.any((m) =>
          m.username.toLowerCase().contains(queryLower) ||
          m.name.toLowerCase().contains(queryLower) ||
          (m.fullName?.toLowerCase().contains(queryLower) ?? false));
      return name.contains(queryLower) || desc.contains(queryLower) || memberMatches;
    }).toList();

    return ListView(
      padding: const EdgeInsets.symmetric(vertical: 12),
      children: [
        // ── 1. 대화방 매칭 결과 ─────────────────────────
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
          child: Row(
            children: [
              Text(
                '대화방 / 참여자 (${matchedRooms.length})',
                style: AppTextStyles.titleSm.copyWith(
                  fontWeight: FontWeight.bold,
                  color: context.colors.textPrimary,
                ),
              ),
            ],
          ),
        ),
        if (matchedRooms.isEmpty)
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
            child: Text(
              '일치하는 대화방이 없습니다.',
              style: AppTextStyles.bodySm.copyWith(color: context.colors.textMuted),
            ),
          )
        else
          ...matchedRooms.map((room) {
            final displayName = room.getDisplayName(currentUserId);
            final isChannel = room.roomType == ChatRoomType.channel;

            return ListTile(
              contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
              leading: Container(
                width: 42,
                height: 42,
                decoration: BoxDecoration(
                  color: isChannel
                      ? context.colors.accentWork.withAlpha(25)
                      : context.colors.accentCorp.withAlpha(25),
                  borderRadius: BorderRadius.circular(10),
                ),
                child: Icon(
                  isChannel ? Icons.tag_rounded : Icons.person_rounded,
                  color: isChannel ? context.colors.accentWork : context.colors.accentCorp,
                  size: 20,
                ),
              ),
              title: Text(
                displayName,
                style: AppTextStyles.bodyMd.copyWith(
                  fontWeight: FontWeight.bold,
                  color: context.colors.textPrimary,
                ),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
              ),
              subtitle: Text(
                room.lastMessage?.content ?? (room.description.isNotEmpty ? room.description : '대화 기록 있음'),
                style: AppTextStyles.bodySm.copyWith(color: context.colors.textMuted),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
              ),
              onTap: () {
                _openChatRoom(context, '/chat/${room.id}', extra: room);
              },
            );
          }),

        const Padding(
          padding: EdgeInsets.symmetric(vertical: 8),
          child: Divider(height: 1),
        ),

        // ── 2. 메시지 / 파일 검색 결과 (영구 보존 데이터) ───────────
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
          child: Row(
            children: [
              Text(
                '대화 내용 / 파일 검색 (${_searchMessageResults.length})',
                style: AppTextStyles.titleSm.copyWith(
                  fontWeight: FontWeight.bold,
                  color: context.colors.textPrimary,
                ),
              ),
              if (_isSearchingMessages) ...[
                const SizedBox(width: 8),
                const SizedBox(
                  width: 14,
                  height: 14,
                  child: CircularProgressIndicator(strokeWidth: 2),
                ),
              ],
            ],
          ),
        ),

        if (!_isSearchingMessages && _searchError)
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
            child: Row(
              children: [
                Expanded(
                  child: Text(
                    '메시지 검색 중 오류가 발생했습니다.',
                    style: AppTextStyles.bodySm.copyWith(color: context.colors.error),
                  ),
                ),
                TextButton(
                  onPressed: () => _onSearchQueryChanged(_searchController.text),
                  child: const Text('재시도'),
                ),
              ],
            ),
          )
        else if (!_isSearchingMessages && _searchMessageResults.isEmpty)
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
            child: Text(
              '일치하는 메시지가 없습니다.',
              style: AppTextStyles.bodySm.copyWith(color: context.colors.textMuted),
            ),
          )
        else
          ..._searchMessageResults.map((msg) {
            final hasFile = msg.fileUrl.isNotEmpty || msg.hasFile;
            final isImg = msg.isImage;

            return ListTile(
              contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
              leading: Container(
                width: 40,
                height: 40,
                decoration: BoxDecoration(
                  color: hasFile ? Colors.amber.withAlpha(30) : Colors.blue.withAlpha(20),
                  borderRadius: BorderRadius.circular(8),
                ),
                child: Icon(
                  hasFile
                      ? (isImg ? Icons.image_rounded : Icons.insert_drive_file_rounded)
                      : Icons.chat_bubble_outline_rounded,
                  color: hasFile ? Colors.amber.shade800 : Colors.blueAccent,
                  size: 20,
                ),
              ),
              title: Row(
                children: [
                  Text(
                    msg.senderName,
                    style: AppTextStyles.bodySm.copyWith(
                      fontWeight: FontWeight.bold,
                      color: context.colors.textPrimary,
                    ),
                  ),
                  const SizedBox(width: 8),
                  Text(
                    _formatTime(msg.created),
                    style: TextStyle(fontSize: 11, color: context.colors.textMuted),
                  ),
                ],
              ),
              subtitle: Padding(
                padding: const EdgeInsets.only(top: 2),
                child: Text(
                  msg.content.isNotEmpty
                      ? msg.content
                      : (msg.fileName.isNotEmpty ? '📎 파일: ${msg.fileName}' : '메시지'),
                  style: AppTextStyles.bodySm.copyWith(color: context.colors.textPrimary),
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                ),
              ),
              onTap: () {
                // 해당 대화방으로 이동
                final room = allRooms.where((r) => r.id == msg.roomId).firstOrNull;
                _openChatRoom(context, '/chat/${msg.roomId}?messageId=${msg.id}', extra: room);
              },
            );
          }),
      ],
    );
  }
}
