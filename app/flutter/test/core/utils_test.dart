import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_ibs/core/utils/format_utils.dart';
import 'package:mobile_ibs/core/utils/temp_file_utils.dart';

void main() {
  group('temp_file_utils', () {
    test('sanitizeTempFilename strips traversal, separators, query strings, and control chars', () {
      expect(
        sanitizeTempFilename('../../secret/report.pdf?token=abc#frag'),
        'report.pdf',
      );
      expect(sanitizeTempFilename('re:po*rt\x00.pdf'), 're_po_rt_.pdf');
      expect(sanitizeTempFilename('..\\..\\evil.xlsx'), 'evil.xlsx');
      expect(sanitizeTempFilename('   '), 'file');
      expect(sanitizeTempFilename('..'), 'file');
    });

    test('buildTempDocPath prepends doc_ prefix without duplicating it', () {
      final dir = Directory('/tmp/ibs_test');
      expect(buildTempDocPath(dir, 'contract.pdf'), '/tmp/ibs_test/doc_contract.pdf');
      expect(buildTempDocPath(dir, 'doc_already.pdf'), '/tmp/ibs_test/doc_already.pdf');
    });
  });

  group('formatCompactKrw', () {
    test('formats amounts into 억원 / 만원 / 원 compact notation', () {
      expect(formatCompactKrw(0), '0원');
      expect(formatCompactKrw(150000000), '1.5억원');
      expect(formatCompactKrw(250000), '25만원');
      expect(formatCompactKrw(9500), '9,500원');
      expect(formatCompactKrw(-100000000), '-1.0억원');
      expect(formatCompactKrw(1200000000000), '1.2조원');
    });
  });
}
