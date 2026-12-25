import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../contract/data/contract_repository.dart';
import '../../contract/data/models/contract_models.dart';
import '../../contract/providers/contract_provider.dart';
import '../../../../core/constants/permissions.dart';
import '../../../../core/providers/auth_provider.dart';
import '../../../../core/providers/permission_provider.dart';
import '../../../../core/providers/project_provider.dart';
import '../data/models/payment_models.dart';
import '../data/payment_repository.dart';

/// 3대 서브 탭 구분 enum (납부 내역 목록, 계약건별 납부내역, 회차별 납부현황)
enum PaymentSubTab {
  transactions, // 💰 납부 내역 목록 (입금 건별)
  byContract, // 📋 계약건별 납부내역 (동호수/계약자별 종합)
  byInstallment, // 📊 회차별 납부 현황 (차수/회차별 집계)
}

/// 현재 선택된 서브 탭 프로바이더
final paymentCurrentSubTabProvider = StateProvider<PaymentSubTab>((ref) {
  ref.watch(authSessionVersionProvider);
  return PaymentSubTab.transactions;
});

/// 검색어 상태 프로바이더 (프로젝트 전환 시 자동 초기화)
final paymentSearchQueryProvider = StateProvider<String>((ref) {
  ref.watch(authSessionVersionProvider);
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return '';
});

/// 매칭 상태 필터 enum (전체, 계약 미매칭, 회차 미매칭)
enum PaymentMatchFilter {
  all, // 전체
  noContract, // 계약 미매칭
  noInstall, // 회차 미매칭
}

/// 현재 선택된 매칭 필터 프로바이더 (프로젝트 전환 시 자동 초기화)
final paymentMatchFilterProvider = StateProvider<PaymentMatchFilter>((ref) {
  ref.watch(authSessionVersionProvider);
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return PaymentMatchFilter.all;
});

/// 계약건별 납부 탭에서 현재 선택된 계약건 프로바이더 (프로젝트 전환 시 자동 초기화)
final selectedContractForPaymentProvider = StateProvider<ContractItemModel?>((ref) {
  ref.watch(authSessionVersionProvider);
  ref.watch(selectedRealEstateProjectProvider.select((p) => p?.realProjectId));
  return null;
});

/// 선택된 계약건의 전체 수납 내역 조회 프로바이더
final paymentsByContractProvider =
    FutureProvider.autoDispose<List<PaymentTransactionItemModel>>((ref) async {
      ref.watch(authSessionVersionProvider);
      if (!ref.watch(isAuthenticatedProvider)) return [];
      final selectedProject = ref.watch(selectedRealEstateProjectProvider);
      final selectedContract = ref.watch(selectedContractForPaymentProvider);

      if (selectedProject == null ||
          selectedContract == null ||
          !ref.can(Perm.paymentRead, projectSlug: selectedProject.slug)) {
        return [];
      }

      final repository = ref.watch(paymentRepositoryProvider);
      return repository.fetchPaymentsByContract(
        projectId: selectedProject.realProjectId,
        contractId: selectedContract.pk,
      );
    });

/// 수납 총괄 KPI 집계 프로바이더
final paymentOverallAggregateProvider =
    FutureProvider.autoDispose<PaymentOverallAggregateModel?>((ref) async {
      ref.watch(authSessionVersionProvider);
      if (!ref.watch(isAuthenticatedProvider)) return null;
      final selectedProject = ref.watch(selectedRealEstateProjectProvider);
      if (selectedProject == null ||
          !ref.can(Perm.paymentRead, projectSlug: selectedProject.slug)) {
        return null;
      }

      final repository = ref.watch(paymentRepositoryProvider);
      return repository.fetchOverallAggregate(selectedProject.realProjectId);
    });

/// 📑 프로젝트 고지서 발행 설정 프로바이더
final salesBillIssueProvider = FutureProvider.autoDispose<SalesBillIssueModel?>(
  (ref) async {
    ref.watch(authSessionVersionProvider);
    if (!ref.watch(isAuthenticatedProvider)) return null;
    final selectedProject = ref.watch(selectedRealEstateProjectProvider);
    if (selectedProject == null ||
        !ref.can(Perm.noticeRead, projectSlug: selectedProject.slug)) {
      return null;
    }
    final repository = ref.watch(paymentRepositoryProvider);
    return repository.fetchSalesBillIssue(selectedProject.realProjectId);
  },
);

/// ── 1. 개별 납부 거래 내역 무한 스크롤 상태 Notifier ──────────────────────
class PaymentTransactionsState {
  final List<PaymentTransactionItemModel> items;
  final int page;
  final bool isLoading;
  final bool isFetchingNextPage;
  final bool hasMore;
  final bool isNextPageError;
  final String? error;

  const PaymentTransactionsState({
    this.items = const [],
    this.page = 1,
    this.isLoading = false,
    this.isFetchingNextPage = false,
    this.hasMore = true,
    this.isNextPageError = false,
    this.error,
  });

  PaymentTransactionsState copyWith({
    List<PaymentTransactionItemModel>? items,
    int? page,
    bool? isLoading,
    bool? isFetchingNextPage,
    bool? hasMore,
    bool? isNextPageError,
    String? error,
  }) {
    return PaymentTransactionsState(
      items: items ?? this.items,
      page: page ?? this.page,
      isLoading: isLoading ?? this.isLoading,
      isFetchingNextPage: isFetchingNextPage ?? this.isFetchingNextPage,
      hasMore: hasMore ?? this.hasMore,
      isNextPageError: isNextPageError ?? this.isNextPageError,
      error: error,
    );
  }
}

class PaymentTransactionsNotifier
    extends StateNotifier<PaymentTransactionsState> {
  final Ref ref;
  int _generation = 0;

  PaymentTransactionsNotifier(this.ref)
    : super(const PaymentTransactionsState()) {
    fetchInitial();
  }

  Future<void> fetchInitial() async {
    final selectedProject = ref.read(selectedRealEstateProjectProvider);
    if (selectedProject == null ||
        !ref.read(isAuthenticatedProvider) ||
        !ref.canOnce(Perm.paymentRead, projectSlug: selectedProject.slug)) {
      _generation++;
      if (!mounted) return;
      state = const PaymentTransactionsState(items: [], hasMore: false);
      return;
    }

    final gen = ++_generation;
    state = state.copyWith(
      isLoading: true,
      isFetchingNextPage: false,
      page: 1,
      items: [],
      hasMore: true,
      isNextPageError: false,
      error: null,
    );

    final search = ref.read(paymentSearchQueryProvider);
    final matchFilter = ref.read(paymentMatchFilterProvider);
    final repository = ref.read(paymentRepositoryProvider);

    try {
      final result = await repository.fetchPaymentTransactions(
        projectId: selectedProject.realProjectId,
        search: search,
        noContract: matchFilter == PaymentMatchFilter.noContract ? true : null,
        noInstall: matchFilter == PaymentMatchFilter.noInstall ? true : null,
        page: 1,
        limit: 10,
      );
      if (!mounted || gen != _generation) return;

      state = state.copyWith(
        isLoading: false,
        items: result.items,
        page: 1,
        hasMore: result.hasMore,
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
    state = state.copyWith(isFetchingNextPage: true, isNextPageError: false);

    final nextPage = state.page + 1;
    final search = ref.read(paymentSearchQueryProvider);
    final matchFilter = ref.read(paymentMatchFilterProvider);
    final repository = ref.read(paymentRepositoryProvider);

    try {
      final result = await repository.fetchPaymentTransactions(
        projectId: selectedProject.realProjectId,
        search: search,
        noContract: matchFilter == PaymentMatchFilter.noContract ? true : null,
        noInstall: matchFilter == PaymentMatchFilter.noInstall ? true : null,
        page: nextPage,
        limit: 10,
      );
      if (!mounted || gen != _generation) return;

      state = state.copyWith(
        isFetchingNextPage: false,
        isNextPageError: false,
        items: [...state.items, ...result.items],
        page: nextPage,
        hasMore: result.hasMore,
      );
    } catch (e) {
      if (!mounted || gen != _generation) return;
      state = state.copyWith(isFetchingNextPage: false, isNextPageError: true);
    }
  }

  /// 계약/회차 매칭 실행 후 목록 새로고침
  Future<({bool ok, String? error})> matchPayment({
    required int paymentPk,
    int? contractId,
    int? installmentOrderId,
    int? bankTransactionId,
    int? accountingEntryId,
  }) async {
    final repository = ref.read(paymentRepositoryProvider);
    final result = await repository.updateContractPayment(
      paymentPk: paymentPk,
      contractId: contractId,
      installmentOrderId: installmentOrderId,
      bankTransactionId: bankTransactionId,
      accountingEntryId: accountingEntryId,
    );

    if (result.ok && mounted) {
      // 목록 및 집계 갱신
      fetchInitial();
      ref.read(paymentContractListProvider.notifier).fetchInitial();
      ref.invalidate(paymentOverallAggregateProvider);
      ref.invalidate(installmentStatusListProvider);
      ref.invalidate(paymentsByContractProvider);
      ref.invalidate(validContractListProvider);

      // 현재 계약건별 납부 상세 화면이 열려 있으면 상단 요약 카드(기수납 누계/미납액/수납률)도 최신화
      final selectedContract = ref.read(selectedContractForPaymentProvider);
      if (selectedContract != null) {
        final updatedContract = await ref
            .read(contractRepositoryProvider)
            .fetchContractDetail(selectedContract.pk);
        if (updatedContract != null && mounted) {
          ref.read(selectedContractForPaymentProvider.notifier).state =
              updatedContract;
        }
      }
    }
    return result;
  }
}

final paymentTransactionsProvider =
    StateNotifierProvider.autoDispose<
      PaymentTransactionsNotifier,
      PaymentTransactionsState
    >((ref) {
      ref.watch(authSessionVersionProvider);
      return PaymentTransactionsNotifier(ref);
    });

/// ── 1-2. 수납 관리 전용 유효 계약 검색 목록 Notifier (계약 관리 화면과 검색 상태 격리) ──
class PaymentContractListNotifier
    extends StateNotifier<ContractPaginationState<ContractItemModel>> {
  final Ref ref;
  int _generation = 0;

  PaymentContractListNotifier(this.ref)
    : super(const ContractPaginationState()) {
    fetchInitial();
  }

  Future<void> fetchInitial() async {
    final selectedProject = ref.read(selectedRealEstateProjectProvider);
    if (selectedProject == null ||
        !ref.read(isAuthenticatedProvider) ||
        !ref.canOnce(Perm.contractRead, projectSlug: selectedProject.slug)) {
      _generation++;
      if (!mounted) return;
      state = const ContractPaginationState(items: [], hasMore: false);
      return;
    }

    final gen = ++_generation;
    state = state.copyWith(
      isLoading: true,
      isFetchingNextPage: false,
      page: 1,
      items: [],
      hasMore: true,
      error: null,
      isNextPageError: false,
    );

    final search = ref.read(paymentSearchQueryProvider);
    final repository = ref.read(contractRepositoryProvider);

    try {
      final result = await repository.fetchContracts(
        projectId: selectedProject.realProjectId,
        search: search,
        page: 1,
        limit: 10,
      );
      if (!mounted || gen != _generation) return;

      state = state.copyWith(
        isLoading: false,
        items: result.items,
        page: 1,
        hasMore: result.hasMore,
        isNextPageError: false,
      );
    } catch (e) {
      if (!mounted || gen != _generation) return;
      state = state.copyWith(
        isLoading: false,
        error: ContractRepository.extractErrorMessage(e, '계약 목록을 불러오지 못했습니다.'),
        isNextPageError: false,
      );
    }
  }

  Future<void> fetchNextPage() async {
    if (state.isLoading || state.isFetchingNextPage || !state.hasMore) return;

    final selectedProject = ref.read(selectedRealEstateProjectProvider);
    if (selectedProject == null) return;

    final gen = _generation;
    state = state.copyWith(isFetchingNextPage: true, isNextPageError: false);

    final nextPage = state.page + 1;
    final search = ref.read(paymentSearchQueryProvider);
    final repository = ref.read(contractRepositoryProvider);

    try {
      final result = await repository.fetchContracts(
        projectId: selectedProject.realProjectId,
        search: search,
        page: nextPage,
        limit: 10,
      );
      if (!mounted || gen != _generation) return;

      state = state.copyWith(
        isFetchingNextPage: false,
        isNextPageError: false,
        items: [...state.items, ...result.items],
        page: nextPage,
        hasMore: result.hasMore,
      );
    } catch (e) {
      if (!mounted || gen != _generation) return;
      state = state.copyWith(isFetchingNextPage: false, isNextPageError: true);
    }
  }
}

final paymentContractListProvider =
    StateNotifierProvider.autoDispose<
      PaymentContractListNotifier,
      ContractPaginationState<ContractItemModel>
    >((ref) {
      ref.watch(authSessionVersionProvider);
      return PaymentContractListNotifier(ref);
    });

/// ── 2. 회차별 수납 현황 목록 프로바이더 ─────────────────────────────────────
final installmentStatusListProvider =
    FutureProvider.autoDispose<List<InstallmentStatusItemModel>>((ref) async {
      ref.watch(authSessionVersionProvider);
      if (!ref.watch(isAuthenticatedProvider)) return [];
      final selectedProject = ref.watch(selectedRealEstateProjectProvider);
      if (selectedProject == null ||
          !ref.can(Perm.paymentRead, projectSlug: selectedProject.slug)) {
        return [];
      }

      final repository = ref.watch(paymentRepositoryProvider);
      return repository.fetchInstallmentStatusList(
        selectedProject.realProjectId,
      );
    });
