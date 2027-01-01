import 'dart:developer' as developer;
import 'dart:ui';
import 'package:flutter/foundation.dart';
import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:firebase_core/firebase_core.dart';
import 'package:firebase_crashlytics/firebase_crashlytics.dart';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:intl/date_symbol_data_local.dart';
import 'core/providers/theme_provider.dart';
import 'core/router/app_router.dart';
import 'core/services/fcm_service.dart';
import 'core/services/network_monitor.dart';
import 'core/theme/app_theme.dart';
import 'core/widgets/app_update_checker.dart';
import 'core/widgets/offline_banner.dart';
import 'core/widgets/share_intent_listener.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();

  // ── 전역 런타임 에러 바운더리 (Crash Shield & 로깅) ──────────────────────
  FlutterError.onError = (details) {
    FlutterError.presentError(details);
    if (!kIsWeb && Firebase.apps.isNotEmpty) {
      FirebaseCrashlytics.instance.recordFlutterFatalError(details);
    }
    _reportError('FlutterError', details.exception, details.stack, sendRemote: false);
  };

  PlatformDispatcher.instance.onError = (error, stack) {
    _reportError('PlatformDispatcher', error, stack, fatal: true);
    return true; // 에러 흡수 및 비정상 프로세스 강제 종료 방지
  };

  // 렌더링 파이프라인 오류 발생 시 회색 화면(Grey Screen) 대신 사용자 안내 UI 제공
  ErrorWidget.builder = (FlutterErrorDetails details) {
    return Directionality(
      textDirection: TextDirection.ltr,
      child: Material(
        color: Colors.transparent,
        child: Center(
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                const Icon(Icons.error_outline_rounded, color: Colors.amber, size: 40),
                const SizedBox(height: 12),
                const Text(
                  '화면 요소를 불러오는 중 일시적인 오류가 발생했습니다.',
                  textAlign: TextAlign.center,
                  style: TextStyle(
                    fontSize: 14,
                    fontWeight: FontWeight.bold,
                    color: Colors.grey,
                  ),
                ),
                if (!kReleaseMode) ...[
                  const SizedBox(height: 8),
                  Text(
                    details.exceptionAsString(),
                    maxLines: 3,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(fontSize: 11, color: Colors.red),
                    textAlign: TextAlign.center,
                  ),
                ],
              ],
            ),
          ),
        ),
      ),
    );
  };

  // 날짜 포맷 초기화와 Firebase 초기화는 서로 독립적이므로 병렬 실행
  await Future.wait([
    initializeDateFormatting('ko_KR', null),
    _initFirebase(),
  ]);

  runApp(
    const ProviderScope(
      child: IBSApp(),
    ),
  );
}

/// Firebase 초기화 및 백그라운드 푸시 리스너 등록. 실패해도 앱은 계속 실행된다.
Future<void> _initFirebase() async {
  try {
    if (Firebase.apps.isEmpty) {
      await Firebase.initializeApp();
    }
    if (!kIsWeb) {
      await FirebaseCrashlytics.instance
          .setCrashlyticsCollectionEnabled(!kDebugMode);
    }
    FirebaseMessaging.onBackgroundMessage(firebaseMessagingBackgroundHandler);
  } catch (e, stack) {
    _reportError('Firebase init failed', e, stack);
  }
}

/// 에러 보고 단일 진입점. 릴리스/프로파일 환경에서 Firebase Crashlytics로 원격 전송.
void _reportError(
  String tag,
  Object error,
  StackTrace? stack, {
  bool fatal = false,
  bool sendRemote = true,
}) {
  developer.log(
    '🚨 [$tag] $error',
    name: 'IBS',
    error: error,
    stackTrace: stack,
    level: 1000,
  );
  if (sendRemote && !kIsWeb && Firebase.apps.isNotEmpty) {
    FirebaseCrashlytics.instance.recordError(
      error,
      stack,
      reason: tag,
      fatal: fatal,
    );
  }
}

class IBSApp extends ConsumerWidget {
  const IBSApp({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final router = ref.watch(appRouterProvider);
    final themeMode = ref.watch(themeModeProvider);

    // 앱 시작 시 네트워크 모니터를 초기화 (warm-up)
    // (watch 시 상태 변경마다 MaterialApp 전체가 rebuild 되므로 listen 사용)
    ref.listen(networkMonitorProvider, (_, __) {});

    return MaterialApp.router(
      title: 'IBS 웍스',
      debugShowCheckedModeBanner: false,
      routerConfig: router,
      builder: (context, child) {
        // go_router(14.x), flutter_markdown_plus, flutter_widget_from_html 등
        // 아직 material_ui로 전환되지 않은 서드파티 위젯에 Theme/Localizations 전달
        // ignore: deprecated_member_use
        return MaterialUiCompatibilityBridge(
          child: AppUpdateChecker(
            child: OfflineBanner(
              child: ShareIntentListener(child: child ?? const SizedBox.shrink()),
            ),
          ),
        );
      },

      // ── 한국어 로케일 설정 ──────────────────────────────────────────
      locale: const Locale('ko', 'KR'),
      supportedLocales: const [
        Locale('ko', 'KR'),
        Locale('en', 'US'),
      ],
      localizationsDelegates: GlobalMaterialLocalizations.delegates,

      // ── 3-Way 테마 시스템 (라이트 / 다크 / 기기설정) ────────────────
      themeMode: themeMode.themeMode,
      theme: AppTheme.light,
      darkTheme: AppTheme.dark,
    );
  }
}
