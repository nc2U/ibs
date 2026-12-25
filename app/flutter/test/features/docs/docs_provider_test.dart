import 'dart:async';
import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_ibs/core/providers/auth_provider.dart';
import 'package:mobile_ibs/features/docs/data/docs_repository.dart';
import 'package:mobile_ibs/features/docs/data/models/docs_model.dart';
import 'package:mobile_ibs/features/docs/providers/docs_provider.dart';

class _FakeDocsRepository extends DocsRepository {
  _FakeDocsRepository() : super(Dio());

  Completer<DocumentListResponseModel>? pageCompleter;
  int calls = 0;

  @override
  Future<DocumentListResponseModel> fetchDocuments({
    int? issueProject,
    String? docType,
    int? category,
    String? search,
    int page = 1,
  }) async {
    calls++;
    if (pageCompleter != null) {
      return pageCompleter!.future;
    }
    return const DocumentListResponseModel(
      count: 2,
      next: 'https://example.com/api/v1/docs/?page=2',
      results: [],
    );
  }
}

void main() {
  test('DocsListNotifier discards stale refresh response after session change', () async {
    final repo = _FakeDocsRepository();
    final container = ProviderContainer(
      overrides: [
        docsRepositoryProvider.overrideWithValue(repo),
        isAuthenticatedProvider.overrideWith((ref) => true),
      ],
    );
    addTearDown(container.dispose);

    // Initial load
    await container.read(docsListProvider.future);
    expect(container.read(docsListProvider).value?.count, 2);

    // Start refresh with delayed response
    final refreshCompleter = Completer<DocumentListResponseModel>();
    repo.pageCompleter = refreshCompleter;
    final refreshFuture = container.read(docsListProvider.notifier).refresh();

    // Simulate logout / account switch before refresh resolves
    container.read(authSessionVersionProvider.notifier).state++;
    repo.pageCompleter = null;
    await container.read(docsListProvider.future);

    // Resolve stale refresh with bogus count — must be ignored
    refreshCompleter.complete(
      const DocumentListResponseModel(count: 999, results: []),
    );
    await refreshFuture;

    expect(container.read(docsListProvider).value?.count, 2);
  });

  test('DocsListNotifier discards stale loadNextPage response after session change', () async {
    final repo = _FakeDocsRepository();
    final container = ProviderContainer(
      overrides: [
        docsRepositoryProvider.overrideWithValue(repo),
        isAuthenticatedProvider.overrideWith((ref) => true),
      ],
    );
    addTearDown(container.dispose);

    await container.read(docsListProvider.future);
    expect(container.read(docsListProvider).value?.count, 2);

    final nextCompleter = Completer<DocumentListResponseModel>();
    repo.pageCompleter = nextCompleter;
    final nextFuture = container.read(docsListProvider.notifier).loadNextPage();

    container.read(authSessionVersionProvider.notifier).state++;
    repo.pageCompleter = null;
    await container.read(docsListProvider.future);

    nextCompleter.complete(
      const DocumentListResponseModel(count: 777, results: []),
    );
    await nextFuture;

    expect(container.read(docsListProvider).value?.count, 2);
  });
}
