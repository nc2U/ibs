import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:intl/intl.dart';
import '../../../core/constants/permissions.dart';
import '../../../core/providers/auth_provider.dart';
import '../../../core/providers/permission_provider.dart';
import '../../project/providers/project_provider.dart';
import '../data/hq_ledger_repository.dart';
import '../data/models/hq_ledger_models.dart';

/// 본사 관리(회계) 접근 권한: 최고관리자 또는 `hq.ledger.read` 보유자
/// (업무관리자(work_manager)는 본사 보안 격리 원칙에 따라 제외 — permission_provider 참고)
final hqAccessProvider = Provider<bool>((ref) {
  return ref.can(Perm.hqLedgerRead, global: true);
});

/// 본사 관리(회계) 권한 로딩 상태 (직접 진입 시 자물쇠 화면 깜빡임 방지)
final hqAccessLoadingProvider = Provider<bool>((ref) {
  final userAsync = ref.watch(currentUserProvider);
  if (userAsync.isLoading) return true;
  if (userAsync.valueOrNull?.isSuperuser == true) return false;
  return ref.watch(myProjectsProvider).isLoading;
});

/// 전체 회사 목록 (세션 변경 시 자동 재조회)
final hqCompaniesProvider = FutureProvider.autoDispose<List<HqCompanyModel>>((ref) {
  ref.watch(authSessionVersionProvider);
  return ref.watch(hqLedgerRepositoryProvider).fetchCompanies();
});

/// 현재 사용자가 본사 회계를 조회할 수 있는 회사 목록
final hqAccessibleCompaniesProvider =
    Provider.autoDispose<AsyncValue<List<HqCompanyModel>>>((ref) {
  final companiesAsync = ref.watch(hqCompaniesProvider);
  final user = ref.watch(currentUserProvider).valueOrNull;
  final myProjects = ref.watch(myProjectsProvider).valueOrNull ?? const [];
  final hasAccess = ref.watch(hqAccessProvider);

  return companiesAsync.whenData((companies) {
    final activeCompanies = companies.where((c) => !c.isHqLocked).toList();
    if (user?.isSuperuser == true) {
      return activeCompanies;
    }

    final allowedIssueProjectPks = myProjects
        .where((p) =>
            p.type == '1' &&
            p.status != '9' &&
            p.myPerms.contains(Perm.hqLedgerRead))
        .map((p) => p.pk)
        .toSet();

    final primary = activeCompanies
        .where((c) =>
            c.comIssueProjects.any(allowedIssueProjectPks.contains) ||
            (c.comIssueProject != null &&
                allowedIssueProjectPks.contains(c.comIssueProject)))
        .toList();
    if (primary.isNotEmpty) return primary;

    // 회사에 HQ 워크스페이스 매핑이 하나라도 존재하면 타 회사 노출 폴백 금지
    final hasAnyHqLink = activeCompanies
        .any((c) => c.comIssueProject != null || c.comIssueProjects.isNotEmpty);
    if (hasAnyHqLink) {
      return const [];
    }

    // 레거시/미연결 단일 회사 폴백
    if (allowedIssueProjectPks.isNotEmpty) {
      final unlinked = activeCompanies
          .where((c) => c.comIssueProject == null && c.comIssueProjects.isEmpty)
          .toList();
      if (unlinked.isNotEmpty) return unlinked;
    }

    return hasAccess ? activeCompanies : const [];
  });
});

/// 사용자가 직접 선택한 회사 (세션 변경 시 초기화)
final hqSelectedCompanyIdProvider = StateProvider<int?>((ref) {
  ref.watch(authSessionVersionProvider);
  return null;
});

/// 실제 조회에 사용하는 회사 ID
final hqEffectiveCompanyIdProvider = Provider.autoDispose<int?>((ref) {
  final selected = ref.watch(hqSelectedCompanyIdProvider);
  final companies = ref.watch(hqAccessibleCompaniesProvider).valueOrNull;
  if (companies == null || companies.isEmpty) return selected;
  if (selected != null && companies.any((c) => c.pk == selected)) return selected;
  return (companies.where((c) => c.isDefault).firstOrNull ?? companies.first).pk;
});

/// 본사 은행 계좌 목록 (필터용)
final hqBankAccountsProvider =
    FutureProvider.autoDispose<List<HqBankAccountModel>>((ref) async {
  final companyId = ref.watch(hqEffectiveCompanyIdProvider);
  if (companyId == null) return const [];
  return ref.watch(hqLedgerRepositoryProvider).fetchBankAccounts(companyId);
});

/// 계좌별 잔액 기준일 (기본값: 오늘)
final hqBalanceDateProvider =
    StateProvider.autoDispose<DateTime>((ref) => DateTime.now());

/// 잔액 0원 계좌 제외 여부
final hqExcludeZeroBalanceProvider =
    StateProvider.autoDispose<bool>((ref) => false);

/// 계좌별 잔액 (기준일·0원 제외 필터 반영)
final hqBalancesProvider =
    FutureProvider.autoDispose<List<HqAccountBalanceModel>>((ref) async {
  final companyId = ref.watch(hqEffectiveCompanyIdProvider);
  if (companyId == null) return const [];
  final date = ref.watch(hqBalanceDateProvider);
  final excludeZero = ref.watch(hqExcludeZeroBalanceProvider);
  final dateStr = DateFormat('yyyy-MM-dd').format(date);
  return ref.watch(hqLedgerRepositoryProvider).fetchBalances(
        companyId: companyId,
        date: dateStr,
        excludeZeroBalance: excludeZero,
      );
});

/// 월별 집계 대상 연월 (기본값: 이번 달 1일)
final hqSummaryMonthProvider = StateProvider.autoDispose<DateTime>((ref) {
  final now = DateTime.now();
  return DateTime(now.year, now.month, 1);
});

/// 본사 월별 자금 집계
final hqMonthlySummaryProvider =
    FutureProvider.autoDispose<HqMonthlySummaryModel?>((ref) async {
  final companyId = ref.watch(hqEffectiveCompanyIdProvider);
  if (companyId == null) return null;
  final month = ref.watch(hqSummaryMonthProvider);
  final fmt = DateFormat('yyyy-MM-dd');
  final fromDate = fmt.format(DateTime(month.year, month.month, 1));
  final toDate = fmt.format(DateTime(month.year, month.month + 1, 0));
  return ref.watch(hqLedgerRepositoryProvider).fetchMonthlySummary(
        companyId: companyId,
        fromDate: fromDate,
        toDate: toDate,
      );
});

// ── 거래 내역 필터 ───────────────────────────────────────────────────────────

enum HqDatePreset { today, thisMonth, lastMonth, last3Months, thisYear, all, custom }

extension HqDatePresetX on HqDatePreset {
  String get label => switch (this) {
        HqDatePreset.today => '오늘',
        HqDatePreset.thisMonth => '이번달',
        HqDatePreset.lastMonth => '지난달',
        HqDatePreset.last3Months => '최근3개월',
        HqDatePreset.thisYear => '올해',
        HqDatePreset.all => '전체기간',
        HqDatePreset.custom => '직접선택',
      };

  /// (from, to) — 둘 다 null이면 전체기간 (custom은 filter의 customFromDate/customToDate 사용)
  (String?, String?) get range {
    final f = DateFormat('yyyy-MM-dd');
    final now = DateTime.now();
    switch (this) {
      case HqDatePreset.today:
        final todayStr = f.format(now);
        return (todayStr, todayStr);
      case HqDatePreset.thisMonth:
        return (
          f.format(DateTime(now.year, now.month, 1)),
          f.format(DateTime(now.year, now.month + 1, 0)),
        );
      case HqDatePreset.lastMonth:
        return (
          f.format(DateTime(now.year, now.month - 1, 1)),
          f.format(DateTime(now.year, now.month, 0)),
        );
      case HqDatePreset.last3Months:
        return (
          f.format(DateTime(now.year, now.month - 2, 1)),
          f.format(DateTime(now.year, now.month + 1, 0)),
        );
      case HqDatePreset.thisYear:
        return ('${now.year}-01-01', '${now.year}-12-31');
      case HqDatePreset.all:
      case HqDatePreset.custom:
        return (null, null);
    }
  }
}

class HqTransactionFilter {
  final HqDatePreset preset;
  final String sort; // '' 전체, '1' 입금, '2' 출금
  final int? bankAccount;
  final String search;
  final String? customFromDate;
  final String? customToDate;

  const HqTransactionFilter({
    this.preset = HqDatePreset.thisMonth,
    this.sort = '',
    this.bankAccount,
    this.search = '',
    this.customFromDate,
    this.customToDate,
  });

  (String?, String?) get effectiveRange {
    if (preset == HqDatePreset.custom) {
      return (customFromDate, customToDate);
    }
    return preset.range;
  }

  HqTransactionFilter copyWith({
    HqDatePreset? preset,
    String? sort,
    int? Function()? bankAccount,
    String? search,
    String? Function()? customFromDate,
    String? Function()? customToDate,
  }) {
    return HqTransactionFilter(
      preset: preset ?? this.preset,
      sort: sort ?? this.sort,
      bankAccount: bankAccount != null ? bankAccount() : this.bankAccount,
      search: search ?? this.search,
      customFromDate:
          customFromDate != null ? customFromDate() : this.customFromDate,
      customToDate: customToDate != null ? customToDate() : this.customToDate,
    );
  }
}

final hqTransactionFilterProvider =
    StateProvider.autoDispose<HqTransactionFilter>((ref) => const HqTransactionFilter());

// ── 거래 내역 (무한 스크롤) ──────────────────────────────────────────────────

class HqTransactionsState {
  final List<HqTransactionModel> items;
  final bool isLoading;
  final bool isLoadingMore;
  final bool hasMore;
  final String? error;
  final String? loadMoreError;

  const HqTransactionsState({
    this.items = const [],
    this.isLoading = true,
    this.isLoadingMore = false,
    this.hasMore = true,
    this.error,
    this.loadMoreError,
  });

  HqTransactionsState copyWith({
    List<HqTransactionModel>? items,
    bool? isLoading,
    bool? isLoadingMore,
    bool? hasMore,
    String? Function()? error,
    String? Function()? loadMoreError,
  }) {
    return HqTransactionsState(
      items: items ?? this.items,
      isLoading: isLoading ?? this.isLoading,
      isLoadingMore: isLoadingMore ?? this.isLoadingMore,
      hasMore: hasMore ?? this.hasMore,
      error: error != null ? error() : this.error,
      loadMoreError: loadMoreError != null ? loadMoreError() : this.loadMoreError,
    );
  }
}

class HqTransactionsNotifier extends StateNotifier<HqTransactionsState> {
  final Ref _ref;
  int _page = 1;
  int _requestSeq = 0; // 필터/회사 변경 시 이전 응답 무시용

  HqTransactionsNotifier(this._ref) : super(const HqTransactionsState()) {
    fetchInitial();
  }

  static const _pageSize = 20;

  Future<void> fetchInitial() async {
    final companyId = _ref.read(hqEffectiveCompanyIdProvider);
    final seq = ++_requestSeq;
    _page = 1;
    if (companyId == null) {
      if (!mounted) return;
      state = const HqTransactionsState(isLoading: false, hasMore: false);
      return;
    }
    state = state.copyWith(
      isLoading: true,
      error: () => null,
      loadMoreError: () => null,
    );
    try {
      final page = await _load(companyId, 1);
      if (!mounted || seq != _requestSeq) return;
      state = HqTransactionsState(
        items: page.items,
        isLoading: false,
        hasMore: page.hasMore,
      );
    } catch (e) {
      if (!mounted || seq != _requestSeq) return;
      state = HqTransactionsState(
        isLoading: false,
        hasMore: false,
        error: e.toString().replaceFirst('Exception: ', ''),
      );
    }
  }

  Future<void> fetchNextPage({bool isRetry = false}) async {
    if (state.isLoading || state.isLoadingMore || !state.hasMore || state.error != null) {
      return;
    }
    if (!isRetry && state.loadMoreError != null) {
      return;
    }
    final companyId = _ref.read(hqEffectiveCompanyIdProvider);
    if (companyId == null) return;
    final seq = _requestSeq;
    state = state.copyWith(isLoadingMore: true, loadMoreError: () => null);
    try {
      final page = await _load(companyId, _page + 1);
      if (!mounted || seq != _requestSeq) return;
      _page += 1;
      state = state.copyWith(
        items: [...state.items, ...page.items],
        isLoadingMore: false,
        hasMore: page.hasMore,
      );
    } catch (e) {
      if (!mounted || seq != _requestSeq) return;
      state = state.copyWith(
        isLoadingMore: false,
        loadMoreError: () => e.toString().replaceFirst('Exception: ', ''),
      );
    }
  }

  Future<HqTransactionPage> _load(int companyId, int page) {
    final filter = _ref.read(hqTransactionFilterProvider);
    final (from, to) = filter.effectiveRange;
    return _ref.read(hqLedgerRepositoryProvider).fetchTransactions(
          companyId: companyId,
          sort: filter.sort,
          bankAccount: filter.bankAccount,
          fromDate: from,
          toDate: to,
          search: filter.search,
          page: page,
          limit: _pageSize,
        );
  }
}

/// 회사/필터가 바뀌면 notifier가 새로 만들어져 자동 재조회됩니다.
final hqTransactionsProvider =
    StateNotifierProvider.autoDispose<HqTransactionsNotifier, HqTransactionsState>((ref) {
  ref.watch(hqEffectiveCompanyIdProvider);
  ref.watch(hqTransactionFilterProvider);
  return HqTransactionsNotifier(ref);
});
