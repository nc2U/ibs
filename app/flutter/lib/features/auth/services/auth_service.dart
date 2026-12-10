import 'dart:convert';
import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../core/constants/api_endpoints.dart';
import '../../../core/providers/dio_provider.dart';
import '../../../core/services/biometric_service.dart';
import '../../../core/services/fcm_service.dart';
import '../../../core/storage/token_storage.dart';

class AuthService {
  final Dio _dio;
  final TokenStorage _tokenStorage;

  AuthService({required Dio dio, required TokenStorage tokenStorage})
      : _dio = dio,
        _tokenStorage = tokenStorage;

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

  /// Django SimpleJWT 로그인 (/api/v1/token/)
  Future<Map<String, dynamic>> login({
    required String email,
    required String password,
    bool rememberEmail = true,
  }) async {
    try {
      final normalizedEmail = email.trim();
      final prevSavedEmail = await _tokenStorage.getSavedEmail();
      final existingBioRefresh = await _tokenStorage.getBiometricRefreshToken();
      final prevBioUserId = _extractJwtUserId(existingBioRefresh);

      final response = await _dio.post(
        ApiEndpoints.jwtCreate,
        data: {'email': normalizedEmail, 'password': password},
      );

      final data = response.data as Map<String, dynamic>;
      final accessToken  = data['access']  as String;
      final refreshToken = data['refresh'] as String;
      final newUserId =
          _extractJwtUserId(accessToken) ?? _extractJwtUserId(refreshToken);

      final isBioOwnerMismatch = prevBioUserId != null &&
          newUserId != null &&
          prevBioUserId != newUserId;
      final isEmailChanged = prevSavedEmail != null &&
          prevSavedEmail.isNotEmpty &&
          prevSavedEmail.toLowerCase() != normalizedEmail.toLowerCase();
      final isAccountChanged = isBioOwnerMismatch || isEmailChanged;

      // 이전 계정의 프로필 캐시 초기화
      await _tokenStorage.clearUserData();
      await _tokenStorage.saveAccessToken(accessToken);
      await _tokenStorage.saveRefreshToken(refreshToken);

      // 생체 인증 사용 설정이 켜져 있고 계정이 동일한 경우 새 토큰으로 갱신하고,
      // 꺼져 있거나 계정이 변경된 경우 이전 계정의 생체 설정/토큰을 완전 해제
      final isBioEnabled = await BiometricService.isBiometricEnabled();
      if (isAccountChanged) {
        await BiometricService.setBiometricEnabled(false);
        await _tokenStorage.clearBiometricRefreshToken();
      } else if (isBioEnabled) {
        await _tokenStorage.saveBiometricRefreshToken(refreshToken);
      } else {
        await _tokenStorage.clearBiometricRefreshToken();
      }

      // 이메일 기억하기 설정 여부에 따라 저장 또는 삭제
      if (rememberEmail) {
        await _tokenStorage.saveSavedEmail(normalizedEmail);
      } else {
        await _tokenStorage.clearSavedEmail();
      }

      return {'success': true, 'access': accessToken, 'refresh': refreshToken};
    } on DioException catch (e) {
      return {'success': false, 'message': _parseDioError(e, defaultMessage: '로그인에 실패했습니다.')};
    } catch (_) {
      return {'success': false, 'message': '서버와의 통신 중 예기치 않은 오류가 발생했습니다.'};
    }
  }

  /// 생체 인증(Face ID / 지문)으로 로그인 가능 여부
  Future<bool> canBiometricLogin() async {
    final canAuth = await BiometricService.canAuthenticate();
    if (!canAuth) return false;
    final isEnabled = await BiometricService.isBiometricEnabled();
    if (!isEnabled) return false;
    final refreshToken = await _tokenStorage.getBiometricRefreshToken();
    return refreshToken != null && refreshToken.isNotEmpty;
  }

  /// 저장된 이메일 조회
  Future<String?> getSavedEmail() async {
    return await _tokenStorage.getSavedEmail();
  }

  /// 생체 인증(Face ID / 지문) 로그인 수행
  Future<Map<String, dynamic>> loginWithBiometrics() async {
    try {
      final label = await BiometricService.getBiometricLabel();
      final bioResult = await BiometricService.authenticate(
        reason: 'IBS 워크스페이스 로그인을 위해 $label 본인 인증을 진행합니다.',
        forceAuth: true,
      );

      if (bioResult != BiometricAuthResult.success) {
        if (bioResult == BiometricAuthResult.canceled) {
          return {'success': false, 'canceled': true};
        }
        if (bioResult == BiometricAuthResult.lockedOut) {
          return {'success': false, 'message': '생체 인증 시도 횟수를 초과했습니다. 비밀번호로 로그인해 주세요.'};
        }
        if (bioResult == BiometricAuthResult.notAvailable) {
          return {'success': false, 'message': '기기에서 생체 인증을 사용할 수 없습니다. 기기 설정을 확인해 주세요.'};
        }
        return {'success': false, 'message': '생체 인증에 실패했습니다.'};
      }

      final refreshToken = await _tokenStorage.getBiometricRefreshToken();
      if (refreshToken == null || refreshToken.isEmpty) {
        return {'success': false, 'message': '저장된 인증 정보가 없습니다. 비밀번호로 먼저 로그인해 주세요.'};
      }

      final response = await _dio.post(
        ApiEndpoints.jwtRefresh,
        data: {'refresh': refreshToken},
      );

      final data = response.data as Map<String, dynamic>;
      final accessToken = data['access'] as String;
      await _tokenStorage.clearUserData();
      await _tokenStorage.saveAccessToken(accessToken);

      // ROTATE_REFRESH_TOKENS=False 인 경우에도 일반 세션 REFRESH_TOKEN을 복원해야
      // 이후 AuthInterceptor._tryRefresh()에서 정상적으로 토큰 갱신이 가능함
      final activeRefresh = (data.containsKey('refresh') && data['refresh'] != null)
          ? data['refresh'] as String
          : refreshToken;
      await _tokenStorage.saveRefreshToken(activeRefresh);
      await _tokenStorage.saveBiometricRefreshToken(activeRefresh);

      return {'success': true, 'access': accessToken, 'refresh': activeRefresh};
    } on DioException catch (e) {
      if (e.response?.statusCode == 401) {
        // 리프레시 토큰 만료 또는 폐기 시 로컬 생체 토큰 삭제
        await _tokenStorage.clearBiometricRefreshToken();
        return {'success': false, 'message': '인증 세션이 만료되었습니다. 비밀번호로 다시 로그인해 주세요.'};
      }
      return {'success': false, 'message': _parseDioError(e, defaultMessage: '생체 인증 로그인에 실패했습니다.')};
    } catch (_) {
      return {'success': false, 'message': '생체 로그인 처리 중 오류가 발생했습니다.'};
    }
  }

  /// 비밀번호 재설정 이메일 발송 요청 (/api/v1/password-reset/)
  Future<Map<String, dynamic>> requestPasswordReset({required String email}) async {
    try {
      final response = await _dio.post(
        ApiEndpoints.passwordReset,
        data: {'email': email.trim()},
      );
      final data = response.data;
      final detail = (data is Map && data['detail'] != null)
          ? data['detail'].toString()
          : '비밀번호 재설정을 위한 이메일을 발송했습니다.';
      return {'success': true, 'message': detail};
    } on DioException catch (e) {
      return {
        'success': false,
        'message': _parseDioError(e, defaultMessage: '비밀번호 재설정 요청에 실패했습니다.'),
      };
    } catch (_) {
      return {'success': false, 'message': '서버와의 통신 중 예기치 않은 오류가 발생했습니다.'};
    }
  }

  /// 로그아웃 (FCM 기기 토큰 비활성화 + 일반 세션 토큰 삭제, 생체 로그인 세션은 유지)
  Future<void> logout() async {
    await FcmService.deactivateTokenOnLogout(_dio);
    await _tokenStorage.clearTokens(clearBiometric: false);
  }

  /// 로그인 상태 확인
  Future<bool> isLoggedIn() async {
    final token = await _tokenStorage.getAccessToken();
    return token != null && token.isNotEmpty;
  }

  /// DioException 에러 파싱 유틸리티
  String _parseDioError(DioException e, {required String defaultMessage}) {
    switch (e.type) {
      case DioExceptionType.connectionTimeout:
      case DioExceptionType.sendTimeout:
      case DioExceptionType.receiveTimeout:
        return '서버 응답 시간이 초과되었습니다. 네트워크 연결을 확인하고 다시 시도해 주세요.';
      case DioExceptionType.connectionError:
        return '서버와 연결할 수 없습니다. 인터넷 상태를 확인해 주세요.';
      case DioExceptionType.badResponse:
        final statusCode = e.response?.statusCode;
        final responseData = e.response?.data;

        if (statusCode == 401) {
          final detail = (responseData is Map) ? responseData['detail']?.toString() : null;
          if (detail != null && detail.contains('No active account found')) {
            return '등록되지 않은 이메일이거나 비밀번호가 일치하지 않습니다.';
          }
          return '이메일 또는 비밀번호가 일치하지 않습니다.';
        }

        if (responseData is Map) {
          if (responseData.containsKey('detail')) {
            return responseData['detail'].toString();
          }
          final messages = <String>[];
          responseData.forEach((key, value) {
            if (value is List) {
              messages.addAll(value.map((v) => '$v'));
            } else if (value is String) {
              messages.add(value);
            }
          });
          if (messages.isNotEmpty) {
            return messages.join('\n');
          }
        }
        return defaultMessage;
      default:
        return defaultMessage;
    }
  }
}

/// AuthService Riverpod 프로바이더
final authServiceProvider = Provider<AuthService>((ref) {
  return AuthService(
    dio: ref.watch(dioProvider),
    tokenStorage: ref.watch(tokenStorageProvider),
  );
});
