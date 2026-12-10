import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_ibs/features/payment/data/models/payment_models.dart';

void main() {
  group('PaymentTransactionItemModel.fromJson', () {
    test('handles both int and Map bank_transaction values safely', () {
      final fromInt = PaymentTransactionItemModel.fromJson({
        'pk': 10,
        'bank_transaction': 99,
        'income': 1000000,
        'deal_date': '2026-12-10',
      });
      expect(fromInt.pk, 10);
      expect(fromInt.bankTransactionId, 99);

      final fromMap = PaymentTransactionItemModel.fromJson({
        'pk': 11,
        'bank_transaction': {'pk': 105},
        'amount': 2000000,
        'deal_date': '2026-12-10',
      });
      expect(fromMap.pk, 11);
      expect(fromMap.bankTransactionId, 105);

      final fromExplicitId = PaymentTransactionItemModel.fromJson({
        'pk': 12,
        'bank_transaction_id': 77,
        'bank_transaction': 88,
        'amount': 500000,
        'deal_date': '2026-12-10',
      });
      expect(fromExplicitId.bankTransactionId, 77);
    });
  });
}
