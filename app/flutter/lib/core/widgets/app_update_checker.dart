import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:material_ui/material_ui.dart';
import '../constants/app_text_styles.dart';
import '../providers/dio_provider.dart';
import '../router/app_router.dart';
import '../services/app_version_service.dart';
import '../theme/app_colors_extension.dart';
import '../utils/url_utils.dart';

/// 앱 실행 시 백엔드 버전 정책(`/api/v1/app-version/`)을 1회 확인해
/// 권장/강제 업데이트 안내 다이얼로그를 표시하는 래퍼 위젯.
/// 오프라인 또는 조회 실패 시에는 사용을 차단하지 않는다(fail-open).
class AppUpdateChecker extends ConsumerStatefulWidget {
  final Widget child;
  const AppUpdateChecker({super.key, required this.child});

  @override
  ConsumerState<AppUpdateChecker> createState() => _AppUpdateCheckerState();
}

class _AppUpdateCheckerState extends ConsumerState<AppUpdateChecker> {
  bool _checked = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      _checkOnce();
    });
  }

  Future<void> _checkOnce() async {
    if (_checked || !mounted) return;
    _checked = true;

    final dio = ref.read(dioProvider);
    final info = await AppVersionService.checkForUpdate(dio);
    if (!mounted || !info.needsUpdate) return;

    final dialogContext = rootNavigatorKey.currentContext;
    if (dialogContext == null || !dialogContext.mounted) return;

    await _showUpdateDialog(dialogContext, info);
  }

  Future<void> _showUpdateDialog(BuildContext context, AppUpdateInfo info) async {
    final hasStoreUrl = info.storeUrl.isNotEmpty;
    final canDismiss = !info.isForce || !hasStoreUrl;

    await showDialog<void>(
      context: context,
      barrierDismissible: canDismiss,
      builder: (dialogCtx) {
        final colors = dialogCtx.colors;
        return PopScope(
          canPop: canDismiss,
          child: AlertDialog(
            backgroundColor: colors.bgCard,
            shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
            title: Row(
              children: [
                Icon(
                  info.isForce
                      ? Icons.system_update_rounded
                      : Icons.info_outline_rounded,
                  color: info.isForce ? colors.error : colors.accentWork,
                  size: 22,
                ),
                const SizedBox(width: 8),
                Text(
                  info.isForce ? '필수 업데이트 안내' : '새 버전 업데이트 안내',
                  style: AppTextStyles.titleMd.copyWith(
                    fontWeight: FontWeight.w800,
                    color: colors.textPrimary,
                  ),
                ),
              ],
            ),
            content: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  info.message,
                  style: AppTextStyles.bodyMd.copyWith(
                    color: colors.textSecond,
                    height: 1.45,
                  ),
                ),
                if (info.latestVersion.isNotEmpty) ...[
                  const SizedBox(height: 12),
                  Text(
                    '현재 버전: v${info.currentVersion}\n최신 버전: v${info.latestVersion}',
                    style: AppTextStyles.caption.copyWith(
                      color: colors.textMuted,
                      height: 1.5,
                    ),
                  ),
                ],
              ],
            ),
            actions: [
              if (canDismiss)
                TextButton(
                  onPressed: () => Navigator.of(dialogCtx).pop(),
                  child: Text(
                    info.isForce ? '확인' : '나중에',
                    style: AppTextStyles.bodyMd.copyWith(color: colors.textMuted),
                  ),
                ),
              if (hasStoreUrl)
                ElevatedButton(
                  style: ElevatedButton.styleFrom(
                    backgroundColor: colors.accentWork,
                    foregroundColor: Colors.white,
                    shape: const RoundedRectangleBorder(
                      borderRadius: BorderRadius.zero,
                    ),
                  ),
                  onPressed: () async {
                    final uri = Uri.tryParse(info.storeUrl);
                    final opened = await launchSafeExternalUri(uri);
                    if (!opened && dialogCtx.mounted) {
                      ScaffoldMessenger.of(dialogCtx).showSnackBar(
                        SnackBar(
                          content: const Text('스토어 페이지를 열 수 없습니다.'),
                          behavior: SnackBarBehavior.floating,
                          backgroundColor: colors.error,
                        ),
                      );
                    } else if (canDismiss && dialogCtx.mounted) {
                      Navigator.of(dialogCtx).pop();
                    }
                  },
                  child: const Text('업데이트'),
                ),
            ],
          ),
        );
      },
    );
  }

  @override
  Widget build(BuildContext context) {
    return widget.child;
  }
}
