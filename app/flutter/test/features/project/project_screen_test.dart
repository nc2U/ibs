import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:mobile_ibs/core/constants/permissions.dart';
import 'package:mobile_ibs/core/models/user_model.dart';
import 'package:mobile_ibs/core/providers/auth_provider.dart';
import 'package:mobile_ibs/core/providers/project_provider.dart';
import 'package:mobile_ibs/core/theme/app_colors_extension.dart';
import 'package:mobile_ibs/features/project/data/models/project_model.dart';
import 'package:mobile_ibs/features/project/presentation/project_screen.dart';
import 'package:mobile_ibs/features/project/providers/project_provider.dart';

void main() {
  testWidgets('ProjectScreen shows dynamic active module count and gates cards by myPerms', (tester) async {
    final project = ProjectModel.fromJson({
      'pk': 10,
      'name': '테스트 개발사업',
      'slug': 'test-dev',
      'type': '2',
      'status': '1',
      'is_public': false,
      'my_perms': [Perm.contractRead, Perm.paymentRead],
    });
    const selected = SelectedProject(
      pk: 10,
      name: '테스트 개발사업',
      slug: 'test-dev',
      type: '2',
      status: '1',
      isPublic: false,
      myPerms: [Perm.contractRead, Perm.paymentRead],
    );
    const user = UserModel(pk: 1, username: 'tester', isSuperuser: false);

    await tester.pumpWidget(
      ProviderScope(
        overrides: [
          currentUserProvider.overrideWith((ref) async => user),
          myProjectsProvider.overrideWith((ref) async => [project]),
          projectListProvider.overrideWith((ref) async => [project]),
          selectedRealEstateProjectProvider.overrideWith((ref) => selected),
        ],
        child: MaterialApp(
          theme: ThemeData.light().copyWith(
            extensions: const [AppColorsExtension.light],
          ),
          home: const ProjectScreen(),
        ),
      ),
    );
    await tester.pumpAndSettle();

    // Only contract.read and payment.read -> 2 modules active
    expect(find.text('2개 모듈 활성'), findsOneWidget);
    // Settings & docs quick buttons hidden without project.update / docs.read
    expect(find.text('프로젝트 설정'), findsNothing);
    expect(find.text('프로젝트 문서함'), findsNothing);

    // Tapping disabled ledger card shows permission SnackBar instead of opening module
    await tester.tap(find.text('회계 자금 관리'));
    await tester.pump();
    expect(find.text('회계 자금 조회 권한(ledger.read)이 없습니다.'), findsOneWidget);
  });
}
