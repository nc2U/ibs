import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';
import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:material_ui/material_ui.dart';
import 'package:intl/intl.dart';
import 'package:mobile_ibs/core/services/share_helper.dart';
import 'package:mobile_ibs/core/utils/temp_file_utils.dart';
import 'package:path_provider/path_provider.dart';
import 'package:share_plus/share_plus.dart';
import '../../data/models/sales_models.dart';

/// 🏦 기업 뱅킹 대량 이체용 CSV 생성 및 공유 헬퍼
class BankingCsvHelper {
  /// 은행 대량 이체 표준 CSV 파일 생성 및 공유
  static Future<void> exportAndShareCsv({
    required BuildContext context,
    required List<CommissionPayoutModel> payouts,
    required String periodTitle,
  }) async {
    if (payouts.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('내보낼 지급 명세 내역이 없습니다.')),
      );
      return;
    }

    try {
      // 은행 대량 이체 14개 표준 헤더 (웹 시스템과 100% 동일 규격)
      final headers = [
        '순번',
        '입금은행',
        '입금계좌번호',
        '예금주',
        '실지급액(세후)',
        '세전총액',
        '원천세(3.3%)',
        '성명',
        '소속팀',
        '직책',
        '지급상태',
        '지급일자',
        '정산회차',
        '비고/메모',
      ];

      final rows = payouts.asMap().entries.map((entry) {
        final index = entry.key + 1;
        final p = entry.value;

        return [
          index.toString(),
          escapeCsvCell(p.bankName ?? ''),
          escapeCsvAccountNumber(p.accountNumber ?? ''),
          escapeCsvCell(p.accountHolder ?? ''),
          p.netAmount.toString(),
          p.grossAmount.toString(),
          p.totalTax.toString(),
          escapeCsvCell(p.salesPersonName ?? ''),
          escapeCsvCell(p.teamName ?? ''),
          escapeCsvCell(p.dutyDisplay ?? ''),
          escapeCsvCell(p.payStatusDisplay ?? ''),
          escapeCsvCell(p.paidDate ?? ''),
          escapeCsvCell(periodTitle),
          escapeCsvCell(p.note ?? ''),
        ];
      }).toList();

      // UTF-8 BOM (\uFEFF) 추가로 엑셀에서 한글 깨짐 원천 방지
      final csvBuffer = StringBuffer('\uFEFF');
      csvBuffer.writeln(headers.join(','));
      for (final row in rows) {
        csvBuffer.writeln(row.join(','));
      }

      final cleanTitle = sanitizeTempFilename(periodTitle, fallback: '정산')
          .replaceAll(RegExp(r'\s+'), '_');
      final dateStr = DateFormat('yyyyMMdd_HHmmss').format(DateTime.now());
      final fileName = '은행이체명세_${cleanTitle}_$dateStr.csv';
      final bytes = Uint8List.fromList(utf8.encode(csvBuffer.toString()));

      final XFile xFile;
      if (kIsWeb) {
        xFile = XFile.fromData(
          bytes,
          name: fileName,
          mimeType: 'text/csv',
        );
      } else {
        final tempDir = await getTemporaryDirectory();
        final filePath = buildTempDocPath(tempDir, fileName);
        final file = File(filePath);
        await file.writeAsBytes(bytes, flush: true);
        xFile = XFile(filePath, mimeType: 'text/csv');
      }

      final box = context.mounted ? context.findRenderObject() as RenderBox? : null;
      final origin = box != null && box.hasSize ? box.localToGlobal(Offset.zero) & box.size : null;

      if (!context.mounted) return;

      // 모바일 공유 시트 / 웹 다운로드 호출
      await AppShareHelper.shareXFiles(
        [xFile],
        text: '[$periodTitle] 은행 대량 이체용 지급 명세서 (${payouts.length}건)',
        subject: '은행 대량 이체 파일 - $periodTitle',
        sharePositionOrigin: origin,
      );
    } catch (e) {
      if (context.mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('이체 파일 생성 실패: $e')),
        );
      }
    }
  }

  static final RegExp _formulaInjectionPattern =
      RegExp(r'^[\s\t\r]*[=+\-@]|^[\t\r]');

  /// 스프레드시트 수식 인젝션(=, +, -, @, 선행 탭/CR) 방지를 위해 선행 어포스트로피(`'`) 부여
  static String sanitizeCsvValue(String value) {
    if (value.isNotEmpty && _formulaInjectionPattern.hasMatch(value)) {
      return "'$value";
    }
    return value;
  }

  static String _quoteCsv(String value) {
    return '"${value.replaceAll('"', '""')}"';
  }

  /// 일반 CSV 셀 안전 이스케이프
  static String escapeCsvCell(String value) {
    return _quoteCsv(sanitizeCsvValue(value));
  }

  /// 계좌번호 전용 CSV 셀 이스케이프 (수식 인젝션 방어 + 지수 표기 방지를 위한 선행 탭 보존)
  static String escapeCsvAccountNumber(String accountNumber) {
    final sanitized = sanitizeCsvValue(accountNumber);
    final value = sanitized.startsWith("'") ? sanitized : '\t$sanitized';
    return _quoteCsv(value);
  }
}
