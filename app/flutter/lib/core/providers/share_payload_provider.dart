import 'dart:io';
import 'package:file_picker/file_picker.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

class SharePayload {
  final List<PlatformFile> files;
  final List<String> links;
  final String? defaultTitle;

  const SharePayload({
    this.files = const [],
    this.links = const [],
    this.defaultTitle,
  });

  bool get isEmpty => files.isEmpty && links.isEmpty;
  bool get isNotEmpty => !isEmpty;
}

class SharePayloadNotifier extends StateNotifier<SharePayload?> {
  SharePayloadNotifier() : super(null);

  void _log(String message) {
    if (kDebugMode) {
      debugPrint(message);
    }
  }

  void setPayload(SharePayload payload) {
    if (payload.isNotEmpty) {
      _log('📥 [SharePayloadProvider] setPayload: files=${payload.files.length}, links=${payload.links.length}');
      state = payload;
    }
  }

  void setFromPath(String rawPath) {
    var cleanPath = rawPath.trim();
    if (cleanPath.isEmpty) return;
    if (cleanPath.startsWith('file://')) {
      cleanPath = cleanPath.substring(7);
    }
    try {
      cleanPath = Uri.decodeFull(cleanPath);
    } catch (_) {
      try {
        cleanPath = Uri.decodeComponent(cleanPath);
      } catch (_) {}
    }

    cleanPath = cleanPath.trim();
    if (cleanPath.isEmpty || cleanPath == '/') return;
    _log('📥 [SharePayloadProvider] setFromPath: raw=$rawPath, clean=$cleanPath');

    if (cleanPath.startsWith('http://') || cleanPath.startsWith('https://')) {
      state = SharePayload(
        links: [cleanPath],
        defaultTitle: '웹 링크 공유 문서',
      );
      return;
    }

    try {
      final file = File(cleanPath);
      if (!file.existsSync()) {
        _log('⚠️ [SharePayloadProvider] Ignored missing file path: $cleanPath');
        return;
      }
      final fileName = cleanPath.split(Platform.pathSeparator).last;
      if (fileName.isEmpty) return;
      final fileSize = file.lengthSync();
      final title = fileName.replaceAll(RegExp(r'\.[^.]+$'), '');

      _log('📥 [SharePayloadProvider] file: $fileName, size: $fileSize, exists: true');

      state = SharePayload(
        files: [
          PlatformFile(
            name: fileName,
            path: cleanPath,
            size: fileSize,
          ),
        ],
        defaultTitle: title,
      );
    } catch (e) {
      _log('⚠️ [SharePayloadProvider] Failed to parse file: $e');
    }
  }

  void clear() {
    _log('🧹 [SharePayloadProvider] clear payload');
    state = null;
  }
}

final pendingSharePayloadProvider =
    StateNotifierProvider<SharePayloadNotifier, SharePayload?>(
  (ref) => SharePayloadNotifier(),
);
