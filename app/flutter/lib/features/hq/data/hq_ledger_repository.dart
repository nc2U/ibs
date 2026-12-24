import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../core/api/api_client.dart';
import '../../../core/constants/api_endpoints.dart';
import '../../../core/providers/dio_provider.dart';
import 'models/hq_ledger_models.dart';

final hqLedgerRepositoryProvider = Provider<HqLedgerRepository>((ref) {
  return HqLedgerRepository(dio: ref.watch(dioProvider));
});

List<dynamic> _extractList(dynamic data) {
  if (data is Map && data['results'] is List) return data['results'] as List;
  if (data is List) return data;
  return const [];
}

/// 본사 회계(조회 전용) Repository
class HqLedgerRepository {
  final Dio dio;

  HqLedgerRepository({required this.dio});

  /// 회사 목록 조회 (/api/v1/company/)
  Future<List<HqCompanyModel>> fetchCompanies() async {
    try {
      final res = await dio.get(ApiEndpoints.companies, queryParameters: {'limit': 100});
      return _extractList(res.data)
          .whereType<Map<String, dynamic>>()
          .map(HqCompanyModel.fromJson)
          .toList();
    } on DioException catch (e) {
      throw Exception(extractDioDetailMessage(e, '회사 목록을 불러오지 못했습니다.'));
    }
  }

  /// 본사 은행 계좌 목록 (거래 필터용)
  Future<List<HqBankAccountModel>> fetchBankAccounts(int companyId) async {
    try {
      final res = await dio.get(
        ApiEndpoints.hqBankAccounts,
        queryParameters: {
          'company': companyId,
          'is_hide': false,
          'inactive': false,
          'limit': 100,
        },
      );
      return _extractList(res.data)
          .whereType<Map<String, dynamic>>()
          .map(HqBankAccountModel.fromJson)
          .toList();
    } on DioException catch (e) {
      throw Exception(extractDioDetailMessage(e, '계좌 목록을 불러오지 못했습니다.'));
    }
  }

  /// 계좌별 잔액 현황 (기준일까지 누적)
  Future<List<HqAccountBalanceModel>> fetchBalances({
    required int companyId,
    required String date,
    bool excludeZeroBalance = false,
  }) async {
    try {
      final res = await dio.get(
        ApiEndpoints.hqBalanceByAccount,
        queryParameters: {
          'company': companyId,
          'date': date,
          if (excludeZeroBalance) 'is_balance': 'true',
        },
      );
      return _extractList(res.data)
          .whereType<Map<String, dynamic>>()
          .map(HqAccountBalanceModel.fromJson)
          .toList();
    } on DioException catch (e) {
      throw Exception(extractDioDetailMessage(e, '계좌별 잔액을 불러오지 못했습니다.'));
    }
  }

  /// 거래 내역 페이지 조회
  Future<HqTransactionPage> fetchTransactions({
    required int companyId,
    String? sort,
    int? bankAccount,
    String? fromDate,
    String? toDate,
    String? search,
    int page = 1,
    int limit = 20,
  }) async {
    try {
      final params = <String, dynamic>{
        'company': companyId,
        'page': page,
        'limit': limit,
      };
      if (sort != null && sort.isNotEmpty) params['sort'] = sort;
      if (bankAccount != null) params['bank_account'] = bankAccount;
      if (fromDate != null && fromDate.isNotEmpty) params['from_deal_date'] = fromDate;
      if (toDate != null && toDate.isNotEmpty) params['to_deal_date'] = toDate;
      if (search != null && search.trim().isNotEmpty) params['search'] = search.trim();

      final res = await dio.get(
        ApiEndpoints.hqTransactions,
        queryParameters: params,
      );
      final items = _extractList(res.data)
          .whereType<Map<String, dynamic>>()
          .map(HqTransactionModel.fromJson)
          .toList();
      final data = res.data;
      final hasMore = data is Map && data.containsKey('next')
          ? data['next'] != null
          : items.length >= limit;
      return HqTransactionPage(items: items, hasMore: hasMore);
    } on DioException catch (e) {
      throw Exception(extractDioDetailMessage(e, '거래 내역을 불러오지 못했습니다.'));
    }
  }

  /// 월별 자금 집계 조회 (/api/v1/ledger/company-transaction/monthly_summary/)
  Future<HqMonthlySummaryModel> fetchMonthlySummary({
    required int companyId,
    required String fromDate,
    required String toDate,
  }) async {
    try {
      final res = await dio.get(
        ApiEndpoints.hqMonthlySummary,
        queryParameters: {
          'company': companyId,
          'from_date': fromDate,
          'to_date': toDate,
        },
      );
      if (res.data is Map<String, dynamic>) {
        return HqMonthlySummaryModel.fromJson(res.data as Map<String, dynamic>);
      }
      throw Exception('월별 자금 집계 응답 형식이 올바르지 않습니다.');
    } on DioException catch (e) {
      throw Exception(extractDioDetailMessage(e, '월별 자금 집계를 불러오지 못했습니다.'));
    }
  }
}
