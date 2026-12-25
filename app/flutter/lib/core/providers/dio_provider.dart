import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../api/api_client.dart';
import '../storage/token_storage.dart';
import 'auth_provider.dart';

/// TokenStorage 프로바이더 (싱글톤)
final tokenStorageProvider = Provider<TokenStorage>((ref) {
  return TokenStorage();
});

/// Dio 프로바이더 (AuthInterceptor 포함)
final dioProvider = Provider<Dio>((ref) {
  final tokenStorage = ref.watch(tokenStorageProvider);
  final dio = createDio(
    tokenStorage,
    onSessionExpired: () {
      ref.read(authProvider.notifier).logout(isSessionExpired: true);
    },
  );
  ref.onDispose(dio.close);
  return dio;
});
