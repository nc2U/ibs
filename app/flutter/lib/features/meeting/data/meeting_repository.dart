import 'dart:io';
import 'dart:typed_data';
import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:path_provider/path_provider.dart';
import '../../../core/constants/api_endpoints.dart';
import '../../../core/models/common_models.dart';
import '../../../core/providers/dio_provider.dart';
import '../../../core/utils/temp_file_utils.dart';
import 'models/meeting_model.dart';

class MeetingRepository {
  final Dio _dio;

  MeetingRepository(this._dio);

  /// 회의록 PDF 다운로드 (바이트 배열 반환 - Web 및 모바일 공통 지원)
  Future<List<int>> downloadMeetingPdfBytes(int meetingId) async {
    final response = await _dio.get(
      '/pdf/work/meeting/$meetingId/',
      options: Options(
        responseType: ResponseType.bytes,
        headers: {'Accept': 'application/pdf, */*'},
      ),
    );
    return response.data as List<int>;
  }

  /// 회의록 PDF 다운로드 (모바일/데스크톱 로컬 임시 파일 경로 반환)
  Future<String> downloadMeetingPdf(int meetingId, String title) async {
    final bytes = await downloadMeetingPdfBytes(meetingId);
    final tempDir = await getTemporaryDirectory();
    final sanitizedTitle = sanitizeTempFilename(title, fallback: 'meeting');
    final filePath = buildTempDocPath(tempDir, '회의록_${sanitizedTitle}_#$meetingId.pdf');
    final file = File(filePath);
    await file.writeAsBytes(bytes);
    return filePath;
  }

  /// 회의 목록 조회
  Future<MeetingListResponse> fetchMeetings(MeetingFilterModel filter) async {
    final response = await _dio.get(
      ApiEndpoints.meetings,
      queryParameters: filter.toQueryParams(),
    );
    return MeetingListResponse.fromJson(response.data as Map<String, dynamic>);
  }

  /// 회의 상세 조회
  Future<MeetingModel> fetchMeetingDetail(int id) async {
    final url = ApiEndpoints.resolve(ApiEndpoints.meetingDetail, {'id': id});
    final response = await _dio.get(url);
    return MeetingModel.fromJson(response.data as Map<String, dynamic>);
  }

  /// 회의 생성 (POST)
  Future<MeetingModel> createMeeting(Map<String, dynamic> data) async {
    final response = await _dio.post(ApiEndpoints.meetings, data: data);
    return MeetingModel.fromJson(response.data as Map<String, dynamic>);
  }

  /// 회의 수정 (PATCH)
  Future<MeetingModel> updateMeeting(int meetingId, Map<String, dynamic> data) async {
    final url = ApiEndpoints.resolve(ApiEndpoints.meetingDetail, {'id': meetingId});
    final response = await _dio.patch(url, data: data);
    return MeetingModel.fromJson(response.data as Map<String, dynamic>);
  }

  /// 회의록 파일 첨부 (파일 경로 또는 바이트 기반)
  Future<void> uploadMeetingFile(
    int meetingId, {
    String? filePath,
    Uint8List? bytes,
    required String fileName,
    String? description,
  }) async {
    final MultipartFile multipartFile;
    if (filePath != null && filePath.isNotEmpty) {
      multipartFile = await MultipartFile.fromFile(filePath, filename: fileName);
    } else if (bytes != null) {
      multipartFile = MultipartFile.fromBytes(bytes, filename: fileName);
    } else {
      throw ArgumentError('filePath 또는 bytes 중 하나는 필수입니다.');
    }

    final formData = FormData.fromMap({
      'meeting': meetingId,
      'file': multipartFile,
      if (description != null && description.isNotEmpty) 'description': description,
    });

    await _dio.post(
      ApiEndpoints.meetingFiles,
      data: formData,
      options: Options(contentType: 'multipart/form-data'),
    );
  }

  /// 회의 카테고리 목록 조회
  Future<List<MeetingCategoryModel>> fetchCategories({int? projectPk}) async {
    final params = <String, dynamic>{'limit': 200};
    if (projectPk != null) params['project'] = projectPk;
    final response = await _dio.get(
      ApiEndpoints.meetingCategories,
      queryParameters: params,
    );
    final data = response.data;
    final list = data is List
        ? data
        : (data is Map && data['results'] is List ? data['results'] as List : const []);
    return list
        .whereType<Map>()
        .map((json) => MeetingCategoryModel.fromJson(Map<String, dynamic>.from(json)))
        .toList();
  }

  /// 신규 카테고리 생성 (POST /api/v1/meeting-category/)
  Future<MeetingCategoryModel> createCategory({required String name, int? projectPk, String? color}) async {
    final payload = <String, dynamic>{
      'name': name.trim(),
      'color': color ?? '#fffdbd',
    };
    if (projectPk != null) {
      payload['project'] = projectPk;
    }
    final response = await _dio.post(ApiEndpoints.meetingCategories, data: payload);
    return MeetingCategoryModel.fromJson(response.data as Map<String, dynamic>);
  }

  /// 시스템 전체 사용자 목록 조회 (중복 제거)
  Future<List<SimpleUserModel>> fetchMembers({int? projectPk}) async {
    final response = await _dio.get(
      ApiEndpoints.users,
      queryParameters: {'is_active': true, 'limit': 500},
    );
    final data = response.data;
    final list = data is List
        ? data
        : (data is Map && data['results'] is List ? data['results'] as List : const []);

    final Map<int, SimpleUserModel> uniqueUsers = {};
    for (final json in list) {
      if (json is Map<String, dynamic>) {
        final user = SimpleUserModel.fromJson(json);
        uniqueUsers[user.pk] = user;
      }
    }
    return uniqueUsers.values.toList();
  }

  /// 회의 삭제 (DELETE)
  Future<void> deleteMeeting(int meetingId) async {
    final url = ApiEndpoints.resolve(ApiEndpoints.meetingDetail, {'id': meetingId});
    await _dio.delete(url);
  }

  /// 회의 확정/확정취소 토글 (POST /api/v1/meeting/{id}/confirm/)
  Future<bool> toggleConfirm(int meetingId) async {
    final url = '${ApiEndpoints.meetings}$meetingId/confirm/';
    final response = await _dio.post(url);
    final data = response.data as Map<String, dynamic>;
    return data['is_confirmed'] as bool? ?? false;
  }

  /// AI 음성 회의록 생성 (바이트 기반 - Web 및 모바일 공통 지원)
  Future<Map<String, dynamic>> aiSummarizeAudioBytes(
      Uint8List bytes, String fileName) async {
    final formData = FormData.fromMap({
      'audio': MultipartFile.fromBytes(bytes, filename: fileName),
    });

    final response = await _dio.post(
      ApiEndpoints.meetingAiSummarize,
      data: formData,
      options: Options(
        sendTimeout: const Duration(seconds: 180),
        receiveTimeout: const Duration(seconds: 180),
      ),
    );

    return response.data as Map<String, dynamic>;
  }

  /// AI 음성 회의록 생성 (File 기반)
  Future<Map<String, dynamic>> aiSummarizeAudio(File audioFile) async {
    final bytes = await audioFile.readAsBytes();
    final fileName = audioFile.path.split(RegExp(r'[/\\]')).last;
    return aiSummarizeAudioBytes(bytes, fileName);
  }
}

/// Riverpod 프로바이더
final meetingRepositoryProvider = Provider<MeetingRepository>((ref) {
  return MeetingRepository(ref.watch(dioProvider));
});
