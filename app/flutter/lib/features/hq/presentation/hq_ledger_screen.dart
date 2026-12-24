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

enum _HqTab { balance, transactions, summary }

/// 🏢 본사 관리 > 회계 (조회 전용)
class HqLedgerScreen extends ConsumerStatefulWidget {
  const HqLedgerScreen({super.key});

  @override
  ConsumerState<HqLedgerScreen> createState() => _HqLedgerScreenState();
}

class _HqLedgerScreenState extends ConsumerState<HqLedgerScreen> {
  _HqTab _tab = _HqTab.balance;
  final Set<_HqTab> _visitedTabs = {_HqTab.balance};

  void _back() {
    if (context.canPop()) {
      context.pop();
    } else {
      context.go(AppRoutes.home);
    }
  }

  void _selectTab(_HqTab tab) {
    setState(() {
      _tab = tab;
      _visitedTabs.add(tab);
    });
  }

  void _refresh() {
    ref.invalidate(hqCompaniesProvider);
    ref.invalidate(hqBalancesProvider);
    ref.invalidate(hqBankAccountsProvider);
    if (_visitedTabs.contains(_HqTab.summary)) {
      ref.invalidate(hqMonthlySummaryProvider);
    }
    if (_visitedTabs.contains(_HqTab.transactions)) {
      ref.read(hqTransactionsProvider.notifier).fetchInitial();
    }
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
                        onTap: () => _selectTab(_HqTab.balance),
                      ),
                      const SizedBox(width: 6),
                      _TabButton(
                        label: '거래 내역',
                        icon: Icons.receipt_long_outlined,
                        selected: _tab == _HqTab.transactions,
                        onTap: () => _selectTab(_HqTab.transactions),
                      ),
                      const SizedBox(width: 6),
                      _TabButton(
                        label: '월별 집계',
                        icon: Icons.bar_chart_rounded,
                        selected: _tab == _HqTab.summary,
                        onTap: () => _selectTab(_HqTab.summary),
                      ),
                    ],
                  ),
                ),
                Divider(height: 1, color: c.border),
                Expanded(
                  child: IndexedStack(
                    index: switch (_tab) {
                      _HqTab.balance => 0,
                      _HqTab.transactions => 1,
                      _HqTab.summary => 2,
                    },
                    children: [
                      const _BalanceView(),
                      _visitedTabs.contains(_HqTab.transactions)
                          ? const _TransactionsView()
                          : const SizedBox.shrink(),
                      _visitedTabs.contains(_HqTab.summary)
                          ? const _MonthlySummaryView()
                          : const SizedBox.shrink(),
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

  Future<void> _pickCustomDateRange(HqTransactionFilter filter) async {
    final now = DateTime.now();
    final firstDate = DateTime(2010);
    final lastDate = DateTime(2035);
    DateTime clampDate(DateTime d) =>
        d.isBefore(firstDate) ? firstDate : (d.isAfter(lastDate) ? lastDate : d);
    DateTime initialStart = now;
    DateTime initialEnd = now;
    if (filter.customFromDate != null) {
      initialStart = DateTime.tryParse(filter.customFromDate!) ?? now;
    }
    if (filter.customToDate != null) {
      initialEnd = DateTime.tryParse(filter.customToDate!) ?? initialStart;
    }
    final picked = await showDateRangePicker(
      context: context,
      firstDate: firstDate,
      lastDate: lastDate,
      initialDateRange: DateTimeRange(
        start: clampDate(initialStart),
        end: clampDate(initialEnd.isBefore(initialStart) ? initialStart : initialEnd),
      ),
      builder: (context, child) {
        final isDark = Theme.of(context).brightness == Brightness.dark;
        final c = context.colors;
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
    if (picked != null && mounted) {
      _updateFilter(
        (f) => f.copyWith(
          preset: HqDatePreset.custom,
          customFromDate: () => _dateFmt.format(picked.start),
          customToDate: () => _dateFmt.format(picked.end),
        ),
      );
    }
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
                      if (p == HqDatePreset.custom)
                        _SmallChip(
                          label: filter.preset == HqDatePreset.custom &&
                                  filter.customFromDate != null &&
                                  filter.customToDate != null
                              ? '${filter.customFromDate!.substring(5)} ~ ${filter.customToDate!.substring(5)}'
                              : p.label,
                          icon: Icons.calendar_month_outlined,
                          selected: filter.preset == HqDatePreset.custom,
                          onTap: () => _pickCustomDateRange(filter),
                        )
                      else
                        _SmallChip(
                          label: p.label,
                          selected: filter.preset == p,
                          onTap: () => _updateFilter(
                            (f) => f.copyWith(
                              preset: p,
                              customFromDate: () => null,
                              customToDate: () => null,
                            ),
                          ),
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
                    if (!tx.isBalanced) ...[
                      const SizedBox(height: 4),
                      Container(
                        padding: const EdgeInsets.symmetric(
                            horizontal: 5, vertical: 1.5),
                        decoration: BoxDecoration(
                          color: const Color(0xFFF59E0B).withAlpha(30),
                          borderRadius: BorderRadius.circular(3),
                          border: Border.all(
                            color: const Color(0xFFF59E0B).withAlpha(140),
                            width: 0.7,
                          ),
                        ),
                        child: const Text(
                          '차액/미분류',
                          style: TextStyle(
                            fontSize: 9.5,
                            fontWeight: FontWeight.bold,
                            color: Color(0xFFD97706),
                          ),
                        ),
                      ),
                    ],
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
            if (!tx.isBalanced) ...[
              Container(
                width: double.infinity,
                margin: const EdgeInsets.only(bottom: 12),
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                decoration: BoxDecoration(
                  color: const Color(0xFFF59E0B).withAlpha(25),
                  borderRadius: BorderRadius.circular(6),
                  border: Border.all(
                    color: const Color(0xFFF59E0B).withAlpha(120),
                    width: 0.8,
                  ),
                ),
                child: const Row(
                  children: [
                    Icon(Icons.warning_amber_rounded,
                        size: 16, color: Color(0xFFD97706)),
                    SizedBox(width: 6),
                    Expanded(
                      child: Text(
                        '은행 거래 금액과 회계 분개 합계가 일치하지 않는 미분류/차액 전표입니다.',
                        style: TextStyle(
                          fontSize: 11.5,
                          fontWeight: FontWeight.w600,
                          color: Color(0xFFB45309),
                        ),
                      ),
                    ),
                  ],
                ),
              ),
            ],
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

// ── 월별 자금 집계 ───────────────────────────────────────────────────────────

class _MonthlySummaryView extends ConsumerWidget {
  const _MonthlySummaryView();

  void _shiftMonth(WidgetRef ref, DateTime current, int delta) {
    final next = DateTime(current.year, current.month + delta, 1);
    final now = DateTime.now();
    final thisMonth = DateTime(now.year, now.month, 1);
    if (next.isAfter(thisMonth)) return;
    ref.read(hqSummaryMonthProvider.notifier).state = next;
  }

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final c = context.colors;
    final month = ref.watch(hqSummaryMonthProvider);
    final summaryAsync = ref.watch(hqMonthlySummaryProvider);
    final now = DateTime.now();
    final isCurrentMonth = month.year == now.year && month.month == now.month;
    final monthLabel = '${month.year}년 ${month.month}월';

    return Column(
      children: [
        Container(
          color: c.bgCard,
          padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 6),
          child: Row(
            children: [
              IconButton(
                icon: const Icon(Icons.chevron_left_rounded, size: 22),
                color: c.textPrimary,
                tooltip: '이전 달',
                onPressed: () => _shiftMonth(ref, month, -1),
              ),
              Expanded(
                child: Text(
                  monthLabel,
                  textAlign: TextAlign.center,
                  style: AppTextStyles.titleSm.copyWith(
                    color: c.textPrimary,
                    fontWeight: FontWeight.bold,
                  ),
                ),
              ),
              IconButton(
                icon: const Icon(Icons.chevron_right_rounded, size: 22),
                color: isCurrentMonth ? c.textDisabled : c.textPrimary,
                tooltip: '다음 달',
                onPressed: isCurrentMonth ? null : () => _shiftMonth(ref, month, 1),
              ),
            ],
          ),
        ),
        Divider(height: 1, color: c.border),
        Expanded(
          child: RefreshIndicator(
            color: c.accentCorp,
            onRefresh: () async {
              ref.invalidate(hqMonthlySummaryProvider);
              await ref
                  .read(hqMonthlySummaryProvider.future)
                  .catchError((_) => null);
            },
            child: summaryAsync.when(
              loading: () =>
                  const Center(child: CircularProgressIndicator(strokeWidth: 2)),
              error: (e, _) => ListView(
                children: [
                  const SizedBox(height: 80),
                  ErrorView(
                    message: '월별 자금 집계를 불러오지 못했습니다.',
                    subMessage: e.toString().replaceFirst('Exception: ', ''),
                    onRetry: () => ref.invalidate(hqMonthlySummaryProvider),
                  ),
                ],
              ),
              data: (summary) {
                if (summary == null) {
                  return ListView(
                    children: const [
                      SizedBox(height: 80),
                      ErrorView.empty(message: '조회 가능한 월별 집계 데이터가 없습니다.'),
                    ],
                  );
                }
                return ListView(
                  physics: const AlwaysScrollableScrollPhysics(),
                  padding: const EdgeInsets.all(12),
                  children: [
                    _SummaryKpiCard(summary: summary),
                    const SizedBox(height: 10),
                    _SummarySectionCard(
                      title: '수입 · 영업수익',
                      accent: _incomeColor,
                      section: summary.revenue,
                    ),
                    const SizedBox(height: 8),
                    _SummarySectionCard(
                      title: '수입 · 기타수입',
                      accent: const Color(0xFF0D9488),
                      section: summary.incomeOther,
                    ),
                    const SizedBox(height: 8),
                    _SummarySectionCard(
                      title: '지출 · 영업비용',
                      accent: _expenseColor,
                      section: summary.cost,
                    ),
                    const SizedBox(height: 8),
                    _SummarySectionCard(
                      title: '지출 · 기타지출',
                      accent: const Color(0xFFF59E0B),
                      section: summary.expenseOther,
                    ),
                    if (summary.hasSideItems) ...[
                      const SizedBox(height: 10),
                      _SummarySideCard(summary: summary),
                    ],
                    if (summary.affiliates.isNotEmpty) ...[
                      const SizedBox(height: 10),
                      _SummaryAffiliatesCard(affiliates: summary.affiliates),
                    ],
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

class _SummaryKpiCard extends StatelessWidget {
  final HqMonthlySummaryModel summary;
  const _SummaryKpiCard({required this.summary});

  @override
  Widget build(BuildContext context) {
    final c = context.colors;
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: c.bgCard,
        border: Border.all(color: c.border, width: 0.8),
        borderRadius: BorderRadius.circular(6),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text('기초 잔액',
                        style: AppTextStyles.caption.copyWith(color: c.textMuted)),
                    const SizedBox(height: 2),
                    Text(
                      '${_won.format(summary.openingBalance)} 원',
                      style: AppTextStyles.bodySm.copyWith(
                        color: c.textSecond,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                  ],
                ),
              ),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.end,
                  children: [
                    Text('기말 잔액',
                        style: AppTextStyles.caption.copyWith(color: c.textMuted)),
                    const SizedBox(height: 2),
                    Text(
                      '${_won.format(summary.closingBalance)} 원',
                      style: AppTextStyles.titleSm.copyWith(
                        color: c.textPrimary,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                  ],
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          Divider(height: 1, color: c.border),
          const SizedBox(height: 10),
          _PeriodRow(
            label: '총 수입',
            amounts: summary.incomeTotal,
            color: _incomeColor,
            bold: true,
          ),
          const SizedBox(height: 4),
          _PeriodRow(
            label: '총 지출',
            amounts: summary.expenseTotal,
            color: _expenseColor,
            bold: true,
          ),
          const SizedBox(height: 4),
          _PeriodRow(
            label: '영업 순수지',
            amounts: summary.operatingNet,
            color: summary.operatingNet.cur >= 0 ? _incomeColor : _expenseColor,
          ),
          const SizedBox(height: 4),
          _PeriodRow(
            label: '총 순수지',
            amounts: summary.net,
            color: summary.net.cur >= 0 ? _incomeColor : _expenseColor,
            bold: true,
          ),
          const SizedBox(height: 6),
          Row(
            mainAxisAlignment: MainAxisAlignment.end,
            children: [
              Text(
                '당월 / 전월 / 당해누계',
                style: AppTextStyles.caption.copyWith(
                  color: c.textMuted,
                  fontSize: 10,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

class _PeriodRow extends StatelessWidget {
  final String label;
  final HqPeriodAmounts amounts;
  final Color color;
  final bool bold;

  const _PeriodRow({
    required this.label,
    required this.amounts,
    required this.color,
    this.bold = false,
  });

  @override
  Widget build(BuildContext context) {
    final c = context.colors;
    return Row(
      children: [
        SizedBox(
          width: 72,
          child: Text(
            label,
            style: AppTextStyles.caption.copyWith(
              color: c.textSecond,
              fontWeight: bold ? FontWeight.bold : FontWeight.normal,
            ),
          ),
        ),
        Expanded(
          child: Text(
            _won.format(amounts.cur),
            textAlign: TextAlign.end,
            style: TextStyle(
              fontSize: 12,
              fontWeight: bold ? FontWeight.bold : FontWeight.w600,
              color: color,
            ),
          ),
        ),
        const SizedBox(width: 8),
        Expanded(
          child: Text(
            _won.format(amounts.prev),
            textAlign: TextAlign.end,
            style: AppTextStyles.caption.copyWith(
              color: c.textMuted,
              fontSize: 11,
            ),
          ),
        ),
        const SizedBox(width: 8),
        Expanded(
          child: Text(
            _won.format(amounts.ytd),
            textAlign: TextAlign.end,
            style: AppTextStyles.caption.copyWith(
              color: c.textSecond,
              fontSize: 11,
            ),
          ),
        ),
      ],
    );
  }
}

class _SummarySectionCard extends StatelessWidget {
  final String title;
  final Color accent;
  final HqMonthlySummarySection section;

  const _SummarySectionCard({
    required this.title,
    required this.accent,
    required this.section,
  });

  @override
  Widget build(BuildContext context) {
    final c = context.colors;
    return Material(
      color: c.bgCard,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(6),
        side: BorderSide(color: c.border, width: 0.8),
      ),
      clipBehavior: Clip.antiAlias,
      child: Theme(
        data: Theme.of(context).copyWith(dividerColor: Colors.transparent),
        child: ExpansionTile(
          tilePadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 2),
          childrenPadding: const EdgeInsets.fromLTRB(12, 0, 12, 10),
          title: Row(
            children: [
              Container(width: 3, height: 14, color: accent),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  title,
                  style: AppTextStyles.bodySm.copyWith(
                    color: c.textPrimary,
                    fontWeight: FontWeight.bold,
                  ),
                ),
              ),
              Text(
                '${_won.format(section.total.cur)} 원',
                style: TextStyle(
                  fontSize: 12.5,
                  fontWeight: FontWeight.bold,
                  color: accent,
                ),
              ),
            ],
          ),
          subtitle: Padding(
            padding: const EdgeInsets.only(left: 11, top: 2),
            child: Text(
              '전월 ${_won.format(section.total.prev)} · 누계 ${_won.format(section.total.ytd)}',
              style: AppTextStyles.caption.copyWith(
                color: c.textMuted,
                fontSize: 10.5,
              ),
            ),
          ),
          children: section.groups.isEmpty
              ? [
                  Align(
                    alignment: Alignment.centerLeft,
                    child: Text(
                      '해당 항목 내역이 없습니다.',
                      style: AppTextStyles.caption.copyWith(color: c.textMuted),
                    ),
                  ),
                ]
              : [
                  for (final group in section.groups) ...[
                    Padding(
                      padding: const EdgeInsets.only(top: 6, bottom: 4),
                      child: Row(
                        children: [
                          Expanded(
                            child: Text(
                              group.name,
                              style: AppTextStyles.caption.copyWith(
                                color: c.textPrimary,
                                fontWeight: FontWeight.bold,
                              ),
                            ),
                          ),
                          Text(
                            _won.format(group.cur),
                            style: TextStyle(
                              fontSize: 11.5,
                              fontWeight: FontWeight.bold,
                              color: c.textPrimary,
                            ),
                          ),
                        ],
                      ),
                    ),
                    for (final row in group.rows)
                      Padding(
                        padding: const EdgeInsets.only(left: 8, bottom: 3),
                        child: Row(
                          children: [
                            Expanded(
                              child: Text(
                                row.name,
                                style: AppTextStyles.caption.copyWith(
                                  color: c.textSecond,
                                  fontSize: 11,
                                ),
                                overflow: TextOverflow.ellipsis,
                              ),
                            ),
                            Text(
                              _won.format(row.cur),
                              style: AppTextStyles.caption.copyWith(
                                color: c.textSecond,
                                fontSize: 11,
                              ),
                            ),
                          ],
                        ),
                      ),
                    Divider(height: 8, color: c.border.withAlpha(120)),
                  ],
                ],
        ),
      ),
    );
  }
}

class _SummarySideCard extends StatelessWidget {
  final HqMonthlySummaryModel summary;
  const _SummarySideCard({required this.summary});

  @override
  Widget build(BuildContext context) {
    final c = context.colors;
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: c.bgCard,
        border: Border.all(color: c.border, width: 0.8),
        borderRadius: BorderRadius.circular(6),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '참고 항목 (집계 제외 / 검산)',
            style: AppTextStyles.bodySm.copyWith(
              color: c.textPrimary,
              fontWeight: FontWeight.bold,
            ),
          ),
          const SizedBox(height: 8),
          if (!summary.transferIn.isAllZero)
            _PeriodRow(label: '이체 입금', amounts: summary.transferIn, color: c.textSecond),
          if (!summary.transferOut.isAllZero)
            _PeriodRow(label: '이체 출금', amounts: summary.transferOut, color: c.textSecond),
          if (!summary.cancelIn.isAllZero)
            _PeriodRow(label: '취소 입금', amounts: summary.cancelIn, color: c.textSecond),
          if (!summary.cancelOut.isAllZero)
            _PeriodRow(label: '취소 출금', amounts: summary.cancelOut, color: c.textSecond),
          if (!summary.unclassifiedIn.isAllZero)
            _PeriodRow(
              label: '미분류 입금',
              amounts: summary.unclassifiedIn,
              color: const Color(0xFFD97706),
            ),
          if (!summary.unclassifiedOut.isAllZero)
            _PeriodRow(
              label: '미분류 출금',
              amounts: summary.unclassifiedOut,
              color: const Color(0xFFD97706),
            ),
        ],
      ),
    );
  }
}

class _SummaryAffiliatesCard extends StatelessWidget {
  final List<HqAffiliateFlow> affiliates;
  const _SummaryAffiliatesCard({required this.affiliates});

  @override
  Widget build(BuildContext context) {
    final c = context.colors;
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: c.bgCard,
        border: Border.all(color: c.border, width: 0.8),
        borderRadius: BorderRadius.circular(6),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '관계사/프로젝트 자금이동',
            style: AppTextStyles.bodySm.copyWith(
              color: c.textPrimary,
              fontWeight: FontWeight.bold,
            ),
          ),
          const SizedBox(height: 8),
          for (final aff in affiliates)
            Padding(
              padding: const EdgeInsets.only(bottom: 6),
              child: Row(
                children: [
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          aff.label,
                          style: AppTextStyles.caption.copyWith(
                            color: c.textPrimary,
                            fontWeight: FontWeight.w600,
                          ),
                          overflow: TextOverflow.ellipsis,
                        ),
                        Text(
                          '당월 순액 ${_won.format(aff.cur.net)} · 누계 ${_won.format(aff.ytd.net)}',
                          style: AppTextStyles.caption.copyWith(
                            color: c.textMuted,
                            fontSize: 10.5,
                          ),
                        ),
                      ],
                    ),
                  ),
                  Text(
                    '${aff.cur.net >= 0 ? '+' : ''}${_won.format(aff.cur.net)}',
                    style: TextStyle(
                      fontSize: 12,
                      fontWeight: FontWeight.bold,
                      color: aff.cur.net >= 0 ? _incomeColor : _expenseColor,
                    ),
                  ),
                ],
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
