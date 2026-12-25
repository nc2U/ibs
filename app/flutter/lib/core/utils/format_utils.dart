import 'package:intl/intl.dart';

final _compactWonFmt = NumberFormat('#,###');

/// 금액 축약 표기 (1억 미만 0.0억원 왜곡 방지: 원 / 만원 / 억원 / 조원 분기)
String formatCompactKrw(int amount) {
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
