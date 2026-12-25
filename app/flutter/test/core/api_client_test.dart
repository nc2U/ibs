import 'dart:convert';
import 'dart:typed_data';
import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_ibs/core/api/api_client.dart';
import 'package:mobile_ibs/core/constants/api_endpoints.dart';
import 'package:mobile_ibs/core/storage/token_storage.dart';

class _FakeTokenStorage implements TokenStorage {
  String? accessToken;
  String? refreshToken;
  String? biometricRefreshToken;
  String? savedEmail;
  String? userData;

  @override
  Future<void> clearBiometricRefreshToken() async {
    biometricRefreshToken = null;
  }

  @override
  Future<void> clearSavedEmail() async {
    savedEmail = null;
  }

  @override
  Future<void> clearTokens({bool clearBiometric = false}) async {
    accessToken = null;
    refreshToken = null;
    userData = null;
    if (clearBiometric) biometricRefreshToken = null;
  }

  @override
  Future<void> clearUserData() async {
    userData = null;
  }

  @override
  Future<String?> getAccessToken() async => accessToken;

  @override
  Future<String?> getBiometricRefreshToken() async => biometricRefreshToken;

  @override
  Future<String?> getRefreshToken() async => refreshToken;

  @override
  Future<String?> getSavedEmail() async => savedEmail;

  @override
  Future<String?> getUserData() async => userData;

  @override
  Future<void> saveAccessToken(String token) async {
    accessToken = token;
  }

  @override
  Future<void> saveBiometricRefreshToken(String token) async {
    biometricRefreshToken = token;
  }

  @override
  Future<void> saveRefreshToken(String token) async {
    refreshToken = token;
  }

  @override
  Future<void> saveSavedEmail(String email) async {
    savedEmail = email;
  }

  @override
  Future<void> saveUserData(String data) async {
    userData = data;
  }
}

typedef _AdapterHandler = Future<ResponseBody> Function(RequestOptions options);

class _FakeHttpClientAdapter implements HttpClientAdapter {
  final _AdapterHandler handler;

  _FakeHttpClientAdapter(this.handler);

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) =>
      handler(options);

  @override
  void close({bool force = false}) {}
}

void main() {
  group('isExternalApiUrl', () {
    test('treats relative and same-origin URLs as internal API URLs', () {
      const base = 'https://ibs.dyibs.com';
      expect(isExternalApiUrl('/api/v1/user/', base), isFalse);
      expect(isExternalApiUrl('/media/docs/file.pdf', base), isFalse);
      expect(isExternalApiUrl('https://ibs.dyibs.com/media/docs/file.pdf', base), isFalse);
    });

    test('treats external hosts and presigned URLs as external URLs', () {
      const base = 'https://ibs.dyibs.com';
      expect(isExternalApiUrl('https://s3.ap-northeast-2.amazonaws.com/bucket/doc.pdf', base), isTrue);
      expect(
        isExternalApiUrl('https://ibs.dyibs.com/minio/doc.pdf?X-Amz-Signature=abc', base),
        isTrue,
      );
      expect(isExternalApiUrl('http://ibs.dyibs.com/media/docs/file.pdf', base), isTrue);
    });

    test('handles uppercase HTTPS/HTTP schemes case-insensitively', () {
      const base = 'https://ibs.dyibs.com';
      expect(isExternalApiUrl('HTTPS://ibs.dyibs.com/media/docs/file.pdf', base), isFalse);
      expect(isExternalApiUrl('HTTPS://s3.amazonaws.com/bucket/doc.pdf', base), isTrue);
      expect(isExternalApiUrl('HTTP://ibs.dyibs.com/media/docs/file.pdf', base), isTrue);
    });
  });

  group('RetryInterceptor', () {
    test('retries GET requests on timeout up to maxRetries', () async {
      var calls = 0;
      final dio = Dio(BaseOptions(baseUrl: 'https://ibs.dyibs.com'));
      dio.httpClientAdapter = _FakeHttpClientAdapter((options) async {
        calls++;
        if (calls < 3) {
          throw DioException.connectionTimeout(
            timeout: const Duration(seconds: 1),
            requestOptions: options,
          );
        }
        return ResponseBody.fromString(
          jsonEncode({'ok': true}),
          200,
          headers: {
            Headers.contentTypeHeader: ['application/json'],
          },
        );
      });
      dio.interceptors.add(
        RetryInterceptor(
          dio: dio,
          maxRetries: 2,
          initialDelay: const Duration(milliseconds: 1),
        ),
      );

      final res = await dio.get<Map<String, dynamic>>('/api/v1/test/');
      expect(res.data?['ok'], isTrue);
      expect(calls, 3);
    });

    test('does not retry non-idempotent POST/PATCH/DELETE or FormData requests', () async {
      for (final method in ['POST', 'PATCH', 'DELETE']) {
        var calls = 0;
        final dio = Dio(BaseOptions(baseUrl: 'https://ibs.dyibs.com'));
        dio.httpClientAdapter = _FakeHttpClientAdapter((options) async {
          calls++;
          throw DioException.receiveTimeout(
            timeout: const Duration(seconds: 1),
            requestOptions: options,
          );
        });
        dio.interceptors.add(
          RetryInterceptor(
            dio: dio,
            maxRetries: 2,
            initialDelay: const Duration(milliseconds: 1),
          ),
        );

        await expectLater(
          dio.request<dynamic>('/api/v1/test/', options: Options(method: method)),
          throwsA(isA<DioException>()),
        );
        expect(calls, 1, reason: '$method should never be auto-retried');
      }

      var formDataCalls = 0;
      final dio = Dio(BaseOptions(baseUrl: 'https://ibs.dyibs.com'));
      dio.httpClientAdapter = _FakeHttpClientAdapter((options) async {
        formDataCalls++;
        throw DioException.receiveTimeout(
          timeout: const Duration(seconds: 1),
          requestOptions: options,
        );
      });
      dio.interceptors.add(
        RetryInterceptor(
          dio: dio,
          maxRetries: 2,
          initialDelay: const Duration(milliseconds: 1),
        ),
      );

      await expectLater(
        dio.post<dynamic>(
          '/api/v1/upload/',
          data: FormData.fromMap({'name': 'test'}),
        ),
        throwsA(isA<DioException>()),
      );
      expect(formDataCalls, 1);
    });
  });

  group('AuthInterceptor', () {
    test('keeps Authorization for same-host media downloads and strips for S3 URLs', () async {
      final storage = _FakeTokenStorage()..accessToken = 'valid-jwt';
      final recordedAuthHeaders = <String, String?>{};

      final dio = Dio(BaseOptions(baseUrl: 'https://ibs.dyibs.com'));
      dio.httpClientAdapter = _FakeHttpClientAdapter((options) async {
        recordedAuthHeaders[options.path] =
            options.headers['Authorization']?.toString();
        return ResponseBody.fromString('ok', 200);
      });
      dio.interceptors.add(AuthInterceptor(dio: dio, tokenStorage: storage));

      await dio.get<String>('https://ibs.dyibs.com/media/person/id.pdf');
      await dio.get<String>('https://s3.amazonaws.com/bucket/id.pdf?X-Amz-Signature=xyz');

      expect(
        recordedAuthHeaders['https://ibs.dyibs.com/media/person/id.pdf'],
        'Bearer valid-jwt',
      );
      expect(
        recordedAuthHeaders['https://s3.amazonaws.com/bucket/id.pdf?X-Amz-Signature=xyz'],
        isNull,
      );
    });

    test('fires onSessionExpired again after fresh login resets the guard', () async {
      final storage = _FakeTokenStorage()..accessToken = 'expired-token-1';
      var expiredCount = 0;

      final dio = Dio(BaseOptions(baseUrl: 'https://ibs.dyibs.com'));
      dio.httpClientAdapter = _FakeHttpClientAdapter((options) async {
        if (options.path.contains(ApiEndpoints.jwtCreate)) {
          return ResponseBody.fromString(
            jsonEncode({'access': 'token-2', 'refresh': ''}),
            200,
            headers: {
              Headers.contentTypeHeader: ['application/json'],
            },
          );
        }
        return ResponseBody.fromString(
          jsonEncode({'detail': 'Token is invalid or expired'}),
          401,
          headers: {
            Headers.contentTypeHeader: ['application/json'],
          },
        );
      });

      final interceptor = AuthInterceptor(
        dio: dio,
        tokenStorage: storage,
        onSessionExpired: () => expiredCount++,
      );
      dio.interceptors.add(interceptor);

      // 1st expiry
      await expectLater(
        dio.get<dynamic>('/api/v1/user/1/'),
        throwsA(isA<DioException>()),
      );
      expect(expiredCount, 1);

      // Re-login request resets _isNotifyingSessionExpired
      await dio.post<dynamic>(
        ApiEndpoints.jwtCreate,
        data: {'email': 'user@example.com', 'password': 'secret'},
      );
      await storage.saveAccessToken('expired-token-2');

      // 2nd expiry must notify again
      await expectLater(
        dio.get<dynamic>('/api/v1/user/1/'),
        throwsA(isA<DioException>()),
      );
      expect(expiredCount, 2);
    });

    test('preserves tokens and does not fire onSessionExpired when refresh hits transient error', () async {
      final storage = _FakeTokenStorage()
        ..accessToken = 'old-access'
        ..refreshToken = 'valid-refresh';
      var expiredCount = 0;

      final dio = Dio(BaseOptions(baseUrl: 'https://ibs.dyibs.com'));
      dio.httpClientAdapter = _FakeHttpClientAdapter((options) async {
        if (options.path.contains(ApiEndpoints.jwtRefresh)) {
          return ResponseBody.fromString(
            '<html>503 Service Unavailable</html>',
            503,
            headers: {
              Headers.contentTypeHeader: ['text/html'],
            },
          );
        }
        return ResponseBody.fromString(
          jsonEncode({'detail': 'Token expired'}),
          401,
          headers: {
            Headers.contentTypeHeader: ['application/json'],
          },
        );
      });

      dio.interceptors.add(
        AuthInterceptor(
          dio: dio,
          tokenStorage: storage,
          onSessionExpired: () => expiredCount++,
        ),
      );

      await expectLater(
        dio.get<dynamic>('/api/v1/user/1/'),
        throwsA(isA<DioException>()),
      );
      expect(expiredCount, 0);
      expect(storage.accessToken, 'old-access');
      expect(storage.refreshToken, 'valid-refresh');
    });

    test('clones finalized FormData on 401 retry after successful token refresh', () async {
      final storage = _FakeTokenStorage()
        ..accessToken = 'expired-access'
        ..refreshToken = 'valid-refresh';
      var uploadCalls = 0;

      final dio = Dio(BaseOptions(baseUrl: 'https://ibs.dyibs.com'));
      dio.httpClientAdapter = _FakeHttpClientAdapter((options) async {
        if (options.path.contains(ApiEndpoints.jwtRefresh)) {
          return ResponseBody.fromString(
            jsonEncode({'access': 'fresh-access', 'refresh': 'fresh-refresh'}),
            200,
            headers: {
              Headers.contentTypeHeader: ['application/json'],
            },
          );
        }
        if (options.path == '/api/v1/upload/') {
          uploadCalls++;
          if (uploadCalls == 1) {
            return ResponseBody.fromString(
              jsonEncode({'detail': 'Token expired'}),
              401,
              headers: {
                Headers.contentTypeHeader: ['application/json'],
              },
            );
          }
          expect(options.headers['Authorization'], 'Bearer fresh-access');
          return ResponseBody.fromString(
            jsonEncode({'uploaded': true}),
            200,
            headers: {
              Headers.contentTypeHeader: ['application/json'],
            },
          );
        }
        return ResponseBody.fromString('{}', 404);
      });

      dio.interceptors.add(
        AuthInterceptor(
          dio: dio,
          tokenStorage: storage,
        ),
      );

      final formData = FormData.fromMap({
        'name': 'report',
        'file': MultipartFile.fromBytes([1, 2, 3], filename: 'test.txt'),
      });

      final res = await dio.post<Map<String, dynamic>>(
        '/api/v1/upload/',
        data: formData,
      );
      expect(formData.isFinalized, isTrue);
      expect(uploadCalls, 2);
      expect(res.data?['uploaded'], isTrue);
    });
  });

  group('extractDioDetailMessage', () {
    test('extracts detail/error/message/list/field errors and falls back for HTML/null', () {
      final req = RequestOptions(path: '/api/v1/test/');
      final htmlErr = DioException(
        requestOptions: req,
        response: Response(
          requestOptions: req,
          statusCode: 502,
          data: '<html>Bad Gateway</html>',
        ),
      );
      final listErr = DioException(
        requestOptions: req,
        response: Response(
          requestOptions: req,
          statusCode: 400,
          data: ['정산 마감일(2026-11-30) 이전의 거래는 수정할 수 없습니다.'],
        ),
      );
      final detailErr = DioException(
        requestOptions: req,
        response: Response(
          requestOptions: req,
          statusCode: 400,
          data: {'detail': '권한이 없습니다.'},
        ),
      );
      final errorKeyErr = DioException(
        requestOptions: req,
        response: Response(
          requestOptions: req,
          statusCode: 400,
          data: {'error': 'valid integer project parameter is required'},
        ),
      );
      final messageErr = DioException(
        requestOptions: req,
        response: Response(
          requestOptions: req,
          statusCode: 400,
          data: {'message': '처리에 실패했습니다.'},
        ),
      );
      final fieldErr = DioException(
        requestOptions: req,
        response: Response(
          requestOptions: req,
          statusCode: 400,
          data: {'content': ['이 필드는 100자 이하여야 합니다.']},
        ),
      );

      expect(extractDioDetailMessage(htmlErr, '기본 오류'), '기본 오류');
      expect(
        extractDioDetailMessage(listErr, '기본 오류'),
        '정산 마감일(2026-11-30) 이전의 거래는 수정할 수 없습니다.',
      );
      expect(extractDioDetailMessage(detailErr, '기본 오류'), '권한이 없습니다.');
      expect(
        extractDioDetailMessage(errorKeyErr, '기본 오류'),
        'valid integer project parameter is required',
      );
      expect(extractDioDetailMessage(messageErr, '기본 오류'), '처리에 실패했습니다.');
      expect(
        extractDioDetailMessage(fieldErr, '기본 오류'),
        '이 필드는 100자 이하여야 합니다.',
      );
    });
  });

  group('Batch 1 AuthInterceptor / Retry / Error masking hardening', () {
    test('invalidateSession during in-flight refresh prevents token resurrection', () async {
      final storage = _FakeTokenStorage()
        ..accessToken = 'old-access'
        ..refreshToken = 'old-refresh';
      final dio = Dio(BaseOptions(baseUrl: 'https://ibs.dyibs.com'));
      final interceptor = AuthInterceptor(dio: dio, tokenStorage: storage);
      dio.httpClientAdapter = _FakeHttpClientAdapter((options) async {
        // Simulate logout / account switch happening while refresh HTTP call is in flight
        interceptor.invalidateSession();
        storage.accessToken = 'new-user-access';
        storage.refreshToken = 'new-user-refresh';
        return ResponseBody.fromString(
          jsonEncode({'access': 'stale-access', 'refresh': 'stale-refresh'}),
          200,
          headers: {Headers.contentTypeHeader: ['application/json']},
        );
      });

      final outcome = await interceptor.refreshSessionTokenOutcome();
      expect(outcome, RefreshSessionOutcome.authExpired);
      expect(storage.accessToken, 'new-user-access');
      expect(storage.refreshToken, 'new-user-refresh');
    });

    test('refreshSessionTokenOutcome distinguishes authExpired vs transientError', () async {
      final storage = _FakeTokenStorage()
        ..accessToken = 'a'
        ..refreshToken = 'r';
      final dio500 = Dio(BaseOptions(baseUrl: 'https://ibs.dyibs.com'));
      dio500.httpClientAdapter = _FakeHttpClientAdapter((options) async {
        return ResponseBody.fromString('server error', 500);
      });
      final i500 = AuthInterceptor(dio: dio500, tokenStorage: storage);
      expect(await i500.refreshSessionTokenOutcome(), RefreshSessionOutcome.transientError);

      final dio401 = Dio(BaseOptions(baseUrl: 'https://ibs.dyibs.com'));
      dio401.httpClientAdapter = _FakeHttpClientAdapter((options) async {
        return ResponseBody.fromString(jsonEncode({'detail': 'expired'}), 401);
      });
      final i401 = AuthInterceptor(dio: dio401, tokenStorage: storage);
      expect(await i401.refreshSessionTokenOutcome(), RefreshSessionOutcome.authExpired);
    });

    test('RetryInterceptor skips ResponseType.stream requests', () async {
      var calls = 0;
      final dio = Dio(BaseOptions(baseUrl: 'https://ibs.dyibs.com'));
      dio.httpClientAdapter = _FakeHttpClientAdapter((options) async {
        calls++;
        throw DioException.receiveTimeout(
          timeout: const Duration(seconds: 1),
          requestOptions: options,
        );
      });
      dio.interceptors.add(
        RetryInterceptor(
          dio: dio,
          maxRetries: 2,
          initialDelay: const Duration(milliseconds: 1),
        ),
      );

      await expectLater(
        dio.get<ResponseBody>(
          '/api/v1/notifications/stream/',
          options: Options(responseType: ResponseType.stream),
        ),
        throwsA(isA<DioException>()),
      );
      expect(calls, 1);
    });

    test('getDioErrorMessage masks HTML error bodies', () {
      final req = RequestOptions(path: '/api/v1/test/');
      final htmlErr = DioException(
        requestOptions: req,
        response: Response(
          requestOptions: req,
          statusCode: 502,
          data: '<!DOCTYPE html><html><body>502 Bad Gateway</body></html>',
        ),
      );
      final msg = getDioErrorMessage(htmlErr);
      expect(msg.toLowerCase().contains('<html'), isFalse);
      expect(msg.toLowerCase().contains('<!doctype'), isFalse);
    });
  });
}
