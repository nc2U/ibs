import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_ibs/features/sales/presentation/widgets/banking_csv_helper.dart';

void main() {
  group('BankingCsvHelper CSV Formula Injection Protection', () {
    test('neutralizes formula prefixes =, +, -, @, leading tab and CR', () {
      expect(BankingCsvHelper.escapeCsvCell('=SUM(A1)'), '"\'=SUM(A1)"');
      expect(BankingCsvHelper.escapeCsvCell('+cmd|/C calc'), '"\'+cmd|/C calc"');
      expect(BankingCsvHelper.escapeCsvCell('-2+3'), '"\'-2+3"');
      expect(BankingCsvHelper.escapeCsvCell('@HYPERLINK("x")'), '"\'@HYPERLINK(""x"")"');
      expect(BankingCsvHelper.escapeCsvCell('\t=1+1'), '"\'\t=1+1"');
      expect(BankingCsvHelper.escapeCsvCell('  =1+1'), '"\'  =1+1"');
    });

    test('quotes normal text and doubles embedded quotes', () {
      expect(BankingCsvHelper.escapeCsvCell('국민은행'), '"국민은행"');
      expect(BankingCsvHelper.escapeCsvCell('홍"길,동'), '"홍""길,동"');
    });

    test('preserves leading tab for numeric account numbers and blocks formula injection', () {
      expect(
        BankingCsvHelper.escapeCsvAccountNumber('110-123-456789'),
        '"\t110-123-456789"',
      );
      expect(
        BankingCsvHelper.escapeCsvAccountNumber('=1+1'),
        '"\'=1+1"',
      );
      expect(
        BankingCsvHelper.escapeCsvAccountNumber('+110-123'),
        '"\'+110-123"',
      );
    });
  });
}
