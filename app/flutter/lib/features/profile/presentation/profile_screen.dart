import 'dart:typed_data';
import 'package:dio/dio.dart';
import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:image_picker/image_picker.dart';
import 'package:package_info_plus/package_info_plus.dart';
import '../../../core/api/api_client.dart';
import '../../../core/constants/api_endpoints.dart';
import '../../../core/constants/app_text_styles.dart';
import '../../../core/models/user_model.dart';
import '../../../core/providers/auth_provider.dart';
import '../../../core/providers/dio_provider.dart';
import '../../../core/providers/theme_provider.dart';
import '../../../core/router/app_router.dart';
import '../../../core/services/biometric_service.dart';
import '../../../core/services/fcm_service.dart';
import '../../../core/theme/app_colors_extension.dart';
import '../../../core/utils/url_utils.dart';
import '../../../core/widgets/user_avatar.dart';
import 'change_password_screen.dart';
import 'delegation_settings_screen.dart';
import 'email_notification_settings_screen.dart';
import 'sign_settings_screen.dart';

/// 내 설정 화면 — 프로필 / 알림 / 계정 관리
class ProfileScreen extends ConsumerStatefulWidget {
  const ProfileScreen({super.key});

  @override
  ConsumerState<ProfileScreen> createState() => _ProfileScreenState();
}

class _ProfileScreenState extends ConsumerState<ProfileScreen> {
  bool _pushNotif = false;
  bool _isBiometricSupported = false;
  bool _biometricEnabled = false;
  String _biometricLabel = '생체 인증';
  String _appVersion = '';
  late final AppLifecycleListener _lifecycleListener;

  @override
  void initState() {
    super.initState();
    _loadBiometricSettings();
    _loadPushSettings();
    _loadAppVersion();

    // iOS/Android 시스템 설정 화면에서 알림 허용 후 앱으로 돌아왔을 때 상태 자동 갱신
    _lifecycleListener = AppLifecycleListener(
      onResume: _loadPushSettings,
      onShow: _loadPushSettings,
    );
  }

  Future<void> _loadAppVersion() async {
    try {
      final info = await PackageInfo.fromPlatform();
      if (mounted) {
        setState(() {
          _appVersion = 'v${info.version} (Build ${info.buildNumber})';
        });
      }
    } catch (_) {
      // 테스트 환경 등 플랫폼 정보 미지원 시 무시
    }
  }

  Future<void> _openPrivacyPolicy() async {
    final uri = Uri.parse('$appBaseUrl${ApiEndpoints.privacyPolicy}');
    final opened = await launchSafeExternalUri(uri);
    if (!opened && mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: const Text('개인정보처리방침 페이지를 열 수 없습니다.'),
          behavior: SnackBarBehavior.floating,
          backgroundColor: context.colors.error,
        ),
      );
    }
  }

  @override
  void dispose() {
    _lifecycleListener.dispose();
    super.dispose();
  }

  Future<void> _loadPushSettings() async {
    final isEnabled = await FcmService.isPushEnabled();
    if (mounted) {
      setState(() => _pushNotif = isEnabled);
    }
  }

  Future<void> _togglePushNotification(bool value) async {
    final dio = ref.read(dioProvider);
    final success = await FcmService.setPushEnabled(dio, value);

    if (mounted) {
      setState(() => _pushNotif = value && success);
      if (value && !success) {
        // iOS/Android에서 시스템 알림 권한이 거부되어 있는 경우
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: const Text('기기 설정에서 IBS 웍스의 알림 권한을 허용해주세요.'),
            behavior: SnackBarBehavior.floating,
            backgroundColor: context.colors.error,
            duration: const Duration(seconds: 5),
            action: SnackBarAction(
              label: '설정 열기',
              textColor: Colors.white,
              onPressed: () async {
                final opened = await FcmService.openNotificationSettings();
                if (!opened && mounted) {
                  ScaffoldMessenger.of(context).showSnackBar(
                    const SnackBar(
                      content: Text('기기 설정 > 앱 > IBS 웍스 > 알림에서 허용해 주세요.'),
                      behavior: SnackBarBehavior.floating,
                    ),
                  );
                }
              },
            ),
          ),
        );
      } else {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              value
                  ? '모바일 푸시 알림이 활성화되었습니다.'
                  : '모바일 푸시 알림이 비활성화되었습니다.',
            ),
            behavior: SnackBarBehavior.floating,
            backgroundColor: value ? const Color(0xFF10B981) : null,
          ),
        );
      }
    }
  }

  Future<void> _loadBiometricSettings() async {
    final canAuth = await BiometricService.canAuthenticate();
    if (canAuth) {
      final isEnabled = await BiometricService.isBiometricEnabled();
      final label = await BiometricService.getBiometricLabel();
      if (mounted) {
        setState(() {
          _isBiometricSupported = true;
          _biometricEnabled = isEnabled;
          _biometricLabel = label;
        });
      }
    }
  }

  Future<void> _toggleBiometric(bool value) async {
    final tokenStorage = ref.read(tokenStorageProvider);
    if (value) {
      // 켤 때는 실제 생체 인증을 한번 확인 (forceAuth: true로 실제 OS 생체 인증 강제)
      final result = await BiometricService.authenticate(
        reason: '$_biometricLabel 사용을 위해 본인 인증을 진행합니다.',
        forceAuth: true,
      );
      if (result == BiometricAuthResult.success) {
        await BiometricService.setBiometricEnabled(true);
        // 현재 세션의 리프레시 토큰을 생체 인증용 스토리지에 즉시 동기화하여
        // 재로그인 없이 다음 로그아웃 직후부터 간편 로그인이 작동하도록 보장
        final currentRefresh = await tokenStorage.getRefreshToken();
        if (currentRefresh != null && currentRefresh.isNotEmpty) {
          await tokenStorage.saveBiometricRefreshToken(currentRefresh);
        }
        if (mounted) setState(() => _biometricEnabled = true);
      }
    } else {
      await BiometricService.setBiometricEnabled(false);
      await tokenStorage.clearBiometricRefreshToken();
      if (mounted) setState(() => _biometricEnabled = false);
    }
  }

  void _showThemeSelector(BuildContext context) {
    final currentMode = ref.read(themeModeProvider);

    showModalBottomSheet(
      context: context,
      backgroundColor: Colors.transparent,
      builder: (ctx) => Container(
        padding: const EdgeInsets.symmetric(vertical: 20, horizontal: 16),
        decoration: BoxDecoration(
          color: context.colors.bgCard,
          borderRadius: BorderRadius.zero,
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Padding(
              padding: const EdgeInsets.only(left: 8, bottom: 12),
              child: Text(
                '화면 테마 설정',
                style: AppTextStyles.titleLg.copyWith(color: context.colors.textPrimary),
              ),
            ),
            ...AppThemeMode.values.map((mode) {
              final isSelected = currentMode == mode;
              final icon = switch (mode) {
                AppThemeMode.light => Icons.light_mode_outlined,
                AppThemeMode.dark => Icons.dark_mode_outlined,
                AppThemeMode.system => Icons.settings_brightness_outlined,
              };

              return ListTile(
                leading: Icon(
                  icon,
                  color: isSelected
                      ? context.colors.accentWork
                      : context.colors.textSecond,
                ),
                title: Text(
                  mode.label,
                  style: AppTextStyles.bodyMd.copyWith(
                    color: isSelected
                        ? context.colors.accentWork
                        : context.colors.textPrimary,
                    fontWeight:
                        isSelected ? FontWeight.w600 : FontWeight.normal,
                  ),
                ),
                trailing: isSelected
                    ? Icon(Icons.check_rounded,
                        color: context.colors.accentWork)
                    : null,
                shape: const RoundedRectangleBorder(
                  borderRadius: BorderRadius.zero,
                ),
                onTap: () {
                  ref.read(themeModeProvider.notifier).setTheme(mode);
                  Navigator.pop(ctx);
                },
              );
            }),
            const SizedBox(height: 8),
          ],
        ),
      ),
    );
  }

  Future<void> _handleLogout() async {
    final confirm = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: context.colors.bgCard,
        shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
        title: Text('로그아웃', style: AppTextStyles.titleLg.copyWith(color: context.colors.textPrimary)),
        content: Text(
          'IBS 웍스에서\n로그아웃 하시겠습니까?',
          style: AppTextStyles.bodyMd.copyWith(color: context.colors.textSecond),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(false),
            child: Text(
              '취소',
              style: AppTextStyles.bodyMd
                  .copyWith(color: context.colors.textMuted),
            ),
          ),
          FilledButton(
            style: FilledButton.styleFrom(
              backgroundColor: context.colors.error,
              foregroundColor: Colors.white,
              shape: const RoundedRectangleBorder(
                  borderRadius: BorderRadius.zero),
            ),
            onPressed: () => Navigator.of(ctx).pop(true),
            child: const Text('로그아웃'),
          ),
        ],
      ),
    );

    if (confirm == true && mounted) {
      await ref.read(authProvider.notifier).logout();
      if (mounted) context.go(AppRoutes.login);
    }
  }

  /// 프로필 정보(실명, 연락처, 생년월일, 아바타 사진) 수정 모달
  Future<void> _openEditProfileModal(UserModel user) async {
    final nameController = TextEditingController(text: user.profile?.name ?? '');
    final phoneController = TextEditingController(text: user.profile?.cellPhone ?? '');
    final birthDateController = TextEditingController(text: user.profile?.birthDate ?? '');
    final emailController = TextEditingController(text: user.email ?? '');

    Uint8List? newAvatarBytes;
    String? newAvatarFileName;
    bool isSaving = false;

    try {
      await showModalBottomSheet<void>(
        context: context,
        isScrollControlled: true,
        backgroundColor: context.colors.bgCard,
        shape: const RoundedRectangleBorder(
          borderRadius: BorderRadius.zero,
        ),
      builder: (ctx) {
        return StatefulBuilder(
          builder: (modalCtx, setModalState) {
            return Padding(
              padding: EdgeInsets.only(
                left: 20,
                right: 20,
                top: 20,
                bottom: MediaQuery.of(modalCtx).viewInsets.bottom + 20,
              ),
              child: SingleChildScrollView(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        Text(
                          '프로필 정보 수정',
                          style: AppTextStyles.titleLg.copyWith(
                            fontWeight: FontWeight.bold,
                            color: context.colors.textPrimary,
                          ),
                        ),
                        IconButton(
                          icon: const Icon(Icons.close),
                          onPressed: () => Navigator.pop(modalCtx),
                        ),
                      ],
                    ),
                    const SizedBox(height: 16),

                    // 아바타 사진 변경
                    Center(
                      child: Stack(
                        children: [
                          if (newAvatarBytes != null)
                            CircleAvatar(
                              radius: 40,
                              backgroundImage: MemoryImage(newAvatarBytes!),
                            )
                          else
                            UserAvatar(user: user, radius: 40),
                          Positioned(
                            bottom: 0,
                            right: 0,
                            child: InkWell(
                              onTap: () async {
                                try {
                                  final picker = ImagePicker();
                                  final picked = await picker.pickImage(
                                    source: ImageSource.gallery,
                                    maxWidth: 512,
                                    maxHeight: 512,
                                    imageQuality: 85,
                                  );
                                  if (picked != null) {
                                    final bytes = await picked.readAsBytes();
                                    if (!modalCtx.mounted) return;
                                    setModalState(() {
                                      newAvatarBytes = bytes;
                                      newAvatarFileName = picked.name;
                                    });
                                  }
                                } catch (_) {
                                  if (modalCtx.mounted) {
                                    ScaffoldMessenger.of(modalCtx).showSnackBar(
                                      SnackBar(
                                        content: const Text('이미지를 불러오지 못했습니다.'),
                                        behavior: SnackBarBehavior.floating,
                                        backgroundColor: modalCtx.colors.error,
                                      ),
                                    );
                                  }
                                }
                              },
                              child: Container(
                                padding: const EdgeInsets.all(6),
                                decoration: BoxDecoration(
                                  color: context.colors.accentWork,
                                  shape: BoxShape.circle,
                                ),
                                child: const Icon(
                                  Icons.camera_alt,
                                  size: 16,
                                  color: Colors.white,
                                ),
                              ),
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 16),

                    // 성명 (이름)
                    Text('성명 (이름)', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                    const SizedBox(height: 6),
                    TextField(
                      controller: nameController,
                      maxLength: 20,
                      style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                      decoration: _flatInputDecoration('이름을 입력하세요').copyWith(counterText: ''),
                    ),
                    const SizedBox(height: 12),

                    // 휴대폰 번호
                    Text('연락처 (휴대폰)', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                    const SizedBox(height: 6),
                    TextField(
                      controller: phoneController,
                      maxLength: 13,
                      keyboardType: TextInputType.phone,
                      style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                      decoration: _flatInputDecoration('010-0000-0000').copyWith(counterText: ''),
                    ),
                    const SizedBox(height: 12),

                    // 생년월일
                    Text('생년월일', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                    const SizedBox(height: 6),
                    TextField(
                      controller: birthDateController,
                      keyboardType: TextInputType.datetime,
                      style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                      decoration: _flatInputDecoration('YYYY-MM-DD').copyWith(
                        suffixIcon: IconButton(
                          icon: const Icon(Icons.calendar_today, size: 18),
                          onPressed: () async {
                            final firstDate = DateTime(1920);
                            final lastDate = DateTime.now();
                            DateTime initial = lastDate;
                            if (birthDateController.text.trim().isNotEmpty) {
                              final parsed = DateTime.tryParse(birthDateController.text.trim());
                              if (parsed != null) initial = parsed;
                            }
                            if (initial.isBefore(firstDate)) initial = firstDate;
                            if (initial.isAfter(lastDate)) initial = lastDate;
                            final picked = await showDatePicker(
                              context: modalCtx,
                              initialDate: initial,
                              firstDate: firstDate,
                              lastDate: lastDate,
                            );
                            if (picked != null && modalCtx.mounted) {
                              birthDateController.text =
                                  '${picked.year}-${picked.month.toString().padLeft(2, '0')}-${picked.day.toString().padLeft(2, '0')}';
                            }
                          },
                        ),
                      ),
                    ),
                    const SizedBox(height: 12),

                    // 이메일
                    Text('이메일', style: AppTextStyles.titleSm.copyWith(color: context.colors.textPrimary)),
                    const SizedBox(height: 6),
                    TextField(
                      controller: emailController,
                      keyboardType: TextInputType.emailAddress,
                      style: AppTextStyles.bodyMd.copyWith(color: context.colors.textPrimary),
                      decoration: _flatInputDecoration('example@email.com'),
                    ),
                    const SizedBox(height: 20),

                    // 저장 버튼
                    SizedBox(
                      width: double.infinity,
                      child: ElevatedButton(
                        style: ElevatedButton.styleFrom(
                          backgroundColor: context.colors.accentWork,
                          foregroundColor: Colors.white,
                          padding: const EdgeInsets.symmetric(vertical: 14),
                          shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
                        ),
                        onPressed: isSaving
                            ? null
                            : () async {
                                setModalState(() => isSaving = true);
                                try {
                                  final dio = ref.read(dioProvider);
                                  final profilePk = user.profile?.pk;
                                  final birthDateText = birthDateController.text.trim();

                                  final mapData = <String, dynamic>{
                                    'name': nameController.text.trim(),
                                    'cell_phone': phoneController.text.trim(),
                                    'birth_date': birthDateText.isEmpty ? null : birthDateText,
                                    'email': emailController.text.trim(),
                                  };

                                  final Object requestData;
                                  if (newAvatarBytes != null) {
                                    mapData['image'] = MultipartFile.fromBytes(
                                      newAvatarBytes!,
                                      filename: newAvatarFileName ?? 'avatar.jpg',
                                    );
                                    if (birthDateText.isEmpty) {
                                      mapData['birth_date'] = '';
                                    }
                                    requestData = FormData.fromMap(mapData);
                                  } else {
                                    requestData = mapData;
                                  }

                                  if (profilePk != null) {
                                    await dio.patch('/api/v1/profile/$profilePk/', data: requestData);
                                  } else {
                                    await dio.post('/api/v1/profile/', data: requestData);
                                  }

                                  ref.invalidate(currentUserProvider);

                                  if (modalCtx.mounted) {
                                    Navigator.pop(modalCtx);
                                  }
                                  if (mounted) {
                                    ScaffoldMessenger.of(context).showSnackBar(
                                      SnackBar(
                                        content: const Text('프로필 정보가 성공적으로 수정되었습니다.'),
                                        backgroundColor: context.colors.success,
                                        behavior: SnackBarBehavior.floating,
                                      ),
                                    );
                                  }
                                } catch (e) {
                                  if (modalCtx.mounted) {
                                    setModalState(() => isSaving = false);
                                  }
                                  if (mounted) {
                                    String errMsg = '$e';
                                    if (e is DioException && e.response?.data != null) {
                                      final data = e.response!.data;
                                      if (data is Map) {
                                        errMsg = data.values
                                            .map((v) => v is List ? v.join(', ') : v.toString())
                                            .join('\n');
                                      } else {
                                        errMsg = data.toString();
                                      }
                                    }
                                    ScaffoldMessenger.of(context).showSnackBar(
                                      SnackBar(
                                        content: Text('프로필 수정 실패: $errMsg'),
                                        backgroundColor: context.colors.error,
                                        behavior: SnackBarBehavior.floating,
                                      ),
                                    );
                                  }
                                }
                              },
                        child: isSaving
                            ? const SizedBox(
                                width: 18,
                                height: 18,
                                child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                              )
                            : const Text('저장하기', style: TextStyle(fontWeight: FontWeight.bold, fontSize: 15)),
                      ),
                    ),
                  ],
                ),
              ),
            );
          },
        );
      },
    );
    } finally {
      nameController.dispose();
      phoneController.dispose();
      birthDateController.dispose();
      emailController.dispose();
    }
  }

  InputDecoration _flatInputDecoration(String hint) {
    return InputDecoration(
      hintText: hint,
      hintStyle: AppTextStyles.bodyMuted.copyWith(color: context.colors.textMuted),
      filled: true,
      fillColor: context.colors.bgPrimary,
      contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
      border: OutlineInputBorder(
        borderRadius: BorderRadius.zero,
        borderSide: BorderSide(color: context.colors.border, width: 0.8),
      ),
      enabledBorder: OutlineInputBorder(
        borderRadius: BorderRadius.zero,
        borderSide: BorderSide(color: context.colors.border, width: 0.8),
      ),
      focusedBorder: OutlineInputBorder(
        borderRadius: BorderRadius.zero,
        borderSide: BorderSide(color: context.colors.accentWork, width: 1.2),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final user = ref.watch(currentUserProvider).valueOrNull;
    final themeMode = ref.watch(themeModeProvider);

    final username = user?.username ?? '';
    final email = user?.email ?? '';
    final cellPhone = user?.profile?.cellPhone;
    final hasRealName = user?.profile?.name != null && user!.profile!.name!.trim().isNotEmpty;
    final displayName = user?.nameOrUsername ?? username;

    return Scaffold(
      backgroundColor: context.colors.bgPrimary,
      appBar: AppBar(
        backgroundColor: context.colors.bgPrimary,
        elevation: 0,
        title: Text(
          '내 설정',
          style: AppTextStyles.titleLg.copyWith(
            fontWeight: FontWeight.bold,
            color: context.colors.textPrimary,
          ),
        ),
        centerTitle: false,
      ),
      body: SingleChildScrollView(
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            // ── 프로필 헤더 카드 ───────────────────────────────────────────
            Container(
              width: double.infinity,
              padding: const EdgeInsets.all(20),
              decoration: BoxDecoration(
                color: context.colors.bgCard,
                borderRadius: BorderRadius.zero,
                border: Border.all(color: context.colors.border, width: 0.8),
              ),
              child: Column(
                children: [
                  Stack(
                    children: [
                      UserAvatar(
                        user: user,
                        radius: 36,
                      ),
                      if (user != null)
                        Positioned(
                          bottom: 0,
                          right: 0,
                          child: InkWell(
                            onTap: () => _openEditProfileModal(user),
                            child: Container(
                              padding: const EdgeInsets.all(5),
                              decoration: BoxDecoration(
                                color: context.colors.accentWork,
                                shape: BoxShape.circle,
                              ),
                              child: const Icon(
                                Icons.edit,
                                size: 14,
                                color: Colors.white,
                              ),
                            ),
                          ),
                        ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  Text(
                    displayName,
                    style: AppTextStyles.titleLg.copyWith(
                      fontWeight: FontWeight.bold,
                      color: context.colors.textPrimary,
                    ),
                  ),
                  if (hasRealName) ...[
                    const SizedBox(height: 3),
                    Text('@$username',
                        style: AppTextStyles.caption
                            .copyWith(color: context.colors.textMuted)),
                  ],
                  if (email.isNotEmpty) ...[
                    const SizedBox(height: 4),
                    Text(email, style: AppTextStyles.bodySecond.copyWith(color: context.colors.textSecond)),
                  ],
                  if (cellPhone != null && cellPhone.isNotEmpty) ...[
                    const SizedBox(height: 2),
                    Text(cellPhone,
                        style: AppTextStyles.caption
                            .copyWith(color: context.colors.textMuted)),
                  ],
                  const SizedBox(height: 12),
                  if (user != null)
                    OutlinedButton.icon(
                      style: OutlinedButton.styleFrom(
                        foregroundColor: context.colors.accentWork,
                        side: BorderSide(color: context.colors.accentWork.withAlpha(120), width: 0.8),
                        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 6),
                        shape: const RoundedRectangleBorder(borderRadius: BorderRadius.zero),
                      ),
                      onPressed: () => _openEditProfileModal(user),
                      icon: const Icon(Icons.badge_outlined, size: 16),
                      label: const Text('프로필 정보 수정'),
                    ),
                ],
              ),
            ),
            const SizedBox(height: 16),

            // ── 화면 설정 섹션 ────────────────────────────────────────────────
            const _SectionLabel(title: '화면 설정'),
            _SettingTile(
              leading: Icon(
                switch (themeMode) {
                  AppThemeMode.light => Icons.light_mode_outlined,
                  AppThemeMode.dark => Icons.dark_mode_outlined,
                  AppThemeMode.system => Icons.settings_brightness_outlined,
                },
                color: context.colors.textSecond,
                size: 22,
              ),
              title: '화면 테마',
              subtitle: themeMode.label,
              trailing: Icon(Icons.chevron_right_rounded,
                  color: context.colors.textDisabled),
              onTap: () => _showThemeSelector(context),
            ),
            const SizedBox(height: 16),

            // ── 알림 설정 섹션 ────────────────────────────────────────────────
            const _SectionLabel(title: '알림 설정'),
            _SettingTile(
              leading: Icon(Icons.mark_email_read_outlined,
                  color: context.colors.accentWork, size: 22),
              title: '업무 및 이메일 알림 설정',
              subtitle: '회의 알림, 업무 자동 지켜보기, 구독 프로젝트',
              trailing: Icon(Icons.chevron_right_rounded,
                  color: context.colors.textDisabled),
              onTap: () {
                Navigator.of(context).push(
                  MaterialPageRoute(
                    builder: (_) => const EmailNotificationSettingsScreen(),
                  ),
                );
              },
            ),
            const _Divider(),
            _SettingTile(
              leading: Icon(Icons.notifications_active_outlined,
                  color: context.colors.textSecond, size: 22),
              title: '푸시 알림',
              subtitle: _pushNotif ? '실시간 모바일 푸시 알림 수신 중' : '모바일 푸시 알림 꺼짐',
              trailing: Switch(
                value: _pushNotif,
                onChanged: _togglePushNotification,
                activeTrackColor: context.colors.accentWork,
                activeThumbColor: Colors.white,
              ),
            ),
            const SizedBox(height: 16),

            // ── 보안 및 인증 섹션 ────────────────────────────────────────────
            if (_isBiometricSupported) ...[
              const _SectionLabel(title: '보안 및 결재 인증'),
              _SettingTile(
                leading: Icon(
                  _biometricLabel == 'Face ID'
                      ? Icons.face_rounded
                      : Icons.fingerprint_rounded,
                  color: context.colors.accentApprovalDeep,
                  size: 24,
                ),
                title: '$_biometricLabel 결재 승인',
                subtitle: '결재 승인 시 본인 생체 인증 사용',
                trailing: Switch(
                  value: _biometricEnabled,
                  onChanged: _toggleBiometric,
                  activeTrackColor: context.colors.accentApproval,
                  activeThumbColor: Colors.white,
                ),
              ),
              const SizedBox(height: 16),
            ],

            // ── 전자결재 및 위임 관리 섹션 ─────────────────────────────────────
            const _SectionLabel(title: '전자결재 및 부재 설정'),
            _SettingTile(
              leading: Icon(Icons.draw_outlined,
                  color: context.colors.accentApprovalDeep, size: 24),
              title: '결재 인장 / 서명 관리',
              subtitle: '결재 승인 시 날인될 개인 도장 또는 서명 관리',
              trailing: Icon(Icons.chevron_right_rounded,
                  color: context.colors.textDisabled),
              onTap: () {
                Navigator.of(context).push(
                  MaterialPageRoute(builder: (_) => const SignSettingsScreen()),
                );
              },
            ),
            const _Divider(),
            _SettingTile(
              leading: Icon(Icons.shield_outlined,
                  color: context.colors.accentApprovalDeep, size: 24),
              title: '부재 및 결재 위임(대결)',
              subtitle: '휴가/출장 시 대결자 지정 및 권한 위임',
              trailing: Icon(Icons.chevron_right_rounded,
                  color: context.colors.textDisabled),
              onTap: () {
                Navigator.of(context).push(
                  MaterialPageRoute(builder: (_) => const DelegationSettingsScreen()),
                );
              },
            ),
            const SizedBox(height: 16),

            // ── 앱 정보 섹션 ──────────────────────────────────────────────────
            const _SectionLabel(title: '앱 정보'),
            _SettingTile(
              leading: Icon(Icons.info_outline_rounded,
                  color: context.colors.textSecond, size: 22),
              title: '앱 버전',
              subtitle: _appVersion.isNotEmpty ? _appVersion : '정보 확인 중',
            ),
            const _Divider(),
            _SettingTile(
              leading: Icon(Icons.privacy_tip_outlined,
                  color: context.colors.textSecond, size: 22),
              title: '개인정보처리방침',
              subtitle: '개인정보 수집·이용 및 앱 권한 안내',
              trailing: Icon(Icons.chevron_right_rounded,
                  color: context.colors.textDisabled),
              onTap: _openPrivacyPolicy,
            ),
            const _Divider(),
            _SettingTile(
              leading: Icon(Icons.description_outlined,
                  color: context.colors.textSecond, size: 22),
              title: '오픈소스 라이선스',
              subtitle: '앱에 사용된 오픈소스 소프트웨어 고지',
              trailing: Icon(Icons.chevron_right_rounded,
                  color: context.colors.textDisabled),
              onTap: () {
                showLicensePage(
                  context: context,
                  applicationName: 'IBS 웍스',
                  applicationVersion: _appVersion.isNotEmpty ? _appVersion : null,
                );
              },
            ),
            const SizedBox(height: 16),

            // ── 계정 섹션 ─────────────────────────────────────────────────────
            const _SectionLabel(title: '계정'),
            _SettingTile(
              leading: Icon(Icons.lock_outline_rounded,
                  color: context.colors.textSecond, size: 22),
              title: '비밀번호 변경',
              subtitle: '현재 비밀번호 확인 후 새 비밀번호로 변경',
              trailing: Icon(Icons.chevron_right_rounded,
                  color: context.colors.textDisabled),
              onTap: () {
                Navigator.of(context).push(
                  MaterialPageRoute(builder: (_) => const ChangePasswordScreen()),
                );
              },
            ),
            const _Divider(),
            _SettingTile(
              leading: Icon(Icons.logout_rounded,
                  color: context.colors.error, size: 22),
              title: '로그아웃',
              titleColor: context.colors.error,
              trailing: Icon(Icons.chevron_right_rounded,
                  color: context.colors.textDisabled),
              onTap: _handleLogout,
            ),
            const SizedBox(height: 32),
          ],
        ),
      ),
    );
  }
}

// ── 섹션 라벨 (구분 헤더) ──────────────────────────────────────────────────────
class _SectionLabel extends StatelessWidget {
  final String title;
  const _SectionLabel({required this.title});

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      color: context.colors.bgSurface,
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
      child: Text(
        title,
        style: AppTextStyles.caption.copyWith(
          color: context.colors.textMuted,
          fontWeight: FontWeight.bold,
          letterSpacing: 0.5,
        ),
      ),
    );
  }
}

// ── 설정 타일 ────────────────────────────────────────────────────────────────
class _SettingTile extends StatelessWidget {
  final Widget leading;
  final String title;
  final Color? titleColor;
  final String? subtitle;
  final Widget? trailing;
  final VoidCallback? onTap;

  const _SettingTile({
    required this.leading,
    required this.title,
    this.titleColor,
    this.subtitle,
    this.trailing,
    this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return Material(
      color: context.colors.bgCard,
      child: InkWell(
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
          child: Row(
            children: [
              leading,
              const SizedBox(width: 14),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      title,
                      style: AppTextStyles.bodyMd.copyWith(
                        color: titleColor ?? context.colors.textPrimary,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                    if (subtitle != null) ...[
                      const SizedBox(height: 2),
                      Text(
                        subtitle!,
                        style: AppTextStyles.bodySm
                            .copyWith(color: context.colors.textMuted),
                      ),
                    ],
                  ],
                ),
              ),
              if (trailing != null) trailing!,
            ],
          ),
        ),
      ),
    );
  }
}

class _Divider extends StatelessWidget {
  const _Divider();

  @override
  Widget build(BuildContext context) {
    return Divider(
      height: 1,
      thickness: 0.8,
      color: context.colors.border,
      indent: 52,
    );
  }
}
