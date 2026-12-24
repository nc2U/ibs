import 'dart:async';
import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:mobile_ibs/core/constants/permissions.dart';
import 'package:mobile_ibs/core/models/user_model.dart';
import 'package:mobile_ibs/core/providers/auth_provider.dart';
import 'package:mobile_ibs/core/providers/notification_provider.dart';
import 'package:mobile_ibs/core/theme/app_colors_extension.dart';
import 'package:mobile_ibs/features/approval/providers/approval_providers.dart';
import 'package:mobile_ibs/features/channel/data/models/company_philosophy_model.dart';
import 'package:mobile_ibs/features/channel/providers/company_philosophy_provider.dart';
import 'package:mobile_ibs/features/chat/providers/chat_provider.dart';
import 'package:mobile_ibs/features/dashboard/views/home_tab.dart';
import 'package:mobile_ibs/features/hq/data/hq_ledger_repository.dart';
import 'package:mobile_ibs/features/hq/data/models/hq_ledger_models.dart';
import 'package:mobile_ibs/features/hq/presentation/hq_ledger_screen.dart';
import 'package:mobile_ibs/features/hq/providers/hq_ledger_provider.dart';
import 'package:mobile_ibs/features/project/data/models/project_model.dart';
import 'package:mobile_ibs/features/project/providers/project_provider.dart';
import 'package:mobile_ibs/features/todo/presentation/providers/todo_provider.dart';

class FakeHqLedgerRepository implements HqLedgerRepository {
  @override
  Dio get dio => throw UnimplementedError();

  List<HqCompanyModel> companies = const [
    HqCompanyModel(pk: 1, name: '(주)본사A', isDefault: true, comIssueProject: 10),
  ];

  Map<int, List<HqBankAccountModel>> bankAccountsByCompany = const {
    1: [HqBankAccountModel(pk: 101, aliasName: '국민 운영')],
  };

  Map<int, List<HqAccountBalanceModel>> balancesByCompany = const {
    1: [
      HqAccountBalanceModel(
        bankAcc: '국민 운영',
        bankNum: '123-45-6789',
        incSum: 5000000,
        outSum: 1000000,
        dateInc: 500000,
        dateOut: 100000,
        balance: 4000000,
      ),
    ],
  };

  Map<int, List<HqTransactionModel>> transactionsByCompany = const {};
  Map<int, HqMonthlySummaryModel> monthlySummaryByCompany = const {};

  int fetchCompaniesCalls = 0;
  final List<({int companyId, String date, bool excludeZeroBalance})> balanceCalls = [];
  final List<({int companyId, int page, int? bankAccount, String? search, String? sort})>
      transactionCalls = [];
  final List<({int companyId, String fromDate, String toDate})> monthlySummaryCalls = [];

  Completer<HqTransactionPage>? nextTransactionsCompleter;
  Object? throwOnTransactionPage;

  @override
  Future<List<HqCompanyModel>> fetchCompanies() async {
    fetchCompaniesCalls++;
    return companies;
  }

  @override
  Future<List<HqBankAccountModel>> fetchBankAccounts(int companyId) async {
    return bankAccountsByCompany[companyId] ?? const [];
  }

  @override
  Future<List<HqAccountBalanceModel>> fetchBalances({
    required int companyId,
    required String date,
    bool excludeZeroBalance = false,
  }) async {
    balanceCalls.add((
      companyId: companyId,
      date: date,
      excludeZeroBalance: excludeZeroBalance,
    ));
    final list = balancesByCompany[companyId] ?? const [];
    if (excludeZeroBalance) {
      return list.where((e) => e.balance != 0).toList();
    }
    return list;
  }

  @override
  Future<HqTransactionPage> fetchTransactions({
    required int companyId,
    String? sort,
    int? bankAccount,
    String? fromDate,
    String? toDate,
    String? search,
    int page = 1,
    int limit = 20,
  }) async {
    transactionCalls.add((
      companyId: companyId,
      page: page,
      bankAccount: bankAccount,
      search: search,
      sort: sort,
    ));

    if (throwOnTransactionPage != null) {
      throw throwOnTransactionPage!;
    }
    if (nextTransactionsCompleter != null) {
      final c = nextTransactionsCompleter!;
      nextTransactionsCompleter = null;
      return c.future;
    }

    var list = transactionsByCompany[companyId] ?? const <HqTransactionModel>[];
    if (bankAccount != null) {
      final bankName = (bankAccountsByCompany[companyId] ?? const [])
          .where((b) => b.pk == bankAccount)
          .firstOrNull
          ?.aliasName;
      if (bankName == null) {
        list = const [];
      } else {
        list = list.where((t) => t.bankAccountName == bankName).toList();
      }
    }
    if (sort != null && sort.isNotEmpty) {
      final sortInt = int.tryParse(sort);
      list = list.where((t) => t.sortId == sortInt).toList();
    }
    if (search != null && search.trim().isNotEmpty) {
      final q = search.trim();
      list = list
          .where((t) =>
              (t.content?.contains(q) ?? false) ||
              t.displayAccountName.contains(q) ||
              (t.displayTrader?.contains(q) ?? false))
          .toList();
    }
    return HqTransactionPage(items: list, hasMore: false);
  }

  @override
  Future<HqMonthlySummaryModel> fetchMonthlySummary({
    required int companyId,
    required String fromDate,
    required String toDate,
  }) async {
    monthlySummaryCalls.add((
      companyId: companyId,
      fromDate: fromDate,
      toDate: toDate,
    ));
    return monthlySummaryByCompany[companyId] ??
        HqMonthlySummaryModel(
          company: companyId,
          fromDate: fromDate,
          toDate: toDate,
          openingBalance: 1000000,
          closingBalance: 2500000,
          incomeTotal: const HqPeriodAmounts(prev: 1000000, cur: 2000000, ytd: 10000000),
          expenseTotal: const HqPeriodAmounts(prev: 400000, cur: 500000, ytd: 3000000),
          operatingNet: const HqPeriodAmounts(prev: 600000, cur: 1500000, ytd: 7000000),
          net: const HqPeriodAmounts(prev: 600000, cur: 1500000, ytd: 7000000),
          revenue: const HqMonthlySummarySection(
            total: HqPeriodAmounts(prev: 1000000, cur: 2000000, ytd: 10000000),
            groups: [
              HqMonthlySummaryGroup(
                name: '매출액',
                cur: 2000000,
                rows: [
                  HqMonthlySummaryRow(
                    account: 1,
                    code: '4101',
                    name: '용역매출',
                    category: 'revenue',
                    cur: 2000000,
                  ),
                ],
              ),
            ],
          ),
        );
  }
}

ThemeData _testTheme() {
  return ThemeData(
    useMaterial3: true,
    extensions: const [AppColorsExtension.light],
  );
}

const _adminUser = UserModel(pk: 1, username: 'admin', isSuperuser: true);
const _workMgrUser = UserModel(pk: 2, username: 'work_mgr', workManager: true);
const _staffUser = UserModel(pk: 3, username: 'hq_staff');

void main() {
  group('1. hqAccessProvider 권한 평가', () {
    test('최고관리자 허용 / workManager 미부여 차단 / 일반 사용자 권한 유무 분기', () {
      ProviderContainer makeContainer({
        required UserModel user,
        required List<ProjectModel> myProjects,
      }) {
        return ProviderContainer(
          overrides: [
            currentUserProvider.overrideWith((ref) async => user),
            myProjectsProvider.overrideWith((ref) async => myProjects),
          ],
        );
      }

      Future<bool> readAccess(ProviderContainer container) async {
        await container.read(currentUserProvider.future);
        await container.read(myProjectsProvider.future);
        return container.read(hqAccessProvider);
      }

      return Future(() async {
        final adminC = makeContainer(user: _adminUser, myProjects: const []);
        addTearDown(adminC.dispose);
        expect(await readAccess(adminC), isTrue);

        final workMgrC = makeContainer(
          user: _workMgrUser,
          myProjects: const [
            ProjectModel(
              pk: 10,
              type: '1',
              status: '1',
              myPerms: [Perm.issueRead],
            ),
          ],
        );
        addTearDown(workMgrC.dispose);
        expect(await readAccess(workMgrC), isFalse);

        final grantedC = makeContainer(
          user: _staffUser,
          myProjects: const [
            ProjectModel(
              pk: 10,
              type: '1',
              status: '1',
              myPerms: [Perm.hqLedgerRead],
            ),
          ],
        );
        addTearDown(grantedC.dispose);
        expect(await readAccess(grantedC), isTrue);

        final deniedC = makeContainer(
          user: _staffUser,
          myProjects: const [
            ProjectModel(
              pk: 10,
              type: '1',
              status: '1',
              myPerms: [Perm.issueRead],
            ),
          ],
        );
        addTearDown(deniedC.dispose);
        expect(await readAccess(deniedC), isFalse);
      });
    });
  });

  group('2. 다중 회사 필터링 및 3. 세션 초기화', () {
    test('비슈퍼유저는 권한 보유 회사만 노출/자동 선택, 슈퍼유저는 전체 노출 및 기본 회사 선택', () async {
      final repo = FakeHqLedgerRepository()
        ..companies = const [
          HqCompanyModel(pk: 1, name: '본사A', isDefault: true, comIssueProject: 10),
          HqCompanyModel(pk: 2, name: '본사B', isDefault: false, comIssueProject: 20),
        ];

      final staffContainer = ProviderContainer(
        overrides: [
          hqLedgerRepositoryProvider.overrideWithValue(repo),
          currentUserProvider.overrideWith((ref) async => _staffUser),
          myProjectsProvider.overrideWith((ref) async => const [
                ProjectModel(pk: 10, type: '1', status: '1', myPerms: []),
                ProjectModel(
                  pk: 20,
                  type: '1',
                  status: '1',
                  myPerms: [Perm.hqLedgerRead],
                ),
              ]),
        ],
      );
      addTearDown(staffContainer.dispose);

      await staffContainer.read(currentUserProvider.future);
      await staffContainer.read(myProjectsProvider.future);
      await staffContainer.read(hqCompaniesProvider.future);

      final accessible = staffContainer.read(hqAccessibleCompaniesProvider).valueOrNull;
      expect(accessible?.map((c) => c.pk).toList(), [2]);
      expect(staffContainer.read(hqEffectiveCompanyIdProvider), 2);

      final adminContainer = ProviderContainer(
        overrides: [
          hqLedgerRepositoryProvider.overrideWithValue(repo),
          currentUserProvider.overrideWith((ref) async => _adminUser),
          myProjectsProvider.overrideWith((ref) async => const []),
        ],
      );
      addTearDown(adminContainer.dispose);

      await adminContainer.read(currentUserProvider.future);
      await adminContainer.read(hqCompaniesProvider.future);

      final adminAccessible =
          adminContainer.read(hqAccessibleCompaniesProvider).valueOrNull;
      expect(adminAccessible?.map((c) => c.pk).toList(), [1, 2]);
      expect(adminContainer.read(hqEffectiveCompanyIdProvider), 1);
    });

    test('authSessionVersionProvider 증가 시 hqSelectedCompanyIdProvider가 null로 초기화됨', () {
      final container = ProviderContainer();
      addTearDown(container.dispose);

      container.read(hqSelectedCompanyIdProvider.notifier).state = 99;
      expect(container.read(hqSelectedCompanyIdProvider), 99);

      container.read(authSessionVersionProvider.notifier).state++;
      expect(container.read(hqSelectedCompanyIdProvider), isNull);
    });
  });

  group('4. HqTransactionsNotifier 안전성', () {
    test('fetchInitial / fetchNextPage 진행 중 dispose되어도 Bad state 예외가 발생하지 않음', () async {
      final repo = FakeHqLedgerRepository();
      final completer1 = Completer<HqTransactionPage>();
      repo.nextTransactionsCompleter = completer1;

      final container = ProviderContainer(
        overrides: [
          hqLedgerRepositoryProvider.overrideWithValue(repo),
          currentUserProvider.overrideWith((ref) async => _adminUser),
          myProjectsProvider.overrideWith((ref) async => const []),
        ],
      );

      await container.read(currentUserProvider.future);
      await container.read(hqCompaniesProvider.future);

      // 구독 시작 -> fetchInitial 진행 중
      final sub = container.listen(hqTransactionsProvider, (_, __) {});
      expect(container.read(hqTransactionsProvider).isLoading, isTrue);

      // 응답 전에 dispose
      sub.close();
      container.dispose();

      completer1.complete(const HqTransactionPage(items: [], hasMore: true));
      await Future<void>.delayed(Duration.zero);

      // fetchNextPage 중 dispose 시나리오
      final repo2 = FakeHqLedgerRepository();
      final container2 = ProviderContainer(
        overrides: [
          hqLedgerRepositoryProvider.overrideWithValue(repo2),
          currentUserProvider.overrideWith((ref) async => _adminUser),
          myProjectsProvider.overrideWith((ref) async => const []),
        ],
      );
      await container2.read(currentUserProvider.future);
      await container2.read(hqCompaniesProvider.future);

      final nextCompleter = Completer<HqTransactionPage>();
      // 1페이지는 hasMore: true로 즉시 반환
      repo2.nextTransactionsCompleter = Completer<HqTransactionPage>()
        ..complete(const HqTransactionPage(
          items: [
            HqTransactionModel(pk: 1, dealDate: '2026-12-01', amount: 1000, sortId: 1),
          ],
          hasMore: true,
        ));
      final sub2 = container2.listen(hqTransactionsProvider, (_, __) {});
      await Future<void>.delayed(Duration.zero);

      repo2.nextTransactionsCompleter = nextCompleter;
      final nextFuture = container2.read(hqTransactionsProvider.notifier).fetchNextPage();
      sub2.close();
      container2.dispose();

      nextCompleter.complete(const HqTransactionPage(items: [], hasMore: false));
      await nextFuture;
    });

    test('fetchNextPage 실패 시 loadMoreError 설정, 자동 재호출 차단, isRetry로 복구', () async {
      final repo = FakeHqLedgerRepository();
      repo.nextTransactionsCompleter = Completer<HqTransactionPage>()
        ..complete(const HqTransactionPage(
          items: [
            HqTransactionModel(pk: 1, dealDate: '2026-12-01', amount: 1000, sortId: 1),
          ],
          hasMore: true,
        ));

      final container = ProviderContainer(
        overrides: [
          hqLedgerRepositoryProvider.overrideWithValue(repo),
          currentUserProvider.overrideWith((ref) async => _adminUser),
          myProjectsProvider.overrideWith((ref) async => const []),
        ],
      );
      addTearDown(container.dispose);

      await container.read(currentUserProvider.future);
      await container.read(hqCompaniesProvider.future);

      final sub = container.listen(hqTransactionsProvider, (_, __) {});
      addTearDown(sub.close);
      await Future<void>.delayed(Duration.zero);

      final callsBeforeFail = repo.transactionCalls.length;
      repo.throwOnTransactionPage = Exception('네트워크 오류');
      await container.read(hqTransactionsProvider.notifier).fetchNextPage();

      var st = container.read(hqTransactionsProvider);
      expect(st.isLoadingMore, isFalse);
      expect(st.loadMoreError, '네트워크 오류');
      expect(repo.transactionCalls.length, callsBeforeFail + 1);

      // isRetry: false 호출 시 추가 요청 차단
      await container.read(hqTransactionsProvider.notifier).fetchNextPage();
      expect(repo.transactionCalls.length, callsBeforeFail + 1);

      // isRetry: true 호출 시 재시도 및 복구
      repo.throwOnTransactionPage = null;
      await container.read(hqTransactionsProvider.notifier).fetchNextPage(isRetry: true);

      st = container.read(hqTransactionsProvider);
      expect(st.loadMoreError, isNull);
      expect(st.hasMore, isFalse);
      expect(repo.transactionCalls.length, callsBeforeFail + 2);
    });
  });

  group('5. HqLedgerScreen 위젯 테스트', () {
    testWidgets('myProjectsProvider 로딩 중에는 자물쇠 화면 대신 로딩 스피너 표시', (tester) async {
      final repo = FakeHqLedgerRepository();
      final projectsCompleter = Completer<List<ProjectModel>>();

      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            hqLedgerRepositoryProvider.overrideWithValue(repo),
            currentUserProvider.overrideWith((ref) async => _staffUser),
            myProjectsProvider.overrideWith((ref) => projectsCompleter.future),
          ],
          child: MaterialApp(
            theme: _testTheme(),
            home: const HqLedgerScreen(),
          ),
        ),
      );
      await tester.pump();

      expect(find.byType(CircularProgressIndicator), findsOneWidget);
      expect(find.text('본사 회계를 조회할 권한이 없습니다.'), findsNothing);

      projectsCompleter.complete(const []);
      await tester.pumpAndSettle();
      expect(find.text('본사 회계를 조회할 권한이 없습니다.'), findsOneWidget);
      expect(repo.fetchCompaniesCalls, 0);
    });

    testWidgets('권한 있음 -> 잔액 탭 렌더링 및 잔액 0원 제외 토글 동작', (tester) async {
      final repo = FakeHqLedgerRepository()
        ..balancesByCompany = const {
          1: [
            HqAccountBalanceModel(
              bankAcc: '국민 운영',
              bankNum: '111-222',
              incSum: 5000000,
              outSum: 1000000,
              dateInc: 500000,
              dateOut: 100000,
              balance: 4000000,
            ),
            HqAccountBalanceModel(
              bankAcc: '신한 유휴',
              bankNum: '333-444',
              incSum: 100000,
              outSum: 100000,
              dateInc: 0,
              dateOut: 0,
              balance: 0,
            ),
          ],
        };

      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            hqLedgerRepositoryProvider.overrideWithValue(repo),
            currentUserProvider.overrideWith((ref) async => _adminUser),
            myProjectsProvider.overrideWith((ref) async => const []),
          ],
          child: MaterialApp(
            theme: _testTheme(),
            home: const HqLedgerScreen(),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('국민 운영'), findsOneWidget);
      expect(find.text('신한 유휴'), findsOneWidget);
      expect(repo.balanceCalls.last.excludeZeroBalance, isFalse);

      await tester.tap(find.text('잔액 0원 제외'));
      await tester.pumpAndSettle();

      expect(repo.balanceCalls.last.excludeZeroBalance, isTrue);
      expect(find.text('국민 운영'), findsOneWidget);
      expect(find.text('신한 유휴'), findsNothing);
    });

    testWidgets('회사 전환 시 계좌 필터 초기화, 탭 왕복 시 검색어 유지, X 지우기 및 상세 시트 표시',
        (tester) async {
      final repo = FakeHqLedgerRepository()
        ..companies = const [
          HqCompanyModel(pk: 1, name: '본사A', isDefault: true, comIssueProject: 10),
          HqCompanyModel(pk: 2, name: '본사B', isDefault: false, comIssueProject: 20),
        ]
        ..bankAccountsByCompany = const {
          1: [HqBankAccountModel(pk: 101, aliasName: '국민A')],
          2: [HqBankAccountModel(pk: 201, aliasName: '신한B')],
        }
        ..balancesByCompany = const {
          1: [
            HqAccountBalanceModel(
              bankAcc: '국민A',
              bankNum: '111',
              incSum: 1000,
              outSum: 0,
              dateInc: 0,
              dateOut: 0,
              balance: 1000,
            ),
          ],
          2: [
            HqAccountBalanceModel(
              bankAcc: '신한B',
              bankNum: '222',
              incSum: 2000,
              outSum: 0,
              dateInc: 0,
              dateOut: 0,
              balance: 2000,
            ),
          ],
        }
        ..transactionsByCompany = const {
          1: [
            HqTransactionModel(
              pk: 11,
              dealDate: '2026-12-10',
              amount: 150000,
              sortId: 2,
              sortName: '출금',
              bankAccountName: '국민A',
              content: '사무용품 구입',
              note: '12월 비품 메모',
              creatorName: 'kim',
              entries: [
                HqAccountingEntryModel(
                  pk: 1001,
                  accountName: '소모품비',
                  accountFullPath: '판관비 > 소모품비',
                  trader: '오피스디포',
                  affiliateDisplay: '본사',
                  evidenceTypeDisplay: '법인카드',
                  amount: 150000,
                ),
              ],
            ),
          ],
          2: [
            HqTransactionModel(
              pk: 21,
              dealDate: '2026-12-11',
              amount: 300000,
              sortId: 1,
              sortName: '입금',
              bankAccountName: '신한B',
              content: '자문수수료',
            ),
          ],
        };

      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            hqLedgerRepositoryProvider.overrideWithValue(repo),
            currentUserProvider.overrideWith((ref) async => _adminUser),
            myProjectsProvider.overrideWith((ref) async => const []),
          ],
          child: MaterialApp(
            theme: _testTheme(),
            home: const HqLedgerScreen(),
          ),
        ),
      );
      await tester.pumpAndSettle();

      // 거래 내역 탭 이동
      await tester.tap(find.text('거래 내역'));
      await tester.pumpAndSettle();

      // 거래 카드 탭 -> 상세 바텀시트 (비고 및 분개 확인)
      expect(find.text('사무용품 구입'), findsOneWidget);
      await tester.tap(find.text('사무용품 구입'));
      await tester.pumpAndSettle();
      expect(find.text('12월 비품 메모'), findsOneWidget);
      expect(find.text('판관비 > 소모품비'), findsOneWidget);
      expect(find.text('회계 분개 내역 (1건)'), findsOneWidget);

      // 시트 닫기
      await tester.tap(find.byIcon(Icons.close));
      await tester.pumpAndSettle();

      // 계좌 필터 선택 ('국민A')
      await tester.tap(find.text('계좌 전체'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('국민A').last);
      await tester.pumpAndSettle();
      expect(repo.transactionCalls.last.bankAccount, 101);

      // 회사 B 전환 -> bankAccount 필터 null로 초기화
      await tester.tap(find.text('본사B'));
      await tester.pumpAndSettle();
      expect(repo.transactionCalls.last.companyId, 2);
      expect(repo.transactionCalls.last.bankAccount, isNull);
      expect(find.text('계좌 전체'), findsOneWidget);
      expect(find.text('자문수수료'), findsOneWidget);

      // 검색어 입력 -> 잔액 탭 왕복 후 검색어 유지 -> X 버튼으로 초기화
      await tester.enterText(find.byType(TextField), '자문');
      await tester.pump(const Duration(milliseconds: 400));
      await tester.pumpAndSettle();
      expect(repo.transactionCalls.last.search, '자문');

      await tester.tap(find.text('계좌별 잔액'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('거래 내역'));
      await tester.pumpAndSettle();

      expect(
        tester.widget<TextField>(find.byType(TextField)).controller?.text,
        '자문',
      );

      await tester.tap(find.byIcon(Icons.clear_rounded));
      await tester.pumpAndSettle();
      expect(
        tester.widget<TextField>(find.byType(TextField)).controller?.text,
        isEmpty,
      );
      expect(repo.transactionCalls.last.search, '');
    });
  });

  group('6. HomeTab 본사 관리 버튼 위젯 테스트', () {
    Widget buildHomeTab({required bool hasHqAccess}) {
      return ProviderScope(
        overrides: [
          pendingApprovalCountProvider.overrideWith((ref) => 0),
          currentUserProvider.overrideWith((ref) async => _staffUser),
          unreadNotificationCountProvider.overrideWith((ref) => 0),
          pendingTodoCountProvider.overrideWith((ref) => 0),
          totalUnreadChatCountProvider.overrideWith((ref) async => 0),
          hqAccessProvider.overrideWithValue(hasHqAccess),
          activeCompanyPhilosophyProvider
              .overrideWithValue(kDefaultCompanyPhilosophy),
        ],
        child: MaterialApp(
          theme: _testTheme(),
          home: const Scaffold(body: HomeTab()),
        ),
      );
    }

    testWidgets('hqAccessProvider가 true일 때 본사 관리 버튼 노출', (tester) async {
      await tester.pumpWidget(buildHomeTab(hasHqAccess: true));
      await tester.pumpAndSettle();
      expect(find.text('본사 관리'), findsOneWidget);
    });

    testWidgets('hqAccessProvider가 false일 때 본사 관리 버튼 미노출', (tester) async {
      await tester.pumpWidget(buildHomeTab(hasHqAccess: false));
      await tester.pumpAndSettle();
      expect(find.text('본사 관리'), findsNothing);
    });
  });

  group('7. 잠금 HQ 필터링 / 다중 HQ 워크스페이스 / 월별 집계 / 미균형 배지', () {
    test('슈퍼유저는 isHqLocked 회사를 제외하고 비슈퍼유저는 comIssueProjects로 다중 HQ 매칭', () async {
      final repo = FakeHqLedgerRepository()
        ..companies = const [
          HqCompanyModel(
            pk: 1,
            name: '잠금회사',
            comIssueProject: 10,
            comIssueProjects: [],
            isHqLocked: true,
          ),
          HqCompanyModel(
            pk: 2,
            name: '정상회사A',
            isDefault: true,
            comIssueProject: 20,
            comIssueProjects: [20, 21],
          ),
          HqCompanyModel(
            pk: 3,
            name: '정상회사B',
            comIssueProject: 30,
            comIssueProjects: [30],
          ),
        ];

      final adminC = ProviderContainer(
        overrides: [
          hqLedgerRepositoryProvider.overrideWithValue(repo),
          currentUserProvider.overrideWith((ref) async => _adminUser),
          myProjectsProvider.overrideWith((ref) async => const []),
        ],
      );
      addTearDown(adminC.dispose);
      await adminC.read(currentUserProvider.future);
      await adminC.read(hqCompaniesProvider.future);
      expect(
        adminC.read(hqAccessibleCompaniesProvider).valueOrNull?.map((c) => c.pk).toList(),
        [2, 3],
      );

      // 두 번째 본사 워크스페이스(21)에서만 권한이 있어도 회사A(2)만 노출되고 회사B(3)는 노출되지 않음
      final staffC = ProviderContainer(
        overrides: [
          hqLedgerRepositoryProvider.overrideWithValue(repo),
          currentUserProvider.overrideWith((ref) async => _staffUser),
          myProjectsProvider.overrideWith((ref) async => const [
                ProjectModel(
                  pk: 21,
                  type: '1',
                  status: '1',
                  myPerms: [Perm.hqLedgerRead],
                ),
              ]),
        ],
      );
      addTearDown(staffC.dispose);
      await staffC.read(currentUserProvider.future);
      await staffC.read(myProjectsProvider.future);
      await staffC.read(hqCompaniesProvider.future);
      expect(
        staffC.read(hqAccessibleCompaniesProvider).valueOrNull?.map((c) => c.pk).toList(),
        [2],
      );
    });

    test('HqDatePreset.today 및 custom 범위 계산', () {
      final (fromToday, toToday) = HqDatePreset.today.range;
      expect(fromToday, isNotNull);
      expect(fromToday, toToday);

      const customFilter = HqTransactionFilter(
        preset: HqDatePreset.custom,
        customFromDate: '2026-10-01',
        customToDate: '2026-10-15',
      );
      expect(customFilter.effectiveRange, ('2026-10-01', '2026-10-15'));
    });

    testWidgets('월별 집계 탭 렌더링 및 이전 달 이동, 미균형 거래 배지 표시', (tester) async {
      final repo = FakeHqLedgerRepository()
        ..transactionsByCompany = const {
          1: [
            HqTransactionModel(
              pk: 50,
              dealDate: '2026-12-10',
              amount: 100000,
              sortId: 2,
              content: '미분류 테스트 거래',
              isBalanced: false,
            ),
          ],
        };

      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            hqLedgerRepositoryProvider.overrideWithValue(repo),
            currentUserProvider.overrideWith((ref) async => _adminUser),
            myProjectsProvider.overrideWith((ref) async => const []),
          ],
          child: MaterialApp(
            theme: _testTheme(),
            home: const HqLedgerScreen(),
          ),
        ),
      );
      await tester.pumpAndSettle();

      // 초기에는 거래/월별집계 탭을 지연 마운트하여 API 미호출
      expect(repo.monthlySummaryCalls, isEmpty);
      expect(repo.transactionCalls, isEmpty);

      // 거래 내역 탭 -> 미균형 경고 배지 노출
      await tester.tap(find.text('거래 내역'));
      await tester.pumpAndSettle();
      expect(find.text('차액/미분류'), findsOneWidget);

      // 월별 집계 탭 이동 -> KPI 및 이전 달 이동 검증
      await tester.tap(find.text('월별 집계'));
      await tester.pumpAndSettle();
      expect(repo.monthlySummaryCalls.length, 1);
      expect(find.text('기말 잔액'), findsOneWidget);
      expect(find.text('수입 · 영업수익'), findsOneWidget);

      await tester.tap(find.byTooltip('이전 달'));
      await tester.pumpAndSettle();
      expect(repo.monthlySummaryCalls.length, 2);
    });
  });
}
