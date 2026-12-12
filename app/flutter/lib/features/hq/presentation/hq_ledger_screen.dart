import 'dart:async';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:intl/intl.dart';
import 'package:material_ui/material_ui.dart';
import '../../../core/constants/app_text_styles.dart';
import '../../../core/router/app_router.dart';
import '../../../core/theme/app_colors_extension.dart';
import '../../../core/widgets/error_view.dart';
import '../data/models/hq_ledger_models.dart';
import '../providers/hq_ledger_provider.dart';

final _won = NumberFormat('#,###');
final _dateFmt = DateFormat('yyyy-MM-dd');
const _incomeColor = Color(0xFF10B981);
const _expenseColor = Color(0xFFEF4444);

enum _HqTab { balance, transactions }

/// 🏢 본사 관리 > 회계 (조회 전용)
class HqLedgerScreen extends ConsumerStatefulWidget {
  const HqLedgerScreen({super.key});

  @override
  ConsumerState<HqLedgerScreen> createState() => _HqLedgerScreenState();
}

class _HqLedgerScreenState extends ConsumerState<HqLedgerScreen> {
  _HqTab _tab = _HqTab.balance;

  void _back() {
    if (context.canPop()) {
      context.pop();
    } else {
      context.go(AppRoutes.home);
    }
  }

  void _refresh() {
    ref.invalidate(hqCompaniesProvider);
    ref.invalidate(hqBalancesProvider);
    ref.invalidate(hqBankAccountsProvider);
    ref.read(hqTransactionsProvider.notifier).fetchInitial();
  }

  @override
  Widget build(BuildContext context) {
    final isAccessLoading = ref.watch(hqAccessLoadingProvider);
    final hasAccess = ref.watch(hqAccessProvider);
    final c = context.colors;

    return Scaffold(
      backgroundColor: c.bgPrimary,
      appBar: AppBar(
        backgroundColor: c.bgSurface,
        elevation: 0,
        leading: IconButton(
          icon: const Icon(Icons.arrow_back_rounded, size: 20),
          color: c.textPrimary,
          onPressed: _back,
        ),
        titleSpacing: 0,
        title: Row(
          children: [
            Text(
              '본사 관리',
              style: AppTextStyles.titleSm.copyWith(
                color: c.textPrimary,
                fontWeight: FontWeight.bold,
              ),
            ),
            const SizedBox(width: 6),
            Text(
              '회계 · 조회',
              style: AppTextStyles.caption.copyWith(color: c.textMuted),
            ),
          ],
        ),
        actions: [
          if (!isAccessLoading && hasAccess)
            IconButton(
              icon: const Icon(Icons.refresh_rounded, size: 18),
              color: c.textSecond,
              tooltip: '새로고침',
              onPressed: _refresh,
            ),
        ],
        bottom: PreferredSize(
          preferredSize: const Size.fromHeight(1),
          child: Divider(height: 1, color: c.border),
        ),
      ),
      body: isAccessLoading
          ? const Center(child: CircularProgressIndicator(strokeWidth: 2))
          : !hasAccess
              ? const ErrorView.empty(
                  message: '본사 회계를 조회할 권한이 없습니다.',
                  subMessage: '관리자에게 [본사 회계 조회] 권한(hq.ledger.read)을 요청해 주세요.',
                  icon: Icons.lock_outline_rounded,
                )
              : _buildBody(context),
    );
  }

  Widget _buildBody(BuildContext context) {
    final c = context.colors;
    return Consumer(
      builder: (context, ref, _) {
        // 권한 확인 완료 후에만 회사 변경 감시 (미인가/로딩 중 불필요한 API 호출 방지)
        ref.listen<int?>(hqEffectiveCompanyIdProvider, (prev, next) {
          if (prev != null && next != null && prev != next) {
            ref.read(hqTransactionFilterProvider.notifier).update(
                  (f) => f.copyWith(bankAccount: () => null),
                );
          }
        });

        final companiesAsync = ref.watch(hqAccessibleCompaniesProvider);

        return companiesAsync.when(
          loading: () => const Center(child: CircularProgressIndicator(strokeWidth: 2)),
          error: (e, _) => ErrorView(
            message: '회사 정보를 불러오지 못했습니다.',
            subMessage: e.toString().replaceFirst('Exception: ', ''),
            onRetry: () => ref.invalidate(hqCompaniesProvider),
          ),
          data: (companies) {
            if (companies.isEmpty) {
              return const ErrorView.empty(message: '조회 가능한 회사가 없습니다.');
            }
            return Column(
              children: [
                if (companies.length > 1) _CompanyBar(companies: companies),
                Container(
                  color: c.bgSurface,
                  padding: const EdgeInsets.fromLTRB(12, 8, 12, 8),
                  child: Row(
                    children: [
                      _TabButton(
                        label: '계좌별 잔액',
                        icon: Icons.account_balance_outlined,
                        selected: _tab == _HqTab.balance,
                        onTap: () => setState(() => _tab = _HqTab.balance),
                      ),
                      const SizedBox(width: 6),
                      _TabButton(
                        label: '거래 내역',
                        icon: Icons.receipt_long_outlined,
                        selected: _tab == _HqTab.transactions,
                        onTap: () => setState(() => _tab = _HqTab.transactions),
                      ),
                    ],
                  ),
                ),
                Divider(height: 1, color: c.border),
                Expanded(
                  child: IndexedStack(
                    index: _tab == _HqTab.balance ? 0 : 1,
                    children: const [
                      _BalanceView(),
                      _TransactionsView(),
                    ],
                  ),
                ),
              ],
            );
          },
        );
      },
    );
  }
}

// ── 회사 선택 ────────────────────────────────────────────────────────────────

class _CompanyBar extends ConsumerWidget {
  final List<HqCompanyModel> companies;
  const _CompanyBar({required this.companies});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final c = context.colors;
    final selectedId = ref.watch(hqEffectiveCompanyIdProvider);

    return Container(
      color: c.bgCard,
      padding: const EdgeInsets.fromLTRB(12, 8, 12, 0),
      child: SingleChildScrollView(
        scrollDirection: Axis.horizontal,
        child: Row(
          children: [
            for (final co in companies) ...[
              _SmallChip(
                label: co.displayName,
                selected: co.pk == selectedId,
                onTap: () {
                  if (co.pk != selectedId) {
                    ref.read(hqTransactionFilterProvider.notifier).update(
                          (f) => f.copyWith(bankAccount: () => null),
                        );
                    ref.read(hqSelectedCompanyIdProvider.notifier).state = co.pk;
                  }
                },
              ),
              const SizedBox(width: 6),
            ],
          ],
        ),
      ),
    );
  }
}

// ── 계좌별 잔액 ──────────────────────────────────────────────────────────────

class _BalanceView extends ConsumerWidget {
  const _BalanceView();

  Future<void> _pickDate(
    BuildContext context,
    WidgetRef ref,
    DateTime current,
  ) async {
    final now = DateTime.now();
    final today = DateTime(now.year, now.month, now.day);
    final initial = current.isAfter(today) ? today : current;
    final c = context.colors;
    final isDark = Theme.of(context).brightness == Brightness.dark;

    final picked = await showDatePicker(
      context: context,
      initialDate: initial,
      firstDate: DateTime(2010),
      lastDate: today,
      builder: (context, child) {
        return Theme(
          data: Theme.of(context).copyWith(
            colorScheme: (isDark ? ColorScheme.dark : ColorScheme.light)(
              primary: c.accentCorp,
              onPrimary: Colors.white,
              surface: c.bgCard,
              onSurface: c.textPrimary,
            ),
          ),
          child: child!,
        );
      },
    );

    if (picked != null) {
      ref.read(hqBalanceDateProvider.notifier).state = picked;
    }
  }

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final c = context.colors;
    final async = ref.watch(hqBalancesProvider);
    final selectedDate = ref.watch(hqBalanceDateProvider);
    final excludeZero = ref.watch(hqExcludeZeroBalanceProvider);
    final dateStr = _dateFmt.format(selectedDate);

    return Column(
      children: [
        Container(
          color: c.bgCard,
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
          child: Row(
            children: [
              _SmallChip(
                label: '기준일 $dateStr',
                icon: Icons.calendar_today_outlined,
                selected: true,
                onTap: () => _pickDate(context, ref, selectedDate),
              ),
              const Spacer(),
              _SmallChip(
                label: '잔액 0원 제외',
                icon: excludeZero
                    ? Icons.check_box_outlined
                    : Icons.check_box_outline_blank_rounded,
                selected: excludeZero,
                onTap: () =>
                    ref.read(hqExcludeZeroBalanceProvider.notifier).state =
                        !excludeZero,
              ),
            ],
          ),
        ),
        Divider(height: 1, color: c.border),
        Expanded(
          child: RefreshIndicator(
            color: c.accentCorp,
            onRefresh: () async {
              ref.invalidate(hqBalancesProvider);
              await ref
                  .read(hqBalancesProvider.future)
                  .catchError((_) => <HqAccountBalanceModel>[]);
            },
            child: async.when(
              loading: () =>
                  const Center(child: CircularProgressIndicator(strokeWidth: 2)),
              error: (e, _) => ListView(
                children: [
                  const SizedBox(height: 80),
                  ErrorView(
                    message: '계좌별 잔액을 불러오지 못했습니다.',
                    subMessage: e.toString().replaceFirst('Exception: ', ''),
                    onRetry: () => ref.invalidate(hqBalancesProvider),
                  ),
                ],
              ),
              data: (rows) {
                if (rows.isEmpty) {
                  return ListView(
                    children: [
                      const SizedBox(height: 80),
                      ErrorView.empty(
                        message: excludeZero
                            ? '잔액이 있는 계좌가 없습니다.'
                            : '등록된 계좌 거래가 없습니다.',
                      ),
                    ],
                  );
                }
                final total = rows.fold<int>(0, (s, r) => s + r.balance);
                final dayIn = rows.fold<int>(0, (s, r) => s + r.dateInc);
                final dayOut = rows.fold<int>(0, (s, r) => s + r.dateOut);

                return ListView(
                  physics: const AlwaysScrollableScrollPhysics(),
                  padding: const EdgeInsets.all(12),
                  children: [
                    Container(
                      padding: const EdgeInsets.all(14),
                      decoration: BoxDecoration(
                        color: c.bgCard,
                        border: Border.all(color: c.border, width: 0.8),
                        borderRadius: BorderRadius.circular(6),
                      ),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            '기준일 잔고액 ($dateStr)',
                            style: AppTextStyles.caption
                                .copyWith(color: c.textMuted),
                          ),
                          const SizedBox(height: 4),
                          Text(
                            '${_won.format(total)} 원',
                            style: AppTextStyles.titleMd.copyWith(
                              color: c.textPrimary,
                              fontWeight: FontWeight.bold,
                            ),
                          ),
                          const SizedBox(height: 8),
                          Row(
                            children: [
                              _MiniKpi(
                                  label: '당일 입금',
                                  value: dayIn,
                                  color: _incomeColor),
                              const SizedBox(width: 16),
                              _MiniKpi(
                                  label: '당일 출금',
                                  value: dayOut,
                                  color: _expenseColor),
                            ],
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 10),
                    for (final r in rows) _BalanceCard(row: r),
                  ],
                );
              },
            ),
          ),
        ),
      ],
    );
  }
}

class _MiniKpi extends StatelessWidget {
  final String label;
  final int value;
  final Color color;
  const _MiniKpi({required this.label, required this.value, required this.color});

  @override
  Widget build(BuildContext context) {
    return Row(
      children: [
        Text(label,
            style: AppTextStyles.caption.copyWith(color: context.colors.textMuted)),
        const SizedBox(width: 6),
        Text(
          _won.format(value),
          style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold, color: color),
        ),
      ],
    );
  }
}

class _BalanceCard extends StatelessWidget {
  final HqAccountBalanceModel row;
  const _BalanceCard({required this.row});

  @override
  Widget build(BuildContext context) {
    final c = context.colors;
    return Container(
      margin: const EdgeInsets.only(bottom: 8),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: c.bgCard,
        border: Border.all(color: c.border, width: 0.8),
        borderRadius: BorderRadius.circular(6),
      ),
      child: Row(
        children: [
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  row.bankAcc.isEmpty ? '(계좌명 없음)' : row.bankAcc,
                  style: AppTextStyles.bodySm.copyWith(
                    color: c.textPrimary,
                    fontWeight: FontWeight.bold,
                  ),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                ),
                if (row.bankNum.isNotEmpty) ...[
                  const SizedBox(height: 2),
                  Text(row.bankNum,
                      style: AppTextStyles.caption.copyWith(color: c.textMuted)),
                ],
                const SizedBox(height: 6),
                Text(
                  '당일 +${_won.format(row.dateInc)} / -${_won.format(row.dateOut)}',
                  style: AppTextStyles.caption.copyWith(color: c.textSecond),
                ),
              ],
            ),
          ),
          Text(
            _won.format(row.balance),
            style: TextStyle(
              fontSize: 15,
              fontWeight: FontWeight.bold,
              color: row.balance < 0 ? _expenseColor : c.textPrimary,
            ),
          ),
        ],
      ),
    );
  }
}

// ── 거래 내역 ────────────────────────────────────────────────────────────────

class _TransactionsView extends ConsumerStatefulWidget {
  const _TransactionsView();

  @override
  ConsumerState<_TransactionsView> createState() => _TransactionsViewState();
}

class _TransactionsViewState extends ConsumerState<_TransactionsView> {
  final _scroll = ScrollController();
  final _searchCtrl = TextEditingController();
  Timer? _debounce;

  @override
  void initState() {
    super.initState();
    _scroll.addListener(() {
      if (_scroll.hasClients &&
          _scroll.position.pixels >= _scroll.position.maxScrollExtent - 200) {
        ref.read(hqTransactionsProvider.notifier).fetchNextPage();
      }
    });
    _searchCtrl.text = ref.read(hqTransactionFilterProvider).search;
  }

  @override
  void dispose() {
    _debounce?.cancel();
    _scroll.dispose();
    _searchCtrl.dispose();
    super.dispose();
  }

  void _updateFilter(HqTransactionFilter Function(HqTransactionFilter f) fn) {
    final notifier = ref.read(hqTransactionFilterProvider.notifier);
    notifier.state = fn(notifier.state);
  }

  void _onSearch(String v) {
    _debounce?.cancel();
    _debounce = Timer(const Duration(milliseconds: 350), () {
      if (mounted) _updateFilter((f) => f.copyWith(search: v));
    });
  }

  void _clearSearch() {
    _debounce?.cancel();
    _searchCtrl.clear();
    _updateFilter((f) => f.copyWith(search: ''));
  }

  @override
  Widget build(BuildContext context) {
    final c = context.colors;
    final filter = ref.watch(hqTransactionFilterProvider);
    final state = ref.watch(hqTransactionsProvider);
    final banks = ref.watch(hqBankAccountsProvider).valueOrNull ?? const [];
    final matchedBank =
        banks.where((b) => b.pk == filter.bankAccount).firstOrNull;

    return Column(
      children: [
        Container(
          color: c.bgCard,
          padding: const EdgeInsets.fromLTRB(12, 8, 12, 8),
          child: Column(
            children: [
              SizedBox(
                height: 38,
                child: ValueListenableBuilder<TextEditingValue>(
                  valueListenable: _searchCtrl,
                  builder: (context, value, _) {
                    return TextField(
                      controller: _searchCtrl,
                      onChanged: _onSearch,
                      style: AppTextStyles.bodySecond.copyWith(
                        color: c.textPrimary,
                        fontSize: 13,
                      ),
                      decoration: InputDecoration(
                        isDense: true,
                        filled: true,
                        fillColor: c.bgSurface,
                        hintText: '적요, 거래처, 계정과목 검색...',
                        hintStyle: AppTextStyles.bodySecond.copyWith(
                          color: c.textMuted,
                          fontSize: 12.5,
                        ),
                        prefixIcon: Icon(Icons.search_rounded,
                            size: 18, color: c.textMuted),
                        suffixIcon: value.text.isNotEmpty
                            ? IconButton(
                                icon: const Icon(Icons.clear_rounded, size: 16),
                                color: c.textMuted,
                                tooltip: '검색어 지우기',
                                onPressed: _clearSearch,
                              )
                            : null,
                        border: OutlineInputBorder(
                          borderRadius: BorderRadius.circular(6),
                          borderSide: BorderSide(color: c.border, width: 0.8),
                        ),
                        enabledBorder: OutlineInputBorder(
                          borderRadius: BorderRadius.circular(6),
                          borderSide: BorderSide(color: c.border, width: 0.8),
                        ),
                        contentPadding: const EdgeInsets.symmetric(vertical: 9),
                      ),
                    );
                  },
                ),
              ),
              const SizedBox(height: 8),
              SingleChildScrollView(
                scrollDirection: Axis.horizontal,
                child: Row(
                  children: [
                    for (final p in HqDatePreset.values) ...[
                      _SmallChip(
                        label: p.label,
                        selected: filter.preset == p,
                        onTap: () => _updateFilter((f) => f.copyWith(preset: p)),
                      ),
                      const SizedBox(width: 4),
                    ],
                  ],
                ),
              ),
              const SizedBox(height: 8),
              Row(
                children: [
                  _SmallChip(
                    label: '전체',
                    selected: filter.sort == '',
                    onTap: () => _updateFilter((f) => f.copyWith(sort: '')),
                  ),
                  const SizedBox(width: 4),
                  _SmallChip(
                    label: '입금(+)',
                    color: _incomeColor,
                    selected: filter.sort == '1',
                    onTap: () => _updateFilter((f) => f.copyWith(sort: '1')),
                  ),
                  const SizedBox(width: 4),
                  _SmallChip(
                    label: '출금(-)',
                    color: _expenseColor,
                    selected: filter.sort == '2',
                    onTap: () => _updateFilter((f) => f.copyWith(sort: '2')),
                  ),
                  const Spacer(),
                  if (banks.isNotEmpty)
                    PopupMenuButton<int>(
                      initialValue: matchedBank?.pk ?? 0,
                      onSelected: (v) => _updateFilter(
                        (f) => f.copyWith(bankAccount: () => v == 0 ? null : v),
                      ),
                      itemBuilder: (_) => [
                        const PopupMenuItem(value: 0, child: Text('계좌 전체')),
                        for (final b in banks)
                          PopupMenuItem(value: b.pk, child: Text(b.aliasName)),
                      ],
                      child: _SmallChip(
                        label: matchedBank?.aliasName ?? '계좌 전체',
                        selected: matchedBank != null,
                        icon: Icons.account_balance_outlined,
                      ),
                    ),
                ],
              ),
            ],
          ),
        ),
        Divider(height: 1, color: c.border),
        Expanded(child: _buildList(context, state)),
      ],
    );
  }

  Widget _buildList(BuildContext context, HqTransactionsState state) {
    final c = context.colors;
    final notifier = ref.read(hqTransactionsProvider.notifier);

    if (state.isLoading) {
      return const Center(child: CircularProgressIndicator(strokeWidth: 2));
    }
    if (state.error != null) {
      return ErrorView(
        message: '거래 내역을 불러오지 못했습니다.',
        subMessage: state.error,
        onRetry: notifier.fetchInitial,
      );
    }
    if (state.items.isEmpty) {
      return RefreshIndicator(
        color: c.accentCorp,
        onRefresh: notifier.fetchInitial,
        child: ListView(children: const [
          SizedBox(height: 80),
          ErrorView.empty(message: '조건에 맞는 거래 내역이 없습니다.'),
        ]),
      );
    }

    final showFooter = state.isLoadingMore || state.loadMoreError != null;

    return RefreshIndicator(
      color: c.accentCorp,
      onRefresh: notifier.fetchInitial,
      child: ListView.separated(
        controller: _scroll,
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.all(12),
        itemCount: state.items.length + (showFooter ? 1 : 0),
        separatorBuilder: (_, __) => const SizedBox(height: 8),
        itemBuilder: (_, i) {
          if (i >= state.items.length) {
            if (state.isLoadingMore) {
              return const Padding(
                padding: EdgeInsets.all(12),
                child: Center(
                  child: SizedBox(
                    width: 18,
                    height: 18,
                    child: CircularProgressIndicator(strokeWidth: 2),
                  ),
                ),
              );
            }
            return Padding(
              padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 12),
              child: Column(
                children: [
                  Text(
                    state.loadMoreError ?? '추가 내역을 불러오지 못했습니다.',
                    style: AppTextStyles.caption.copyWith(color: c.error),
                    textAlign: TextAlign.center,
                  ),
                  const SizedBox(height: 4),
                  TextButton.icon(
                    onPressed: () => notifier.fetchNextPage(isRetry: true),
                    icon: const Icon(Icons.refresh_rounded, size: 16),
                    label: const Text('다시 시도'),
                  ),
                ],
              ),
            );
          }
          return _TransactionCard(tx: state.items[i]);
        },
      ),
    );
  }
}

class _TransactionCard extends StatelessWidget {
  final HqTransactionModel tx;
  const _TransactionCard({required this.tx});

  @override
  Widget build(BuildContext context) {
    final c = context.colors;
    final color =
        tx.isIncome ? _incomeColor : (tx.isExpense ? _expenseColor : c.textPrimary);
    final sign = tx.isIncome ? '+' : (tx.isExpense ? '-' : '');
    final trader = tx.displayTrader;
    final title = (tx.content != null && tx.content!.trim().isNotEmpty)
        ? tx.content!.trim()
        : tx.displayAccountName;

    return Material(
      color: c.bgCard,
      borderRadius: BorderRadius.circular(6),
      child: InkWell(
        borderRadius: BorderRadius.circular(6),
        onTap: () => _HqTransactionDetailSheet.show(context, tx),
        child: Container(
          padding: const EdgeInsets.all(12),
          decoration: BoxDecoration(
            border: Border.all(color: c.border, width: 0.8),
            borderRadius: BorderRadius.circular(6),
          ),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      title,
                      style: AppTextStyles.bodySm.copyWith(
                        color: c.textPrimary,
                        fontWeight: FontWeight.w600,
                      ),
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                    ),
                    const SizedBox(height: 4),
                    Text(
                      [
                        tx.dealDate,
                        tx.displayAccountName,
                        if (trader != null) trader,
                      ].join(' · '),
                      style: AppTextStyles.caption.copyWith(color: c.textMuted),
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                    ),
                    if (tx.bankAccountName != null &&
                        tx.bankAccountName!.isNotEmpty) ...[
                      const SizedBox(height: 2),
                      Text(
                        tx.bankAccountName!,
                        style: AppTextStyles.caption.copyWith(color: c.textMuted),
                      ),
                    ],
                  ],
                ),
              ),
              const SizedBox(width: 10),
              Text(
                '$sign${_won.format(tx.amount)}',
                style: TextStyle(
                    fontSize: 14, fontWeight: FontWeight.bold, color: color),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

// ── 읽기 전용 거래 상세 바텀시트 ─────────────────────────────────────────────

class _HqTransactionDetailSheet extends StatelessWidget {
  final HqTransactionModel tx;
  const _HqTransactionDetailSheet({required this.tx});

  static Future<void> show(BuildContext context, HqTransactionModel tx) {
    return showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      backgroundColor: context.colors.bgCard,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(16)),
      ),
      builder: (_) => _HqTransactionDetailSheet(tx: tx),
    );
  }

  @override
  Widget build(BuildContext context) {
    final c = context.colors;
    final sortColor =
        tx.isIncome ? _incomeColor : (tx.isExpense ? _expenseColor : c.accentCorp);
    final sortIcon = tx.isIncome
        ? Icons.arrow_downward_rounded
        : (tx.isExpense ? Icons.arrow_upward_rounded : Icons.swap_horiz_rounded);
    final sign = tx.isIncome ? '+' : (tx.isExpense ? '-' : '');
    final sortLabel = (tx.sortName != null && tx.sortName!.trim().isNotEmpty)
        ? tx.sortName!.trim()
        : (tx.isIncome ? '입금' : (tx.isExpense ? '출금' : '대체'));
    final title = (tx.content != null && tx.content!.trim().isNotEmpty)
        ? tx.content!.trim()
        : tx.displayAccountName;

    return SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Container(
                  padding: const EdgeInsets.all(6),
                  decoration: BoxDecoration(
                    color: sortColor.withAlpha(25),
                    shape: BoxShape.circle,
                  ),
                  child: Icon(sortIcon, size: 20, color: sortColor),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        title,
                        style: AppTextStyles.titleSm.copyWith(
                          color: c.textPrimary,
                          fontWeight: FontWeight.bold,
                        ),
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                      ),
                      Text(
                        '거래일: ${tx.dealDate}',
                        style: AppTextStyles.caption.copyWith(color: c.textMuted),
                      ),
                    ],
                  ),
                ),
                IconButton(
                  icon: const Icon(Icons.close, size: 18),
                  color: c.textSecond,
                  onPressed: () => Navigator.pop(context),
                ),
              ],
            ),
            const SizedBox(height: 12),
            Divider(color: c.border, height: 1),
            const SizedBox(height: 14),
            _SheetInfoRow(
              label: '거래 구분',
              value: sortLabel,
              valueColor: sortColor,
              bold: true,
            ),
            _SheetInfoRow(
              label: '거래 금액',
              value: '$sign${_won.format(tx.amount)} 원',
              valueColor: sortColor,
              bold: true,
            ),
            if (tx.bankAccountName != null && tx.bankAccountName!.trim().isNotEmpty)
              _SheetInfoRow(label: '계좌', value: tx.bankAccountName!.trim()),
            if (tx.content != null && tx.content!.trim().isNotEmpty)
              _SheetInfoRow(label: '적요', value: tx.content!.trim()),
            if (tx.note != null && tx.note!.trim().isNotEmpty)
              _SheetInfoRow(label: '비고/메모', value: tx.note!.trim()),
            if (tx.creatorName != null && tx.creatorName!.trim().isNotEmpty)
              _SheetInfoRow(label: '등록자', value: tx.creatorName!.trim()),
            const SizedBox(height: 10),
            Divider(color: c.border, height: 1),
            const SizedBox(height: 12),
            Text(
              '회계 분개 내역 (${tx.entries.length}건)',
              style: AppTextStyles.bodySm.copyWith(
                color: c.textPrimary,
                fontWeight: FontWeight.bold,
              ),
            ),
            const SizedBox(height: 8),
            if (tx.entries.isEmpty)
              Text(
                '등록된 회계 분개 내역이 없습니다.',
                style: AppTextStyles.caption.copyWith(color: c.textMuted),
              )
            else
              for (final entry in tx.entries)
                Container(
                  margin: const EdgeInsets.only(bottom: 8),
                  padding: const EdgeInsets.all(10),
                  decoration: BoxDecoration(
                    color: c.bgSurface,
                    border: Border.all(color: c.border, width: 0.8),
                    borderRadius: BorderRadius.circular(6),
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Expanded(
                            child: Text(
                              (entry.accountFullPath != null &&
                                      entry.accountFullPath!.trim().isNotEmpty)
                                  ? entry.accountFullPath!.trim()
                                  : (entry.accountName ?? '계정과목 미지정'),
                              style: AppTextStyles.bodySm.copyWith(
                                color: c.textPrimary,
                                fontWeight: FontWeight.w600,
                              ),
                            ),
                          ),
                          const SizedBox(width: 8),
                          Text(
                            '${_won.format(entry.amount)} 원',
                            style: TextStyle(
                              fontSize: 13,
                              fontWeight: FontWeight.bold,
                              color: sortColor,
                            ),
                          ),
                        ],
                      ),
                      if ((entry.trader?.trim().isNotEmpty ?? false) ||
                          (entry.affiliateDisplay?.trim().isNotEmpty ?? false) ||
                          (entry.evidenceTypeDisplay?.trim().isNotEmpty ?? false)) ...[
                        const SizedBox(height: 4),
                        Text(
                          [
                            if (entry.trader?.trim().isNotEmpty ?? false)
                              '거래처: ${entry.trader!.trim()}',
                            if (entry.affiliateDisplay?.trim().isNotEmpty ?? false)
                              '관계사: ${entry.affiliateDisplay!.trim()}',
                            if (entry.evidenceTypeDisplay?.trim().isNotEmpty ?? false)
                              '증빙: ${entry.evidenceTypeDisplay!.trim()}',
                          ].join(' · '),
                          style: AppTextStyles.caption.copyWith(color: c.textSecond),
                        ),
                      ],
                    ],
                  ),
                ),
          ],
        ),
      ),
    );
  }
}

class _SheetInfoRow extends StatelessWidget {
  final String label;
  final String value;
  final Color? valueColor;
  final bool bold;

  const _SheetInfoRow({
    required this.label,
    required this.value,
    this.valueColor,
    this.bold = false,
  });

  @override
  Widget build(BuildContext context) {
    final c = context.colors;
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 78,
            child: Text(
              label,
              style: AppTextStyles.caption.copyWith(color: c.textMuted),
            ),
          ),
          Expanded(
            child: Text(
              value,
              style: AppTextStyles.bodySm.copyWith(
                color: valueColor ?? c.textPrimary,
                fontWeight: bold ? FontWeight.bold : FontWeight.normal,
              ),
            ),
          ),
        ],
      ),
    );
  }
}

// ── 공통 소형 위젯 ───────────────────────────────────────────────────────────

class _TabButton extends StatelessWidget {
  final String label;
  final IconData icon;
  final bool selected;
  final VoidCallback onTap;
  const _TabButton({
    required this.label,
    required this.icon,
    required this.selected,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    final c = context.colors;
    final accent = c.accentCorp;
    return Expanded(
      child: InkWell(
        onTap: onTap,
        child: Container(
          padding: const EdgeInsets.symmetric(vertical: 8),
          decoration: BoxDecoration(
            color: selected ? accent.withAlpha(25) : c.bgCard,
            border: Border.all(
                color: selected ? accent : c.border, width: selected ? 1 : 0.8),
            borderRadius: BorderRadius.circular(4),
          ),
          child: Row(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Icon(icon, size: 14, color: selected ? accent : c.textMuted),
              const SizedBox(width: 5),
              Text(
                label,
                style: TextStyle(
                  fontSize: 12,
                  fontWeight: selected ? FontWeight.bold : FontWeight.normal,
                  color: selected ? accent : c.textSecond,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _SmallChip extends StatelessWidget {
  final String label;
  final bool selected;
  final Color? color;
  final IconData? icon;
  final VoidCallback? onTap;
  const _SmallChip({
    required this.label,
    required this.selected,
    this.color,
    this.icon,
    this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    final c = context.colors;
    final accent = color ?? c.accentCorp;
    final fg = selected ? accent : c.textSecond;
    final box = Container(
      constraints: const BoxConstraints(maxWidth: 170),
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
      decoration: BoxDecoration(
        color: selected ? accent.withAlpha(25) : c.bgSurface,
        border: Border.all(
            color: selected ? accent : c.border, width: selected ? 1 : 0.8),
        borderRadius: BorderRadius.circular(4),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (icon != null) ...[
            Icon(icon, size: 12, color: fg),
            const SizedBox(width: 4),
          ],
          Flexible(
            child: Text(
              label,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                fontSize: 11,
                fontWeight: selected ? FontWeight.bold : FontWeight.normal,
                color: fg,
              ),
            ),
          ),
        ],
      ),
    );

    if (onTap == null) return box;
    return InkWell(onTap: onTap, child: box);
  }
}
