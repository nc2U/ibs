import 'dart:convert';
import 'dart:io';
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:freezed_annotation/freezed_annotation.dart';
import 'package:path_provider/path_provider.dart';
import '../api/api_client.dart';
import '../models/user_model.dart';
import '../services/fcm_service.dart';
import 'dio_provider.dart';
import 'docs_context_provider.dart';
import 'project_provider.dart';
import 'share_payload_provider.dart';

part 'auth_provider.freezed.dart';

/// 세션 변경 식별자 (로그아웃 또는 로그인 시마다 증가하여 세션 종속 프로바이더 자동 초기화)
final authSessionVersionProvider = StateProvider<int>((ref) => 0);

// ── 인증 상태 모델 ─────────────────────────────────────────────────────────────
@freezed
class AuthState with _$AuthState {
  const factory AuthState.authenticated({required String accessToken}) = _Authenticated;
  const factory AuthState.unauthenticated() = _Unauthenticated;
  const factory AuthState.loading() = _Loading;
}

// ── AuthNotifier ───────────────────────────────────────────────────────────────
class AuthNotifier extends AsyncNotifier<AuthState> {
  bool _isLoggingOut = false;

  @override
  Future<AuthState> build() async {
    final tokenStorage = ref.read(tokenStorageProvider);
    final token = await tokenStorage.getAccessToken();
    if (token != null && token.isNotEmpty) {
      return AuthState.authenticated(accessToken: token);
    }
    return const AuthState.unauthenticated();
  }

  Future<void> logout({bool isSessionExpired = false}) async {
    if (_isLoggingOut) return;
    _isLoggingOut = true;
    try {
      final dio = ref.read(dioProvider);
      final tokenStorage = ref.read(tokenStorageProvider);
      final accessToken = await tokenStorage.getAccessToken();

      // 진행 중인 토큰 리프레시 응답이 로그아웃 후 토큰을 재저장하지 못하도록 세대 무효화
      for (final interceptor
          in dio.interceptors.whereType<AuthInterceptor>()) {
        interceptor.invalidateSession();
      }

      // 유효 토큰이 살아있는 능동 로그아웃일 때만 서버에 FCM 비활성화 요청 (세션 만료 시 401 재귀 방지)
      if (!isSessionExpired && accessToken != null && accessToken.isNotEmpty) {
        await FcmService.deactivateTokenOnLogout(dio);
      } else {
        await FcmService.resetLocalStateOnLogout();
      }

      await tokenStorage.clearTokens(clearBiometric: isSessionExpired);
      if (!kIsWeb) {
        try {
          final tempDir = await getTemporaryDirectory();
          if (await tempDir.exists()) {
            await for (final entity in tempDir.list()) {
              if (entity is File && entity.uri.pathSegments.last.startsWith('doc_')) {
                try {
                  await entity.delete();
                } catch (_) {}
              }
            }
          }
        } catch (_) {}
      }
      ref.read(pendingSharePayloadProvider.notifier).clear();
      ref.read(selectedWorkspaceProvider.notifier).state = null;
      ref.read(selectedRealEstateProjectProvider.notifier).state = null;
      ref.read(docsContextProvider.notifier).state = DocsContext.all();
      ref.read(authSessionVersionProvider.notifier).state++;
      state = const AsyncData(AuthState.unauthenticated());
    } finally {
      _isLoggingOut = false;
    }
  }

  void setAuthenticated(String accessToken) {
    for (final interceptor
        in ref.read(dioProvider).interceptors.whereType<AuthInterceptor>()) {
      interceptor.invalidateSession();
      interceptor.resetSessionExpiredFlag();
    }
    ref.read(selectedWorkspaceProvider.notifier).state = null;
    ref.read(selectedRealEstateProjectProvider.notifier).state = null;
    ref.read(docsContextProvider.notifier).state = DocsContext.all();
    ref.read(authSessionVersionProvider.notifier).state++;
    state = AsyncData(AuthState.authenticated(accessToken: accessToken));
  }
}

// ── 프로바이더 ──────────────────────────────────────────────────────────────────
final authProvider = AsyncNotifierProvider<AuthNotifier, AuthState>(
  AuthNotifier.new,
);

/// 간편 인증 여부 확인 (go_router 가드에서 사용)
final isAuthenticatedProvider = Provider<bool>((ref) {
  return ref.watch(authProvider).maybeWhen(
    data: (state) => state.maybeWhen(
      authenticated: (_) => true,
      orElse: () => false,
    ),
    orElse: () => false,
  );
});

/// 현재 로그인 사용자 정보 프로바이더 (로컬 캐시 즉시 반환 + 백그라운드 API 동기화)
final currentUserProvider = FutureProvider<UserModel?>((ref) async {
  final authState = ref.watch(authProvider).valueOrNull;
  if (authState == null) return null;

  final token = authState.maybeWhen(
    authenticated: (t) => t,
    orElse: () => null,
  );
  if (token == null || token.isEmpty) return null;

  final tokenStorage = ref.read(tokenStorageProvider);
  final dio = ref.watch(dioProvider);
  final sessionVersion = ref.watch(authSessionVersionProvider);
  var disposed = false;
  ref.onDispose(() => disposed = true);

  try {
    // 1. JWT base64 payload 디코딩 (user_id 추출)
    final parts = token.split('.');
    if (parts.length >= 2) {
      final normalized = base64Url.normalize(parts[1]);
      final payloadString = utf8.decode(base64Url.decode(normalized));
      final payload = jsonDecode(payloadString) as Map<String, dynamic>;
      final userId = payload['user_id'];

      // 2. 로컬 캐시된 프로필이 현재 토큰 user_id 와 일치할 때만 로드
      UserModel? cachedUser;
      final cachedJsonStr = await tokenStorage.getUserData();
      if (disposed || ref.read(authSessionVersionProvider) != sessionVersion) {
        return null;
      }
      if (cachedJsonStr != null && cachedJsonStr.isNotEmpty) {
        try {
          final decoded = jsonDecode(cachedJsonStr) as Map<String, dynamic>;
          final parsed = UserModel.fromJson(decoded);
          if (userId == null || parsed.pk.toString() == userId.toString()) {
            cachedUser = parsed;
          }
        } catch (_) {}
      }

      if (userId != null) {
        try {
          final res = await dio.get('/api/v1/user/$userId/');
          if (disposed || ref.read(authSessionVersionProvider) != sessionVersion) {
            return null;
          }
          final user = UserModel.fromJson(res.data as Map<String, dynamic>);
          // 최신 사용자 정보 캐싱 (세션 변경 이후 이전 계정의 PII 재저장 방지)
          await tokenStorage.saveUserData(jsonEncode(user.toJson()));
          return user;
        } catch (_) {
          if (disposed || ref.read(authSessionVersionProvider) != sessionVersion) {
            return null;
          }
          // 네트워크 실패/오프라인 시 캐시된 정보 반환
          if (cachedUser != null) return cachedUser;
          // 캐시도 없으면 JWT 페이로드 기반 최소 UserModel 생성
          final jwtUsername = payload['username'] as String? ?? '';
          if (jwtUsername.isNotEmpty) {
            return UserModel(
              pk: userId is int ? userId : int.tryParse('$userId') ?? 0,
              username: jwtUsername,
            );
          }
        }
      }
      return cachedUser;
    }
  } catch (_) {}
  return null;
});

/// 현재 로그인 사용자의 PK ID 즉시 반환 프로바이더 (네트워크 대기 없이 토큰에서 동기 추출)
final currentUserIdProvider = Provider<int?>((ref) {
  final authState = ref.watch(authProvider).valueOrNull;
  if (authState == null) return null;

  final token = authState.maybeWhen(
    authenticated: (t) => t,
    orElse: () => null,
  );
  if (token == null || token.isEmpty) return null;

  try {
    final parts = token.split('.');
    if (parts.length >= 2) {
      final normalized = base64Url.normalize(parts[1]);
      final payloadString = utf8.decode(base64Url.decode(normalized));
      final payload = jsonDecode(payloadString) as Map<String, dynamic>;
      final uid = payload['user_id'];
      if (uid is int) return uid;
      if (uid is num) return uid.toInt();
      if (uid is String) return int.tryParse(uid);
    }
  } catch (_) {}
  return null;
});

/// 전체 사용자/직원 목록 프로바이더 (대결자 지정, 업무 담당자 지정 등)
final usersListProvider = FutureProvider<List<UserModel>>((ref) async {
  ref.watch(authSessionVersionProvider);
  if (!ref.watch(isAuthenticatedProvider)) return [];
  final dio = ref.watch(dioProvider);
  final res = await dio.get('/api/v1/user/', queryParameters: {'limit': 500});
  final list = (res.data is List)
      ? res.data as List
      : ((res.data as Map<String, dynamic>)['results'] as List? ?? []);
  return list.map((e) => UserModel.fromJson(e as Map<String, dynamic>)).toList();
});
