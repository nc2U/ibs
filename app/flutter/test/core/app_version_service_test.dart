import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_ibs/core/services/app_version_service.dart';

void main() {
  group('compareSemver', () {
    test('compares equal and unequal semver strings', () {
      expect(compareSemver('1.0.0', '1.0.0'), 0);
      expect(compareSemver('1.0.0', '1.0.1'), lessThan(0));
      expect(compareSemver('1.2.0', '1.1.9'), greaterThan(0));
      expect(compareSemver('1.9.9', '2.0.0'), lessThan(0));
    });

    test('pads missing segments and strips suffixes', () {
      expect(compareSemver('1.2', '1.2.0'), 0);
      expect(compareSemver('1.2.3+45', '1.2.3'), 0);
      expect(compareSemver('1.2.3-beta.1', '1.2.4'), lessThan(0));
    });

    test('returns 0 for empty or malformed versions', () {
      expect(compareSemver('', '1.0.0'), 0);
      expect(compareSemver('invalid', '1.0.0'), 0);
      expect(compareSemver('1.0.0', ''), 0);
    });
  });

  group('evaluateAppUpdate', () {
    const storeUrl = 'https://play.google.com/store/apps/details?id=com.dyibs.mobileibs';
    const message = '업데이트가 필요합니다.';

    test('returns none when up to date', () {
      final info = evaluateAppUpdate(
        currentVersion: '1.2.0',
        currentBuild: 10,
        platformConfig: {
          'min_version': '1.0.0',
          'latest_version': '1.2.0',
          'min_build': 5,
          'store_url': storeUrl,
        },
        message: message,
      );
      expect(info.urgency, AppUpdateUrgency.none);
      expect(info.needsUpdate, isFalse);
    });

    test('returns force when version is below min_version', () {
      final info = evaluateAppUpdate(
        currentVersion: '1.0.9',
        currentBuild: 100,
        platformConfig: {
          'min_version': '1.1.0',
          'latest_version': '1.2.0',
          'min_build': 1,
          'store_url': storeUrl,
        },
        message: message,
      );
      expect(info.urgency, AppUpdateUrgency.force);
      expect(info.isForce, isTrue);
      expect(info.storeUrl, storeUrl);
      expect(info.latestVersion, '1.2.0');
    });

    test('returns force when build number is below min_build', () {
      final info = evaluateAppUpdate(
        currentVersion: '1.2.0',
        currentBuild: 9,
        platformConfig: {
          'min_version': '1.0.0',
          'latest_version': '1.2.0',
          'min_build': 10,
          'store_url': storeUrl,
        },
        message: message,
      );
      expect(info.urgency, AppUpdateUrgency.force);
      expect(info.isForce, isTrue);
    });

    test('returns recommended when version is below latest_version only', () {
      final info = evaluateAppUpdate(
        currentVersion: '1.1.0',
        currentBuild: 10,
        platformConfig: {
          'min_version': '1.0.0',
          'latest_version': '1.2.0',
          'min_build': 5,
          'store_url': storeUrl,
        },
        message: message,
      );
      expect(info.urgency, AppUpdateUrgency.recommended);
      expect(info.isForce, isFalse);
      expect(info.needsUpdate, isTrue);
    });
  });
}
