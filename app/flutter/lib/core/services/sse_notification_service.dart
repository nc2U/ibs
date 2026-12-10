import 'dart:async';
import 'dart:convert';
import 'dart:math';
import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../providers/auth_provider.dart';
import '../providers/dio_provider.dart';
import '../providers/notification_provider.dart';
import '../../features/approval/providers/approval_providers.dart';

/// Server-Sent Events (SSE) 실시간 알림 스트림 서비스
/// - 앱 실행 중 백엔드(/api/v1/notifications/stream/)와 영구 HTTP 스트림 연결 유지
/// - 결재 요청, 승인, 업무 등 이벤트 발생 즉시(0.1초 내) 알림 목록 및 결재 대기 상태 동기화
class SseNotificationService {
  final Dio _dio;
  final Ref _ref;
  CancelToken? _cancelToken;
  Completer<void>? _backoffCompleter;
  bool _isRunning = false;
  bool _isDisposed = false;
  int _generation = 0;

  SseNotificationService(this._dio, this._ref);

  void _log(String message) {
    if (kDebugMode) {
      debugPrint(message);
    }
  }

  bool _isActive(int gen, CancelToken? localToken) {
    return _isRunning &&
        !_isDisposed &&
        gen == _generation &&
        !(localToken?.isCancelled ?? false);
  }

  void start() {
    if (_isRunning || _isDisposed) return;
    _isRunning = true;
    final gen = ++_generation;
    unawaited(_listenStream(gen));
  }

  void stop() {
    _isRunning = false;
    _generation++;
    _cancelToken?.cancel('SSE Service stopped');
    _cancelToken = null;
    final completer = _backoffCompleter;
    _backoffCompleter = null;
    if (completer != null && !completer.isCompleted) {
      completer.complete();
    }
  }

  void dispose() {
    _isDisposed = true;
    stop();
  }

  Future<void> _listenStream(int gen) async {
    int reconnectAttempts = 0;

    while (_isRunning && !_isDisposed && gen == _generation) {
      if (!_ref.read(isAuthenticatedProvider)) {
        _isRunning = false;
        break;
      }

      final localToken = CancelToken();
      _cancelToken = localToken;

      try {
        _log('📡 [SSE] 실시간 알림 스트림 연결 시도...');

        final response = await _dio.get<ResponseBody>(
          '/api/v1/notifications/stream/',
          cancelToken: localToken,
          options: Options(
            responseType: ResponseType.stream,
            headers: {
              'Accept': 'text/event-stream',
              'Cache-Control': 'no-cache',
            },
            receiveTimeout: const Duration(minutes: 10),
          ),
        );

        if (!_isActive(gen, localToken)) break;
        if (response.data == null) {
          throw Exception('SSE response stream is null');
        }

        _log('✅ [SSE] 실시간 알림 스트림 연결 성공');
        reconnectAttempts = 0;

        final eventLines = <String>[];
        final lineStream = response.data!.stream
            .cast<List<int>>()
            .transform(const Utf8Decoder(allowMalformed: true))
            .transform(const LineSplitter());

        await for (final line in lineStream) {
          if (!_isActive(gen, localToken)) break;
          if (line.isEmpty) {
            if (eventLines.isNotEmpty) {
              _processSseEvent(eventLines, gen);
              eventLines.clear();
            }
          } else {
            eventLines.add(line);
          }
        }
        if (eventLines.isNotEmpty && _isActive(gen, localToken)) {
          _processSseEvent(eventLines, gen);
        }
      } on DioException catch (e) {
        if (localToken.isCancelled || _isDisposed || gen != _generation) {
          _log('📡 [SSE] 스트림이 정상적으로 취소됨');
          break;
        }
        final code = e.response?.statusCode;
        // 토큰 갱신 이후에도 인증 거부(401/403)라면 무한 루프 방지
        if (code == 401 || code == 403 || !_ref.read(isAuthenticatedProvider)) {
          _log('🛑 [SSE] 인증 만료/거부로 스트림 종료 (status=$code)');
          _isRunning = false;
          break;
        }
        _log('⚠️ [SSE] 스트림 연결 끊김 / 오류 ($e), 재연결 대기...');
      } catch (e) {
        if (localToken.isCancelled || _isDisposed || gen != _generation) {
          _log('📡 [SSE] 스트림이 정상적으로 취소됨');
          break;
        }
        if (!_ref.read(isAuthenticatedProvider)) {
          _isRunning = false;
          break;
        }
        _log('⚠️ [SSE] 스트림 연결 끊김 / 오류 ($e), 재연결 대기...');
      }

      if (_isRunning &&
          !_isDisposed &&
          gen == _generation &&
          _ref.read(isAuthenticatedProvider)) {
        final delaySeconds = min(30, 3 * (1 << min(reconnectAttempts, 4)));
        reconnectAttempts++;
        final completer = Completer<void>();
        _backoffCompleter = completer;
        final timer = Timer(Duration(seconds: delaySeconds), () {
          if (!completer.isCompleted) completer.complete();
        });
        await completer.future;
        timer.cancel();
        if (identical(_backoffCompleter, completer)) {
          _backoffCompleter = null;
        }
      } else {
        break;
      }
    }
  }

  void _processSseEvent(List<String> lines, int gen) {
    if (_isDisposed || gen != _generation) return;
    try {
      String? eventType;
      final dataLines = <String>[];

      for (final line in lines) {
        if (line.startsWith(':')) continue;
        if (line.startsWith('event:')) {
          eventType = line.substring(6).trim();
        } else if (line.startsWith('data:')) {
          dataLines.add(line.substring(5).trimLeft());
        }
      }

      final dataStr = dataLines.isNotEmpty ? dataLines.join('\n').trim() : null;

      if (eventType == 'notification' ||
          (dataStr != null && dataStr.isNotEmpty && eventType != 'connected')) {
        _log('🔔 [SSE] 실시간 알림 수신: $dataStr');

        // 채팅(chat) 관련 SSE 이벤트는 알림 센터 갱신에서 제외
        if (dataStr != null && dataStr.isNotEmpty) {
          try {
            final decoded = jsonDecode(dataStr);
            if (decoded is Map && decoded['category'] == 'chat') {
              return;
            }
          } catch (_) {}
        }

        if (_isDisposed || gen != _generation) return;

        // 1. 알림 목록 및 미확인 배지 즉시 갱신
        _ref.read(notificationListProvider.notifier).fetchNotifications();

        // 2. 전자결재 결재 대기 목록 프로바이더 즉시 무효화/갱신
        _ref.invalidate(pendingApprovalsProvider);
        _ref.invalidate(draftedApprovalsProvider);
        _ref.invalidate(approvedApprovalsProvider);
        _ref.invalidate(allApprovalsProvider);
      }
    } catch (e) {
      _log('⚠️ [SSE] 이벤트 처리 오류: $e');
    }
  }
}

final sseNotificationServiceProvider = Provider.autoDispose<SseNotificationService>((ref) {
  ref.watch(authSessionVersionProvider);
  final dio = ref.watch(dioProvider);
  final isAuth = ref.watch(isAuthenticatedProvider);
  final service = SseNotificationService(dio, ref);
  if (isAuth) {
    service.start();
  }

  ref.onDispose(() {
    service.dispose();
  });

  return service;
});
