import 'package:url_launcher/url_launcher.dart';

/// 사용자 입력/외부 링크 실행 시 허용할 기본 스킴 목록
const Set<String> kDefaultAllowedUrlSchemes = {'http', 'https', 'mailto', 'tel'};

/// 외부 URL 스킴이 안전한 허용 목록에 속하는지 검사
bool isAllowedExternalUri(
  Uri? uri, {
  Set<String> allowedSchemes = kDefaultAllowedUrlSchemes,
}) {
  if (uri == null || !uri.hasScheme) return false;
  return allowedSchemes.contains(uri.scheme.toLowerCase());
}

/// 허용된 스킴의 외부 URI 만 안전하게 실행
Future<bool> launchSafeExternalUri(
  Uri? uri, {
  Set<String> allowedSchemes = kDefaultAllowedUrlSchemes,
  LaunchMode mode = LaunchMode.externalApplication,
}) async {
  if (!isAllowedExternalUri(uri, allowedSchemes: allowedSchemes)) {
    return false;
  }
  if (!await canLaunchUrl(uri!)) return false;
  return launchUrl(uri, mode: mode);
}
