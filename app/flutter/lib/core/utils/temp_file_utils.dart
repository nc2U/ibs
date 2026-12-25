import 'dart:io';

/// 로그아웃 시 AuthNotifier.logout()이 자동 일괄 삭제하는 기밀 임시 파일 접두어
const String kTempDocPrefix = 'doc_';

/// 임시 파일명에서 경로 탈출(`..`), 경로 구분자, 쿼리스트링, 제어문자를 제거합니다.
String sanitizeTempFilename(String rawName, {String fallback = 'file'}) {
  var name = rawName.trim();
  final qIdx = name.indexOf('?');
  if (qIdx >= 0) {
    name = name.substring(0, qIdx);
  }
  final hashIdx = name.indexOf('#');
  if (hashIdx >= 0) {
    name = name.substring(0, hashIdx);
  }
  name = name.replaceAll('\\', '/');
  if (name.contains('/')) {
    name = name.split('/').last;
  }
  name = name.replaceAll('..', '');
  name = name.replaceAll(RegExp(r'[\x00-\x1F\x7F<>:"|?*]'), '_');
  name = name.replaceAll(RegExp(r'\s+'), ' ').trim();
  if (name.isEmpty || name == '.' || name == '_') {
    return fallback;
  }
  return name;
}

/// 로그아웃 자동 정리 대상(`doc_` 접두어) 임시 파일 경로를 생성합니다.
String buildTempDocPath(Directory dir, String filename) {
  final sanitized = sanitizeTempFilename(filename);
  final prefixed = sanitized.startsWith(kTempDocPrefix)
      ? sanitized
      : '$kTempDocPrefix$sanitized';
  return '${dir.path}/$prefixed';
}
