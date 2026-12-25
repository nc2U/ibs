import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:dio/dio.dart';
import 'dart:io';
import '../services/biometric_service.dart';
import '../storage/token_storage.dart';
import '../constants/api_endpoints.dart';

// ─── 재시도 대상 DioException 유형 및 멱등 메서드 ────────────────────────────
const _retryableTypes = {
  DioExceptionType.connectionError,
  DioExceptionType.connectionTimeout,
  DioExceptionType.receiveTimeout,
  DioExceptionType.sendTimeout,
};

const _retryableMethods = {'GET', 'HEAD', 'OPTIONS'};

/// 요청 경로가 API 베이스 URL 과 다른 외부 스토리지(S3/MinIO Presigned URL 등)인지 판별
bool isExternalApiUrl(String path, String baseUrl) {
  final lower = path.toLowerCase();
  if (!lower.startsWith('http://') && !lower.startsWith('https://')) {
    return false;
  }
  final reqUri = Uri.tryParse(path);
  final baseUri = Uri.tryParse(baseUrl);
  if (reqUri == null || baseUri == null || reqUri.host.isEmpty || baseUri.host.isEmpty) {
    return true;
  }
  // 동일 도메인 리버스 프록시 뒤 Presigned URL 에도 Authorization 헤더 삽입 금지
  if (reqUri.queryParameters.containsKey('X-Amz-Signature') ||
      reqUri.queryParameters.containsKey('Signature')) {
    return true;
  }
  return reqUri.scheme.toLowerCase() != baseUri.scheme.toLowerCase() ||
      reqUri.host.toLowerCase() != baseUri.host.toLowerCase() ||
      reqUri.port != baseUri.port;
}

/// 개발/운영 환경별 Base URL
/// - CI/CD 빌드 시 `--dart-define=BASE_URL=https://...` 옵션으로 동적 주입 최우선 적용
/// - 릴리즈 빌드 미지정 시: 안전장치로 운영 서버(`https://ibs.dyibs.com`) 적용
/// - 로컬 디버그 모드(`flutter run`): 로컬 백엔드 서버(Android: 10.0.2.2:8000, iOS/Web: localhost:8000)
String get appBaseUrl {
  const envUrl = String.fromEnvironment('BASE_URL');
  if (envUrl.isNotEmpty) {
    var url = envUrl.trim();
    if (!url.startsWith('http://') && !url.startsWith('https://')) {
      url = 'https://$url';
    }
    return url.endsWith('/') ? url.substring(0, url.length - 1) : url;
  }

  // 릴리즈 빌드 시 안전 fallback: 운영 서버 도메인
  if (kReleaseMode) {
    return 'https://ibs.dyibs.com';
  }

  // 로컬 개발 디버그 모드 (flutter run)
  if (!kIsWeb && Platform.isAndroid) return 'http://10.0.2.2';
  return 'http://localhost';
}

String get _baseUrl => appBaseUrl;

/// Dio 싱글톤 인스턴스 생성 함수
/// Riverpod dioProvider에서 호출
Dio createDio(TokenStorage tokenStorage, {void Function()? onSessionExpired}) {
  final dio = Dio(
    BaseOptions(
      baseUrl: _baseUrl,
      connectTimeout: const Duration(seconds: 15),
      receiveTimeout: const Duration(seconds: 30),
      headers: {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
      },
    ),
  );

  // 1) 네트워크 오류 자동 재시도 (최대 2회, 지수 백오프)
  dio.interceptors.add(RetryInterceptor(dio: dio));

  // 2) JWT 토큰 자동 갱신
  dio.interceptors.add(
    AuthInterceptor(
      dio: dio,
      tokenStorage: tokenStorage,
      onSessionExpired: onSessionExpired,
    ),
  );

  return dio;
}

/// 네트워크 오류 자동 재시도 인터셉터
/// - 재시도 대상: connectionError, connectionTimeout, receiveTimeout, sendTimeout
/// - 최대 재시도 횟수: 2회
/// - 지수 백오프: 1초 → 2초
/// - 4xx/5xx 응답 오류는 재시도하지 않음 (서버 로직 오류)
/// - 이미 재시도한 요청은 extra['_retryCount']로 횟수 추적
class RetryInterceptor extends Interceptor {
  final Dio dio;
  final int maxRetries;
  final Duration initialDelay;

  RetryInterceptor({
    required this.dio,
    this.maxRetries = 2,
    this.initialDelay = const Duration(seconds: 1),
  });

  @override
  Future<void> onError(
    DioException err,
    ErrorInterceptorHandler handler,
  ) async {
    final options = err.requestOptions;
    final retryCount = (options.extra['_retryCount'] as int?) ?? 0;

    final isIdempotent = _retryableMethods.contains(options.method.toUpperCase());
    final shouldRetry = isIdempotent &&
        options.data is! FormData &&
        options.responseType != ResponseType.stream &&
        _retryableTypes.contains(err.type) &&
        retryCount < maxRetries &&
        // S3 Presigned URL 등 외부 URL은 재시도하지 않음
        !isExternalApiUrl(options.path, dio.options.baseUrl);

    if (!shouldRetry) {
      return handler.next(err);
    }

    // 인터셉터 없는 별도 Dio로 반복 재시도하여 AuthInterceptor.onError 중복 호출 방지
    final retryDio = Dio(
      BaseOptions(
        baseUrl: dio.options.baseUrl,
        connectTimeout: dio.options.connectTimeout,
        receiveTimeout: dio.options.receiveTimeout,
        sendTimeout: dio.options.sendTimeout,
      ),
    );
    retryDio.httpClientAdapter = dio.httpClientAdapter;

    DioException lastErr = err;
    for (var attempt = retryCount; attempt < maxRetries; attempt++) {
      final delay = initialDelay * (1 << attempt); // 1s, 2s
      await Future<void>.delayed(delay);

      options.extra['_retryCount'] = attempt + 1;
      try {
        final response = await retryDio.fetch<dynamic>(options);
        return handler.resolve(response);
      } on DioException catch (retryErr) {
        lastErr = retryErr;
        if (!_retryableTypes.contains(retryErr.type)) {
          return handler.next(retryErr);
        }
      }
    }
    return handler.next(lastErr);
  }
}

enum RefreshSessionOutcome { refreshed, authExpired, transientError }

/// JWT 토큰 자동 갱신 인터셉터
/// - 모든 요청에 Authorization 헤더 자동 삽입
/// - 401 응답 시 동시 다발적 refresh 요청을 방지(Completer 락)하고 단 1회만 안전하게 갱신
/// - 큐 내부 데드락(Deadlock) 방지를 위해 독립 retry Dio 인스턴스로 원요청 재시도
/// - 갱신 실패 시(Refresh 토큰 만료 401/403)에만 토큰 삭제 및 세션 만료 알림(일시 네트워크 장애는 유지)
class AuthInterceptor extends QueuedInterceptorsWrapper {
  final Dio dio;
  final TokenStorage tokenStorage;
  final void Function()? onSessionExpired;

  // 동시 401 발생 시 중복 리프레시 요청 방지 (Lock)
  Completer<RefreshSessionOutcome>? _refreshCompleter;
  bool _isNotifyingSessionExpired = false;
  int _sessionGeneration = 0;

  // QueuedInterceptorsWrapper 내부 데드락 방지를 위한 인터셉터 없는 독립 retry 전용 Dio
  late final Dio _retryDio;

  AuthInterceptor({
    required this.dio,
    required this.tokenStorage,
    this.onSessionExpired,
  }) {
    _retryDio = Dio(
      BaseOptions(
        baseUrl: dio.options.baseUrl,
        connectTimeout: dio.options.connectTimeout,
        receiveTimeout: dio.options.receiveTimeout,
        sendTimeout: dio.options.sendTimeout,
      ),
    );
  }

  /// 재로그인 시 세션 만료 알림 1회 가드 초기화
  void resetSessionExpiredFlag() {
    _isNotifyingSessionExpired = false;
  }

  /// 로그아웃/계정 전환 시 진행 중인 토큰 갱신 응답의 저장을 차단
  void invalidateSession() {
    _sessionGeneration++;
  }

  @override
  Future<void> onRequest(
    RequestOptions options,
    RequestInterceptorHandler handler,
  ) async {
    // 새 로그인 요청 시 세션 만료 알림 플래그 초기화
    if (options.path.contains(ApiEndpoints.jwtCreate)) {
      _isNotifyingSessionExpired = false;
    }

    // 로그인 및 토큰 갱신 요청 및 외부 스토리지(S3 등) Presigned URL에는 Authorization 헤더를 붙이지 않음
    final isAuthEndpoint = options.path.contains(ApiEndpoints.jwtCreate) ||
        options.path.contains(ApiEndpoints.jwtRefresh);

    final isExternalStorageUrl = isExternalApiUrl(options.path, dio.options.baseUrl);

    if (isExternalStorageUrl) {
      // S3 Presigned URL 서명 불일치(403 SignatureDoesNotMatch) 및 복수 인증 오류(400) 방지
      options.headers.remove('Authorization');
      options.headers.remove('Content-Type');
    } else if (!isAuthEndpoint) {
      final token = await tokenStorage.getAccessToken();
      if (token != null && token.isNotEmpty) {
        options.headers['Authorization'] = 'Bearer $token';
      } else {
        options.headers.remove('Authorization');
      }
    }
    handler.next(options);
  }

  String? _extractJwtUserId(String? token) {
    if (token == null || token.isEmpty) return null;
    try {
      final parts = token.split('.');
      if (parts.length < 2) return null;
      final normalized = base64Url.normalize(parts[1]);
      final payload =
          jsonDecode(utf8.decode(base64Url.decode(normalized))) as Map<String, dynamic>;
      return payload['user_id']?.toString();
    } catch (_) {
      return null;
    }
  }

  void _notifySessionExpired() {
    if (_isNotifyingSessionExpired) return;
    _isNotifyingSessionExpired = true;
    onSessionExpired?.call();
  }

  @override
  Future<void> onError(
    DioException err,
    ErrorInterceptorHandler handler,
  ) async {
    final isAuthEndpoint = err.requestOptions.path.contains(ApiEndpoints.jwtCreate) ||
        err.requestOptions.path.contains(ApiEndpoints.jwtRefresh);
    final skipAuthRefresh = err.requestOptions.extra['skipAuthRefresh'] == true;
    final statusCode = err.response?.statusCode;
    // SSE(/api/v1/notifications/stream/)는 토큰 만료 시 403을 반환하므로 401과 동일하게 갱신 대상으로 취급
    final isSseAuthFailure =
        statusCode == 403 && err.requestOptions.path.contains('/notifications/stream');

    if (!isAuthEndpoint && !skipAuthRefresh && (statusCode == 401 || isSseAuthFailure)) {
      // 1. 현재 저장된 최신 토큰 및 요청 시 전송했던 토큰 확인
      final currentToken = await tokenStorage.getAccessToken();
      final sentToken = err.requestOptions.headers['Authorization']
          ?.toString()
          .replaceFirst('Bearer ', '')
          .trim();

      // 이미 토큰이 비워진 상태에서 호출된 경우 중복 세션만료/로그아웃 루프 방지
      if (sentToken == null || sentToken.isEmpty) {
        return handler.next(err);
      }

      late final RefreshSessionOutcome refreshResult;
      // 다른 동시 요청이나 로그인으로 인해 이미 최신 토큰으로 갱신된 상태 확인
      if (currentToken != null &&
          currentToken.isNotEmpty &&
          sentToken != currentToken) {
        final sentUserId = _extractJwtUserId(sentToken);
        final currentUserId = _extractJwtUserId(currentToken);
        // 계정 전환 이후 뒤늦게 도착한 이전 사용자 요청을 새 사용자 토큰으로 재전송 금지
        if (sentUserId != null &&
            currentUserId != null &&
            sentUserId != currentUserId) {
          return handler.next(err);
        }
        refreshResult = RefreshSessionOutcome.refreshed;
      } else {
        // 현재 유효했던 토큰이 만료된 것이므로 1회만 안전하게 토큰 갱신
        refreshResult = await _synchronizedRefresh();
      }

      if (refreshResult == RefreshSessionOutcome.refreshed) {
        // 새 access_token으로 원 요청 재시도
        final newToken = await tokenStorage.getAccessToken();
        if (newToken != null && newToken.isNotEmpty) {
          final retryOptions = err.requestOptions;
          retryOptions.headers['Authorization'] = 'Bearer $newToken';
          if (retryOptions.data is FormData) {
            retryOptions.data = (retryOptions.data as FormData).clone();
          }
          try {
            // 데드락 방지를 위해 인터셉터 없는 _retryDio로 재시도
            _retryDio.httpClientAdapter = dio.httpClientAdapter;
            final retryResponse = await _retryDio.fetch<dynamic>(retryOptions);
            return handler.resolve(retryResponse);
          } on DioException catch (retryErr) {
            // 재시도한 요청마저 인증 실패인 경우에만 최종 세션 만료로 처리
            final retryCode = retryErr.response?.statusCode;
            if (retryCode == 401 || (isSseAuthFailure && retryCode == 403)) {
              invalidateSession();
              await tokenStorage.clearTokens(clearBiometric: true);
              _notifySessionExpired();
            }
            return handler.reject(retryErr);
          } catch (e) {
            return handler.reject(
              DioException(
                requestOptions: err.requestOptions,
                error: e,
              ),
            );
          }
        }
      }

      // 리프레시 토큰 자체가 만료/폐기(401/403 등)된 경우에만 토큰 삭제 및 세션 만료 처리
      // 일시적 네트워크 오류/5xx에서는 유효한 refresh 토큰을 보존한다.
      if (refreshResult == RefreshSessionOutcome.authExpired) {
        invalidateSession();
        await tokenStorage.clearTokens(clearBiometric: true);
        _notifySessionExpired();
      }
      return handler.next(err);
    }

    handler.next(err);
  }

  Future<RefreshSessionOutcome> refreshSessionTokenOutcome() =>
      _synchronizedRefresh();

  Future<bool> refreshSessionToken() async =>
      await _synchronizedRefresh() == RefreshSessionOutcome.refreshed;

  Future<RefreshSessionOutcome> _synchronizedRefresh() async {
    if (_refreshCompleter != null) {
      return _refreshCompleter!.future;
    }

    final completer = Completer<RefreshSessionOutcome>();
    _refreshCompleter = completer;
    try {
      final result = await _tryRefresh();
      completer.complete(result);
      return result;
    } catch (_) {
      completer.complete(RefreshSessionOutcome.transientError);
      return RefreshSessionOutcome.transientError;
    } finally {
      _refreshCompleter = null;
    }
  }

  Future<RefreshSessionOutcome> _tryRefresh() async {
    final gen = _sessionGeneration;
    final refreshToken = await tokenStorage.getRefreshToken();
    if (refreshToken == null || refreshToken.isEmpty) {
      return RefreshSessionOutcome.authExpired;
    }

    try {
      // 인터셉터 없는 별도 Dio 인스턴스로 refresh 요청 (무한루프 방지 및 타임아웃 10초 설정)
      final effectiveBaseUrl =
          dio.options.baseUrl.isNotEmpty ? dio.options.baseUrl : _baseUrl;
      final refreshDio = Dio(
        BaseOptions(
          baseUrl: effectiveBaseUrl,
          connectTimeout: const Duration(seconds: 10),
          receiveTimeout: const Duration(seconds: 10),
        ),
      );
      refreshDio.httpClientAdapter = dio.httpClientAdapter;
      final response = await refreshDio.post(
        ApiEndpoints.jwtRefresh,
        data: {'refresh': refreshToken},
      );
      final data = response.data;
      final newAccess = data is Map ? data['access'] as String? : null;
      if (newAccess != null && newAccess.isNotEmpty) {
        // 대기 중 로그아웃 또는 타 계정 로그인이 발생했으면 이전 세션 토큰 재저장(부활/덮어쓰기) 차단
        final currentRefresh = await tokenStorage.getRefreshToken();
        if (gen != _sessionGeneration || currentRefresh != refreshToken) {
          return RefreshSessionOutcome.authExpired;
        }
        _isNotifyingSessionExpired = false;
        await tokenStorage.saveAccessToken(newAccess);

        // 토큰 로테이션이 켜져 있는 경우 새로 발급된 refresh 토큰도 저장
        final newRefresh = data is Map ? data['refresh'] as String? : null;
        if (newRefresh != null && newRefresh.isNotEmpty) {
          await tokenStorage.saveRefreshToken(newRefresh);
          try {
            if (await BiometricService.isBiometricEnabled()) {
              await tokenStorage.saveBiometricRefreshToken(newRefresh);
            }
          } catch (_) {}
        }
        return RefreshSessionOutcome.refreshed;
      }
      return RefreshSessionOutcome.authExpired;
    } on DioException catch (e) {
      final code = e.response?.statusCode;
      if (code == 401 || code == 403) {
        return RefreshSessionOutcome.authExpired;
      }
      return RefreshSessionOutcome.transientError;
    } catch (_) {
      return RefreshSessionOutcome.transientError;
    }
  }
}

/// DioException 또는 일반 예외로부터 서버가 전달한 한국어 상세 에러 메시지를 추출
String getDioErrorMessage(Object error) {
  if (error is DioException) {
    final response = error.response;
    if (response?.data != null) {
      final dynamic data = response!.data;
      if (data is Map) {
        if (data['detail'] != null) {
          return data['detail'].toString();
        }
        if (data['message'] != null) {
          return data['message'].toString();
        }
        if (data['error'] != null) {
          return data['error'].toString();
        }
        // 필드별 유효성 검사 에러 (예: {'category': ['이 필드는 null일 수 없습니다.']})
        final messages = <String>[];
        data.forEach((key, val) {
          if (val is List && val.isNotEmpty) {
            messages.add('$key: ${val.first}');
          } else if (val is String && val.trim().isNotEmpty) {
            messages.add('$key: $val');
          }
        });
        if (messages.isNotEmpty) {
          return messages.join('\n');
        }
      } else if (data is List && data.isNotEmpty) {
        return data.first.toString();
      } else if (data is String && data.isNotEmpty) {
        final lower = data.toLowerCase();
        if (lower.contains('<html') || lower.contains('<!doctype')) {
          return '서버와 통신 중 오류가 발생했습니다.';
        }
        return data;
      }
    }
    if (error.type == DioExceptionType.connectionTimeout ||
        error.type == DioExceptionType.receiveTimeout) {
      return '서버 응답 시간이 초과되었습니다.';
    }
    if (error.type == DioExceptionType.connectionError) {
      return '서버에 연결할 수 없습니다. 네트워크를 확인해 주세요.';
    }
  }
  return error.toString();
}

/// DioException 응답 본문에서 DRF 오류 메시지(`detail`/`error`/`message`/필드 검증/리스트)를 안전하게 추출
String extractDioDetailMessage(DioException e, String fallback) {
  final data = e.response?.data;
  if (data is Map) {
    for (final key in const ['detail', 'error', 'message']) {
      final val = data[key];
      if (val != null && val.toString().trim().isNotEmpty) {
        return val.toString();
      }
    }
    final messages = <String>[];
    data.forEach((key, val) {
      if (val is List && val.isNotEmpty) {
        messages.add(val.first.toString());
      } else if (val is String && val.trim().isNotEmpty) {
        messages.add(val);
      }
    });
    if (messages.isNotEmpty) {
      return messages.join('\n');
    }
  } else if (data is List && data.isNotEmpty && data.first != null) {
    final msg = data.first.toString().trim();
    if (msg.isNotEmpty) return msg;
  }
  return fallback;
}
