import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:mobile_ibs/core/constants/permissions.dart';
import 'package:mobile_ibs/core/models/user_model.dart';
import 'package:mobile_ibs/core/providers/auth_provider.dart';
import 'package:mobile_ibs/core/providers/permission_provider.dart';
import 'package:mobile_ibs/core/providers/project_provider.dart';
import 'package:mobile_ibs/features/project/data/models/project_model.dart';
import 'package:mobile_ibs/features/project/providers/project_provider.dart';

void main() {
  const activeProject = ProjectModel(
    pk: 1,
    name: 'Active',
    slug: 'active',
    status: '1',
    myPerms: [Perm.issueRead, Perm.issueCreate],
  );

  const closedProject = ProjectModel(
    pk: 2,
    name: 'Closed',
    slug: 'closed',
    status: '2',
    myPerms: [Perm.issueRead, Perm.issueCreate, Perm.projectUpdate],
  );

  const archivedProject = ProjectModel(
    pk: 3,
    name: 'Archived',
    slug: 'archived',
    status: '9',
    myPerms: [Perm.issueRead, Perm.projectUpdate],
  );

  const regularUser = UserModel(
    pk: 10,
    username: 'staff1',
    isSuperuser: false,
    workManager: false,
  );

  const adminUser = UserModel(
    pk: 1,
    username: 'admin',
    isSuperuser: true,
    workManager: false,
  );

  const workManagerUser = UserModel(
    pk: 2,
    username: 'work_mgr',
    isSuperuser: false,
    workManager: true,
  );

  Future<WidgetRef> pumpProbe(
    WidgetTester tester, {
    required UserModel user,
    SelectedProject? selectedWorkspace,
    List<ProjectModel> myProjects = const [
      activeProject,
      closedProject,
      archivedProject,
    ],
  }) async {
    late WidgetRef capturedRef;
    await tester.pumpWidget(
      ProviderScope(
        overrides: [
          currentUserProvider.overrideWith((ref) async => user),
          myProjectsProvider.overrideWith((ref) async => myProjects),
          projectListProvider.overrideWith((ref) async => myProjects),
          selectedWorkspaceProvider.overrideWith((ref) => selectedWorkspace),
        ],
        child: MaterialApp(
          home: Consumer(
            builder: (context, ref, _) {
              capturedRef = ref;
              // Watch providers so FutureProviders settle before assertions
              ref.watch(currentUserProvider);
              ref.watch(myProjectsProvider);
              ref.watch(projectListProvider);
              return const SizedBox.shrink();
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    return capturedRef;
  }

  group('Permission evaluation', () {
    testWidgets('evaluates active workspace, closed (status=2), and archived (status=9) correctly', (
      WidgetTester tester,
    ) async {
      final ref = await pumpProbe(tester, user: regularUser);

      expect(ref.canOnce(Perm.issueRead, projectSlug: 'active'), isTrue);
      expect(ref.canOnce(Perm.issueCreate, projectSlug: 'active'), isTrue);
      expect(ref.canOnce(Perm.issueDelete, projectSlug: 'active'), isFalse);

      expect(
        ref.canAnyOnce([Perm.issueDelete, Perm.issueCreate], projectSlug: 'active'),
        isTrue,
      );
      expect(
        ref.canAllOnce([Perm.issueRead, Perm.issueDelete], projectSlug: 'active'),
        isFalse,
      );

      // status == '2' (닫힘): 읽기만 허용, 쓰기/수정 차단
      expect(ref.canOnce(Perm.issueRead, projectSlug: 'closed'), isTrue);
      expect(ref.canOnce(Perm.issueCreate, projectSlug: 'closed'), isFalse);
      expect(ref.canOnce(Perm.projectUpdate, projectSlug: 'closed'), isFalse);

      // status == '9' (잠금보관): 일반 사용자 전면 차단
      expect(ref.canOnce(Perm.issueRead, projectSlug: 'archived'), isFalse);
      expect(ref.canOnce(Perm.projectUpdate, projectSlug: 'archived'), isFalse);
    });

    testWidgets('admin bypasses active projects but only manages project.* on archived projects', (
      WidgetTester tester,
    ) async {
      final ref = await pumpProbe(tester, user: adminUser);

      expect(ref.canOnce(Perm.issueDelete, projectSlug: 'active'), isTrue);
      expect(ref.canOnce(Perm.issueRead, projectSlug: 'archived'), isFalse);
      expect(ref.canOnce(Perm.projectUpdate, projectSlug: 'archived'), isTrue);
      expect(ref.canOnce(Perm.hqLedgerRead, global: true), isTrue);
      expect(ref.canOnce(Perm.hqHrWorkRead, projectSlug: 'active'), isTrue);
    });

    testWidgets('workManager bypasses workspace perms but is blocked from hq.* unless granted', (
      WidgetTester tester,
    ) async {
      final ref = await pumpProbe(
        tester,
        user: workManagerUser,
        myProjects: const [
          ProjectModel(
            pk: 1,
            name: 'Active',
            slug: 'active',
            status: '1',
            isPublic: true,
            myPerms: [Perm.issueRead, Perm.hqLedgerRead],
          ),
        ],
      );

      // workManager has implicit workspace permissions (e.g. issue.delete)
      expect(ref.canOnce(Perm.issueDelete, projectSlug: 'active'), isTrue);
      // hq.* is NOT implicitly bypassed by workManager or public workspace
      expect(ref.canOnce(Perm.hqHrWorkRead, global: true), isFalse);
      expect(ref.canOnce(Perm.hqHrWorkRead, projectSlug: 'active'), isFalse);
      // Explicit grant in myPerms is still honored
      expect(ref.canOnce(Perm.hqLedgerRead, projectSlug: 'active'), isTrue);
      expect(ref.canOnce(Perm.hqLedgerRead, global: true), isTrue);
    });

    testWidgets('public workspace only grants WORK_CORE read perms, not ledger/contract/payment/sales/site read', (
      WidgetTester tester,
    ) async {
      final ref = await pumpProbe(
        tester,
        user: regularUser,
        myProjects: const [
          ProjectModel(
            pk: 20,
            name: 'PublicProject',
            slug: 'public-project',
            type: '2',
            status: '1',
            isPublic: true,
            myPerms: [],
          ),
        ],
      );

      // WORK_CORE read permissions are allowed on public workspaces
      expect(ref.canOnce(Perm.issueRead, projectSlug: 'public-project'), isTrue);
      expect(ref.canOnce(Perm.meetingRead, projectSlug: 'public-project'), isTrue);
      expect(ref.canOnce(Perm.docsRead, projectSlug: 'public-project'), isTrue);

      // Domain-confidential read permissions must remain denied without explicit grant
      expect(ref.canOnce(Perm.ledgerRead, projectSlug: 'public-project'), isFalse);
      expect(ref.canOnce(Perm.contractRead, projectSlug: 'public-project'), isFalse);
      expect(ref.canOnce(Perm.paymentRead, projectSlug: 'public-project'), isFalse);
      expect(ref.canOnce(Perm.salesRead, projectSlug: 'public-project'), isFalse);
      expect(ref.canOnce(Perm.siteRead, projectSlug: 'public-project'), isFalse);
    });
  });
}
