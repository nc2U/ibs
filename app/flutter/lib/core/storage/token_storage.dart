import 'package:flutter_secure_storage/flutter_secure_storage.dart';

class TokenStorage {
  final _storage = const FlutterSecureStorage(
    aOptions: AndroidOptions(encryptedSharedPreferences: true),
    iOptions: IOSOptions(accessibility: KeychainAccessibility.first_unlock_this_device),
  );

  String? _cachedAccessToken;
  String? _cachedRefreshToken;

  static const _accessTokenKey = 'ACCESS_TOKEN';
  static const _refreshTokenKey = 'REFRESH_TOKEN';
  static const _biometricRefreshTokenKey = 'BIOMETRIC_REFRESH_TOKEN';
  static const _savedEmailKey = 'SAVED_EMAIL';
  static const _cachedUserKey = 'CACHED_USER_DATA';

  String? _inMemoryUserData;

  Future<String?> _safeRead(String key) async {
    try {
      return await _storage.read(key: key);
    } catch (_) {
      // Android Keystore 손상(BadPaddingException/AEADBadTagException) 시 키 초기화
      try {
        await _storage.delete(key: key);
      } catch (_) {}
      return null;
    }
  }

  Future<void> _safeWrite(String key, String value) async {
    try {
      await _storage.write(key: key, value: value);
    } catch (_) {}
  }

  Future<void> _safeDelete(String key) async {
    try {
      await _storage.delete(key: key);
    } catch (_) {}
  }

  // Cached User Data (JSON string)
  Future<void> saveUserData(String userJson) async {
    _inMemoryUserData = userJson;
    await _safeWrite(_cachedUserKey, userJson);
  }

  Future<String?> getUserData() async {
    if (_inMemoryUserData != null && _inMemoryUserData!.isNotEmpty) {
      return _inMemoryUserData;
    }
    _inMemoryUserData = await _safeRead(_cachedUserKey);
    return _inMemoryUserData;
  }

  Future<void> clearUserData() async {
    _inMemoryUserData = null;
    await _safeDelete(_cachedUserKey);
  }

  // Access Token 저장/읽기/삭제
  Future<void> saveAccessToken(String token) async {
    _cachedAccessToken = token;
    await _safeWrite(_accessTokenKey, token);
  }

  Future<String?> getAccessToken() async {
    if (_cachedAccessToken != null && _cachedAccessToken!.isNotEmpty) {
      return _cachedAccessToken;
    }
    _cachedAccessToken = await _safeRead(_accessTokenKey);
    return _cachedAccessToken;
  }

  // Refresh Token 저장/읽기/삭제
  Future<void> saveRefreshToken(String token) async {
    _cachedRefreshToken = token;
    await _safeWrite(_refreshTokenKey, token);
  }

  Future<void> saveBiometricRefreshToken(String token) async {
    await _safeWrite(_biometricRefreshTokenKey, token);
  }

  Future<String?> getRefreshToken() async {
    if (_cachedRefreshToken != null && _cachedRefreshToken!.isNotEmpty) {
      return _cachedRefreshToken;
    }
    _cachedRefreshToken = await _safeRead(_refreshTokenKey);
    return _cachedRefreshToken;
  }

  Future<String?> getBiometricRefreshToken() async {
    return await _safeRead(_biometricRefreshTokenKey);
  }

  Future<void> clearBiometricRefreshToken() async {
    await _safeDelete(_biometricRefreshTokenKey);
  }

  // 저장된 이메일
  Future<void> saveSavedEmail(String email) async {
    await _safeWrite(_savedEmailKey, email);
  }

  Future<String?> getSavedEmail() async {
    return await _safeRead(_savedEmailKey);
  }

  Future<void> clearSavedEmail() async {
    await _safeDelete(_savedEmailKey);
  }

  // 모든 토큰 삭제 (일반 로그아웃 시 생체 로그인 토큰은 보존, 세션 만료 시에는 삭제)
  Future<void> clearTokens({bool clearBiometric = false}) async {
    _cachedAccessToken = null;
    _cachedRefreshToken = null;
    _inMemoryUserData = null;
    await _safeDelete(_accessTokenKey);
    await _safeDelete(_refreshTokenKey);
    await _safeDelete(_cachedUserKey);
    if (clearBiometric) {
      await clearBiometricRefreshToken();
    }
  }
}
