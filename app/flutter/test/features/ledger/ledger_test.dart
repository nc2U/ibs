import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:mobile_ibs/core/constants/permissions.dart';
import 'package:mobile_ibs/core/models/user_model.dart';
import 'package:mobile_ibs/core/providers/auth_provider.dart';
import 'package:mobile_ibs/core/providers/project_provider.dart';
import 'package:mobile_ibs/core/theme/app_colors_extension.dart';
import 'package:mobile_ibs/features/ledger/data/ledger_repository.dart';
import 'package:mobile_ibs/features/ledger/data/models/ledger_models.dart';
import 'package:mobile_ibs/features/ledger/presentation/ledger_screen.dart';
import 'package:mobile_ibs/features/ledger/presentation/widgets/edit_transaction_note_dialog.dart';
import 'package:mobile_ibs/features/ledger/presentation/widgets/transaction_detail_sheet.dart';
import 'package:mobile_ibs/features/project/data/models/project_model.dart';
import 'package:mobile_ibs/features/project/providers/project_provider.dart';

class _FakeLedgerRepository implements LedgerRepository {
  @override
  Dio get dio => throw UnimplementedError();

  int bankAccountsCalls = 0;
  int transactionsCalls = 0;
  int balancesCalls = 0;
  int cashflowCalls = 0;
  int? lastBankFilter;
  Object? throwOnNoteUpdate;

  List<ProjectBankAccountModel> bankAccounts = [
    ProjectBankAccountModel(pk: 1, aliasName: '분양수입통장', isImprest: false),
    ProjectBankAccountModel(pk: 2, aliasName: '전도금계좌', isImprest: true),
  ];

  List<ProjectBalanceByAccountModel> balances = [
    ProjectBalanceByAccountModel(
      bankId: 1,
      bankAcc: '분양수입통장',
      bankNum: '111-222-333',
      isImprest: false,
      incSum: 10000000,
      outSum: 5500000,
      dateInc: 200000,
      dateOut: 50000,
      balance: 4500000,
    ),
    ProjectBalanceByAccountModel(
      bankId: 2,
      bankAcc: '전도금계좌',
      bankNum: '444-555-666',
      isImprest: true,
      incSum: 1000000,
      outSum: 200000,
      dateInc: 0,
      dateOut: 0,
      balance: 800000,
    ),
  ];

  List<ProjectTransactionItemModel> transactions = [
    ProjectTransactionItemModel(
      pk: 10,
      project: 100,
      sort: '1',
      sortName: '입금',
      content: '계약금 입금',
      bankAccountId: 1,
      bankAccountName: '분양수입통장',
      amount: 1000000,
      dealDate: '2026-12-20',
      isBalanced: false,
      creatorName: 'kim',
      accountingEntries: [
        ProjectAccountingEntryModel(
          pk: 101,
          accountName: '분양수입',
          accountFullPath: '수익 > 분양매출 > 분양수입',
          trader: '홍길동',
          evidenceTypeDisplay: '세금계산서',
          amount: 800000,
        ),
      ],
    ),
  ];

  @override
  Future<List<ProjectBankAccountModel>> fetchProjectBankAccounts(int projectId) async {
    bankAccountsCalls++;
    return bankAccounts;
  }

  @override
  Future<List<ProjectBalanceByAccountModel>> fetchBalanceByAccount(int projectId) async {
    balancesCalls++;
    return balances;
  }

  @override
  Future<ProjectMonthlyCashflowModel> fetchMonthlyCashflow(
    int projectId, {
    int months = 6,
  }) async {
    cashflowCalls++;
    return ProjectMonthlyCashflowModel(
      months: [
        MonthlyCashflowItemModel(
          yearMonth: '2026-11',
          monthLabel: '11월',
          income: 3000000,
          expense: 1000000,
          balance: 2000000,
        ),
        MonthlyCashflowItemModel(
          yearMonth: '2026-12',
          monthLabel: '12월',
          income: 4500000,
          expense: 1500000,
          balance: 3000000,
        ),
      ],
      currentMonth: MonthlyCashflowItemModel(
        yearMonth: '2026-12',
        monthLabel: '12월',
        income: 4500000,
        expense: 1500000,
        balance: 3000000,
      ),
    );
  }

  @override
  Future<ProjectTransactionPageResult> fetchProjectTransactionsPage({
    required int projectId,
    String? search,
    String? sort,
    int? bankAccount,
    String? fromDate,
    String? toDate,
    int page = 1,
    int limit = 10,
  }) async {
    transactionsCalls++;
    lastBankFilter = bankAccount;
    final filtered = bankAccount == null
        ? transactions
        : transactions.where((t) => t.bankAccountId == bankAccount).toList();
    return ProjectTransactionPageResult(items: filtered, hasMore: false);
  }

  @override
  Future<void> updateTransactionNoteAndContent({
    required int pk,
    String? content,
    String? note,
  }) async {
    if (throwOnNoteUpdate != null) {
      throw throwOnNoteUpdate!;
    }
  }
}

ThemeData _testTheme() {
  return ThemeData(
    useMaterial3: true,
    extensions: const [AppColorsExtension.light],
  );
}

const _staffUser = UserModel(pk: 5, username: 'staff');
const _readerProject = ProjectModel(
  pk: 10,
  projectId: 100,
  name: '테스트사업지',
  slug: 'test-site',
  type: '2',
  status: '1',
  myPerms: [Perm.ledgerRead, Perm.ledgerUpdate],
);
const _noPermProject = ProjectModel(
  pk: 10,
  projectId: 100,
  name: '테스트사업지',
  slug: 'test-site',
  type: '2',
  status: '1',
  myPerms: [],
);
const _selectedProj = SelectedProject(
  pk: 10,
  projectId: 100,
  name: '테스트사업지',
  slug: 'test-site',
  type: '2',
  status: '1',
);

void main() {
  group('1. ledger models & formatLedgerCompactKrw', () {
    test('parses integer sort, is_balanced, creator_name, and entry metadata correctly', () {
      final txIn = ProjectTransactionItemModel.fromJson({
        'pk': 1,
        'project': 100,
        'sort': 1,
        'amount': 500000,
        'deal_date': '2026-12-20',
        'creator_name': 'park',
        'is_balanced': false,
        'accounting_entries': [
          {
            'pk': 9,
            'account': 12,
            'account_code': '4101',
            'account_name': '분양수입',
            'account_full_path': '수익 > 분양수입',
            'evidence_type_display': '세금계산서',
            'amount': 300000,
            'trader': '홍길동',
          },
        ],
      });
      expect(txIn.sort, '1');
      expect(txIn.sortName, '입금');
      expect(txIn.isIncome, isTrue);
      expect(txIn.isBalanced, isFalse);
      expect(txIn.creatorName, 'park');
      expect(txIn.accountingEntries.first.accountCode, '4101');
      expect(txIn.accountingEntries.first.accountFullPath, '수익 > 분양수입');
      expect(txIn.accountingEntries.first.evidenceTypeDisplay, '세금계산서');

      final txOut = ProjectTransactionItemModel.fromJson({
        'pk': 2,
        'project': 100,
        'sort': 2,
        'amount': 100000,
        'deal_date': '2026-12-21',
      });
      expect(txOut.sortName, '출금');
      expect(txOut.isExpense, isTrue);
      expect(txOut.isBalanced, isTrue);
    });

    test('formatLedgerCompactKrw handles all magnitude boundaries', () {
      expect(formatLedgerCompactKrw(0), '0원');
      expect(formatLedgerCompactKrw(9999), '9,999원');
      expect(formatLedgerCompactKrw(10000), '1만원');
      expect(formatLedgerCompactKrw(4500000), '450만원');
      expect(formatLedgerCompactKrw(-4500000), '-450만원');
      expect(formatLedgerCompactKrw(100000000), '1.0억원');
      expect(formatLedgerCompactKrw(1500000000000), '1.5조원');
    });
  });

  group('2. LedgerScreen permissions & rendering', () {
    testWidgets('does not call any API when user lacks ledger.read', (tester) async {
      final repo = _FakeLedgerRepository();

      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            ledgerRepositoryProvider.overrideWithValue(repo),
            currentUserProvider.overrideWith((ref) async => _staffUser),
            myProjectsProvider.overrideWith((ref) async => const [_noPermProject]),
            projectListProvider.overrideWith((ref) async => const [_noPermProject]),
            selectedRealEstateProjectProvider.overrideWith((ref) => _selectedProj),
          ],
          child: MaterialApp(
            theme: _testTheme(),
            home: LedgerScreen(onBackToMain: () {}),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('회계 자금 내역을 조회할 권한이 없습니다.'), findsOneWidget);
      expect(repo.bankAccountsCalls, 0);
      expect(repo.balancesCalls, 0);
      expect(repo.cashflowCalls, 0);
      expect(repo.transactionsCalls, 0);
    });

    testWidgets('renders KPI/chart/unbalanced badge and tapping account card filters transactions', (tester) async {
      final repo = _FakeLedgerRepository();

      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            ledgerRepositoryProvider.overrideWithValue(repo),
            currentUserProvider.overrideWith((ref) async => _staffUser),
            myProjectsProvider.overrideWith((ref) async => const [_readerProject]),
            projectListProvider.overrideWith((ref) async => const [_readerProject]),
            selectedRealEstateProjectProvider.overrideWith((ref) => _selectedProj),
          ],
          child: MaterialApp(
            theme: _testTheme(),
            home: LedgerScreen(onBackToMain: () {}),
          ),
        ),
      );
      await tester.pumpAndSettle();

      // KPI: 450만원 + 80만원 = 530만원 (0.0억원 왜곡 없음)
      expect(find.text('530만원'), findsOneWidget);
      expect(find.text('450만원'), findsOneWidget);
      expect(find.text('150만원'), findsOneWidget);
      expect(find.text('300만원'), findsOneWidget);
      expect(find.text('차액/미분류'), findsOneWidget);
      expect(find.text('계약금 입금'), findsOneWidget);

      // 계좌별 잔액 탭 -> 당일 입출금 확인 -> 카드 탭 시 거래 내역 탭으로 전환 + 계좌 필터 적용
      await tester.tap(find.text('계좌별 잔액'));
      await tester.pumpAndSettle();
      expect(find.text('당일 +200,000 / -50,000'), findsOneWidget);

      await tester.tap(find.text('분양수입통장'));
      await tester.pumpAndSettle();
      expect(repo.lastBankFilter, 1);
      expect(find.text('계약금 입금'), findsOneWidget);

      // 전도금 정산 탭 -> is_imprest 계좌만 노출
      await tester.tap(find.text('전도금 정산'));
      await tester.pumpAndSettle();
      expect(find.text('전도금계좌'), findsOneWidget);
      expect(find.text('분양수입통장'), findsNothing);
    });
  });

  group('3. Dialog & DetailSheet', () {
    testWidgets('EditTransactionNoteDialog displays server validation/lock error message', (tester) async {
      final repo = _FakeLedgerRepository()
        ..throwOnNoteUpdate = Exception('정산 마감일(2026-11-30) 이전의 거래는 수정할 수 없습니다.');
      final tx = repo.transactions.first;

      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            ledgerRepositoryProvider.overrideWithValue(repo),
          ],
          child: MaterialApp(
            theme: _testTheme(),
            home: Scaffold(
              body: EditTransactionNoteDialog(item: tx),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      await tester.tap(find.text('저장하기'));
      await tester.pumpAndSettle();

      expect(
        find.text('정산 마감일(2026-11-30) 이전의 거래는 수정할 수 없습니다.'),
        findsOneWidget,
      );
    });

    testWidgets('TransactionDetailSheet renders long account path and trader without overflow', (tester) async {
      final longTx = ProjectTransactionItemModel(
        pk: 99,
        project: 100,
        sort: '2',
        sortName: '출금',
        content: '아주 긴 적요 내용 테스트입니다',
        bankAccountName: '운영 계좌',
        amount: 123456789,
        dealDate: '2026-12-20',
        isBalanced: false,
        creatorName: 'tester',
        accountingEntries: [
          ProjectAccountingEntryModel(
            pk: 1,
            accountName: '아주긴계정명',
            accountFullPath: '사업비용 > 공사비 > 토목공사비 > 아주긴세부계정과목명칭테스트입니다',
            trader: '매우긴거래처법인주식회사명칭테스트입니다',
            evidenceTypeDisplay: '세금계산서',
            amount: 123456789,
          ),
        ],
      );

      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            currentUserProvider.overrideWith((ref) async => _staffUser),
            myProjectsProvider.overrideWith((ref) async => const [_readerProject]),
            projectListProvider.overrideWith((ref) async => const [_readerProject]),
            selectedRealEstateProjectProvider.overrideWith((ref) => _selectedProj),
          ],
          child: MaterialApp(
            theme: _testTheme(),
            home: Scaffold(
              body: SizedBox(
                width: 320,
                child: TransactionDetailSheet(item: longTx),
              ),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(tester.takeException(), isNull);
      expect(find.textContaining('아주긴세부계정과목명칭테스트입니다'), findsOneWidget);
      expect(find.textContaining('매우긴거래처법인주식회사명칭테스트입니다'), findsOneWidget);
      expect(find.textContaining('미분류/차액 전표'), findsOneWidget);
    });
  });
}
