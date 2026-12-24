int _toInt(dynamic val) {
  if (val == null) return 0;
  if (val is int) return val;
  if (val is num) return val.toInt();
  if (val is String) {
    return int.tryParse(val) ?? double.tryParse(val)?.toInt() ?? 0;
  }
  return 0;
}

/// 본사(회사) 모델 (/api/v1/company/)
class HqCompanyModel {
  final int pk;
  final String name;
  final String? shortName;
  final bool isDefault;
  final int? comIssueProject;
  final List<int> comIssueProjects;
  final bool isHqLocked;

  const HqCompanyModel({
    required this.pk,
    required this.name,
    this.shortName,
    this.isDefault = false,
    this.comIssueProject,
    this.comIssueProjects = const [],
    this.isHqLocked = false,
  });

  String get displayName =>
      (shortName != null && shortName!.trim().isNotEmpty) ? shortName! : name;

  factory HqCompanyModel.fromJson(Map<String, dynamic> json) {
    final rawProjects = json['com_issue_projects'];
    final parsedProjects = rawProjects is List
        ? rawProjects.whereType<num>().map((e) => e.toInt()).toList()
        : const <int>[];
    return HqCompanyModel(
      pk: json['pk'] as int? ?? 0,
      name: json['name']?.toString() ?? '',
      shortName: json['short_name']?.toString(),
      isDefault: json['is_default'] == true,
      comIssueProject: json['com_issue_project'] as int?,
      comIssueProjects: parsedProjects,
      isHqLocked: json['is_hq_locked'] == true,
    );
  }
}

/// 본사 계좌별 잔액 모델 (/api/v1/ledger/company-transaction/balance_by_account/)
class HqAccountBalanceModel {
  final String bankAcc;
  final String bankNum;
  final int incSum;
  final int outSum;
  final int dateInc;
  final int dateOut;
  final int balance;

  const HqAccountBalanceModel({
    required this.bankAcc,
    required this.bankNum,
    required this.incSum,
    required this.outSum,
    required this.dateInc,
    required this.dateOut,
    required this.balance,
  });

  factory HqAccountBalanceModel.fromJson(Map<String, dynamic> json) {
    return HqAccountBalanceModel(
      bankAcc: json['bank_acc']?.toString() ?? '',
      bankNum: json['bank_num']?.toString() ?? '',
      incSum: _toInt(json['inc_sum']),
      outSum: _toInt(json['out_sum']),
      dateInc: _toInt(json['date_inc']),
      dateOut: _toInt(json['date_out']),
      balance: _toInt(json['balance']),
    );
  }
}

/// 본사 은행 계좌 모델 (/api/v1/ledger/company-bank-account/)
class HqBankAccountModel {
  final int pk;
  final String aliasName;

  const HqBankAccountModel({required this.pk, required this.aliasName});

  factory HqBankAccountModel.fromJson(Map<String, dynamic> json) {
    return HqBankAccountModel(
      pk: json['pk'] as int? ?? 0,
      aliasName: json['alias_name']?.toString() ?? '',
    );
  }
}

/// 본사 회계 분개 항목
class HqAccountingEntryModel {
  final int pk;
  final String? accountName;
  final String? accountFullPath;
  final String? trader;
  final String? affiliateDisplay;
  final String? evidenceTypeDisplay;
  final int amount;

  const HqAccountingEntryModel({
    required this.pk,
    this.accountName,
    this.accountFullPath,
    this.trader,
    this.affiliateDisplay,
    this.evidenceTypeDisplay,
    required this.amount,
  });

  factory HqAccountingEntryModel.fromJson(Map<String, dynamic> json) {
    return HqAccountingEntryModel(
      pk: json['pk'] as int? ?? 0,
      accountName: json['account_name']?.toString(),
      accountFullPath: json['account_full_path']?.toString(),
      trader: json['trader']?.toString(),
      affiliateDisplay: json['affiliate_display']?.toString(),
      evidenceTypeDisplay: json['evidence_type_display']?.toString(),
      amount: _toInt(json['amount']),
    );
  }
}

/// 본사 은행 거래 모델 (/api/v1/ledger/company-transaction/)
class HqTransactionModel {
  final int pk;
  final String dealDate;
  final int amount;
  final int sortId; // 1: 입금, 2: 출금
  final String? sortName;
  final String? bankAccountName;
  final String? content;
  final String? note;
  final String? creatorName;
  final bool isBalanced;
  final List<HqAccountingEntryModel> entries;

  const HqTransactionModel({
    required this.pk,
    required this.dealDate,
    required this.amount,
    required this.sortId,
    this.sortName,
    this.bankAccountName,
    this.content,
    this.note,
    this.creatorName,
    this.isBalanced = true,
    this.entries = const [],
  });

  bool get isIncome => sortId == 1;
  bool get isExpense => sortId == 2;

  /// 계정과목 표시 (예: '복리후생비', '복리후생비 외 2건')
  String get displayAccountName {
    final names = entries
        .map((e) => e.accountName?.trim() ?? '')
        .where((n) => n.isNotEmpty)
        .toSet()
        .toList();
    if (names.isEmpty) return '계정과목 미지정';
    return names.length > 1 ? '${names.first} 외 ${names.length - 1}건' : names.first;
  }

  /// 거래처 표시 (예: '스타벅스', '스타벅스 외 2곳')
  String? get displayTrader {
    final traders = entries
        .map((e) => e.trader?.trim() ?? '')
        .where((t) => t.isNotEmpty)
        .toList();
    if (traders.isEmpty) return null;
    return traders.length > 1 ? '${traders.first} 외 ${traders.length - 1}곳' : traders.first;
  }

  factory HqTransactionModel.fromJson(Map<String, dynamic> json) {
    final rawEntries = json['accounting_entries'];
    return HqTransactionModel(
      pk: json['pk'] as int? ?? 0,
      dealDate: json['deal_date']?.toString() ?? '',
      amount: _toInt(json['amount']),
      sortId: _toInt(json['sort']),
      sortName: json['sort_name']?.toString(),
      bankAccountName: json['bank_account_name']?.toString(),
      content: json['content']?.toString(),
      note: json['note']?.toString(),
      creatorName: json['creator_name']?.toString(),
      isBalanced: json['is_balanced'] == true,
      entries: rawEntries is List
          ? rawEntries
              .whereType<Map<String, dynamic>>()
              .map(HqAccountingEntryModel.fromJson)
              .toList()
          : const [],
    );
  }
}

/// 거래 목록 페이지 응답
class HqTransactionPage {
  final List<HqTransactionModel> items;
  final bool hasMore;

  const HqTransactionPage({required this.items, required this.hasMore});
}

// ── 본사 월별 자금 집계 모델 (/api/v1/ledger/company-transaction/monthly_summary/) ──

class HqPeriodAmounts {
  final int prev;
  final int cur;
  final int ytd;

  const HqPeriodAmounts({
    this.prev = 0,
    this.cur = 0,
    this.ytd = 0,
  });

  bool get isAllZero => prev == 0 && cur == 0 && ytd == 0;

  factory HqPeriodAmounts.fromJson(dynamic json) {
    if (json is! Map) return const HqPeriodAmounts();
    return HqPeriodAmounts(
      prev: _toInt(json['prev']),
      cur: _toInt(json['cur']),
      ytd: _toInt(json['ytd']),
    );
  }
}

class HqMonthlySummaryRow {
  final int account;
  final String code;
  final String name;
  final String category;
  final int prev;
  final int cur;
  final int ytd;

  const HqMonthlySummaryRow({
    required this.account,
    required this.code,
    required this.name,
    required this.category,
    this.prev = 0,
    this.cur = 0,
    this.ytd = 0,
  });

  factory HqMonthlySummaryRow.fromJson(Map<String, dynamic> json) {
    return HqMonthlySummaryRow(
      account: _toInt(json['account']),
      code: json['code']?.toString() ?? '',
      name: json['name']?.toString() ?? '',
      category: json['category']?.toString() ?? '',
      prev: _toInt(json['prev']),
      cur: _toInt(json['cur']),
      ytd: _toInt(json['ytd']),
    );
  }
}

class HqMonthlySummaryGroup {
  final String name;
  final List<HqMonthlySummaryRow> rows;
  final int prev;
  final int cur;
  final int ytd;

  const HqMonthlySummaryGroup({
    required this.name,
    this.rows = const [],
    this.prev = 0,
    this.cur = 0,
    this.ytd = 0,
  });

  factory HqMonthlySummaryGroup.fromJson(Map<String, dynamic> json) {
    final rawRows = json['rows'];
    return HqMonthlySummaryGroup(
      name: json['name']?.toString() ?? '',
      rows: rawRows is List
          ? rawRows
              .whereType<Map<String, dynamic>>()
              .map(HqMonthlySummaryRow.fromJson)
              .toList()
          : const [],
      prev: _toInt(json['prev']),
      cur: _toInt(json['cur']),
      ytd: _toInt(json['ytd']),
    );
  }
}

class HqMonthlySummarySection {
  final List<HqMonthlySummaryGroup> groups;
  final HqPeriodAmounts total;

  const HqMonthlySummarySection({
    this.groups = const [],
    this.total = const HqPeriodAmounts(),
  });

  factory HqMonthlySummarySection.fromJson(dynamic json) {
    if (json is! Map) return const HqMonthlySummarySection();
    final rawGroups = json['groups'];
    return HqMonthlySummarySection(
      groups: rawGroups is List
          ? rawGroups
              .whereType<Map<String, dynamic>>()
              .map(HqMonthlySummaryGroup.fromJson)
              .toList()
          : const [],
      total: HqPeriodAmounts.fromJson(json['total']),
    );
  }
}

class HqAffiliateFlowPeriod {
  final int lend;
  final int collect;
  final int borrow;
  final int repay;
  final int otherIn;
  final int otherOut;
  final int net;

  const HqAffiliateFlowPeriod({
    this.lend = 0,
    this.collect = 0,
    this.borrow = 0,
    this.repay = 0,
    this.otherIn = 0,
    this.otherOut = 0,
    this.net = 0,
  });

  factory HqAffiliateFlowPeriod.fromJson(dynamic json) {
    if (json is! Map) return const HqAffiliateFlowPeriod();
    return HqAffiliateFlowPeriod(
      lend: _toInt(json['lend']),
      collect: _toInt(json['collect']),
      borrow: _toInt(json['borrow']),
      repay: _toInt(json['repay']),
      otherIn: _toInt(json['other_in']),
      otherOut: _toInt(json['other_out']),
      net: _toInt(json['net']),
    );
  }
}

class HqAffiliateFlow {
  final int affiliate;
  final String label;
  final String sort;
  final HqAffiliateFlowPeriod cur;
  final HqAffiliateFlowPeriod ytd;

  const HqAffiliateFlow({
    required this.affiliate,
    required this.label,
    required this.sort,
    this.cur = const HqAffiliateFlowPeriod(),
    this.ytd = const HqAffiliateFlowPeriod(),
  });

  factory HqAffiliateFlow.fromJson(Map<String, dynamic> json) {
    return HqAffiliateFlow(
      affiliate: _toInt(json['affiliate']),
      label: json['label']?.toString() ?? '',
      sort: json['sort']?.toString() ?? '',
      cur: HqAffiliateFlowPeriod.fromJson(json['cur']),
      ytd: HqAffiliateFlowPeriod.fromJson(json['ytd']),
    );
  }
}

class HqMonthlySummaryModel {
  final int company;
  final String fromDate;
  final String toDate;
  final int openingBalance;
  final int closingBalance;
  final HqMonthlySummarySection revenue;
  final HqMonthlySummarySection incomeOther;
  final HqPeriodAmounts incomeTotal;
  final HqMonthlySummarySection cost;
  final HqMonthlySummarySection expenseOther;
  final HqPeriodAmounts expenseTotal;
  final HqPeriodAmounts operatingNet;
  final HqPeriodAmounts net;
  final HqPeriodAmounts transferIn;
  final HqPeriodAmounts transferOut;
  final HqPeriodAmounts cancelIn;
  final HqPeriodAmounts cancelOut;
  final HqPeriodAmounts unclassifiedIn;
  final HqPeriodAmounts unclassifiedOut;
  final List<HqAffiliateFlow> affiliates;

  const HqMonthlySummaryModel({
    required this.company,
    required this.fromDate,
    required this.toDate,
    this.openingBalance = 0,
    this.closingBalance = 0,
    this.revenue = const HqMonthlySummarySection(),
    this.incomeOther = const HqMonthlySummarySection(),
    this.incomeTotal = const HqPeriodAmounts(),
    this.cost = const HqMonthlySummarySection(),
    this.expenseOther = const HqMonthlySummarySection(),
    this.expenseTotal = const HqPeriodAmounts(),
    this.operatingNet = const HqPeriodAmounts(),
    this.net = const HqPeriodAmounts(),
    this.transferIn = const HqPeriodAmounts(),
    this.transferOut = const HqPeriodAmounts(),
    this.cancelIn = const HqPeriodAmounts(),
    this.cancelOut = const HqPeriodAmounts(),
    this.unclassifiedIn = const HqPeriodAmounts(),
    this.unclassifiedOut = const HqPeriodAmounts(),
    this.affiliates = const [],
  });

  bool get hasSideItems =>
      !transferIn.isAllZero ||
      !transferOut.isAllZero ||
      !cancelIn.isAllZero ||
      !cancelOut.isAllZero ||
      !unclassifiedIn.isAllZero ||
      !unclassifiedOut.isAllZero;

  factory HqMonthlySummaryModel.fromJson(Map<String, dynamic> json) {
    final income = json['income'] is Map ? json['income'] as Map : const {};
    final expense = json['expense'] is Map ? json['expense'] as Map : const {};
    final transfer = json['transfer'] is Map ? json['transfer'] as Map : const {};
    final cancel = json['cancel'] is Map ? json['cancel'] as Map : const {};
    final unclassified =
        json['unclassified'] is Map ? json['unclassified'] as Map : const {};
    final rawAff = json['affiliates'];

    return HqMonthlySummaryModel(
      company: _toInt(json['company']),
      fromDate: json['from_date']?.toString() ?? '',
      toDate: json['to_date']?.toString() ?? '',
      openingBalance: _toInt(json['opening_balance']),
      closingBalance: _toInt(json['closing_balance']),
      revenue: HqMonthlySummarySection.fromJson(income['revenue']),
      incomeOther: HqMonthlySummarySection.fromJson(income['other']),
      incomeTotal: HqPeriodAmounts.fromJson(income['total']),
      cost: HqMonthlySummarySection.fromJson(expense['cost']),
      expenseOther: HqMonthlySummarySection.fromJson(expense['other']),
      expenseTotal: HqPeriodAmounts.fromJson(expense['total']),
      operatingNet: HqPeriodAmounts.fromJson(json['operating_net']),
      net: HqPeriodAmounts.fromJson(json['net']),
      transferIn: HqPeriodAmounts.fromJson(transfer['in']),
      transferOut: HqPeriodAmounts.fromJson(transfer['out']),
      cancelIn: HqPeriodAmounts.fromJson(cancel['in']),
      cancelOut: HqPeriodAmounts.fromJson(cancel['out']),
      unclassifiedIn: HqPeriodAmounts.fromJson(unclassified['in']),
      unclassifiedOut: HqPeriodAmounts.fromJson(unclassified['out']),
      affiliates: rawAff is List
          ? rawAff
              .whereType<Map<String, dynamic>>()
              .map(HqAffiliateFlow.fromJson)
              .toList()
          : const [],
    );
  }
}
