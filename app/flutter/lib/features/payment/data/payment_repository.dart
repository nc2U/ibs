import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../../core/api/api_client.dart';
import '../../../../core/constants/api_endpoints.dart';
import '../../../../core/providers/dio_provider.dart';
import 'models/payment_models.dart';

final paymentRepositoryProvider = Provider<PaymentRepository>((ref) {
  final dio = ref.watch(dioProvider);
  return PaymentRepository(dio: dio);
});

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

/// 대금 수납 관리 Repository
class PaymentRepository {
  final Dio dio;

  PaymentRepository({required this.dio});

  /// 1. 수납 총괄 KPI 집계 조회 (/api/v1/ledger/payment-summary/?project={projectId})
  Future<PaymentOverallAggregateModel?> fetchOverallAggregate(
    int projectId,
  ) async {
    try {
      final response = await dio.get(
        ApiEndpoints.ledgerPaymentSummary,
        queryParameters: {'project': projectId},
      );

      if (response.data is List) {
        final List<dynamic> list = response.data;
        int totalBudget = 0;
        int totalContractAmt = 0;
        int totalPaid = 0;
        int totalUnpaid = 0;
        int totalUnsold = 0;

        for (final item in list) {
          if (item is Map) {
            totalBudget += _parseInt(item['total_budget']);
            totalContractAmt += _parseInt(item['total_contract_amount']);
            totalPaid += _parseInt(item['total_paid_amount']);
            totalUnpaid += _parseInt(item['unpaid_amount']);
            totalUnsold += _parseInt(item['unsold_amount']);
          }
        }

        // unsold_amount가 API에 없을 경우 보정
        if (totalUnsold == 0 && totalBudget > totalContractAmt) {
          totalUnsold = totalBudget - totalContractAmt;
        }
        // unpaid_amount가 API에 없을 경우 보정
        if (totalUnpaid == 0 && totalContractAmt > totalPaid) {
          totalUnpaid = totalContractAmt - totalPaid;
        }

        final rate = totalContractAmt > 0
            ? (totalPaid / totalContractAmt) * 100
            : 0.0;

        return PaymentOverallAggregateModel(
          totalBudget: totalBudget,
          totalContractAmount: totalContractAmt,
          totalPaidAmount: totalPaid,
          totalUnpaidAmount: totalUnpaid,
          unsoldAmount: totalUnsold,
          paymentRate: rate,
          totalUnits: 0,
          contractedUnits: 0,
        );
      }
      return null;
    } catch (e) {
      rethrow;
    }
  }

  /// 2. 개별 납부 거래 내역 목록 조회 (/api/v1/ledger/payment/?project={projectId}&limit=10&page={page})
  Future<({List<PaymentTransactionItemModel> items, bool hasMore})>
  fetchPaymentTransactions({
    required int projectId,
    String? search,
    int? installmentOrder,
    bool? noContract,
    bool? noInstall,
    int page = 1,
    int limit = 10,
  }) async {
    try {
      final queryParams = <String, dynamic>{
        'project': projectId,
        'is_payment_mismatch': 'false',
        'page': page,
        'limit': limit,
      };
      if (search != null && search.trim().isNotEmpty) {
        queryParams['search'] = search.trim();
      }
      if (installmentOrder != null) {
        queryParams['installment_order'] = installmentOrder;
      }
      if (noContract == true) {
        queryParams['no_contract'] = 'true';
      }
      if (noInstall == true) {
        queryParams['no_install'] = 'true';
        queryParams['no_contract'] = 'false';
      }

      final response = await dio.get(
        ApiEndpoints.ledgerPayments,
        queryParameters: queryParams,
      );

      final data = response.data;
      final List<dynamic> results =
          data is Map && data.containsKey('results')
          ? (data['results'] as List<dynamic>? ?? const [])
          : (data is List ? data : const []);
      final hasMore = data is Map && data['next'] != null;

      return (
        items: results
            .map((json) => PaymentTransactionItemModel.fromJson(json))
            .toList(),
        hasMore: hasMore,
      );
    } on DioException catch (e) {
      if (page > 1 && e.response?.statusCode == 404) {
        return (items: <PaymentTransactionItemModel>[], hasMore: false);
      }
      rethrow;
    } catch (e) {
      rethrow;
    }
  }

  /// 3. 회차별 수납 현황 목록 조회 (/api/v1/ledger/overall-summary/?project={projectId})
  Future<List<InstallmentStatusItemModel>> fetchInstallmentStatusList(
    int projectId,
  ) async {
    try {
      final response = await dio.get(
        ApiEndpoints.ledgerOverallSummary,
        queryParameters: {'project': projectId},
      );

      if (response.data is Map && response.data['pay_orders'] is List) {
        final list = response.data['pay_orders'] as List;
        return list
            .whereType<Map>()
            .map((json) => InstallmentStatusItemModel.fromJson(
                  Map<String, dynamic>.from(json),
                ))
            .toList();
      }
      return [];
    } catch (e) {
      rethrow;
    }
  }

  /// 3-1. 특정 계약건의 전체 수납 내역 조회 (/api/v1/ledger/all-payment/?project={projectId}&contract={contractId}&limit=100)
  Future<List<PaymentTransactionItemModel>> fetchPaymentsByContract({
    required int projectId,
    required int contractId,
  }) async {
    try {
      final response = await dio.get(
        ApiEndpoints.ledgerAllPayments,
        queryParameters: {
          'project': projectId,
          'contract': contractId,
          'is_payment_mismatch': 'false',
          'ordering': 'installment_order,deal_date,created_at',
          'limit': 100,
        },
      );

      final List<dynamic> results =
          response.data is Map && response.data.containsKey('results')
          ? response.data['results']
          : (response.data is List ? response.data : []);

      return results
          .map((json) => PaymentTransactionItemModel.fromJson(json))
          .toList();
    } catch (e) {
      rethrow;
    }
  }

  /// 4. 유효 계약건 실시간 검색 (/api/v1/contract-set/?project={projectId}&search={query}&is_active=true&is_contract=true)
  Future<List<Map<String, dynamic>>> searchContracts({
    required int projectId,
    required String query,
    int limit = 20,
  }) async {
    try {
      final response = await dio.get(
        '/api/v1/contract-set/',
        queryParameters: {
          'project': projectId,
          'search': query.trim(),
          'is_active': true,
          'is_contract': true,
          'limit': limit,
        },
      );

      final List<dynamic> results =
          response.data is Map && response.data.containsKey('results')
          ? response.data['results']
          : (response.data is List ? response.data : []);

      return results.cast<Map<String, dynamic>>();
    } catch (e) {
      return [];
    }
  }

  /// 5. 계약 및 납부회차 매칭 업데이트 (PATCH /api/v1/ledger/payment/{paymentPk}/)
  /// 1순위 복합거래 PATCH 시 403(ledger.update 미보유)인 경우에만 2순위 ContractPayment PATCH 폴백.
  /// 400 등 도메인 검증 오류(정산 마감일, 초과납부 등)는 즉시 서버 메시지와 함께 반환.
  Future<({bool ok, String? error})> updateContractPayment({
    required int paymentPk,
    int? contractId,
    int? installmentOrderId,
    int? bankTransactionId,
    int? accountingEntryId,
  }) async {
    // 1순위: 복합 거래 수정이 필요한 경우 (bankTransactionId + accountingEntryId가 있을 때 웹 방식과 호환)
    if (bankTransactionId != null && accountingEntryId != null) {
      try {
        final patchData = <String, dynamic>{
          'accounting_entries': [
            {
              'pk': accountingEntryId,
              if (contractId != null) 'contract': contractId,
              'installment_order': installmentOrderId,
            },
          ],
        };
        await dio.patch(
          ApiEndpoints.resolve(
            ApiEndpoints.projectCompositeTransactionDetail,
            {'id': bankTransactionId},
          ),
          data: patchData,
        );
        return (ok: true, error: null);
      } on DioException catch (e) {
        if (e.response?.statusCode != 403) {
          return (
            ok: false,
            error: extractDioDetailMessage(e, '매칭 저장에 실패했습니다.'),
          );
        }
        // ledger.update 권한이 없고 payment.update 권한만 있는 경우 2순위로 폴백
      } catch (e) {
        return (ok: false, error: e.toString().replaceFirst('Exception: ', ''));
      }
    }

    // 2순위: ContractPayment 직접 PATCH (payment.update 권한 사용, null 회차 해제 지원)
    try {
      final data = <String, dynamic>{
        if (contractId != null) 'contract': contractId,
        'installment_order': installmentOrderId,
      };

      await dio.patch(
        ApiEndpoints.resolve(
          ApiEndpoints.ledgerPaymentDetail,
          {'id': paymentPk},
        ),
        data: data,
      );
      return (ok: true, error: null);
    } on DioException catch (e) {
      return (
        ok: false,
        error: extractDioDetailMessage(e, '매칭 저장에 실패했습니다.'),
      );
    } catch (e) {
      return (ok: false, error: e.toString().replaceFirst('Exception: ', ''));
    }
  }

  /// 6. 분양대금 납부 고지서 PDF 다운로드 (/pdf/bill/?project={projectId}&seq={contractId}&date={date}&np={np}&nl={nl})
  Future<dynamic> downloadPaymentBillPdf({
    required int projectId,
    required int contractId,
    String? pubDate,
    bool noPrice = false,
    bool noLate = false,
  }) async {
    try {
      final queryParams = <String, dynamic>{
        'project': projectId,
        'seq': contractId.toString(),
        if (pubDate != null && pubDate.isNotEmpty) 'date': pubDate,
        if (noPrice) 'np': '1',
        if (noLate) 'nl': '1',
      };

      final response = await dio.get(
        '/pdf/bill/',
        queryParameters: queryParams,
        options: Options(responseType: ResponseType.bytes),
      );

      if (response.statusCode == 200 && response.data != null) {
        final contentType =
            response.headers.value('content-type')?.toLowerCase() ?? '';
        if (contentType.contains('text/html')) return null;
        return response.data;
      }
      return null;
    } catch (e) {
      return null;
    }
  }

  /// 7. 프로젝트 고지서 발행 설정 조회 (/api/v1/sales-bill-issue/?project={projectId})
  Future<SalesBillIssueModel?> fetchSalesBillIssue(int projectId) async {
    try {
      final response = await dio.get(
        '/api/v1/sales-bill-issue/',
        queryParameters: {'project': projectId},
      );

      final List<dynamic> results =
          response.data is Map && response.data.containsKey('results')
          ? response.data['results']
          : (response.data is List ? response.data : []);

      if (results.isNotEmpty) {
        return SalesBillIssueModel.fromJson(
          results.first as Map<String, dynamic>,
        );
      }
      return null;
    } catch (e) {
      return null;
    }
  }

  /// 8. 현재 발행 기준 회차(now_payment_order) 수정 (PATCH /api/v1/sales-bill-issue/{id}/)
  Future<bool> updateNowPaymentOrder({
    required int billIssueId,
    required int? nowPaymentOrderId,
  }) async {
    try {
      final response = await dio.patch(
        '/api/v1/sales-bill-issue/$billIssueId/',
        data: {'now_payment_order': nowPaymentOrderId},
      );
      return response.statusCode == 200 || response.statusCode == 204;
    } catch (e) {
      return false;
    }
  }
}
