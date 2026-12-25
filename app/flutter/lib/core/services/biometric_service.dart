import 'package:flutter/services.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:local_auth/local_auth.dart';

class BiometricService {
  static final LocalAuthentication _auth = LocalAuthentication();
  static const _storage = FlutterSecureStorage(
    aOptions: AndroidOptions(encryptedSharedPreferences: true),
    iOptions: IOSOptions(accessibility: KeychainAccessibility.first_unlock_this_device),
  );
  static const _biometricEnabledKey = 'BIOMETRIC_AUTH_ENABLED';

  /// 기기 및 OS에서 생체 인증을 지원하고 등록된 정보가 있는지 여부
  static Future<bool> canAuthenticate() async {
    try {
      final bool canCheckBiometrics = await _auth.canCheckBiometrics;
      final bool isDeviceSupported = await _auth.isDeviceSupported();
      return canCheckBiometrics && isDeviceSupported;
    } catch (_) {
      return false;
    }
  }

  /// 사용 가능한 생체 인증 수단 목록 조회 (지문, Face ID, 홍채 등)
  static Future<List<BiometricType>> getAvailableBiometrics() async {
    try {
      return await _auth.getAvailableBiometrics();
    } catch (_) {
      return [];
    }
  }

  /// 생체 인증 유형 한글 명칭 (예: "Face ID", "지문 인식", "생체 인증")
  static Future<String> getBiometricLabel() async {
    final biometrics = await getAvailableBiometrics();
    if (biometrics.contains(BiometricType.face)) {
      return 'Face ID';
    } else if (biometrics.contains(BiometricType.fingerprint) ||
        biometrics.contains(BiometricType.strong) ||
        biometrics.contains(BiometricType.weak)) {
      return '지문 인식';
    } else if (biometrics.contains(BiometricType.iris)) {
      return '홍채 인식';
    }
    return '생체 인증';
  }

  /// 사용자가 앱 내에서 생체 인증 결재를 활성화했는지 여부 (기본값: 기기가 지원하면 true)
  static Future<bool> isBiometricEnabled() async {
    try {
      final value = await _storage.read(key: _biometricEnabledKey);
      if (value == null) {
        // 초기 설정이 없으면 기기 지원 여부에 따라 기본 활성화
        return await canAuthenticate();
      }
      return value == 'true';
    } catch (_) {
      return false;
    }
  }

  /// 생체 인증 사용 설정 변경
  static Future<void> setBiometricEnabled(bool enabled) async {
    try {
      await _storage.write(key: _biometricEnabledKey, value: enabled.toString());
    } catch (_) {}
  }

  /// 생체 인증 실행
  /// - [forceAuth]: true이면 설정에서 아직 생체 인증이 꺼져 있어도(예: 설정 활성화 시점)
  ///   건너뛰지 않고 실제 OS 생체 인증 팝업을 호출합니다.
  static Future<BiometricAuthResult> authenticate({
    String reason = '전자결재 승인을 위해 본인 인증을 진행합니다.',
    bool forceAuth = false,
  }) async {
    try {
      // 비강제 인증(결재 승인 등)은 설정/기기 미지원 여부를 먼저 검사해 영구 차단을 방지
      if (!forceAuth) {
        final isEnabled = await isBiometricEnabled();
        if (!isEnabled) {
          return BiometricAuthResult.success;
        }
      }

      final canAuth = await canAuthenticate();
      if (!canAuth) {
        return BiometricAuthResult.notAvailable;
      }

      final bool didAuthenticate = await _auth.authenticate(
        localizedReason: reason,
        options: const AuthenticationOptions(
          stickyAuth: true,
          biometricOnly: false, // 생체 인증 실패 시 디바이스 PIN/패턴 폴백 허용
          useErrorDialogs: true,
        ),
      );

      return didAuthenticate
          ? BiometricAuthResult.success
          : BiometricAuthResult.canceled;
    } on PlatformException catch (e) {
      if (e.code == 'NotAvailable' || e.code == 'NotEnrolled' || e.code == 'PasscodeNotSet') {
        return BiometricAuthResult.notAvailable;
      } else if (e.code == 'LockedOut' || e.code == 'PermanentlyLockedOut') {
        return BiometricAuthResult.lockedOut;
      } else if (e.code == 'UserCanceled' || e.code == 'SystemCanceled') {
        return BiometricAuthResult.canceled;
      }
      return BiometricAuthResult.failed;
    } catch (_) {
      return BiometricAuthResult.failed;
    }
  }
}

enum BiometricAuthResult {
  success,
  canceled,
  failed,
  notAvailable,
  lockedOut,
}
