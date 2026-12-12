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

  const HqCompanyModel({
    required this.pk,
    required this.name,
    this.shortName,
    this.isDefault = false,
    this.comIssueProject,
  });

  String get displayName =>
      (shortName != null && shortName!.trim().isNotEmpty) ? shortName! : name;

  factory HqCompanyModel.fromJson(Map<String, dynamic> json) {
    return HqCompanyModel(
      pk: json['pk'] as int? ?? 0,
      name: json['name']?.toString() ?? '',
      shortName: json['short_name']?.toString(),
      isDefault: json['is_default'] == true,
      comIssueProject: json['com_issue_project'] as int?,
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
