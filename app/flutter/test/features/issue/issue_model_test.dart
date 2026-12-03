import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_ibs/core/models/common_models.dart';
import 'package:mobile_ibs/features/issue/data/models/issue_model.dart';

void main() {
  Map<String, dynamic> buildIssueJson({Map<String, dynamic>? updater}) => {
        'pk': 101,
        'project': {
          'pk': 1,
          'name': '테스트 프로젝트',
          'slug': 'test-project',
          'status': '1',
        },
        'tracker': {
          'pk': 2,
          'name': '업무',
          'description': '일반 업무',
        },
        'status': {
          'pk': 3,
          'name': '진행중',
          'closed': false,
        },
        'priority': {
          'pk': 4,
          'name': '보통',
        },
        'subject': '업무 목록 역직렬화 테스트',
        'start_date': '2026-12-01',
        'created': '2026-12-01T09:00:00+09:00',
        'updated': '2026-12-02T10:00:00+09:00',
        'updater': updater,
      };

  group('IssueModel & IssueListResponse', () {
    test('parses nested updater object as SimpleUserModel', () {
      final response = IssueListResponse.fromJson({
        'count': 1,
        'next': null,
        'previous': null,
        'results': [
          buildIssueJson(
            updater: {
              'pk': 2,
              'username': 'editor',
              'name': '김수정',
              'email': 'editor@example.com',
            },
          ),
        ],
      });

      expect(response.count, 1);
      expect(response.results, hasLength(1));

      final issue = response.results.first;
      expect(issue.updater, isA<SimpleUserModel>());
      expect(issue.updater?.pk, 2);
      expect(issue.updater?.username, 'editor');
      expect(issue.updater?.name, '김수정');
      expect(issue.updater?.email, 'editor@example.com');
      expect(issue.updater?.displayName, '김수정 (editor)');
    });

    test('parses null updater as null', () {
      final issue = IssueModel.fromJson(buildIssueJson(updater: null));

      expect(issue.updater, isNull);
    });
  });
}
