import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:dio/dio.dart';
import 'package:firebase_core/firebase_core.dart';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:flutter/foundation.dart';
import 'package:material_ui/material_ui.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:go_router/go_router.dart';
import 'package:url_launcher/url_launcher.dart';
import '../constants/api_endpoints.dart';
import '../router/app_router.dart';
import 'app_badge_service.dart';

/// 백엔드(_utils/push_service.py)와 일치하는 중요 알림 채널 ID
const String kHighImportanceChannelId = 'ibs_high_importance_channel';

/// 안드로이드 고유 Notification Channel 정의 (소리, 진동, 헤드업 알림 및 뱃지 허용)
const AndroidNotificationChannel kAndroidNotificationChannel = AndroidNotificationChannel(
  kHighImportanceChannelId,
  'IBS 중요 알림',
  description: '전자결재, 업무, 회의 및 긴급 공지사항 알림',
  importance: Importance.max,
  playSound: true,
  enableVibration: true,
  showBadge: true,
);

/// 로컬 알림 플러그인 싱글톤 인스턴스
final FlutterLocalNotificationsPlugin kLocalNotificationsPlugin =
    FlutterLocalNotificationsPlugin();

/// 백그라운드 / 앱 종료 상태에서 FCM 메시지 수신 시 실행되는 글로벌 최상위 핸들러
@pragma('vm:entry-point')
Future<void> firebaseMessagingBackgroundHandler(RemoteMessage message) async {
  if (Firebase.apps.isEmpty) {
    await Firebase.initializeApp();
  }
  if (kDebugMode) {
    debugPrint('🌙 [FCM Background] 알림 수신: ${message.messageId} / ${message.notification?.title}');
  }

  final badgeStr = message.data['badge'] ?? message.notification?.android?.count;
  if (badgeStr != null) {
    final badgeCount = int.tryParse(badgeStr.toString());
    if (badgeCount != null) {
      await AppBadgeService.updateBadgeCount(badgeCount);
    }
  }
}

/// Firebase Cloud Messaging (FCM) 푸시 알림 및 로컬 알림 서비스
class FcmService {
  static final FirebaseMessaging _messaging = FirebaseMessaging.instance;
  static const _storage = FlutterSecureStorage(
    aOptions: AndroidOptions(encryptedSharedPreferences: true),
    iOptions: IOSOptions(accessibility: KeychainAccessibility.first_unlock_this_device),
  );
  static const _pushEnabledKey = 'PUSH_NOTIFICATION_ENABLED';
  static const _pushPromptShownKey = 'PUSH_NOTIFICATION_PROMPT_SHOWN';
  static bool _isInitialized = false;
  static bool _listenersRegistered = false;
  static StreamSubscription<String>? _tokenRefreshSub;
  static StreamSubscription<RemoteMessage>? _onMessageSub;
  static StreamSubscription<RemoteMessage>? _onMessageOpenedAppSub;

  static void _log(String message) {
    if (kDebugMode) {
      debugPrint(message);
    }
  }

  /// 로그아웃 시 서버 측 기기 토큰 비활성화 및 로컬 알림 상태 리셋
  static Future<void> deactivateTokenOnLogout(Dio dio) async {
    try {
      if (!kIsWeb && Firebase.apps.isNotEmpty) {
        final fcmToken = await _messaging
            .getToken()
            .timeout(const Duration(seconds: 3), onTimeout: () => null);
        if (fcmToken != null && fcmToken.isNotEmpty) {
          await _registerTokenToServer(dio, fcmToken, isActive: false)
              .timeout(const Duration(seconds: 3), onTimeout: () {});
        }
      }
    } catch (e) {
      _log('⚠️ [FCM] 로그아웃 토큰 비활성화 건너뜀: $e');
    } finally {
      await resetLocalStateOnLogout();
    }
  }

  /// 네트워크 요청 없이 로컬 푸시/뱃지 상태만 초기화 (세션 만료 등)
  static Future<void> resetLocalStateOnLogout() async {
    _isInitialized = false;
    _listenersRegistered = false;
    await _tokenRefreshSub?.cancel();
    _tokenRefreshSub = null;
    await _onMessageSub?.cancel();
    _onMessageSub = null;
    await _onMessageOpenedAppSub?.cancel();
    _onMessageOpenedAppSub = null;
    if (!kIsWeb) {
      try {
        await kLocalNotificationsPlugin.cancelAll();
      } catch (_) {}
    }
    await AppBadgeService.removeBadge();
  }

  static Future<String?> _safeRead(String key) async {
    try {
      return await _storage.read(key: key);
    } catch (_) {
      return null;
    }
  }

  static Future<void> _safeWrite(String key, String value) async {
    try {
      await _storage.write(key: key, value: value);
    } catch (_) {}
  }

  /// 최초 푸시 권한 모달 안내를 표시했는지 여부
  static Future<bool> hasPromptedPushPermission() async {
    final value = await _safeRead(_pushPromptShownKey);
    return value == 'true';
  }

  /// 최초 푸시 권한 모달 안내 완료 기록
  static Future<void> markPushPromptShown() async {
    await _safeWrite(_pushPromptShownKey, 'true');
  }

  /// OS 기기 설정 화면으로 바로 이동 (알림 권한 거부 상태 시 사용)
  static Future<bool> openNotificationSettings() async {
    try {
      if (!kIsWeb && Platform.isIOS) {
        final uri = Uri.parse('app-settings:');
        return await launchUrl(uri);
      }
    } catch (e) {
      _log('⚠️ [FCM] 앱 설정 열기 실패: $e');
    }
    return false;
  }

  /// 푸시 알림 활성화 여부 확인 (기본값: false - 최초 권한 유도 전까지 꺼짐 상태 유지)
  static Future<bool> isPushEnabled() async {
    try {
      final settings = await _messaging.getNotificationSettings();
      final hasOsPermission =
          settings.authorizationStatus == AuthorizationStatus.authorized ||
              settings.authorizationStatus == AuthorizationStatus.provisional;

      final value = await _safeRead(_pushEnabledKey);
      if (value == null) {
        return hasOsPermission;
      }
      // 로컬 설정이 켜져 있더라도 OS 알림 권한이 거부된 상태면 false 반환
      if (value == 'true' && !hasOsPermission) {
        return false;
      }
      return value == 'true';
    } catch (_) {
      final value = await _safeRead(_pushEnabledKey);
      return value == 'true';
    }
  }

  /// 푸시 알림 설정 변경 및 서버 동기화
  static Future<bool> setPushEnabled(Dio dio, bool enabled) async {
    try {
      if (enabled) {
        // 1. Firebase 앱 초기화 확인
        if (Firebase.apps.isEmpty) {
          await Firebase.initializeApp();
        }

        // 2. iOS/Android 시스템 알림 권한 요청 (팝업 허용 유도)
        try {
          if (!kIsWeb && Platform.isIOS) {
            final iosPlugin = kLocalNotificationsPlugin
                .resolvePlatformSpecificImplementation<
                    IOSFlutterLocalNotificationsPlugin>();
            if (iosPlugin != null) {
              await iosPlugin.requestPermissions(alert: true, badge: true, sound: true);
            }
          }
          final settings = await _messaging.requestPermission(
            alert: true,
            badge: true,
            sound: true,
          );
          final granted =
              settings.authorizationStatus == AuthorizationStatus.authorized ||
                  settings.authorizationStatus == AuthorizationStatus.provisional;
          if (!granted) {
            await _safeWrite(_pushEnabledKey, 'false');
            return false;
          }
        } catch (e) {
          _log('⚠️ [FCM setPushEnabled] 권한 요청 실패: $e');
          await _safeWrite(_pushEnabledKey, 'false');
          return false;
        }

        // 3. 권한 허용 확인 후 로컬 저장소에 활성 상태 기록
        await _safeWrite(_pushEnabledKey, 'true');

        // 4. 백그라운드 리스너 및 기기 토큰 등록 초기화 (중복 POST 방지)
        try {
          _isInitialized = false;
          await initialize(dio);
        } catch (e) {
          _log('⚠️ [FCM setPushEnabled] initialize 오류 무시: $e');
        }

        return true;
      } else {
        await _safeWrite(_pushEnabledKey, 'false');
        _listenersRegistered = false;
        _isInitialized = false;
        await _tokenRefreshSub?.cancel();
        _tokenRefreshSub = null;
        await _onMessageSub?.cancel();
        _onMessageSub = null;
        await _onMessageOpenedAppSub?.cancel();
        _onMessageOpenedAppSub = null;
        // 끌 때는 백엔드 기기 토큰을 is_active = false 로 업데이트
        try {
          String? fcmToken = await _messaging.getToken();
          if (fcmToken != null && fcmToken.isNotEmpty) {
            await _registerTokenToServer(dio, fcmToken, isActive: false);
          }
        } catch (e) {
          _log('⚠️ [FCM] 토큰 비활성화 실패: $e');
        }
        return true;
      }
    } catch (e) {
      _log('❌ [FCM setPushEnabled] 오류 발생: $e');
      return false;
    }
  }

  /// FCM 초기화, 알림 채널 등록 및 백엔드 기기 토큰 등록
  static Future<void> initialize(Dio dio) async {
    if (_isInitialized) return;

    try {
      // 1. Firebase 앱 초기화 확인
      if (Firebase.apps.isEmpty) {
        await Firebase.initializeApp();
      }

      // 2. 안드로이드/iOS 로컬 알림 플러그인 초기화 및 Notification Channel 등록
      const androidInit = AndroidInitializationSettings('@mipmap/ic_launcher');
      const iosInit = DarwinInitializationSettings(
        requestAlertPermission: false,
        requestBadgePermission: false,
        requestSoundPermission: false,
      );
      const initSettings = InitializationSettings(android: androidInit, iOS: iosInit);

      await kLocalNotificationsPlugin.initialize(
        initSettings,
        onDidReceiveNotificationResponse: (response) {
          _log('👆 [LocalNotification] 알림 탭: ${response.payload}');
          if (response.payload != null && response.payload!.isNotEmpty) {
            try {
              final dynamic decoded = jsonDecode(response.payload!);
              if (decoded is Map<String, dynamic>) {
                handleNotificationNavigation(decoded);
              }
            } catch (e) {
              _log('⚠️ [LocalNotification] payload 파싱 오류: $e');
            }
          }
        },
      );

      // 안드로이드 시스템에 'ibs_high_importance_channel' 채널 공식 등록
      final androidImplementation = kLocalNotificationsPlugin
          .resolvePlatformSpecificImplementation<
              AndroidFlutterLocalNotificationsPlugin>();
      if (androidImplementation != null) {
        await androidImplementation.createNotificationChannel(kAndroidNotificationChannel);
        _log('📢 [FCM] Android Notification Channel 등록 완료 ($kHighImportanceChannelId)');
      }

      // 3. 사용자 설정 확인
      final enabled = await isPushEnabled();
      if (!enabled) {
        _log('ℹ️ [FCM] 사용자가 푸시 알림을 비활성화했거나 아직 켜지 않았습니다.');
        _isInitialized = true;
        return;
      }

      // 3. 푸시 알림 수신 권한 요청 (Android 13+ 및 iOS)
      NotificationSettings settings = await _messaging.requestPermission(
        alert: true,
        announcement: false,
        badge: true,
        carPlay: false,
        criticalAlert: false,
        provisional: false,
        sound: true,
      );

      if (settings.authorizationStatus == AuthorizationStatus.authorized ||
          settings.authorizationStatus == AuthorizationStatus.provisional) {
        _log('🔔 [FCM] 푸시 알림 권한 승인됨: ${settings.authorizationStatus}');

        // 4. APNs 토큰 대기 (iOS인 경우)
        if (!kIsWeb && Platform.isIOS) {
          String? apnsToken;
          int retryCount = 0;
          while (apnsToken == null && retryCount < 10) {
            apnsToken = await _messaging.getAPNSToken();
            if (apnsToken == null) {
              await Future.delayed(const Duration(milliseconds: 500));
              retryCount++;
            }
          }
          _log('🍎 [FCM] APNs Token: $apnsToken (retries: $retryCount)');
        }

        // 5. 기기 고유 FCM 토큰 발급
        try {
          String? fcmToken = await _messaging.getToken();
          if (fcmToken != null && fcmToken.isNotEmpty) {
            _log('🔑 [FCM] Device Token: $fcmToken');
            await _registerTokenToServer(dio, fcmToken);
          } else {
            _log('⚠️ [FCM] FCM Token 발급 실패 (null 또는 empty)');
          }
        } catch (e) {
          _log('⚠️ [FCM] FCM Token 발급 예외: $e');
        }

        // 6. 토큰 갱신 및 메시지 이벤트 리스너 (중복 구독 방지)
        if (!_listenersRegistered) {
          _listenersRegistered = true;

          await _tokenRefreshSub?.cancel();
          _tokenRefreshSub = _messaging.onTokenRefresh.listen((newToken) async {
            _log('🔄 [FCM] Device Token Refreshed: $newToken');
            if (!await isPushEnabled()) return;
            await _registerTokenToServer(dio, newToken);
          });

          // 7. 포그라운드(앱 켜진 상태) 메시지 리스너
          await _onMessageSub?.cancel();
          _onMessageSub = FirebaseMessaging.onMessage.listen((RemoteMessage message) async {
            if (!await isPushEnabled()) return;
            _log('📩 [FCM] 포그라운드 알림 수신: ${message.notification?.title} / ${message.notification?.body}');

            final notification = message.notification;
            final android = message.notification?.android;

            // Android 포그라운드에서만 로컬 알림으로 상단 헤드업 표출 (iOS는 AppDelegate.willPresent가 담당)
            if (notification != null && !kIsWeb && !Platform.isIOS) {
              kLocalNotificationsPlugin.show(
                notification.hashCode,
                notification.title,
                notification.body,
                NotificationDetails(
                  android: AndroidNotificationDetails(
                    kAndroidNotificationChannel.id,
                    kAndroidNotificationChannel.name,
                    channelDescription: kAndroidNotificationChannel.description,
                    importance: Importance.max,
                    priority: Priority.high,
                    icon: android?.smallIcon ?? '@mipmap/ic_launcher',
                    playSound: true,
                    enableVibration: true,
                    number: android?.count,
                  ),
                  iOS: const DarwinNotificationDetails(
                    presentAlert: true,
                    presentBadge: true,
                    presentSound: true,
                  ),
                ),
                payload: jsonEncode(message.data),
              );
            }

            // 뱃지 카운트 갱신
            final badgeStr = message.data['badge'] ?? message.notification?.android?.count;
            if (badgeStr != null) {
              final badgeCount = int.tryParse(badgeStr.toString());
              if (badgeCount != null) {
                AppBadgeService.updateBadgeCount(badgeCount);
              }
            }
          });

          // 8. 백그라운드 푸시 탭하여 앱 진입 시 리스너
          await _onMessageOpenedAppSub?.cancel();
          _onMessageOpenedAppSub =
              FirebaseMessaging.onMessageOpenedApp.listen((RemoteMessage message) {
            _log('🚀 [FCM] 백그라운드 푸시 탭으로 앱 진입: ${message.data}');
            handleNotificationNavigation(message.data);
          });
        }

        // 9. 앱 완전 종료(Terminated) 상태에서 푸시 탭으로 진입한 경우 확인
        final initialMessage = await _messaging.getInitialMessage();
        if (initialMessage != null) {
          _log('🚀 [FCM] 종료 상태에서 푸시 탭으로 실행: ${initialMessage.data}');
          WidgetsBinding.instance.addPostFrameCallback((_) {
            handleNotificationNavigation(initialMessage.data);
          });
        }

        _isInitialized = true;
      } else {
        _log('⚠️ [FCM] 푸시 알림 권한 거부됨');
      }
    } catch (e) {
      _log('⚠️ [FCM] 초기화 중 예외 발생: $e');
    }
  }

  /// 알림 페이로드 데이터 기반 대상 화면 라우팅 처리
  static void handleNotificationNavigation(Map<String, dynamic> data) {
    if (data.isEmpty) return;

    final navContext = rootNavigatorKey.currentContext;
    if (navContext == null) {
      _log('⚠️ [FCM Routing] rootNavigatorKey context is null');
      return;
    }

    try {
      final category = data['category']?.toString() ?? '';
      final targetType = data['target_type']?.toString() ?? '';
      final targetId = data['target_id']?.toString() ?? data['id']?.toString() ?? '';
      final roomId = data['room_id']?.toString() ?? data['roomId']?.toString() ?? '';

      _log('🧭 [FCM Routing] category=$category, targetType=$targetType, targetId=$targetId, roomId=$roomId');

      // 1. 채팅 알림
      if (category == 'chat' || targetType == 'chat_room' || targetType == 'chat_message' || roomId.isNotEmpty) {
        final rawId = roomId.isNotEmpty ? roomId : targetId;
        final parsedRoomId = int.tryParse(rawId);
        if (parsedRoomId != null && parsedRoomId > 0) {
          navContext.push('/chat/$parsedRoomId');
          return;
        }
        navContext.push('/chat');
        return;
      }

      // 2. 전자결재 알림
      if (category == 'approval' ||
          targetType == 'approval_document' ||
          targetType == 'approval_doc' ||
          targetType == 'approval') {
        final parsedId = int.tryParse(targetId);
        if (parsedId != null && parsedId > 0) {
          navContext.push('/approval/$parsedId');
          return;
        }
        navContext.push('/approval');
        return;
      }

      // 3. 업무(이슈) 알림
      if (category == 'work' || category == 'issue' || targetType == 'issue' || targetType == 'work_issue') {
        final parsedId = int.tryParse(targetId);
        if (parsedId != null && parsedId > 0) {
          navContext.push('/work/issues/$parsedId');
          return;
        }
        navContext.push('/work/issues');
        return;
      }

      // 4. 회의 알림
      if (category == 'meeting' || targetType == 'meeting') {
        final parsedId = int.tryParse(targetId);
        if (parsedId != null && parsedId > 0) {
          navContext.push('/work/meetings/$parsedId');
          return;
        }
        navContext.push('/work/meetings');
        return;
      }

      // 5. 공지/채널 알림
      if (category == 'notice' || targetType == 'news') {
        navContext.go('/channel?section=0&tab=0');
        return;
      }

      // 6. 공용문서 알림
      if (category == 'docs' || targetType == 'doc') {
        navContext.push('/docs');
        return;
      }
    } catch (e) {
      _log('⚠️ [FCM Routing] 라우팅 실패: $e');
    }
  }

  /// 백엔드 (/api/v1/fcm-device/)에 기기 토큰 등록/갱신
  static Future<void> _registerTokenToServer(Dio dio, String token, {bool isActive = true}) async {
    try {
      final deviceType = kIsWeb
          ? 'web'
          : (Platform.isIOS
              ? 'ios'
              : (Platform.isAndroid ? 'android' : 'web'));

      await dio.post(
        ApiEndpoints.fcmDevice,
        data: {
          'registration_id': token,
          'platform': deviceType,
          'device_type': deviceType,
          'is_active': isActive,
        },
        options: !isActive ? Options(extra: {'skipAuthRefresh': true}) : null,
      );
      _log('✅ [FCM] 백엔드에 기기 토큰 등록 성공 ($deviceType, is_active: $isActive)');
    } on DioException catch (e) {
      _log('❌ [FCM] 기기 토큰 백엔드 등록 실패: ${e.response?.statusCode} ${e.response?.data}');
    } catch (e) {
      _log('❌ [FCM] 기기 토큰 등록 오류: $e');
    }
  }

  /// 클라이언트 자체 알림 채널 및 뱃지 자가 진단용 로컬 알림 발송
  static Future<void> showTestLocalNotification() async {
    await kLocalNotificationsPlugin.show(
      9999,
      '[IBS 웍스] 알림 시스템 자가 진단',
      '알림 채널(ibs_high_importance_channel) 및 배지 연동이 정상 작동합니다.',
      NotificationDetails(
        android: AndroidNotificationDetails(
          kAndroidNotificationChannel.id,
          kAndroidNotificationChannel.name,
          channelDescription: kAndroidNotificationChannel.description,
          importance: Importance.max,
          priority: Priority.high,
          icon: '@mipmap/ic_launcher',
          playSound: true,
          enableVibration: true,
          number: 1,
        ),
        iOS: const DarwinNotificationDetails(
          presentAlert: true,
          presentBadge: true,
          presentSound: true,
          badgeNumber: 1,
        ),
      ),
    );
    await AppBadgeService.updateBadgeCount(1);
    _log('🧪 [FCM] 자가 진단 로컬 알림 및 배지(1) 테스트 완료');
  }
}
