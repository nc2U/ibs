import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../core/providers/auth_provider.dart';
import '../../../core/providers/project_provider.dart';
import '../data/models/notice_model.dart';
import '../data/notice_repository.dart';

/// 공지 검색어 StateProvider (세션 변경 시 초기화)
final noticeSearchProvider = StateProvider<String>((ref) {
  ref.watch(authSessionVersionProvider);
  return '';
});

/// 공지사항 목록 Notifier
final noticeListProvider =
    AsyncNotifierProvider<NoticeListNotifier, NoticeListResponse>(
  NoticeListNotifier.new,
);

class NoticeListNotifier extends AsyncNotifier<NoticeListResponse> {
  int _currentPage = 1;
  int _generation = 0;
  bool _isLoadingMore = false;

  @override
  Future<NoticeListResponse> build() async {
    ref.watch(authSessionVersionProvider);
    _currentPage = 1;
    _generation++;
    _isLoadingMore = false;
    if (!ref.watch(isAuthenticatedProvider)) {
      return const NoticeListResponse(count: 0, results: []);
    }
    final selectedWorkspace = ref.watch(selectedWorkspaceProvider);
    final search = ref.watch(noticeSearchProvider);
    final repo = ref.watch(noticeRepositoryProvider);

    return repo.fetchNotices(
      project: selectedWorkspace?.pk,
      search: search,
      page: _currentPage,
    );
  }

  Future<void> refresh() async {
    final gen = ++_generation;
    _currentPage = 1;
    _isLoadingMore = false;
    final sessionVer = ref.read(authSessionVersionProvider);
    final selectedWorkspace = ref.read(selectedWorkspaceProvider);
    final search = ref.read(noticeSearchProvider);
    final prev = state.valueOrNull;
    if (prev == null) {
      state = const AsyncValue.loading();
    }
    try {
      final updated = await ref.read(noticeRepositoryProvider).fetchNotices(
        project: selectedWorkspace?.pk,
        search: search,
        page: 1,
      );
      if (gen != _generation ||
          ref.read(authSessionVersionProvider) != sessionVer) {
        return;
      }
      state = AsyncValue.data(updated);
    } catch (e, st) {
      if (gen != _generation ||
          ref.read(authSessionVersionProvider) != sessionVer) {
        return;
      }
      state = prev != null ? AsyncValue.data(prev) : AsyncValue.error(e, st);
    }
  }

  Future<void> loadMore() async {
    final current = state.valueOrNull;
    if (current == null ||
        current.next == null ||
        state.isLoading ||
        _isLoadingMore) {
      return;
    }

    _isLoadingMore = true;
    final gen = _generation;
    final selectedWorkspace = ref.read(selectedWorkspaceProvider);
    final search = ref.read(noticeSearchProvider);
    final repo = ref.read(noticeRepositoryProvider);

    try {
      final nextPage = _currentPage + 1;
      final response = await repo.fetchNotices(
        project: selectedWorkspace?.pk,
        search: search,
        page: nextPage,
      );
      if (gen != _generation) return;
      _currentPage = nextPage;
      state = AsyncValue.data(
        NoticeListResponse(
          count: response.count,
          next: response.next,
          previous: response.previous,
          results: [...current.results, ...response.results],
        ),
      );
    } catch (e, st) {
      if (gen != _generation) return;
      state = AsyncValue<NoticeListResponse>.error(e, st).copyWithPrevious(state);
    } finally {
      if (gen == _generation) {
        _isLoadingMore = false;
      }
    }
  }
}

/// 공지사항 단건 상세 FutureProvider
final noticeDetailProvider =
    FutureProvider.autoDispose.family<NoticeModel, int>((ref, id) async {
  ref.watch(authSessionVersionProvider);
  if (!ref.watch(isAuthenticatedProvider)) {
    throw StateError('로그인이 필요합니다.');
  }
  final repo = ref.watch(noticeRepositoryProvider);
  return repo.fetchNoticeDetail(id);
});
