import 'dart:io';
import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:package_info_plus/package_info_plus.dart';
import '../constants/api_endpoints.dart';

/// 앱 업데이트 긴급도
enum AppUpdateUrgency {
  none,
  recommended,
  force,
}

/// 앱 버전 비교 결과 모델
class AppUpdateInfo {
  final AppUpdateUrgency urgency;
  final String currentVersion;
  final String latestVersion;
  final String minVersion;
  final String storeUrl;
  final String message;

  const AppUpdateInfo({
    required this.urgency,
    this.currentVersion = '',
    this.latestVersion = '',
    this.minVersion = '',
    this.storeUrl = '',
    this.message = '',
  });

  static const AppUpdateInfo none = AppUpdateInfo(
    urgency: AppUpdateUrgency.none,
  );

  bool get needsUpdate => urgency != AppUpdateUrgency.none;
  bool get isForce => urgency == AppUpdateUrgency.force;
}

/// SemVer 문자열 비교 (`1.2.3` 형태, `+build` / `-prerelease` 접미사 제거)
/// - 반환값: current < target 이면 음수, 같으면 0, current > target 이면 양수
int compareSemver(String current, String target) {
  List<int> parse(String raw) {
    final cleaned = raw.trim().split('+').first.split('-').first.trim();
    if (cleaned.isEmpty) return const [];
    final parts = cleaned.split('.');
    final result = <int>[];
    for (final part in parts) {
      final value = int.tryParse(part.trim());
      if (value == null || value < 0) return const [];
      result.add(value);
    }
    return result;
  }

  final a = parse(current);
  final b = parse(target);
  if (a.isEmpty || b.isEmpty) return 0;

  final maxLen = a.length > b.length ? a.length : b.length;
  for (var i = 0; i < maxLen; i++) {
    final av = i < a.length ? a[i] : 0;
    final bv = i < b.length ? b[i] : 0;
    if (av != bv) return av.compareTo(bv);
  }
  return 0;
}

/// 서버 플랫폼 정책과 현재 앱 버전/빌드 번호를 비교해 업데이트 안내 여부 판정
AppUpdateInfo evaluateAppUpdate({
  required String currentVersion,
  required int currentBuild,
  required Map<String, dynamic> platformConfig,
  required String message,
}) {
  final minVersion = platformConfig['min_version']?.toString().trim() ?? '';
  final latestVersion = platformConfig['latest_version']?.toString().trim() ?? '';
  final minBuildRaw = platformConfig['min_build'];
  final minBuild = minBuildRaw is int
      ? minBuildRaw
      : int.tryParse(minBuildRaw?.toString() ?? '') ?? 0;
  final storeUrl = platformConfig['store_url']?.toString().trim() ?? '';

  final isBelowMinVersion =
      minVersion.isNotEmpty && compareSemver(currentVersion, minVersion) < 0;
  final isBelowMinBuild =
      minBuild > 0 && currentBuild > 0 && currentBuild < minBuild;

  if (isBelowMinVersion || isBelowMinBuild) {
    return AppUpdateInfo(
      urgency: AppUpdateUrgency.force,
      currentVersion: currentVersion,
      latestVersion: latestVersion.isNotEmpty ? latestVersion : minVersion,
      minVersion: minVersion,
      storeUrl: storeUrl,
      message: message,
    );
  }

  if (latestVersion.isNotEmpty &&
      compareSemver(currentVersion, latestVersion) < 0) {
    return AppUpdateInfo(
      urgency: AppUpdateUrgency.recommended,
      currentVersion: currentVersion,
      latestVersion: latestVersion,
      minVersion: minVersion,
      storeUrl: storeUrl,
      message: message,
    );
  }

  return AppUpdateInfo.none;
}

/// 서버 버전 정책 조회 서비스 (실패 시 항상 fail-open으로 `AppUpdateInfo.none` 반환)
class AppVersionService {
  const AppVersionService._();

  static Future<AppUpdateInfo> checkForUpdate(Dio dio) async {
    if (kIsWeb || (!Platform.isAndroid && !Platform.isIOS)) {
      return AppUpdateInfo.none;
    }

    try {
      final info = await PackageInfo.fromPlatform();
      final currentBuild = int.tryParse(info.buildNumber) ?? 0;

      final response = await dio.get(
        ApiEndpoints.appVersion,
        options: Options(
          sendTimeout: const Duration(seconds: 5),
          receiveTimeout: const Duration(seconds: 5),
        ),
      );

      final data = response.data;
      if (data is! Map<String, dynamic>) return AppUpdateInfo.none;

      final platformKey = Platform.isAndroid ? 'android' : 'ios';
      final platformData = data[platformKey];
      if (platformData is! Map) return AppUpdateInfo.none;

      final platformConfig = Map<String, dynamic>.from(platformData);
      final message = data['message']?.toString().trim() ??
          '안정적인 서비스 이용을 위해 최신 버전의 IBS 웍스로 업데이트해 주세요.';

      return evaluateAppUpdate(
        currentVersion: info.version,
        currentBuild: currentBuild,
        platformConfig: platformConfig,
        message: message,
      );
    } catch (_) {
      return AppUpdateInfo.none;
    }
  }
}
