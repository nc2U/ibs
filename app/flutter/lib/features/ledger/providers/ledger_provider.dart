import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../../core/constants/permissions.dart';
import '../../../../core/providers/auth_provider.dart';
import '../../../../core/providers/permission_provider.dart';
import '../../../../core/providers/project_provider.dart';
import '../../project/providers/project_provider.dart';
import '../data/ledger_repository.dart';
import '../data/models/ledger_models.dart';

/// 3대 서브 탭 구분 enum (출납 전표 목록, 계좌별 잔액 현황, 전도금 정산)
enum LedgerSubTab {
  transactions, // 💳 입출금 출납내역
  balanceStatus, // 🏦 계좌별 잔액현황
  imprest,      // 💼 프로젝트 전도금/운영비 관리
}

/// 프로젝트 원장 권한 로딩 상태 (직접 진입 시 미인가 화면 깜빡임 방지)
final ledgerAccessLoadingProvider = Provider.autoDispose<bool>((ref) {
  final userAsync = ref.watch(currentUserProvider);
  if (userAsync.isLoading) return true;
  final user = userAsync.valueOrNull;
  if (user?.isSuperuser == true || user?.workManager == true) return false;
  return ref.watch(myProjectsProvider).isLoading;
});

/// 현재 선택된 서브 탭 (세션/프로젝트 변경 시 초기화)
final ledgerCurrentSubTabProvider = StateProvider.autoDispose<LedgerSubTab>((ref) {
  ref.watch(authSessionVersionProvider);
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return LedgerSubTab.transactions;
});

/// 검색어 상태 (프로젝트/세션 전환 시 자동 초기화)
final ledgerSearchQueryProvider = StateProvider.autoDispose<String>((ref) {
  ref.watch(authSessionVersionProvider);
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return '';
});

/// 거래 구분 필터 (전체 '', '1': 수입, '2': 지출)
final ledgerSortFilterProvider = StateProvider.autoDispose<String>((ref) {
  ref.watch(authSessionVersionProvider);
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
final ledgerDatePresetProvider = StateProvider.autoDispose<LedgerDatePreset>((ref) {
  ref.watch(authSessionVersionProvider);
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return LedgerDatePreset.all;
});

/// 시작일자 필터 (YYYY-MM-DD)
final ledgerFromDateFilterProvider = StateProvider.autoDispose<String?>((ref) {
  ref.watch(authSessionVersionProvider);
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return null;
});

/// 종료일자 필터 (YYYY-MM-DD)
final ledgerToDateFilterProvider = StateProvider.autoDispose<String?>((ref) {
  ref.watch(authSessionVersionProvider);
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return null;
});

/// 계좌 필터 (선택된 계좌 ID)
final ledgerSelectedBankAccFilterProvider = StateProvider.autoDispose<int?>((ref) {
  ref.watch(authSessionVersionProvider);
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return null;
});

/// 프로젝트 은행 계좌 목록 프로바이더
final projectBankAccountsProvider =
    FutureProvider.autoDispose<List<ProjectBankAccountModel>>((ref) async {
  ref.watch(authSessionVersionProvider);
  final selectedProject = ref.watch(selectedRealEstateProjectProvider);
  if (selectedProject == null ||
      !ref.can(Perm.ledgerRead, projectSlug: selectedProject.slug)) {
    return [];
  }

  final repository = ref.watch(ledgerRepositoryProvider);
  return repository.fetchProjectBankAccounts(selectedProject.realProjectId);
});

/// 계좌별 잔액 현황 목록 프로바이더
final ledgerBalanceByAccountProvider =
    FutureProvider.autoDispose<List<ProjectBalanceByAccountModel>>((ref) async {
  ref.watch(authSessionVersionProvider);
  final selectedProject = ref.watch(selectedRealEstateProjectProvider);
  if (selectedProject == null ||
      !ref.can(Perm.ledgerRead, projectSlug: selectedProject.slug)) {
    return [];
  }

  final repository = ref.watch(ledgerRepositoryProvider);
  return repository.fetchBalanceByAccount(selectedProject.realProjectId);
});

/// 📊 최근 6개월 월별 캐시플로우 응답 프로바이더 (백엔드 집계 API 1회 호출)
final projectMonthlyCashflowProvider =
    FutureProvider.autoDispose<ProjectMonthlyCashflowModel?>((ref) async {
  ref.watch(authSessionVersionProvider);
  final selectedProject = ref.watch(selectedRealEstateProjectProvider);
  if (selectedProject == null ||
      !ref.can(Perm.ledgerRead, projectSlug: selectedProject.slug)) {
    return null;
  }

  final repository = ref.watch(ledgerRepositoryProvider);
  return repository.fetchMonthlyCashflow(selectedProject.realProjectId, months: 6);
});

/// 📊 최근 6개월 월별 캐시플로우 리스트 프로바이더
final monthlyCashflowChartProvider =
    Provider.autoDispose<AsyncValue<List<MonthlyCashflowItemModel>>>((ref) {
  final cashflowAsync = ref.watch(projectMonthlyCashflowProvider);
  return cashflowAsync.whenData((data) => data?.months ?? const []);
});

/// 자금 총괄 KPI 집계 프로바이더 (추가 API 호출 없이 잔액/캐시플로우 결과 병합)
final ledgerOverallAggregateProvider =
    Provider.autoDispose<AsyncValue<LedgerOverallAggregateModel?>>((ref) {
  final selectedProject = ref.watch(selectedRealEstateProjectProvider);
  if (selectedProject == null ||
      !ref.can(Perm.ledgerRead, projectSlug: selectedProject.slug)) {
    return const AsyncData(null);
  }

  final balancesAsync = ref.watch(ledgerBalanceByAccountProvider);
  final cashflowAsync = ref.watch(projectMonthlyCashflowProvider);

  if (balancesAsync.isLoading || cashflowAsync.isLoading) {
    return const AsyncLoading();
  }
  if (balancesAsync.hasError && cashflowAsync.hasError) {
    return AsyncError(
      balancesAsync.error!,
      balancesAsync.stackTrace ?? StackTrace.current,
    );
  }

  final balances = balancesAsync.valueOrNull ?? const <ProjectBalanceByAccountModel>[];
  int totalBalance = 0;
  for (final item in balances) {
    totalBalance += item.balance;
  }

  final current = cashflowAsync.valueOrNull?.currentMonth;
  final monthIncome = current?.income ?? 0;
  final monthExpense = current?.expense ?? 0;

  return AsyncData(
    LedgerOverallAggregateModel(
      totalBalance: totalBalance,
      monthIncome: monthIncome,
      monthExpense: monthExpense,
      monthBalance: monthIncome - monthExpense,
    ),
  );
});

/// 프로젝트 전도금/운영비 계좌 목록 프로바이더 (is_imprest 플래그 기준만 사용)
final ledgerImprestAccountsProvider =
    Provider.autoDispose<AsyncValue<List<ProjectBalanceByAccountModel>>>((ref) {
  final balancesAsync = ref.watch(ledgerBalanceByAccountProvider);
  final bankAccountsAsync = ref.watch(projectBankAccountsProvider);
  final imprestBankIds = <int>{};
  if (bankAccountsAsync.valueOrNull != null) {
    for (final acc in bankAccountsAsync.valueOrNull!) {
      if (acc.isImprest) {
        imprestBankIds.add(acc.pk);
      }
    }
  }

  return balancesAsync.whenData((items) {
    return items
        .where(
          (i) =>
              i.isImprest ||
              (i.bankId != null && imprestBankIds.contains(i.bankId)),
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

  bool _canReadCurrentProject() {
    final selectedProject = ref.read(selectedRealEstateProjectProvider);
    if (selectedProject == null) return false;
    return ref.canOnce(Perm.ledgerRead, projectSlug: selectedProject.slug);
  }

  Future<void> fetchInitial() async {
    final selectedProject = ref.read(selectedRealEstateProjectProvider);
    if (selectedProject == null || !_canReadCurrentProject()) {
      _generation++;
      if (!mounted) return;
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
      state = state.copyWith(
        isLoading: false,
        error: e.toString().replaceFirst('Exception: ', ''),
      );
    }
  }

  Future<void> fetchNextPage() async {
    if (state.isLoading || state.isFetchingNextPage || !state.hasMore) return;

    final selectedProject = ref.read(selectedRealEstateProjectProvider);
    if (selectedProject == null || !_canReadCurrentProject()) return;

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
    if (selectedProject == null || state.isLoading || !_canReadCurrentProject()) return;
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

final projectTransactionsProvider = StateNotifierProvider.autoDispose<
    ProjectTransactionsNotifier, ProjectTransactionsState>((ref) {
  ref.watch(authSessionVersionProvider);
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return ProjectTransactionsNotifier(ref);
});
