import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../../core/providers/auth_provider.dart';
import '../../../../core/providers/project_provider.dart';
import '../data/ledger_repository.dart';
import '../data/models/ledger_models.dart';

/// 3대 서브 탭 구분 enum (출납 전표 목록, 계좌별 잔액 현황, 전도금 정산)
enum LedgerSubTab {
  transactions, // 💳 입출금 출납내역
  balanceStatus, // 🏦 계좌별 잔액현황
  imprest,      // 💼 프로젝트 전도금/운영비 관리
}

/// 현재 선택된 서브 탭
final ledgerCurrentSubTabProvider =
    StateProvider<LedgerSubTab>((ref) => LedgerSubTab.transactions);

/// 검색어 상태 (프로젝트 전환 시 자동 초기화)
final ledgerSearchQueryProvider = StateProvider<String>((ref) {
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return '';
});

/// 거래 구분 필터 (전체 '', '1': 수입, '2': 지출, '3': 대체)
final ledgerSortFilterProvider = StateProvider<String>((ref) {
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return '';
});

/// 날짜 범위 프리셋 (전체, 오늘, 이번달, 지난달, 최근3개월, 올해, 직접입력)
enum LedgerDatePreset {
  all,         // 전체 기간
  today,       // 오늘
  thisMonth,   // 이번 달
  lastMonth,   // 지난 달
  last3Months, // 최근 3개월
  thisYear,    // 올해
  custom,      // 직접 지정
}

/// 날짜 프리셋 상태
final ledgerDatePresetProvider = StateProvider<LedgerDatePreset>((ref) {
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return LedgerDatePreset.all;
});

/// 시작일자 필터 (YYYY-MM-DD)
final ledgerFromDateFilterProvider = StateProvider<String?>((ref) {
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return null;
});

/// 종료일자 필터 (YYYY-MM-DD)
final ledgerToDateFilterProvider = StateProvider<String?>((ref) {
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return null;
});

/// 계좌 필터 (선택된 계좌 ID)
final ledgerSelectedBankAccFilterProvider = StateProvider<int?>((ref) {
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return null;
});

/// 프로젝트 은행 계좌 목록 프로바이더
final projectBankAccountsProvider =
    FutureProvider<List<ProjectBankAccountModel>>((ref) async {
  ref.watch(authSessionVersionProvider);
  final selectedProject = ref.watch(selectedRealEstateProjectProvider);
  if (selectedProject == null) return [];

  final repository = ref.watch(ledgerRepositoryProvider);
  return repository.fetchProjectBankAccounts(selectedProject.realProjectId);
});

/// 자금 총괄 KPI 집계 프로바이더
final ledgerOverallAggregateProvider =
    FutureProvider<LedgerOverallAggregateModel?>((ref) async {
  ref.watch(authSessionVersionProvider);
  final selectedProject = ref.watch(selectedRealEstateProjectProvider);
  if (selectedProject == null) return null;

  final repository = ref.watch(ledgerRepositoryProvider);
  return repository.fetchLedgerAggregate(selectedProject.realProjectId);
});

/// 계좌별 잔액 현황 목록 프로바이더
final ledgerBalanceByAccountProvider =
    FutureProvider<List<ProjectBalanceByAccountModel>>((ref) async {
  ref.watch(authSessionVersionProvider);
  final selectedProject = ref.watch(selectedRealEstateProjectProvider);
  if (selectedProject == null) return [];

  final repository = ref.watch(ledgerRepositoryProvider);
  return repository.fetchBalanceByAccount(selectedProject.realProjectId);
});

/// 프로젝트 전도금/운영비 계좌 목록 프로바이더 (is_imprest 플래그 우선 + 운영비/전도금 키워드 폴백)
final ledgerImprestAccountsProvider =
    Provider.autoDispose<AsyncValue<List<ProjectBalanceByAccountModel>>>((ref) {
  final balancesAsync = ref.watch(ledgerBalanceByAccountProvider);
  final bankAccountsAsync = ref.watch(projectBankAccountsProvider);
  final imprestBankIds = <int>{};
  final imprestAliases = <String>{};
  if (bankAccountsAsync.valueOrNull != null) {
    for (final acc in bankAccountsAsync.valueOrNull!) {
      if (acc.isImprest) {
        imprestBankIds.add(acc.pk);
        imprestAliases.add(acc.aliasName);
      }
    }
  }

  return balancesAsync.whenData((items) {
    return items
        .where(
          (i) =>
              i.isImprest ||
              (i.bankId != null && imprestBankIds.contains(i.bankId)) ||
              imprestAliases.contains(i.bankAcc) ||
              i.bankAcc.contains('운영비') ||
              i.bankAcc.contains('전도금'),
        )
        .toList();
  });
});

/// ── 1. 프로젝트 거래 전표 무한 스크롤 Notifier ──────────────────────────────
class ProjectTransactionsState {
  final List<ProjectTransactionItemModel> items;
  final int page;
  final bool isLoading;
  final bool isFetchingNextPage;
  final bool hasMore;
  final bool loadMoreFailed;
  final String? error;

  const ProjectTransactionsState({
    this.items = const [],
    this.page = 1,
    this.isLoading = false,
    this.isFetchingNextPage = false,
    this.hasMore = true,
    this.loadMoreFailed = false,
    this.error,
  });

  ProjectTransactionsState copyWith({
    List<ProjectTransactionItemModel>? items,
    int? page,
    bool? isLoading,
    bool? isFetchingNextPage,
    bool? hasMore,
    bool? loadMoreFailed,
    String? error,
  }) {
    return ProjectTransactionsState(
      items: items ?? this.items,
      page: page ?? this.page,
      isLoading: isLoading ?? this.isLoading,
      isFetchingNextPage: isFetchingNextPage ?? this.isFetchingNextPage,
      hasMore: hasMore ?? this.hasMore,
      loadMoreFailed: loadMoreFailed ?? this.loadMoreFailed,
      error: error,
    );
  }
}

class ProjectTransactionsNotifier
    extends StateNotifier<ProjectTransactionsState> {
  final Ref ref;

  /// 필터/프로젝트 변경으로 이전 요청이 무효화되었는지 판별하는 세대 토큰
  int _generation = 0;

  ProjectTransactionsNotifier(this.ref)
      : super(const ProjectTransactionsState()) {
    fetchInitial();
  }

  Future<void> fetchInitial() async {
    final selectedProject = ref.read(selectedRealEstateProjectProvider);
    if (selectedProject == null) {
      _generation++;
      state = const ProjectTransactionsState(items: [], hasMore: false);
      return;
    }

    final gen = ++_generation;
    state = state.copyWith(
        isLoading: true,
        isFetchingNextPage: false,
        page: 1,
        items: [],
        hasMore: true,
        loadMoreFailed: false,
        error: null);

    final search = ref.read(ledgerSearchQueryProvider);
    final sort = ref.read(ledgerSortFilterProvider);
    final bankAcc = ref.read(ledgerSelectedBankAccFilterProvider);
    final fromDate = ref.read(ledgerFromDateFilterProvider);
    final toDate = ref.read(ledgerToDateFilterProvider);
    final repository = ref.read(ledgerRepositoryProvider);

    try {
      final pageResult = await repository.fetchProjectTransactionsPage(
        projectId: selectedProject.realProjectId,
        search: search,
        sort: sort,
        bankAccount: bankAcc,
        fromDate: fromDate,
        toDate: toDate,
        page: 1,
        limit: 10,
      );
      if (!mounted || gen != _generation) return;

      state = state.copyWith(
        isLoading: false,
        items: pageResult.items,
        page: 1,
        hasMore: pageResult.hasMore,
      );
    } catch (e) {
      if (!mounted || gen != _generation) return;
      state = state.copyWith(isLoading: false, error: e.toString());
    }
  }

  Future<void> fetchNextPage() async {
    if (state.isLoading || state.isFetchingNextPage || !state.hasMore) return;

    final selectedProject = ref.read(selectedRealEstateProjectProvider);
    if (selectedProject == null) return;

    final gen = _generation;
    state = state.copyWith(isFetchingNextPage: true, loadMoreFailed: false);

    final nextPage = state.page + 1;
    final search = ref.read(ledgerSearchQueryProvider);
    final sort = ref.read(ledgerSortFilterProvider);
    final bankAcc = ref.read(ledgerSelectedBankAccFilterProvider);
    final fromDate = ref.read(ledgerFromDateFilterProvider);
    final toDate = ref.read(ledgerToDateFilterProvider);
    final repository = ref.read(ledgerRepositoryProvider);

    try {
      final pageResult = await repository.fetchProjectTransactionsPage(
        projectId: selectedProject.realProjectId,
        search: search,
        sort: sort,
        bankAccount: bankAcc,
        fromDate: fromDate,
        toDate: toDate,
        page: nextPage,
        limit: 10,
      );
      if (!mounted || gen != _generation) return;

      state = state.copyWith(
        isFetchingNextPage: false,
        items: [...state.items, ...pageResult.items],
        page: nextPage,
        hasMore: pageResult.hasMore,
      );
    } catch (e) {
      if (!mounted || gen != _generation) return;
      state = state.copyWith(isFetchingNextPage: false, loadMoreFailed: true);
    }
  }

  /// 현재까지 불러온 페이지를 목록 초기화 없이(스크롤 위치 유지) 다시 조회
  Future<void> reloadLoaded() async {
    final selectedProject = ref.read(selectedRealEstateProjectProvider);
    if (selectedProject == null || state.isLoading) return;
    final gen = ++_generation;
    final loadedPages = state.page;
    final search = ref.read(ledgerSearchQueryProvider);
    final sort = ref.read(ledgerSortFilterProvider);
    final bankAcc = ref.read(ledgerSelectedBankAccFilterProvider);
    final fromDate = ref.read(ledgerFromDateFilterProvider);
    final toDate = ref.read(ledgerToDateFilterProvider);
    final repository = ref.read(ledgerRepositoryProvider);

    try {
      final items = <ProjectTransactionItemModel>[];
      var hasMore = true;
      for (var p = 1; p <= loadedPages; p++) {
        final r = await repository.fetchProjectTransactionsPage(
          projectId: selectedProject.realProjectId,
          search: search,
          sort: sort,
          bankAccount: bankAcc,
          fromDate: fromDate,
          toDate: toDate,
          page: p,
          limit: 10,
        );
        if (!mounted || gen != _generation) return;
        items.addAll(r.items);
        hasMore = r.hasMore;
        if (!hasMore) break;
      }
      if (!mounted || gen != _generation) return;
      state = state.copyWith(
          items: items, isFetchingNextPage: false, hasMore: hasMore);
    } catch (_) {
      // 실패 시 기존 목록 유지
    }
  }
}

final projectTransactionsProvider = StateNotifierProvider<
    ProjectTransactionsNotifier, ProjectTransactionsState>((ref) {
  ref.watch(authSessionVersionProvider);
  return ProjectTransactionsNotifier(ref);
});

/// 📊 최근 6개월 월별 캐시플로우(수입/지출/수지차) 집계 프로바이더
final monthlyCashflowChartProvider =
    FutureProvider<List<MonthlyCashflowItemModel>>((ref) async {
  ref.watch(authSessionVersionProvider);
  final selectedProject = ref.watch(selectedRealEstateProjectProvider);
  if (selectedProject == null) return [];

  final repository = ref.watch(ledgerRepositoryProvider);
  final now = DateTime.now();

  // 최근 6개월 범위 계산 (현재 월 포함 6개월)
  final sixMonthsAgo = DateTime(now.year, now.month - 5, 1);
  final fromDate = '${sixMonthsAgo.year}-${sixMonthsAgo.month.toString().padLeft(2, '0')}-01';
  final lastDayOfThisMonth = DateTime(now.year, now.month + 1, 0).day;
  final toDate = '${now.year}-${now.month.toString().padLeft(2, '0')}-${lastDayOfThisMonth.toString().padLeft(2, '0')}';

  // 최근 6개월 전체 거래 조회 (전 페이지 순회)
  final transactions = await repository.fetchAllProjectTransactions(
    projectId: selectedProject.realProjectId,
    fromDate: fromDate,
    toDate: toDate,
  );

  // 6개월 월별 버킷 초기화
  final Map<String, MonthlyCashflowItemModel> monthlyMap = {};
  for (int i = 5; i >= 0; i--) {
    final d = DateTime(now.year, now.month - i, 1);
    final ym = '${d.year}-${d.month.toString().padLeft(2, '0')}';
    final label = '${d.month}월';
    monthlyMap[ym] = MonthlyCashflowItemModel(
      monthLabel: label,
      yearMonth: ym,
      income: 0,
      expense: 0,
      balance: 0,
    );
  }

  // 거래 금액 누적
  for (final tx in transactions) {
    if (tx.dealDate.length >= 7) {
      final ym = tx.dealDate.substring(0, 7);
      if (monthlyMap.containsKey(ym)) {
        final current = monthlyMap[ym]!;
        int inc = current.income;
        int exp = current.expense;
        if (tx.sort == '1') {
          inc += tx.amount;
        } else if (tx.sort == '2') {
          exp += tx.amount;
        }
        monthlyMap[ym] = MonthlyCashflowItemModel(
          monthLabel: current.monthLabel,
          yearMonth: ym,
          income: inc,
          expense: exp,
          balance: inc - exp,
        );
      }
    }
  }

  return monthlyMap.values.toList();
});
