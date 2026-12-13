import 'package:dio/dio.dart';
import '../../../../core/constants/api_endpoints.dart';
import 'models/company_philosophy_model.dart';

class CompanyPhilosophyRepository {
  final Dio dio;

  CompanyPhilosophyRepository({required this.dio});

  Future<CompanyPhilosophyModel> fetchCurrent() async {
    try {
      final res = await dio.get(ApiEndpoints.companyPhilosophyCurrent);
      if (res.data is Map<String, dynamic>) {
        return CompanyPhilosophyModel.fromJson(res.data as Map<String, dynamic>);
      }
      return kDefaultCompanyPhilosophy;
    } catch (_) {
      return kDefaultCompanyPhilosophy;
    }
  }
}
