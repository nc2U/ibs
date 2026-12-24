import 'package:intl/intl.dart';
import 'package:material_ui/material_ui.dart';

final _compactWonFmt = NumberFormat('#,###');

/// KPI용 금액 축약 포맷 (1억 미만 왜곡 방지: 원/만원/억원/조원 분기)
String formatLedgerCompactKrw(int amount) {
  if (amount == 0) return '0원';
  final isNegative = amount < 0;
  final absAmount = amount.abs();
  final prefix = isNegative ? '-' : '';

  if (absAmount < 10000) {
    return '$prefix${_compactWonFmt.format(absAmount)}원';
  }
  if (absAmount < 100000000) {
    final manwon = (absAmount / 10000).round();
    return '$prefix${_compactWonFmt.format(manwon)}만원';
  }
  final double billion = absAmount / 100000000;
  if (billion >= 10000) {
    final double trillion = billion / 10000;
    return '$prefix${trillion.toStringAsFixed(1)}조원';
  }
  return '$prefix${billion.toStringAsFixed(1)}억원';
}

int _parseInt(dynamic val) {
  if (val == null) return 0;
  if (val is int) return val;
  if (val is num) return val.toInt();
  if (val is String) {
    return int.tryParse(val) ?? double.tryParse(val)?.toInt() ?? 0;
  }
  return 0;
}

/// 🏦 1. 프로젝트 은행 계좌 모델 (/api/v1/ledger/project-bank-account/)
class ProjectBankAccountModel {
  final int pk;
  final String aliasName;
  final String? number;
  final String? holder;
  final String? bankName;
  final bool isHide;
  final bool inactive;
  final bool isImprest;
  final bool directpay;

  ProjectBankAccountModel({
    required this.pk,
    required this.aliasName,
    this.number,
    this.holder,
    this.bankName,
    this.isHide = false,
    this.inactive = false,
    this.isImprest = false,
    this.directpay = false,
  });

  factory ProjectBankAccountModel.fromJson(Map<String, dynamic> json) {
    return ProjectBankAccountModel(
      pk: json['pk'] ?? json['id'] ?? 0,
      aliasName: json['alias_name']?.toString() ?? '',
      number: json['number']?.toString(),
      holder: json['holder']?.toString(),
      bankName: json['bankcode_name'] ?? json['bankcode_desc'] ?? json['bank_name'],
      isHide: json['is_hide'] ?? false,
      inactive: json['inactive'] ?? false,
      isImprest: json['is_imprest'] ?? false,
      directpay: json['directpay'] ?? false,
    );
  }
}

/// 💳 2. 프로젝트 거래 전표(출납) 모델 (/api/v1/ledger/project-transaction/)
class ProjectTransactionItemModel {
  final int pk;
  final String? transactionId;
  final int project;
  final String? sort;           // '1': 입금/수입, '2': 출금/지출
  final String? sortName;
  final String? accountName;
  final String? content;
  final String? trader;
  final int? bankAccountId;
  final String? bankAccountName;
  final int amount;
  final String dealDate;
  final String? note;
  final String? creatorName;
  final bool isBalanced;
  final List<ProjectAccountingEntryModel> accountingEntries;

  ProjectTransactionItemModel({
    required this.pk,
    this.transactionId,
    required this.project,
    this.sort,
    this.sortName,
    this.accountName,
    this.content,
    this.trader,
    this.bankAccountId,
    this.bankAccountName,
    required this.amount,
    required this.dealDate,
    this.note,
    this.creatorName,
    this.isBalanced = true,
    this.accountingEntries = const [],
  });

  factory ProjectTransactionItemModel.fromJson(Map<String, dynamic> json) {
    final entries = (json['accounting_entries'] is List)
        ? (json['accounting_entries'] as List)
            .whereType<Map<String, dynamic>>()
            .map(ProjectAccountingEntryModel.fromJson)
            .toList()
        : <ProjectAccountingEntryModel>[];

    // 대표 거래처 및 계정과목 추출
    String? firstTrader;
    String? firstAccount;
    if (entries.isNotEmpty) {
      firstTrader = entries.first.trader;
      firstAccount = entries.first.accountName;
    }

    final sortStr = json['sort']?.toString();
    final rawSortName = json['sort_desc'] ?? json['sort_name'];
    final resolvedSortName = (rawSortName != null && rawSortName.toString().trim().isNotEmpty)
        ? rawSortName.toString().trim()
        : (sortStr == '1' ? '입금' : (sortStr == '2' ? '출금' : '기타'));

    return ProjectTransactionItemModel(
      pk: json['pk'] ?? json['id'] ?? 0,
      transactionId: json['transaction_id']?.toString(),
      project: json['project'] ?? 0,
      sort: sortStr,
      sortName: resolvedSortName,
      accountName: firstAccount ?? json['account_name']?.toString(),
      content: json['content']?.toString(),
      trader: firstTrader ?? json['trader']?.toString(),
      bankAccountId: json['bank_account'] is int ? json['bank_account'] as int : null,
      bankAccountName: (json['bank_account_desc'] ?? json['bank_account_name'])?.toString(),
      amount: _parseInt(json['amount']),
      dealDate: json['deal_date']?.toString() ?? '',
      note: json['note']?.toString(),
      creatorName: json['creator_name']?.toString(),
      isBalanced: json.containsKey('is_balanced') ? json['is_balanced'] == true : true,
      accountingEntries: entries,
    );
  }

  bool get isIncome => sort == '1';
  bool get isExpense => sort == '2';

  /// 계정과목 표출 텍스트 (예: '복리후생비', '소방 공사비 외 2건')
  String get displayAccountName {
    final validAccounts = accountingEntries
        .map((e) => e.accountName?.trim())
        .where((name) => name != null && name.isNotEmpty)
        .map((name) => name!)
        .toSet() // 동일한 계정과목 중복 제거
        .toList();

    if (validAccounts.isEmpty) {
      if (accountName != null && accountName!.isNotEmpty) {
        return accountName!;
      }
      return '계정과목 미지정';
    }

    final firstName = validAccounts.first;
    final otherCount = validAccounts.length - 1;

    if (otherCount > 0) {
      return '$firstName 외 $otherCount건';
    }
    return firstName;
  }

  /// 거래처 표출 텍스트 (예: '스타벅스', '스타벅스 외 2곳')
  String? get displayTraderName {
    final validTraders = accountingEntries
        .map((e) => e.trader?.trim())
        .where((t) => t != null && t.isNotEmpty)
        .map((t) => t!)
        .toList();

    if (validTraders.isEmpty) {
      return trader;
    }

    final firstTrader = validTraders.first;
    final otherCount = validTraders.length - 1;

    if (otherCount > 0) {
      return '$firstTrader 외 $otherCount곳';
    }
    return firstTrader;
  }

  Color get sortColor {
    if (isIncome) return const Color(0xFF10B981); // 수입 (초록)
    if (isExpense) return const Color(0xFFEF4444); // 지출 (빨강)
    return const Color(0xFF38BDF8);                // 대체/이체 (파랑)
  }

  String get sortSign => isIncome ? '+' : (isExpense ? '-' : '');

  /// 순수 분양대금(분담금, ProjectAccount.is_payment=true) 수납 분개 항목 조회
  ProjectAccountingEntryModel? get paymentContractEntry {
    for (final entry in accountingEntries) {
      if (entry.isPayment && entry.contractId != null) {
        return entry;
      }
    }
    return null;
  }
}

/// 📑 3. 회계 분개 항목 모델 (복식부기 항목)
class ProjectAccountingEntryModel {
  final int pk;
  final int? accountId;
  final String? accountCode;
  final String? accountName;
  final String? accountFullPath;
  final int amount;
  final String? trader;
  final String? evidenceTypeDisplay;
  final bool isPayment;
  final int? contractId;
  final String? contractDisplay;
  final String? contractorDisplay;

  ProjectAccountingEntryModel({
    required this.pk,
    this.accountId,
    this.accountCode,
    this.accountName,
    this.accountFullPath,
    required this.amount,
    this.trader,
    this.evidenceTypeDisplay,
    this.isPayment = false,
    this.contractId,
    this.contractDisplay,
    this.contractorDisplay,
  });

  factory ProjectAccountingEntryModel.fromJson(Map<String, dynamic> json) {
    return ProjectAccountingEntryModel(
      pk: json['pk'] ?? json['id'] ?? 0,
      accountId: json['account'] is int
          ? json['account'] as int
          : (json['account'] is Map ? json['account']['pk'] as int? : null),
      accountCode: json['account_code']?.toString(),
      accountName: (json['account_name'] ??
              json['account_desc'] ??
              (json['account'] is Map ? json['account']['name'] : null))
          ?.toString(),
      accountFullPath: json['account_full_path']?.toString(),
      amount: _parseInt(json['amount']),
      trader: json['trader']?.toString(),
      evidenceTypeDisplay: json['evidence_type_display']?.toString(),
      isPayment: json['is_payment'] == true,
      contractId: json['contract'] is int
          ? json['contract'] as int
          : (json['contract'] is Map ? json['contract']['pk'] as int? : null),
      contractDisplay: json['contract_display']?.toString(),
      contractorDisplay: json['contractor_display']?.toString(),
    );
  }
}

/// 📊 4. 계좌별 잔액 현황 모델 (/api/v1/ledger/project-transaction/balance_by_account/)
class ProjectBalanceByAccountModel {
  final int? bankId;          // 계좌 ID
  final String bankAcc;       // 계좌 별칭
  final String bankNum;       // 계좌 번호
  final bool isImprest;       // 전도금/운영비 계좌 여부
  final int incSum;           // 수입 총누계
  final int outSum;           // 지출 총누계
  final int dateInc;          // 당일 수입
  final int dateOut;          // 당일 지출
  final int balance;          // 현재 잔액

  ProjectBalanceByAccountModel({
    this.bankId,
    required this.bankAcc,
    required this.bankNum,
    this.isImprest = false,
    required this.incSum,
    required this.outSum,
    required this.dateInc,
    required this.dateOut,
    required this.balance,
  });

  factory ProjectBalanceByAccountModel.fromJson(Map<String, dynamic> json) {
    return ProjectBalanceByAccountModel(
      bankId: json['bank_id'] is int ? json['bank_id'] as int : null,
      bankAcc: json['bank_acc']?.toString() ?? '',
      bankNum: json['bank_num']?.toString() ?? '',
      isImprest: json['is_imprest'] == true,
      incSum: _parseInt(json['inc_sum']),
      outSum: _parseInt(json['out_sum']),
      dateInc: _parseInt(json['date_inc']),
      dateOut: _parseInt(json['date_out']),
      balance: _parseInt(json['balance']),
    );
  }
}

/// 📄 거래 전표 페이지네이션 응답 모델
class ProjectTransactionPageResult {
  final List<ProjectTransactionItemModel> items;
  final bool hasMore;

  const ProjectTransactionPageResult({
    required this.items,
    required this.hasMore,
  });
}

/// 📈 5. 회계 자금 종합 요약 KPI 모델 (100% 팩트 기반 실시간 잔고 & 당월 캐시플로우)
class LedgerOverallAggregateModel {
  final int totalBalance;      // 총 잔고액 (모든 프로젝트 계좌 실시간 가용 시재)
  final int monthIncome;       // 당월 입금(수입)
  final int monthExpense;      // 당월 출금(지출)
  final int monthBalance;      // 당월 수지차 (당월 입금 - 당월 지출)

  LedgerOverallAggregateModel({
    required this.totalBalance,
    required this.monthIncome,
    required this.monthExpense,
    required this.monthBalance,
  });
}

/// 📊 6. 월별 캐시플로우 데이터 모델 (월별 수입/지출/수지차)
class MonthlyCashflowItemModel {
  final String monthLabel; // 예: "3월", "26.03"
  final String yearMonth;  // 예: "2026-03"
  final int income;        // 입금(수입) 합계
  final int expense;       // 출금(지출) 합계
  final int balance;       // 수지차 (수입 - 지출)

  MonthlyCashflowItemModel({
    required this.monthLabel,
    required this.yearMonth,
    required this.income,
    required this.expense,
    required this.balance,
  });

  factory MonthlyCashflowItemModel.fromJson(Map<String, dynamic> json) {
    final ym = json['year_month']?.toString() ?? '';
    final label = json['month_label']?.toString() ?? '';
    final inc = _parseInt(json['income']);
    final exp = _parseInt(json['expense']);
    return MonthlyCashflowItemModel(
      yearMonth: ym,
      monthLabel: label,
      income: inc,
      expense: exp,
      balance: json.containsKey('balance') ? _parseInt(json['balance']) : (inc - exp),
    );
  }
}

/// 📊 7. 프로젝트 월별 캐시플로우 API 응답 모델
class ProjectMonthlyCashflowModel {
  final List<MonthlyCashflowItemModel> months;
  final MonthlyCashflowItemModel? currentMonth;

  const ProjectMonthlyCashflowModel({
    required this.months,
    this.currentMonth,
  });

  factory ProjectMonthlyCashflowModel.fromJson(Map<String, dynamic> json) {
    final rawMonths = json['months'];
    final months = rawMonths is List
        ? rawMonths
            .whereType<Map<String, dynamic>>()
            .map(MonthlyCashflowItemModel.fromJson)
            .toList()
        : <MonthlyCashflowItemModel>[];
    final rawCur = json['current_month'];
    final cur = rawCur is Map<String, dynamic>
        ? MonthlyCashflowItemModel.fromJson(rawCur)
        : (months.isNotEmpty ? months.last : null);
    return ProjectMonthlyCashflowModel(
      months: months,
      currentMonth: cur,
    );
  }
}

