import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_ibs/features/site/data/models/site_models.dart';

void main() {
  group('SiteAggregateModel', () {
    test('copyWith preserves totalIncorporatedArea and updates isReturnedArea', () {
      final aggregate = SiteAggregateModel(
        totalSitesCount: 12,
        totalOfficialArea: 1000.0,
        totalReturnedArea: 800.0,
        totalIncorporatedArea: 900.0,
        isReturnedArea: false,
        totalOwnersCount: 8,
        totalContractsCount: 6,
        totalContractedArea: 450.0,
        totalPrice: 500000000,
      );

      final updated = aggregate.copyWith(isReturnedArea: true);

      expect(updated.isReturnedArea, isTrue);
      expect(updated.totalIncorporatedArea, 900.0);
      expect(updated.targetTotalArea, 900.0);
      expect(updated.uncontractedArea, 450.0);
      expect(updated.securedAreaRate, closeTo(50.0, 0.001));
    });
  });
}
