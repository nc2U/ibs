import 'package:flutter/foundation.dart';
import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import '../providers/auth_provider.dart';
import '../providers/share_payload_provider.dart';
import '../../features/auth/views/login_page.dart';
import '../../features/dashboard/views/main_shell.dart';
import '../../features/dashboard/views/home_tab.dart';
import '../../features/issue/data/models/issue_model.dart';
import '../../features/issue/presentation/issue_detail_screen.dart';

import '../../features/meeting/data/models/meeting_model.dart';
import '../../features/meeting/presentation/meeting_detail_screen.dart';
import '../../features/meeting/presentation/meeting_form_screen.dart';

import '../../features/work/presentation/work_screen.dart';
import '../../features/issue/presentation/issue_form_screen.dart';
import '../../features/project/presentation/project_screen.dart';
import '../../features/channel/presentation/channel_tab.dart';
import '../../features/profile/presentation/profile_screen.dart';
import '../../features/docs/presentation/docs_screen.dart';
import '../../features/search/presentation/search_results_screen.dart';
import '../../features/approval/data/models/approval_model.dart';
import '../../features/approval/presentation/approval_main_screen.dart';
import '../../features/approval/presentation/approval_detail_screen.dart';
import '../../features/approval/presentation/approval_draft_screen.dart';
import '../../features/approval/presentation/official_letter_detail_screen.dart';
import '../../features/approval/presentation/inbound_letter_detail_screen.dart';
import '../../features/chat/data/models/chat_model.dart';
import '../../features/chat/presentation/chat_room_list_screen.dart';
import '../../features/chat/presentation/chat_room_screen.dart';
import '../../features/todo/presentation/todo_screen.dart';
import '../../features/hq/presentation/hq_ledger_screen.dart';

// ── Route 이름 상수 ─────────────────────────────────────────────────────────────
abstract class AppRoutes {
  static const splash       = '/splash';
  static const login        = '/login';
  static const home         = '/home';
  static const todo         = '/todo';
  static const work         = '/work';
  static const issues       = '/work/issues';
  static const issueDetail  = '/work/issues/:issueId';
  static const meetings     = '/work/meetings';
  static const meetingDetail = '/work/meetings/:meetingId';
  static const project      = '/project';
  static const approval     = '/approval';
  static const docs         = '/docs';
  static const search       = '/search';
  static const channel      = '/channel';
  static const chat         = '/chat';
  static const chatRoom     = '/chat/:roomId';
  static const profile      = '/profile';
  static const hq           = '/hq';
}

final rootNavigatorKey = GlobalKey<NavigatorState>(debugLabel: 'rootNavigatorKey');

class _RouterRefreshListenable extends ChangeNotifier {
  void refresh() => notifyListeners();
}

// ── 라우터 프로바이더 (단일 인스턴스 + refreshListenable) ─────────────────────────
final appRouterProvider = Provider<GoRouter>((ref) {
  final refreshListenable = _RouterRefreshListenable();
  String? pendingInitialLocation;

  ref.listen<AsyncValue<AuthState>>(authProvider, (_, __) {
    refreshListenable.refresh();
  });

  final router = GoRouter(
    navigatorKey: rootNavigatorKey,
    initialLocation: AppRoutes.home,
    refreshListenable: refreshListenable,
    debugLogDiagnostics: false,

    // ── 인증 가드 및 외부 파일 공유 딥링크 안전 처리 ─────────────────────────────
    redirect: (context, state) {
      final authAsync = ref.read(authProvider);
      final isLoading = authAsync.isLoading ||
          (authAsync.valueOrNull?.maybeWhen(
                loading: () => true,
                orElse: () => false,
              ) ??
              false);
      final isAuthenticated = authAsync.valueOrNull?.maybeWhen(
            authenticated: (_) => true,
            orElse: () => false,
          ) ??
          false;

      final uri = state.uri;
      final path = uri.path;

      // 외부 앱(시놀로지 드라이브, 카카오톡, 시스템 공유 등)에서 파일 공유 시 들어오는 file:/// 또는 /private/... 딥링크 가로채기
      final rawUriString = uri.toString();
      final isShareMediaScheme = uri.scheme.startsWith('sharemedia');
      final isExternalShareDeepLink = path.startsWith('/private') ||
          path.startsWith('/var') ||
          uri.scheme == 'file' ||
          isShareMediaScheme ||
          rawUriString.contains('/Documents/Inbox/');

      if (isExternalShareDeepLink) {
        // sharemedia* 스킴은 실제 파일/텍스트를 ReceiveSharingIntent 스트림이 전달하므로 빈 path 등록을 건너뛴다
        if (!isShareMediaScheme) {
          String filePath = '';
          try {
            if (uri.isScheme('file')) {
              filePath = uri.toFilePath(windows: false);
            }
          } catch (_) {}
          if (filePath.isEmpty) {
            filePath = path;
          }
          if (filePath.trim().isNotEmpty && filePath != '/') {
            if (kDebugMode) {
              debugPrint('📥 [AppRouter] External share deep link intercepted: $filePath (uri=$uri)');
            }
            Future.microtask(() {
              ref.read(pendingSharePayloadProvider.notifier).setFromPath(filePath);
            });
          }
        }
        if (isLoading) {
          return state.matchedLocation == AppRoutes.splash ? null : AppRoutes.splash;
        }
        return isAuthenticated
            ? (state.matchedLocation.isNotEmpty &&
                    state.matchedLocation != AppRoutes.login &&
                    state.matchedLocation != AppRoutes.splash
                ? state.matchedLocation
                : AppRoutes.home)
            : AppRoutes.login;
      }

      if (isLoading) {
        if (state.matchedLocation != AppRoutes.splash &&
            state.matchedLocation != AppRoutes.login) {
          pendingInitialLocation ??= state.uri.toString();
        }
        return state.matchedLocation == AppRoutes.splash ? null : AppRoutes.splash;
      }

      final onLogin = state.matchedLocation == AppRoutes.login;
      final onSplash = state.matchedLocation == AppRoutes.splash;

      if (!isAuthenticated) {
        pendingInitialLocation = null;
        return onLogin ? null : AppRoutes.login;
      }

      if (onLogin || onSplash) {
        final target = pendingInitialLocation;
        pendingInitialLocation = null;
        if (target != null &&
            target.isNotEmpty &&
            target != AppRoutes.login &&
            target != AppRoutes.splash) {
          return target;
        }
        return AppRoutes.home;
      }
      return null;
    },

    routes: [
      // 초기 인증 로딩 스플래시 (Shell 밖)
      GoRoute(
        path: AppRoutes.splash,
        builder: (ctx, state) => const Scaffold(
          body: Center(child: CircularProgressIndicator()),
        ),
      ),

      // 로그인 (Shell 밖)
      GoRoute(
        path: AppRoutes.login,
        builder: (ctx, state) => const LoginPage(),
      ),

      // 내 설정 (Shell 밖 — 독립 AppBar 보유)
      GoRoute(
        path: AppRoutes.profile,
        builder: (ctx, state) => const ProfileScreen(),
      ),

      // 본사 관리 > 회계 조회 (Shell 밖 — 독립 AppBar 보유, 접근 권한은 화면 내부에서 hqAccessProvider로 검증)
      GoRoute(
        path: AppRoutes.hq,
        builder: (ctx, state) => const HqLedgerScreen(),
      ),

      // ── ShellRoute: 하단 탭바 유지 ─────────────────────────────────────────
      ShellRoute(
        builder: (ctx, state, child) => MainShell(child: child),
        routes: [
          // 홈
          GoRoute(
            path: AppRoutes.home,
            builder: (ctx, state) => const HomeTab(),
          ),

          // 업무 관리 탭
          GoRoute(
            path: AppRoutes.work,
            builder: (ctx, state) {
              final tab = state.uri.queryParameters['tab'];
              final initialIndex = (tab == '1' || tab == 'issues') ? 1 : 0;
              return WorkScreen(initialIndex: initialIndex);
            },
            routes: [
              GoRoute(
                path: 'issues',
                redirect: (ctx, state) => '${AppRoutes.work}?tab=1',
              ),
              GoRoute(
                path: 'issues/new',
                builder: (ctx, state) {
                  final meetingIdStr = state.uri.queryParameters['meeting_id'];
                  final meetingId =
                      meetingIdStr != null ? int.tryParse(meetingIdStr) : null;
                  final projectSlug = state.uri.queryParameters['project_slug'];
                  final subject = state.uri.queryParameters['subject'];
                  final description = state.uri.queryParameters['description'];

                  return IssueFormScreen(
                    initialMeetingId: meetingId,
                    initialProjectSlug: projectSlug,
                    initialSubject: subject,
                    initialDescription: description,
                  );
                },
              ),
              GoRoute(
                path: 'issues/:issueId',
                builder: (ctx, state) {
                  final id = int.tryParse(
                          state.pathParameters['issueId'] ?? '') ??
                      0;
                  return IssueDetailScreen(issueId: id);
                },
                routes: [
                  GoRoute(
                    path: 'edit',
                    builder: (ctx, state) {
                      final initialIssue = state.extra as IssueModel?;
                      return IssueFormScreen(initialIssue: initialIssue);
                    },
                  ),
                ],
              ),
              GoRoute(
                path: 'meetings',
                redirect: (ctx, state) => '${AppRoutes.work}?tab=0',
              ),
              GoRoute(
                path: 'meetings/new',
                builder: (ctx, state) => const MeetingFormScreen(),
              ),
              GoRoute(
                path: 'meetings/:meetingId',
                builder: (ctx, state) {
                  final id = int.tryParse(
                          state.pathParameters['meetingId'] ?? '') ??
                      0;
                  return MeetingDetailScreen(meetingId: id);
                },
                routes: [
                  GoRoute(
                    path: 'edit',
                    builder: (ctx, state) {
                      final initialMeeting = state.extra as MeetingModel?;
                      return MeetingFormScreen(
                        initialMeeting: initialMeeting,
                      );
                    },
                  ),
                ],
              ),
            ],
          ),

          // 프로젝트 관리 탭
          GoRoute(
            path: AppRoutes.project,
            builder: (ctx, state) => const ProjectScreen(),
          ),

          // 채널 탭 (소통 피드 + 전사 라운지 & 온보딩)
          GoRoute(
            path: AppRoutes.channel,
            builder: (ctx, state) {
              final sectionParam = state.uri.queryParameters['section'];
              final tabParam = state.uri.queryParameters['tab'];
              final initialSection = sectionParam != null
                  ? (int.tryParse(sectionParam) ?? 0)
                  : 0;
              final initialIndex = tabParam != null
                  ? (int.tryParse(tabParam) ?? 0)
                  : (state.extra as int? ?? 0);
              return ChannelTab(
                key: ValueKey('channel_${initialSection}_$initialIndex'),
                initialSection: initialSection,
                initialIndex: initialIndex,
              );
            },
          ),

          // 전자결재
          GoRoute(
            path: AppRoutes.approval,
            builder: (ctx, state) {
              final tab = state.uri.queryParameters['tab'];
              final initialTab = tab != null ? (int.tryParse(tab) ?? 0) : 0;
              return ApprovalMainScreen(initialTabIndex: initialTab);
            },
            routes: [
              GoRoute(
                path: 'draft',
                builder: (ctx, state) {
                  final editDoc = state.extra as ApprovalDocumentModel?;
                  return ApprovalDraftScreen(editDoc: editDoc);
                },
              ),
              GoRoute(
                path: 'letters/inbound/:letterId',
                builder: (ctx, state) {
                  final id = int.tryParse(state.pathParameters['letterId'] ?? '') ?? 0;
                  return InboundLetterDetailScreen(letterId: id);
                },
              ),
              GoRoute(
                path: 'letters/:letterId',
                builder: (ctx, state) {
                  final id = int.tryParse(state.pathParameters['letterId'] ?? '') ?? 0;
                  return OfficialLetterDetailScreen(letterId: id);
                },
              ),
              GoRoute(
                path: ':docId',
                builder: (ctx, state) {
                  final id = int.tryParse(state.pathParameters['docId'] ?? '') ?? 0;
                  return ApprovalDetailScreen(docId: id);
                },
              ),
            ],
          ),

          // 공용 문서 화면
          GoRoute(
            path: AppRoutes.docs,
            builder: (ctx, state) => const DocsScreen(),
          ),

          // 통합 검색 화면 (하단 탭바 유지)
          GoRoute(
            path: AppRoutes.search,
            builder: (ctx, state) {
              final q = state.uri.queryParameters['q'];
              return SearchResultsScreen(initialQuery: q);
            },
          ),

          // 할일 관리 화면
          GoRoute(
            path: AppRoutes.todo,
            builder: (ctx, state) => const TodoScreen(),
          ),

          // 메신저 대화방 목록
          GoRoute(
            path: AppRoutes.chat,
            builder: (ctx, state) => const ChatRoomListScreen(),
          ),

          // 개별 대화방 (채팅창)
          GoRoute(
            path: AppRoutes.chatRoom,
            builder: (ctx, state) {
              final roomId = int.tryParse(state.pathParameters['roomId'] ?? '') ?? 0;
              final initialRoom = state.extra as ChatRoomModel?;
              final initialMessageId = int.tryParse(state.uri.queryParameters['messageId'] ?? '');
              return ChatRoomScreen(
                roomId: roomId,
                initialRoom: initialRoom,
                initialMessageId: initialMessageId,
              );
            },
          ),
        ],
      ),
    ],

    errorBuilder: (ctx, state) {
      final isAuth = ref.read(isAuthenticatedProvider);
      return isAuth ? const MainShell(child: HomeTab()) : const LoginPage();
    },
  );

  ref.onDispose(() {
    router.dispose();
    refreshListenable.dispose();
  });

  return router;
});
