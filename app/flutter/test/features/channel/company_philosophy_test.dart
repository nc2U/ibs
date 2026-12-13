import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:mobile_ibs/core/models/user_model.dart';
import 'package:mobile_ibs/core/providers/auth_provider.dart';
import 'package:mobile_ibs/core/providers/notification_provider.dart';
import 'package:mobile_ibs/core/theme/app_colors_extension.dart';
import 'package:mobile_ibs/features/approval/providers/approval_providers.dart';
import 'package:mobile_ibs/features/channel/data/models/company_philosophy_model.dart';
import 'package:mobile_ibs/features/channel/presentation/widgets/company_intro_tab_view.dart';
import 'package:mobile_ibs/features/channel/providers/company_philosophy_provider.dart';
import 'package:mobile_ibs/features/chat/providers/chat_provider.dart';
import 'package:mobile_ibs/features/dashboard/views/home_tab.dart';
import 'package:mobile_ibs/features/hq/providers/hq_ledger_provider.dart';
import 'package:mobile_ibs/features/todo/presentation/providers/todo_provider.dart';

ThemeData _testTheme() {
  return ThemeData(
    useMaterial3: true,
    extensions: const [AppColorsExtension.light],
  );
}

void main() {
  group('CompanyPhilosophyModel 단위 테스트', () {
    test('기본값에 목적, Mission 2035, 5대 핵심 가치관이 포함됨', () {
      expect(kDefaultCompanyPhilosophy.purposeLabel, 'PURPOSE');
      expect(kDefaultCompanyPhilosophy.purposeHeadline, '사람과 도시의 가치를 높인다.');
      expect(kDefaultCompanyPhilosophy.missionLabel, 'MISSION 2035');
      expect(kDefaultCompanyPhilosophy.coreValues.length, 5);
      expect(
        kDefaultCompanyPhilosophy.coreValues.map((v) => v.title).toList(),
        ['존중', '혁신', '미래가치', '신뢰', '품격'],
      );
    });

    test('일자별 로테이션은 결정적이며 highlightedValueNo 지정 시 고정 우선함', () {
      expect(dailyCoreValueIndex(5, DateTime(2026, 1, 1)), 0);
      expect(dailyCoreValueIndex(5, DateTime(2026, 1, 2)), 1);
      expect(dailyCoreValueIndex(5, DateTime(2026, 1, 5)), 4);
      expect(dailyCoreValueIndex(5, DateTime(2026, 1, 6)), 0);

      final autoFeatured =
          kDefaultCompanyPhilosophy.featuredCoreValue(DateTime(2026, 1, 2));
      expect(autoFeatured.isPinned, isFalse);
      expect(autoFeatured.badge, '오늘의 핵심가치');
      expect(autoFeatured.item.no, '02');

      final custom = CompanyPhilosophyModel.fromJson({
        'purpose_headline': '테스트 목적',
        'highlighted_value_no': '04',
        'core_values': [
          {'no': '01', 'en': 'RESPECT', 'title': '존중', 'copy': '카피1', 'desc': '설명1'},
          {'no': '04', 'en': 'TRUST', 'title': '신뢰', 'copy': '카피4', 'desc': '설명4'},
        ],
      });
      final pinned = custom.featuredCoreValue(DateTime(2026, 1, 2));
      expect(pinned.isPinned, isTrue);
      expect(pinned.badge, '이달의 핵심가치');
      expect(pinned.item.no, '04');
      expect(pinned.item.title, '신뢰');
    });
  });

  group('HomeTab 오늘의 핵심가치 스트립 위젯 테스트', () {
    testWidgets('홈 화면에 핵심가치 스트립이 노출됨', (tester) async {
      final customPhilosophy = CompanyPhilosophyModel.fromJson({
        'mission_label': 'MISSION 2035',
        'highlighted_value_no': '02',
        'core_values': [
          {
            'no': '02',
            'en': 'INNOVATION',
            'title': '혁신',
            'copy': '우리는 익숙한 기준에 끊임없이 질문한다.',
            'desc': '설명',
          },
        ],
      });

      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            pendingApprovalCountProvider.overrideWith((ref) => 0),
            currentUserProvider
                .overrideWith((ref) async => const UserModel(pk: 1, username: 'u')),
            unreadNotificationCountProvider.overrideWith((ref) => 0),
            pendingTodoCountProvider.overrideWith((ref) => 0),
            totalUnreadChatCountProvider.overrideWith((ref) async => 0),
            hqAccessProvider.overrideWithValue(false),
            activeCompanyPhilosophyProvider.overrideWithValue(customPhilosophy),
          ],
          child: MaterialApp(
            theme: _testTheme(),
            home: const Scaffold(body: HomeTab()),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('이달의 핵심가치'), findsOneWidget);
      expect(find.text('02 혁신'), findsOneWidget);
      expect(find.text('우리는 익숙한 기준에 끊임없이 질문한다.'), findsOneWidget);
    });
  });

  group('CompanyIntroTabView 위젯 테스트', () {
    testWidgets('프로바이더의 목적·사명·핵심가치관과 강조 배지를 렌더링함', (tester) async {
      final custom = CompanyPhilosophyModel.fromJson({
        'purpose_headline': '커스텀 목적 문구',
        'mission_headline': '커스텀 사명 문구',
        'highlighted_value_no': '03',
        'core_values': [
          {
            'no': '01',
            'en': 'RESPECT',
            'sub': 'Human Experience First',
            'title': '존중',
            'copy': '카피 01',
            'desc': '설명 01',
          },
          {
            'no': '03',
            'en': 'LEGACY',
            'sub': 'Legacy & Sustainability',
            'title': '미래가치',
            'copy': '카피 03',
            'desc': '설명 03',
          },
        ],
      });

      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            activeCompanyPhilosophyProvider.overrideWithValue(custom),
          ],
          child: MaterialApp(
            theme: _testTheme(),
            home: const CompanyIntroTabView(),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('커스텀 목적 문구'), findsOneWidget);
      expect(find.text('커스텀 사명 문구'), findsOneWidget);
      expect(find.text('카피 01'), findsOneWidget);
      expect(find.text('카피 03'), findsOneWidget);
      expect(find.text('이달의 가치'), findsOneWidget);
    });
  });
}
