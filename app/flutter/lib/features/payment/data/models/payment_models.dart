import 'package:material_ui/material_ui.dart';

int _parseInt(dynamic value, [int defaultValue = 0]) {
  if (value == null) return defaultValue;
  if (value is int) return value;
  if (value is num) return value.toInt();
  if (value is String) {
    final cleaned = value.trim();
    if (cleaned.isEmpty) return defaultValue;
    final intVal = int.tryParse(cleaned);
    if (intVal != null) return intVal;
    final doubleVal = double.tryParse(cleaned);
    if (doubleVal != null) return doubleVal.toInt();
  }
  return defaultValue;
}

int? _tryParseInt(dynamic value) {
  if (value == null) return null;
  if (value is int) return value;
  if (value is num) return value.toInt();
  if (value is String) {
    final cleaned = value.trim();
    if (cleaned.isEmpty) return null;
    final intVal = int.tryParse(cleaned);
    if (intVal != null) return intVal;
    final doubleVal = double.tryParse(cleaned);
    if (doubleVal != null) return doubleVal.toInt();
  }
  return null;
}

double _parseDouble(dynamic value, [double defaultValue = 0.0]) {
  if (value == null) return defaultValue;
  if (value is double) return value;
  if (value is num) return value.toDouble();
  if (value is String) {
    return double.tryParse(value.trim()) ?? defaultValue;
  }
  return defaultValue;
}

/// 💰 1. 개별 납부 거래 내역 모델 (/api/v1/ledger/payment/)
class PaymentTransactionItemModel {
  final int pk;
  final int? dealId;
  final String? contractorName;
  final String? unitStr;
  final String? unitTypeName;
  final String? unitTypeColor;
  final int? contractId;
  final int? installmentOrderId;
  final int? accountingEntryId;
  final int? bankTransactionId;
  final bool isPaymentMismatch;
  final String? payName;
  final int amount;
  final String dealDate;
  final String? bankAccountName;
  final String? trader;
  final String? note;

  PaymentTransactionItemModel({
    required this.pk,
    this.dealId,
    this.contractorName,
    this.unitStr,
    this.unitTypeName,
    this.unitTypeColor,
    this.contractId,
    this.installmentOrderId,
    this.accountingEntryId,
    this.bankTransactionId,
    this.isPaymentMismatch = false,
    this.payName,
    required this.amount,
    required this.dealDate,
    this.bankAccountName,
    this.trader,
    this.note,
  });

  factory PaymentTransactionItemModel.fromJson(Map<String, dynamic> json) {
    // contract 객체/ID 파싱
    final contractRaw = json['contract'];
    final contract = contractRaw is Map ? contractRaw : null;
    final int? parsedContractId = contract != null
        ? _tryParseInt(contract['pk'] ?? contract['id'])
        : (contractRaw is int
            ? contractRaw
            : _tryParseInt(json['contract_id']));

    String? parsedContractorName;
    if (contract != null) {
      final cRaw = contract['contractor'];
      if (cRaw is Map) {
        parsedContractorName = cRaw['name']?.toString();
      } else if (cRaw is String && cRaw.trim().isNotEmpty) {
        parsedContractorName = cRaw.trim();
      }
    }
    parsedContractorName ??= json['contractor_name']?.toString() ??
        (json['contractor'] is String ? json['contractor']?.toString() : null) ??
        json['trader']?.toString();
    final unitType = contract != null && contract['unit_type'] is Map
        ? contract['unit_type']
        : null;
    final keyUnit = contract != null && contract['key_unit'] is Map
        ? contract['key_unit']
        : null;
    final houseunit = keyUnit != null && keyUnit['houseunit'] is Map
        ? keyUnit['houseunit']
        : null;

    // installment_order 객체/ID 파싱
    final installRaw = json['installment_order'];
    final installmentOrder = installRaw is Map ? installRaw : null;
    final int? parsedInstallOrderId = installmentOrder != null
        ? _tryParseInt(installmentOrder['pk'] ?? installmentOrder['id'])
        : (installRaw is int
            ? installRaw
            : _tryParseInt(json['installment_order_id']));

    // accounting_entry 파싱
    final entryRaw = json['accounting_entry'];
    final int? parsedEntryId = entryRaw is Map
        ? _tryParseInt(entryRaw['pk'] ?? entryRaw['id'])
        : (entryRaw is int ? entryRaw : null);

    // bank_transaction 객체/ID 파싱
    final bankTxRaw = json['bank_transaction'];
    final bankTxValue = json['bank_transaction_id'] ??
        (bankTxRaw is Map ? (bankTxRaw['pk'] ?? bankTxRaw['id']) : bankTxRaw);

    // bank_account 파싱
    final bankAcc = json['bank_account'] is Map ? json['bank_account'] : null;

    String? parsedUnit;
    if (houseunit != null) {
      final name = houseunit['name']?.toString() ?? '';
      final bldg = houseunit['building_unit']?.toString() ?? '';
      if (bldg.isNotEmpty) {
        parsedUnit = name.isNotEmpty ? '$bldg동 $name호' : '$bldg동';
      } else if (name.isNotEmpty) {
        parsedUnit = name;
      } else {
        final str = houseunit['__str__']?.toString() ?? '';
        if (str.contains('-')) {
          final parts = str.split('-');
          parsedUnit = '${parts[0]}동 ${parts[1]}호';
        } else if (str.isNotEmpty) {
          parsedUnit = str;
        }
      }
    }
    if ((parsedUnit == null || parsedUnit.isEmpty) &&
        contract != null &&
        contract['serial_number'] != null) {
      parsedUnit = contract['serial_number']?.toString();
    }

    return PaymentTransactionItemModel(
      pk: _parseInt(json['pk'] ?? json['id']),
      dealId: _tryParseInt(json['deal_id']),
      contractorName: parsedContractorName,
      unitStr:
          parsedUnit ??
          (json['unit_desc']?.toString() ??
              (parsedContractId == null ? '계약 미매칭' : '-')),
      unitTypeName: unitType != null
          ? unitType['name']?.toString()
          : json['unit_type_name']?.toString(),
      unitTypeColor: unitType != null
          ? unitType['color']?.toString()
          : json['unit_type_color']?.toString(),
      contractId: parsedContractId,
      installmentOrderId: parsedInstallOrderId,
      accountingEntryId: parsedEntryId,
      bankTransactionId: _tryParseInt(bankTxValue),
      isPaymentMismatch: json['is_payment_mismatch'] == true,
      payName: installmentOrder != null
          ? installmentOrder['pay_name']?.toString()
          : (json['pay_name']?.toString() ??
              (parsedInstallOrderId == null ? null : '-')),
      amount: _parseInt(json['income'] ?? json['amount']),
      dealDate: json['deal_date']?.toString() ?? '',
      bankAccountName: bankAcc != null
          ? (bankAcc['alias_name']?.toString() ??
              bankAcc['bank_name']?.toString())
          : json['bank_account_name']?.toString(),
      trader: json['trader']?.toString(),
      note: json['note']?.toString(),
    );
  }

  /// 계약 미매칭 여부
  bool get isContractUnmatched => contractId == null;

  /// 회차 미매칭 여부 (계약은 있으나 납부 회차가 없음)
  bool get isInstallmentUnmatched =>
      contractId != null && installmentOrderId == null;

  /// 정상 매칭 완료 여부
  bool get isFullyMatched => contractId != null && installmentOrderId != null;

  /// 배지 배경색: 타입 원색 그대로 사용 (불투명)
  Color get typeBadgeBgColor {
    if (unitTypeColor == null || unitTypeColor!.isEmpty) {
      return const Color(0xFF64748B);
    }
    try {
      final hex = unitTypeColor!.replaceAll('#', '');
      return Color(int.parse('FF$hex', radix: 16));
    } catch (_) {
      return const Color(0xFF64748B);
    }
  }

  /// 배지 텍스트색: 배경 밝기에 따라 흰색 또는 다크 자동 선택
  Color get typeBadgeTextColor {
    final bg = typeBadgeBgColor;
    // 상대 휘도 기준 (W3C WCAG): 0.179 임계값
    final luminance = bg.computeLuminance();
    return luminance > 0.179 ? const Color(0xFF1E293B) : Colors.white;
  }
}

/// 📊 2. 회차별 수납 현황 모델 (/api/v1/overall-summary/)
class InstallmentStatusItemModel {
  final int orderId;
  final int payCode;
  final int payTime;
  final String payName;
  final String? aliasName;
  final String? payDueDate;
  final int payAmt;
  final double payRatio;
  final bool isExceptPrice;
  final int totalDueAmount; // 약정 합계금액
  final int totalPaidAmount; // 실제 수납금액
  final int unpaidAmount; // 미납액
  final double collectionRate; // 수납률 (%)
  final int paidCount; // 완납 세대수
  final int totalCount; // 대상 세대수

  InstallmentStatusItemModel({
    required this.orderId,
    required this.payCode,
    required this.payTime,
    required this.payName,
    this.aliasName,
    this.payDueDate,
    required this.payAmt,
    required this.payRatio,
    required this.isExceptPrice,
    required this.totalDueAmount,
    required this.totalPaidAmount,
    required this.unpaidAmount,
    required this.collectionRate,
    required this.paidCount,
    required this.totalCount,
  });

  factory InstallmentStatusItemModel.fromJson(Map<String, dynamic> json) {
    final collection = json['collection'] is Map ? json['collection'] : null;
    final duePeriod = json['due_period'] is Map ? json['due_period'] : null;

    final totalDue = _parseInt(
      json['contract_amount'] ?? json['total_due_amount'] ?? json['amount'],
    );
    final totalPaid = collection != null
        ? _parseInt(
            collection['actual_collected'] ?? collection['collected_amount'],
          )
        : _parseInt(
            json['actual_collected'] ??
                json['total_paid_amount'] ??
                json['paid_amount'],
          );
    final unpaid = _parseInt(
      json['total_unpaid'] ??
          (duePeriod != null ? duePeriod['unpaid_amount'] : null) ??
          (totalDue > totalPaid ? totalDue - totalPaid : 0),
    );

    double rate = 0.0;
    if (collection != null && collection['collection_rate'] != null) {
      rate = _parseDouble(collection['collection_rate']);
    } else if (json['collection_rate'] != null) {
      rate = _parseDouble(json['collection_rate']);
    } else if (totalDue > 0) {
      rate = (totalPaid / totalDue) * 100;
    }

    return InstallmentStatusItemModel(
      orderId: _parseInt(json['pk'] ?? json['id']),
      payCode: _parseInt(json['pay_code']),
      payTime: _parseInt(json['pay_time']),
      payName: json['pay_name']?.toString() ?? '',
      aliasName: json['alias_name']?.toString(),
      payDueDate: json['pay_due_date']?.toString(),
      payAmt: _parseInt(json['pay_amt']),
      payRatio: _parseDouble(json['pay_ratio']),
      isExceptPrice: json['is_except_price'] == true,
      totalDueAmount: totalDue,
      totalPaidAmount: totalPaid,
      unpaidAmount: unpaid,
      collectionRate: rate,
      paidCount: _parseInt(json['paid_count']),
      totalCount: _parseInt(json['total_count']),
    );
  }

  String get displayDueDate =>
      (payDueDate != null && payDueDate!.isNotEmpty) ? payDueDate! : '일정 미지정';
}

/// 📈 3. 수납 종합 집계 KPI 모델
class PaymentOverallAggregateModel {
  final int totalBudget; // 총 매출예산 (A) — 전체 공급 가능 금액
  final int totalContractAmount; // 총 분양금액 (B) — 계약된 금액 합계
  final int totalPaidAmount; // 총 수납금액 (C) — 실제 수납된 금액
  final int totalUnpaidAmount; // 미수납금액 (B-C) — 계약됐으나 미납
  final int unsoldAmount; // 미분양금액 (A-B) — 미계약 공급가
  final double paymentRate; // 전체 수납률 (%)
  final int totalUnits; // 총 세대수
  final int contractedUnits; // 계약 세대수

  PaymentOverallAggregateModel({
    required this.totalBudget,
    required this.totalContractAmount,
    required this.totalPaidAmount,
    required this.totalUnpaidAmount,
    required this.unsoldAmount,
    required this.paymentRate,
    required this.totalUnits,
    required this.contractedUnits,
  });

  factory PaymentOverallAggregateModel.fromJson(Map<String, dynamic> json) {
    final budget = _parseInt(
      json['total_budget'] ?? json['total_sales_price'],
    );
    final contractAmt = _parseInt(json['total_contract_amount']);
    final totalPaid = _parseInt(
      json['total_paid_amount'] ??
          json['total_paid'] ??
          json['total_collected'],
    );
    final unpaid = _parseInt(
      json['unpaid_amount'] ??
          (contractAmt > totalPaid ? contractAmt - totalPaid : 0),
    );
    final unsold = _parseInt(
      json['unsold_amount'] ??
          (budget > contractAmt ? budget - contractAmt : 0),
    );
    final rate = _parseDouble(
      json['payment_rate'] ??
          (contractAmt > 0 ? (totalPaid / contractAmt) * 100 : 0.0),
    );

    return PaymentOverallAggregateModel(
      totalBudget: budget,
      totalContractAmount: contractAmt,
      totalPaidAmount: totalPaid,
      totalUnpaidAmount: unpaid,
      unsoldAmount: unsold,
      paymentRate: rate,
      totalUnits: _parseInt(json['total_units']),
      contractedUnits: _parseInt(json['conts_num']),
    );
  }
}

/// 📑 4. 프로젝트 고지서 발행 기본 설정 모델 (/api/v1/sales-bill-issue/)
class SalesBillIssueModel {
  final int pk;
  final int project;
  final int? nowPaymentOrder; // 현재 발행(도래) 기준 회차 PK
  final String hostName;
  final String hostTel;
  final String? agency;
  final String? agencyTel;
  final String bankAccount1;
  final String bankNumber1;
  final String bankHost1;
  final String? bankAccount2;
  final String? bankNumber2;
  final String? bankHost2;
  final String zipcode;
  final String address1;
  final String? address2;
  final String? address3;
  final String title;
  final String content;
  final String? updated;

  SalesBillIssueModel({
    required this.pk,
    required this.project,
    this.nowPaymentOrder,
    required this.hostName,
    required this.hostTel,
    this.agency,
    this.agencyTel,
    required this.bankAccount1,
    required this.bankNumber1,
    required this.bankHost1,
    this.bankAccount2,
    this.bankNumber2,
    this.bankHost2,
    required this.zipcode,
    required this.address1,
    this.address2,
    this.address3,
    required this.title,
    required this.content,
    this.updated,
  });

  factory SalesBillIssueModel.fromJson(Map<String, dynamic> json) {
    return SalesBillIssueModel(
      pk: _parseInt(json['pk'] ?? json['id']),
      project: _parseInt(json['project']),
      nowPaymentOrder: _tryParseInt(json['now_payment_order']),
      hostName: json['host_name']?.toString() ?? '',
      hostTel: json['host_tel']?.toString() ?? '',
      agency: json['agency']?.toString(),
      agencyTel: json['agency_tel']?.toString(),
      bankAccount1: json['bank_account1']?.toString() ?? '',
      bankNumber1: json['bank_number1']?.toString() ?? '',
      bankHost1: json['bank_host1']?.toString() ?? '',
      bankAccount2: json['bank_account2']?.toString(),
      bankNumber2: json['bank_number2']?.toString(),
      bankHost2: json['bank_host2']?.toString(),
      zipcode: json['zipcode']?.toString() ?? '',
      address1: json['address1']?.toString() ?? '',
      address2: json['address2']?.toString(),
      address3: json['address3']?.toString(),
      title: json['title']?.toString() ?? '',
      content: json['content']?.toString() ?? '',
      updated: json['updated']?.toString(),
    );
  }
}
