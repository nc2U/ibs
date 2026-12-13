import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../core/providers/auth_provider.dart';
import '../../../core/providers/dio_provider.dart';
import '../data/company_philosophy_repository.dart';
import '../data/models/company_philosophy_model.dart';

final companyPhilosophyRepositoryProvider =
    Provider<CompanyPhilosophyRepository>((ref) {
  return CompanyPhilosophyRepository(dio: ref.watch(dioProvider));
});

final companyPhilosophyProvider =
    FutureProvider<CompanyPhilosophyModel>((ref) async {
  ref.watch(authSessionVersionProvider);
  try {
    return await ref.watch(companyPhilosophyRepositoryProvider).fetchCurrent();
  } catch (_) {
    return kDefaultCompanyPhilosophy;
  }
});

/// 로딩 지연 없이 즉시 렌더링 가능한 활성 기업 철학 (초기에는 기본값, 수신 후 자동 반영)
final activeCompanyPhilosophyProvider = Provider<CompanyPhilosophyModel>((ref) {
  return ref.watch(companyPhilosophyProvider).valueOrNull ??
      kDefaultCompanyPhilosophy;
});
