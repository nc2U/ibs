import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../../core/api/api_client.dart';
import '../../../../core/constants/api_endpoints.dart';
import '../../../../core/providers/dio_provider.dart';
import 'models/ledger_models.dart';

final ledgerRepositoryProvider = Provider<LedgerRepository>((ref) {
  final dio = ref.watch(dioProvider);
  return LedgerRepository(dio: dio);
});

/// 회계 자금 관리 Repository
class LedgerRepository {
  final Dio dio;

  LedgerRepository({required this.dio});

  /// 1. 프로젝트 은행 계좌 목록 조회 (/api/v1/ledger/project-bank-account/?project={projectId})
  Future<List<ProjectBankAccountModel>> fetchProjectBankAccounts(int projectId) async {
    try {
      final response = await dio.get(
        ApiEndpoints.projectBankAccounts,
        queryParameters: {'project': projectId, 'is_hide': false, 'inactive': false, 'limit': 500},
      );
      final List<dynamic> results = response.data is Map && response.data.containsKey('results')
          ? response.data['results']
          : (response.data is List ? response.data : []);
      return results
          .whereType<Map<String, dynamic>>()
          .map(ProjectBankAccountModel.fromJson)
          .toList();
    } on DioException catch (e) {
      throw Exception(extractDioDetailMessage(e, '프로젝트 계좌 목록을 불러오지 못했습니다.'));
    }
  }

  /// 1-2. 프로젝트 거래 전표 적요 및 비고(프로젝트 메모) 수정 (PATCH)
  /// 실패 시 서버 상세 에러 메시지(정산 마감일, 권한, 유효성 검증)를 포함한 Exception throw
  Future<void> updateTransactionNoteAndContent({
    required int pk,
    String? content,
    String? note,
  }) async {
    try {
      final data = <String, dynamic>{};
      if (content != null) data['content'] = content;
      if (note != null) data['note'] = note;

      final response = await dio.patch(
        ApiEndpoints.resolve(ApiEndpoints.projectTransactionDetail, {'id': pk}),
        data: data,
      );
      if (response.statusCode != 200) {
        throw Exception('전표 저장에 실패했습니다. (HTTP ${response.statusCode})');
      }
    } on DioException catch (e) {
      throw Exception(extractDioDetailMessage(e, '전표 저장에 실패했습니다.'));
    }
  }

  /// 2. 프로젝트 거래 전표 페이지 조회 (/api/v1/ledger/project-transaction/?project={projectId}&page={page})
  Future<ProjectTransactionPageResult> fetchProjectTransactionsPage({
    required int projectId,
    String? search,
    String? sort,
    int? bankAccount,
    String? fromDate,
    String? toDate,
    int page = 1,
    int limit = 10,
  }) async {
    try {
      final queryParams = <String, dynamic>{
        'project': projectId,
        'page': page,
        'limit': limit,
      };
      if (search != null && search.trim().isNotEmpty) {
        queryParams['search'] = search.trim();
      }
      if (sort != null && sort.isNotEmpty) {
        queryParams['sort'] = sort;
      }
      if (bankAccount != null) {
        queryParams['bank_account'] = bankAccount;
      }
      if (fromDate != null && fromDate.isNotEmpty) {
        queryParams['from_date'] = fromDate;
      }
      if (toDate != null && toDate.isNotEmpty) {
        queryParams['to_date'] = toDate;
      }

      final response = await dio.get(
        ApiEndpoints.projectTransactions,
        queryParameters: queryParams,
      );

      final data = response.data;
      final List<dynamic> results = data is Map && data.containsKey('results')
          ? data['results']
          : (data is List ? data : []);
      final items = results
          .whereType<Map<String, dynamic>>()
          .map(ProjectTransactionItemModel.fromJson)
          .toList();
      final bool hasMore = data is Map && data.containsKey('next')
          ? data['next'] != null
          : items.length >= limit;

      return ProjectTransactionPageResult(items: items, hasMore: hasMore);
    } on DioException catch (e) {
      throw Exception(extractDioDetailMessage(e, '출납 거래 내역을 불러오지 못했습니다.'));
    }
  }

  /// 3. 계좌별 잔액 현황 조회 (/api/v1/ledger/project-transaction/balance_by_account/?project={projectId})
  Future<List<ProjectBalanceByAccountModel>> fetchBalanceByAccount(int projectId) async {
    try {
      final response = await dio.get(
        ApiEndpoints.projectBalanceByAccount,
        queryParameters: {'project': projectId},
      );

      if (response.data is List) {
        final List<dynamic> list = response.data;
        return list
            .whereType<Map<String, dynamic>>()
            .map(ProjectBalanceByAccountModel.fromJson)
            .toList();
      }
      return [];
    } on DioException catch (e) {
      throw Exception(extractDioDetailMessage(e, '계좌별 잔액 현황을 불러오지 못했습니다.'));
    }
  }

  /// 4. 프로젝트 월별 캐시플로우 집계 조회 (직불 계좌 및 transfer/cancel 제외)
  Future<ProjectMonthlyCashflowModel> fetchMonthlyCashflow(
    int projectId, {
    int months = 6,
  }) async {
    try {
      final response = await dio.get(
        ApiEndpoints.projectMonthlyCashflow,
        queryParameters: {'project': projectId, 'months': months},
      );
      if (response.data is Map<String, dynamic>) {
        return ProjectMonthlyCashflowModel.fromJson(
          response.data as Map<String, dynamic>,
        );
      }
      return const ProjectMonthlyCashflowModel(months: []);
    } on DioException catch (e) {
      throw Exception(extractDioDetailMessage(e, '월별 캐시플로우 현황을 불러오지 못했습니다.'));
    }
  }
}
