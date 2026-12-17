from collections import defaultdict
from datetime import datetime
import logging

from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.filters import OrderingFilter
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from apiV1.pagination import PageNumberPaginationThreeThousand
from apiV1.permissions.auth_perms import IsProjectStaffOrReadOnly, permissions
from apiV1.permissions.ibs_perms import IbsModulePermission
from apiV1.permissions._utils import get_project_ids_with_permission
from contract.models import Contractor, Contract, ContractorAddress, ContractorContact
from notice.models import (
    EmailNotice, EmailSendLog, MessageSendHistory, MessageTemplate,
    RegisteredSenderNumber, SalesBillIssue, normalize_korean_phone_digits,
)
from notice.tasks import send_mass_email_task
from notice.utils import (
    IwinvSMSService, SMSConfigurationError, build_safe_lms_title,
    get_euckr_byte_length, sanitize_email_html,
)
from project.models import Project
from ..serializers.notice import (
    EmailNoticeListSerializer, EmailNoticeSerializer, EmailSendRequestSerializer,
    KakaoMessageSerializer, MMSMessageSerializer, MessageSendHistoryListSerializer,
    MessageSendHistorySerializer, MessageTemplateSerializer, PostLabelSerializer,
    RegisteredSenderNumberSerializer, SMSHistoryQuerySerializer, SMSMessageSerializer,
    SalesBillIssueSerializer,
)

logger = logging.getLogger(__name__)

_MAX_INT32 = 2_147_483_647
_MAX_POST_LABEL_SEARCH_LEN = 100


def get_accessible_project_ids(user, required_perm: str = 'notice.read'):
    """[RLS] 사용자가 특정 권한(기본: notice.read)을 보유한 비잠금 프로젝트 ID 목록 반환"""
    return get_project_ids_with_permission(user, required_perm)


def _parse_int_param(raw_val):
    """쿼리/입력 정수 파라미터 안전 파싱 (32비트 양의 정수 범위 외 또는 비정수 시 None 반환)."""
    if raw_val is None or isinstance(raw_val, bool):
        return None
    try:
        val = int(raw_val)
    except (ValueError, TypeError):
        return None
    if not (-_MAX_INT32 <= val <= _MAX_INT32):
        return None
    return val


def _is_privileged(user):
    return bool(user and user.is_authenticated and (user.is_superuser or getattr(user, 'work_manager', False)))


def _check_message_project_permission(request, required_perm: str = 'notice.create'):
    """메시지 발송 엔드포인트의 요청 본문 형식, 프로젝트 상태('9'/'2') 및 권한 검증."""
    if not isinstance(request.data, dict):
        return Response({'error': '올바른 요청 본문 형식이 아닙니다.'}, status=status.HTTP_400_BAD_REQUEST)

    project_id = request.data.get('project')
    if project_id in (None, ''):
        if _is_privileged(request.user):
            return None
        return Response({'error': '프로젝트를 지정해야 합니다.'}, status=status.HTTP_400_BAD_REQUEST)

    p_id_int = _parse_int_param(project_id)
    if p_id_int is None or p_id_int < 1:
        return Response({'error': '유효하지 않은 프로젝트 ID입니다.'}, status=status.HTTP_400_BAD_REQUEST)

    proj = Project.objects.select_related('issue_project').filter(pk=p_id_int).first()
    if proj is None:
        return Response({'error': '존재하지 않는 프로젝트입니다.'}, status=status.HTTP_400_BAD_REQUEST)

    ws_status = getattr(proj.issue_project, 'status', None) if proj.issue_project else None
    if ws_status == '9':
        return Response({'error': '잠금보관 상태의 프로젝트입니다.'}, status=status.HTTP_403_FORBIDDEN)
    if required_perm != 'notice.read' and ws_status == '2':
        return Response({'error': '닫힘 상태의 프로젝트에서는 발송할 수 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

    if _is_privileged(request.user):
        return None

    accessible_projects = list(get_accessible_project_ids(request.user, required_perm))
    if p_id_int not in accessible_projects:
        return Response({'error': '해당 프로젝트에 대한 발송 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)
    return None


class BillIssueViewSet(viewsets.ModelViewSet):
    queryset = SalesBillIssue.objects.select_related(
        'project', 'now_payment_order', 'creator__profile'
    ).all()
    serializer_class = SalesBillIssueSerializer
    filterset_fields = ('project',)
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset().exclude(project__issue_project__status='9')
        if _is_privileged(user):
            return qs
        return qs.filter(project_id__in=get_accessible_project_ids(user))

    @property
    def required_permission(self):
        return (
            'notice.read' if self.action in ('list', 'retrieve')
            else 'notice.create' if self.action == 'create'
            else 'notice.update' if self.action in ('update', 'partial_update')
            else 'notice.delete' if self.action == 'destroy'
            else 'notice.read'
        )

    def perform_create(self, serializer):
        user = self.request.user
        project = serializer.validated_data.get('project')
        if project and not _is_privileged(user):
            accessible = get_accessible_project_ids(user, 'notice.create')
            if project.id not in accessible:
                raise PermissionDenied('해당 프로젝트의 고지서 생성 권한이 없습니다.')
        try:
            serializer.save(creator=user)
        except IntegrityError:
            raise serializers.ValidationError({'project': '해당 프로젝트의 고지서 정보가 이미 존재합니다.'})

    def perform_update(self, serializer):
        user = self.request.user
        project = serializer.validated_data.get('project') or getattr(serializer.instance, 'project', None)
        if project and not _is_privileged(user):
            accessible = get_accessible_project_ids(user, 'notice.update')
            if project.id not in accessible:
                raise PermissionDenied('해당 프로젝트의 고지서 수정 권한이 없습니다.')
        serializer.save()


class RegisteredSenderNumberViewSet(viewsets.ModelViewSet):
    """등록된 발신번호 관리 ViewSet (전역 자원: 쓰기/삭제는 관리자 전용)"""
    queryset = RegisteredSenderNumber.objects.filter(is_active=True)
    serializer_class = RegisteredSenderNumberSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly)

    def get_queryset(self):
        """활성화된 발신번호 중 고지 읽기 권한 보유 사용자에게만 조회 허용"""
        user = self.request.user
        qs = RegisteredSenderNumber.objects.filter(is_active=True).order_by('-created_at')
        if not _is_privileged(user):
            if not get_accessible_project_ids(user, 'notice.read'):
                return qs.none()
        return qs

    def check_manage_permission(self):
        if not _is_privileged(self.request.user):
            raise PermissionDenied('발신번호 관리 권한이 없습니다.')

    def perform_create(self, serializer):
        self.check_manage_permission()
        phone_number = serializer.validated_data['phone_number']
        target_digits = normalize_korean_phone_digits(phone_number)
        inactive_match = None
        for candidate in RegisteredSenderNumber.objects.filter(is_active=False):
            if normalize_korean_phone_digits(candidate.phone_number) == target_digits:
                inactive_match = candidate
                break
        if inactive_match is not None:
            inactive_match.phone_number = phone_number
            inactive_match.label = serializer.validated_data.get('label', '')
            inactive_match.is_active = True
            inactive_match.save()
            serializer.instance = inactive_match
            return
        serializer.save()

    def perform_update(self, serializer):
        self.check_manage_permission()
        serializer.save()

    def destroy(self, request, *args, **kwargs):
        """삭제 대신 비활성화"""
        self.check_manage_permission()
        instance = self.get_object()
        instance.is_active = False
        instance.save(update_fields=['is_active', 'updated_at'])
        return Response(status=status.HTTP_204_NO_CONTENT)


class MessageTemplateViewSet(viewsets.ModelViewSet):
    """메시지 템플릿 관리 ViewSet"""
    queryset = MessageTemplate.objects.filter(is_active=True).select_related('created_by__profile')
    serializer_class = MessageTemplateSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly)

    def get_queryset(self):
        """활성화된 템플릿 중 고지 읽기 권한 보유 사용자에게만 조회 허용"""
        user = self.request.user
        qs = MessageTemplate.objects.filter(is_active=True).select_related('created_by__profile').order_by('-created_at')
        if not _is_privileged(user):
            if not get_accessible_project_ids(user, 'notice.read'):
                return qs.none()
        return qs

    def _check_create_permission(self):
        user = self.request.user
        if not _is_privileged(user):
            if not get_accessible_project_ids(user, 'notice.create'):
                raise PermissionDenied('메시지 템플릿 등록 권한이 없습니다.')

    def _check_mutate_permission(self, instance, required_perm: str):
        user = self.request.user
        if _is_privileged(user):
            return
        if instance.created_by_id != user.pk or not get_accessible_project_ids(user, required_perm):
            raise PermissionDenied('본인이 등록한 템플릿만 수정 또는 삭제할 수 있습니다.')

    def perform_create(self, serializer):
        """템플릿 생성 시 현재 사용자 저장"""
        self._check_create_permission()
        serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        self._check_mutate_permission(serializer.instance, 'notice.update')
        serializer.save()

    def destroy(self, request, *args, **kwargs):
        """삭제 대신 비활성화"""
        instance = self.get_object()
        self._check_mutate_permission(instance, 'notice.delete')
        instance.is_active = False
        instance.save(update_fields=['is_active', 'updated_at'])
        return Response(status=status.HTTP_204_NO_CONTENT)


class MessageViewSet(viewsets.ViewSet):
    """SMS/MMS/카카오톡 메시지 발송 ViewSet"""
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly)
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_throttles(self):
        if self.action in ('send_sms', 'send_mms', 'send_kakao'):
            self.throttle_scope = 'notice_sms'
            return [ScopedRateThrottle()]
        return super().get_throttles()

    @staticmethod
    def _error_status_from_result(result: dict) -> int:
        err_type = result.get('errorType')
        if err_type in ('upstream', 'internal'):
            return status.HTTP_502_BAD_GATEWAY
        return status.HTTP_400_BAD_REQUEST

    @action(detail=False, methods=['post'], url_path='send-sms')
    def send_sms(self, request):
        """SMS/LMS 메시지 발송"""
        perm_error = _check_message_project_permission(request, 'notice.create')
        if perm_error:
            return perm_error

        serializer = SMSMessageSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        validated_data = serializer.validated_data
        message_type = validated_data.get('message_type', 'AUTO')

        try:
            sms_service = IwinvSMSService()

            is_scheduled = bool(validated_data.get('scheduled_send', False))
            schedule_date = validated_data.get('schedule_date') if is_scheduled else None
            schedule_time = validated_data.get('schedule_time') if is_scheduled else None
            schedule_date_str = schedule_date.strftime('%Y-%m-%d') if schedule_date else None
            schedule_time_str = schedule_time.strftime('%H:%M') if schedule_time else None
            schedule_datetime = (
                timezone.make_aware(datetime.combine(schedule_date, schedule_time))
                if (schedule_date and schedule_time)
                else None
            )

            is_personalized = validated_data.get('is_personalized', False)
            saved_message_content = validated_data.get('message', '')
            saved_recipients = list(validated_data.get('recipients') or [])
            company_id = validated_data.get('company_id') or ''
            project_id = validated_data.get('project')
            use_v2_api = validated_data.get('use_v2_api', True)

            if is_personalized:
                personalized_items = validated_data.get('personalized_recipients') or []
                grouped_messages = defaultdict(list)
                for item in personalized_items:
                    msg_text = str(item['message'])
                    grouped_messages[msg_text].append(str(item['phone']))

                first_success_result = None
                last_error_result = None
                success_recipients = []
                failed_batches = 0
                request_nos = []

                for msg_text, group_phones in grouped_messages.items():
                    msg_bytes = get_euckr_byte_length(msg_text)
                    effective_type = message_type
                    if effective_type == 'SMS' and msg_bytes > 90:
                        effective_type = 'LMS'

                    if effective_type == 'SMS':
                        batch_res = sms_service.send_sms(
                            recipients=group_phones,
                            message=msg_text,
                            sender_number=validated_data['sender_number'],
                            schedule_date=schedule_date_str,
                            schedule_time=schedule_time_str,
                            use_v2_api=use_v2_api,
                        )
                    elif effective_type == 'LMS':
                        batch_title = (validated_data.get('title') or '').strip() or build_safe_lms_title(msg_text)
                        batch_res = sms_service.send_lms(
                            recipients=group_phones,
                            message=msg_text,
                            title=batch_title,
                            sender_number=validated_data['sender_number'],
                            schedule_date=schedule_date_str,
                            schedule_time=schedule_time_str,
                            use_v2_api=use_v2_api,
                        )
                    else:
                        batch_res = sms_service.send_auto_message(
                            recipients=group_phones,
                            message=msg_text,
                            sender_number=validated_data['sender_number'],
                            title=validated_data.get('title'),
                            schedule_date=schedule_date_str,
                            schedule_time=schedule_time_str,
                            use_v2_api=use_v2_api,
                        )

                    if batch_res.get('resultCode') == 0:
                        if first_success_result is None:
                            first_success_result = dict(batch_res)
                        if batch_res.get('requestNo'):
                            request_nos.append(batch_res['requestNo'])
                        success_recipients.extend(group_phones)
                    else:
                        failed_batches += 1
                        last_error_result = dict(batch_res)

                if first_success_result is not None:
                    result = first_success_result
                    saved_recipients = success_recipients
                    first_msg = next(iter(grouped_messages.keys()), '')
                    saved_message_content = f'[개별 치환 {len(success_recipients)}건] {first_msg}'
                    result['requestNos'] = request_nos
                    result['success_count'] = len(success_recipients)
                    result['fail_count'] = len(personalized_items) - len(success_recipients)
                    result['partial_success'] = failed_batches > 0
                else:
                    result = last_error_result or {
                        'resultCode': -1,
                        'message': '개별 메시지 발송에 실패했습니다.',
                        'requestNo': None,
                        'msgType': message_type,
                    }
            elif message_type == 'SMS':
                result = sms_service.send_sms(
                    recipients=saved_recipients,
                    message=saved_message_content,
                    sender_number=validated_data['sender_number'],
                    schedule_date=schedule_date_str,
                    schedule_time=schedule_time_str,
                    use_v2_api=use_v2_api,
                )
            elif message_type == 'LMS':
                result = sms_service.send_lms(
                    recipients=saved_recipients,
                    message=saved_message_content,
                    title=validated_data.get('title', ''),
                    sender_number=validated_data['sender_number'],
                    schedule_date=schedule_date_str,
                    schedule_time=schedule_time_str,
                    use_v2_api=use_v2_api,
                )
            else:
                result = sms_service.send_auto_message(
                    recipients=saved_recipients,
                    message=saved_message_content,
                    sender_number=validated_data['sender_number'],
                    title=validated_data.get('title'),
                    schedule_date=schedule_date_str,
                    schedule_time=schedule_time_str,
                    use_v2_api=use_v2_api,
                )

            result_code = result.get('resultCode')
            if result_code == 0:
                response_status = status.HTTP_200_OK
                request_no = result.get('requestNo')
                if request_no:
                    try:
                        MessageSendHistory.objects.create(
                            message_type=result.get('msgType', message_type),
                            sender_number=validated_data['sender_number'],
                            message_content=saved_message_content,
                            title=validated_data.get('title', ''),
                            recipients=saved_recipients,
                            recipient_count=len(saved_recipients),
                            sent_at=timezone.now(),
                            request_no=request_no,
                            company_id=company_id,
                            project_id=project_id,
                            scheduled_send=is_scheduled,
                            schedule_datetime=schedule_datetime,
                            sent_by=request.user,
                        )
                    except Exception as exc:
                        logger.error("Failed to save MessageSendHistory (SMS): %s", exc)
            else:
                response_status = self._error_status_from_result(result)

            if not result.get('message'):
                result['message'] = IwinvSMSService.get_error_message(result.get('resultCode', -1))

            return Response(result, status=response_status)

        except SMSConfigurationError:
            return Response({
                'resultCode': -1,
                'message': '문자 발송 서비스가 설정되지 않았습니다.',
                'requestNo': None,
                'msgType': message_type,
            }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        except ValueError as e:
            logger.warning("ValueError in send_sms: %s", e, exc_info=True)
            return Response({
                'resultCode': -1,
                'message': '잘못된 요청입니다.',
                'requestNo': None,
                'msgType': message_type,
            }, status=status.HTTP_400_BAD_REQUEST)

        except Exception:
            logger.exception("Unhandled exception in send_sms")
            return Response({
                'resultCode': -1,
                'message': '서버 내부 오류가 발생했습니다.',
                'requestNo': None,
                'msgType': message_type,
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'], url_path='send-mms')
    def send_mms(self, request):
        """MMS 메시지 발송"""
        perm_error = _check_message_project_permission(request, 'notice.create')
        if perm_error:
            return perm_error

        serializer = MMSMessageSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        validated_data = serializer.validated_data

        try:
            sms_service = IwinvSMSService()

            is_scheduled = bool(validated_data.get('scheduled_send', False))
            schedule_date = validated_data.get('schedule_date') if is_scheduled else None
            schedule_time = validated_data.get('schedule_time') if is_scheduled else None
            schedule_date_str = schedule_date.strftime('%Y-%m-%d') if schedule_date else None
            schedule_time_str = schedule_time.strftime('%H:%M') if schedule_time else None

            result = sms_service.send_mms(
                recipients=validated_data['recipients'],
                message=validated_data['message'],
                title=validated_data['title'],
                sender_number=validated_data['sender_number'],
                image_file=validated_data['image'],
                schedule_date=schedule_date_str,
                schedule_time=schedule_time_str,
                use_v2_api=validated_data.get('use_v2_api', True),
            )

            result_code = result.get('resultCode')
            if result_code == 0:
                response_status = status.HTTP_200_OK
                company_id = validated_data.get('company_id') or ''
                request_no = result.get('requestNo')
                if request_no:
                    try:
                        schedule_datetime = (
                            timezone.make_aware(datetime.combine(schedule_date, schedule_time))
                            if (schedule_date and schedule_time)
                            else None
                        )
                        MessageSendHistory.objects.create(
                            message_type='MMS',
                            sender_number=validated_data['sender_number'],
                            message_content=validated_data['message'],
                            title=validated_data['title'],
                            recipients=validated_data['recipients'],
                            recipient_count=len(validated_data['recipients']),
                            sent_at=timezone.now(),
                            request_no=request_no,
                            company_id=company_id,
                            project_id=validated_data.get('project'),
                            scheduled_send=is_scheduled,
                            schedule_datetime=schedule_datetime,
                            sent_by=request.user,
                        )
                    except Exception as exc:
                        logger.error("Failed to save MessageSendHistory (MMS): %s", exc)
            else:
                response_status = self._error_status_from_result(result)

            if not result.get('message'):
                result['message'] = IwinvSMSService.get_error_message(result.get('resultCode', -1))

            return Response(result, status=response_status)

        except SMSConfigurationError:
            return Response({
                'resultCode': -1,
                'message': '문자 발송 서비스가 설정되지 않았습니다.',
                'requestNo': None,
                'msgType': 'MMS',
            }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        except ValueError as e:
            logger.exception("Validation error in send_mms: %s", e)
            return Response({
                'resultCode': -1,
                'message': '잘못된 요청입니다.',
                'requestNo': None,
                'msgType': 'MMS',
            }, status=status.HTTP_400_BAD_REQUEST)

        except Exception:
            logger.exception("Unhandled exception in send_mms")
            return Response({
                'resultCode': -1,
                'message': '서버 내부 오류가 발생했습니다.',
                'requestNo': None,
                'msgType': 'MMS',
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'], url_path='send-kakao')
    def send_kakao(self, request):
        """카카오 알림톡 발송"""
        perm_error = _check_message_project_permission(request, 'notice.create')
        if perm_error:
            return perm_error

        serializer = KakaoMessageSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        validated_data = serializer.validated_data
        fail_count = len(validated_data.get('recipients', []))

        try:
            sms_service = IwinvSMSService()

            is_scheduled = bool(validated_data.get('scheduled_send', False))
            schedule_date = validated_data.get('schedule_date') if is_scheduled else None
            schedule_time = validated_data.get('schedule_time') if is_scheduled else None
            schedule_date_str = schedule_date.strftime('%Y-%m-%d') if schedule_date else None
            schedule_time_str = schedule_time.strftime('%H:%M') if schedule_time else None

            result = sms_service.send_kakao_alimtalk(
                recipients=validated_data['recipients'],
                template_code=validated_data['template_code'],
                sender_number=validated_data['sender_number'],
                reserve=is_scheduled,
                send_date=schedule_date_str,
                send_time=schedule_time_str,
                re_send=validated_data.get('re_send', False),
                resend_type=validated_data.get('resend_type', 'Y'),
                resend_title=validated_data.get('resend_title'),
                resend_content=validated_data.get('resend_content'),
            )

            if result.get('code') == 200:
                response_status = status.HTTP_200_OK
                try:
                    schedule_datetime = (
                        timezone.make_aware(datetime.combine(schedule_date, schedule_time))
                        if (schedule_date and schedule_time)
                        else None
                    )
                    recipients_phone = [r['phone'] for r in validated_data['recipients'] if 'phone' in r]
                    message_content = validated_data.get('resend_content') or f"알림톡 템플릿: {validated_data['template_code']}"

                    MessageSendHistory.objects.create(
                        message_type='KAKAO',
                        sender_number=validated_data['sender_number'],
                        message_content=message_content,
                        title=validated_data.get('resend_title', ''),
                        recipients=recipients_phone,
                        recipient_count=len(recipients_phone),
                        sent_at=timezone.now(),
                        request_no='',
                        company_id=validated_data.get('company_id', '') or '',
                        project_id=validated_data.get('project'),
                        scheduled_send=is_scheduled,
                        schedule_datetime=schedule_datetime,
                        sent_by=request.user,
                    )
                except Exception as exc:
                    logger.error("Failed to save MessageSendHistory (Kakao): %s", exc)
            else:
                response_status = self._error_status_from_result(result)

            if not result.get('message'):
                result['message'] = IwinvSMSService.get_kakao_error_message(result.get('code', -1))

            return Response(result, status=response_status)

        except SMSConfigurationError:
            return Response({
                'code': -1,
                'message': '알림톡 발송 서비스가 설정되지 않았습니다.',
                'success': 0,
                'fail': fail_count,
            }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        except ValueError:
            logger.warning("Validation error in send_kakao", exc_info=True)
            return Response({
                'code': -1,
                'message': '잘못된 요청 값입니다.',
                'success': 0,
                'fail': fail_count,
            }, status=status.HTTP_400_BAD_REQUEST)

        except Exception:
            logger.exception("Unhandled exception in send_kakao")
            return Response({
                'code': -1,
                'message': '서버 내부 오류가 발생했습니다.',
                'success': 0,
                'fail': fail_count,
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['get'], url_path='error-codes')
    def get_error_codes(self, request):
        """에러 코드 목록 조회"""
        return Response({
            'sms_error_codes': dict(IwinvSMSService.SMS_ERROR_MESSAGES),
            'kakao_error_codes': dict(IwinvSMSService.KAKAO_ERROR_MESSAGES),
        }, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='send-history')
    def get_send_history(self, request):
        """전송 내역 조회 (일반 사용자는 본인이 열람 권한을 가진 프로젝트 발송의 request_no만 허용)"""
        is_priv = _is_privileged(request.user)
        accessible_projects = []
        if not is_priv:
            accessible_projects = list(get_accessible_project_ids(request.user, 'notice.read'))
            if not accessible_projects:
                return Response({'error': '조회 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = SMSHistoryQuerySerializer(data=request.query_params)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        validated_data = serializer.validated_data
        request_no = (validated_data.get('request_no') or '').strip()
        effective_company_id = validated_data['company_id']

        if not is_priv:
            if not request_no:
                return Response(
                    {'error': '특정 발송 요청번호(request_no)를 지정해야 조회할 수 있습니다.'},
                    status=status.HTTP_403_FORBIDDEN,
                )
            authorized_history = (
                MessageSendHistory.objects.exclude(project__issue_project__status='9')
                .filter(
                    Q(project_id__in=accessible_projects) | Q(project__isnull=True, sent_by=request.user),
                    request_no=request_no,
                )
                .first()
            )
            if authorized_history is None:
                return Response({'error': '해당 발송 요청 이력에 대한 조회 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)
            if authorized_history.company_id:
                if effective_company_id != authorized_history.company_id:
                    return Response({'error': '요청한 조직 ID와 발송 이력이 일치하지 않습니다.'}, status=status.HTTP_403_FORBIDDEN)
                effective_company_id = authorized_history.company_id

        try:
            sms_service = IwinvSMSService()
            start_date = validated_data['start_date'].strftime('%Y-%m-%d')
            end_date = validated_data['end_date'].strftime('%Y-%m-%d')
            page_num = validated_data.get('page_num', 1)
            page_size = validated_data.get('page_size', 15)

            result = sms_service.get_send_history(
                company_id=effective_company_id,
                start_date=start_date,
                end_date=end_date,
                request_no=request_no or None,
                page_num=page_num,
                page_size=page_size,
                phone=validated_data.get('phone'),
            )

            if result.get('resultCode') == 0:
                response_status = status.HTTP_200_OK
                items = result.get('list')
                if not isinstance(items, list):
                    items = []
                    result['list'] = items
                for item in items:
                    if isinstance(item, dict) and 'sendStatusCode' in item and 'msgType' in item:
                        item['sendStatusMessage'] = IwinvSMSService.get_send_status_message(
                            item['msgType'],
                            item['sendStatusCode'],
                        )
            else:
                response_status = self._error_status_from_result(result)

            return Response(result, status=response_status)

        except SMSConfigurationError:
            return Response({
                'resultCode': -1,
                'message': '문자 발송 서비스가 설정되지 않았습니다.',
                'totalCount': 0,
                'list': [],
            }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        except ValueError:
            return Response({
                'resultCode': -1,
                'message': '요청 값이 유효하지 않습니다.',
                'totalCount': 0,
                'list': [],
            }, status=status.HTTP_400_BAD_REQUEST)

        except Exception:
            logger.exception("Unhandled exception in get_send_history")
            return Response({
                'resultCode': -1,
                'message': '서버 내부 오류가 발생했습니다.',
                'totalCount': 0,
                'list': [],
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['get'], url_path='balance')
    def get_balance(self, request):
        """잔액 조회 (활성 프로젝트의 notice.create 이상 권한 보유자 또는 관리자 전용)"""
        if not _is_privileged(request.user):
            create_ids = get_accessible_project_ids(request.user, 'notice.create')
            has_active = Project.objects.filter(pk__in=create_ids).exclude(
                issue_project__status__in=('2', '9')
            ).exists()
            if not has_active:
                return Response({'error': '조회 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            sms_service = IwinvSMSService()
            result = sms_service.get_balance()
            if result.get('code') == 0:
                response_status = status.HTTP_200_OK
            else:
                response_status = self._error_status_from_result(result)
            return Response(result, status=response_status)

        except SMSConfigurationError:
            return Response({
                'code': -1,
                'message': '문자 발송 서비스가 설정되지 않았습니다.',
                'charge': 0.0,
            }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        except Exception:
            logger.exception("Unhandled exception in get_balance")
            return Response({
                'code': -1,
                'message': '서버 내부 오류가 발생했습니다.',
                'charge': 0.0,
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['get'], url_path='recipient-groups')
    def get_recipient_groups(self, request):
        """수신자 그룹별 연락처 조회 (프로젝트 + 차수별 필터링 지원)"""
        project_id = request.query_params.get('project')
        group_type = request.query_params.get('group_type')

        if not project_id:
            return Response({'error': 'project 파라미터가 필요합니다.'}, status=status.HTTP_400_BAD_REQUEST)

        p_id_int = _parse_int_param(project_id)
        if p_id_int is None or p_id_int < 1:
            return Response({'error': '유효하지 않은 project 파라미터입니다.'}, status=status.HTTP_400_BAD_REQUEST)

        proj = Project.objects.select_related('issue_project').filter(pk=p_id_int).first()
        if proj is None:
            return Response({'error': '존재하지 않는 프로젝트입니다.'}, status=status.HTTP_404_NOT_FOUND)
        if proj.issue_project and proj.issue_project.status == '9':
            return Response({'error': '잠금보관 상태의 프로젝트입니다.'}, status=status.HTTP_403_FORBIDDEN)

        user = request.user
        if not _is_privileged(user):
            accessible_projects = list(get_accessible_project_ids(user, 'notice.read'))
            if p_id_int not in accessible_projects:
                return Response({'error': '해당 프로젝트에 대한 접근 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        if not group_type:
            return Response({'error': 'group_type 파라미터가 필요합니다.'}, status=status.HTTP_400_BAD_REQUEST)

        base_filter = Q(
            contractor__contract__project_id=p_id_int,
            contractor__contract__is_active=True,
            contractor__is_active=True,
        )

        if group_type == 'all':
            pass
        elif group_type.startswith('order_'):
            order_id = _parse_int_param(group_type.replace('order_', '', 1))
            if order_id is None or order_id < 1:
                return Response({'error': '유효하지 않은 차수(order) 그룹 식별자입니다.'}, status=status.HTTP_400_BAD_REQUEST)
            base_filter &= Q(contractor__contract__order_group_id=order_id)
        else:
            return Response({'error': '지원하지 않는 group_type 파라미터입니다.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            contacts = ContractorContact.objects.filter(
                base_filter
            ).exclude(
                Q(cell_phone__isnull=True) | Q(cell_phone='')
            ).values_list('cell_phone', flat=True).distinct()

            phone_list = list(contacts)
            resp_data = {
                'count': len(phone_list),
                'phone_numbers': phone_list,
            }

            if not phone_list:
                resp_data['debug'] = {
                    'total_contractors': Contractor.objects.filter(contract__project_id=p_id_int).count(),
                    'active_contracts': Contract.objects.filter(project_id=p_id_int, is_active=True).count(),
                    'active_contractors': Contractor.objects.filter(
                        contract__project_id=p_id_int, contract__is_active=True, is_active=True
                    ).count(),
                }
            else:
                resp_data['debug'] = {'active_contractors': len(phone_list)}

            return Response(resp_data, status=status.HTTP_200_OK)

        except Exception:
            logger.exception("Unhandled exception in get_recipient_groups")
            return Response({'error': '연락처 조회 중 오류가 발생했습니다.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class MessageSendHistoryViewSet(viewsets.ReadOnlyModelViewSet):
    """메시지 발송 기록 조회 ViewSet (읽기 전용)"""
    queryset = MessageSendHistory.objects.select_related('sent_by__profile', 'project').all()
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filter_backends = (DjangoFilterBackend, OrderingFilter)
    filterset_fields = ('message_type', 'sender_number', 'project')
    ordering_fields = ('created', 'sent_at', 'recipient_count')
    ordering = ('-created',)

    @property
    def required_permission(self):
        return 'notice.read'

    def get_serializer_class(self):
        if self.action == 'list':
            return MessageSendHistoryListSerializer
        return MessageSendHistorySerializer

    def check_object_permissions(self, request, obj):
        if (
            obj.project_id is None
            and obj.sent_by_id == getattr(request.user, 'pk', None)
            and get_accessible_project_ids(request.user, 'notice.read')
        ):
            for perm in self.get_permissions():
                if not isinstance(perm, IbsModulePermission):
                    if not perm.has_object_permission(request, self, obj):
                        self.permission_denied(request)
            return
        super().check_object_permissions(request, obj)

    def get_queryset(self):
        """쿼리 파라미터로 필터링 및 프로젝트/작성자 격리 (잠금 워크스페이스 제외)"""
        user = self.request.user
        queryset = super().get_queryset().exclude(project__issue_project__status='9')
        if not _is_privileged(user):
            accessible_projects = list(get_accessible_project_ids(user, 'notice.read'))
            if accessible_projects:
                queryset = queryset.filter(
                    Q(project_id__in=accessible_projects) | Q(project__isnull=True, sent_by=user)
                )
            else:
                return queryset.none()

        start_date_raw = self.request.query_params.get('start_date')
        end_date_raw = self.request.query_params.get('end_date')

        if start_date_raw:
            parsed_start = parse_date(str(start_date_raw))
            queryset = queryset.filter(sent_at__date__gte=parsed_start) if parsed_start else queryset.none()
        if end_date_raw:
            parsed_end = parse_date(str(end_date_raw))
            queryset = queryset.filter(sent_at__date__lte=parsed_end) if parsed_end else queryset.none()

        return queryset


class PostLabelViewSet(viewsets.ReadOnlyModelViewSet):
    """우편 라벨 출력용 계약자 주소 목록 ViewSet (읽기 전용)"""
    serializer_class = PostLabelSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    pagination_class = PageNumberPaginationThreeThousand

    def get_queryset(self):
        user = self.request.user
        queryset = ContractorAddress.objects.filter(
            is_current=True,
            contractor__is_active=True,
            contractor__contract__is_active=True,
        ).exclude(
            contractor__contract__project__issue_project__status='9'
        ).select_related(
            'contractor__contract__order_group',
            'contractor__contract__unit_type',
            'contractor__contract__key_unit__houseunit__building_unit',
        ).order_by(
            'contractor__contract__key_unit__houseunit__building_unit__name',
            'contractor__contract__key_unit__houseunit__name',
            'contractor__name',
        )

        if not _is_privileged(user):
            accessible_projects = get_accessible_project_ids(user, 'notice.read')
            queryset = queryset.filter(contractor__contract__project_id__in=accessible_projects)

        project_id = self.request.query_params.get('project')
        if project_id:
            p_int = _parse_int_param(project_id)
            if p_int is None:
                return queryset.none()
            queryset = queryset.filter(contractor__contract__project_id=p_int)

        order_group = self.request.query_params.get('order_group')
        if order_group:
            og_int = _parse_int_param(order_group)
            if og_int is None:
                return queryset.none()
            queryset = queryset.filter(contractor__contract__order_group_id=og_int)

        building = self.request.query_params.get('building')
        if building:
            b_int = _parse_int_param(building)
            if b_int is None:
                return queryset.none()
            queryset = queryset.filter(contractor__contract__key_unit__houseunit__building_unit_id=b_int)

        unit_type = self.request.query_params.get('unit_type')
        if unit_type:
            ut_int = _parse_int_param(unit_type)
            if ut_int is None:
                return queryset.none()
            queryset = queryset.filter(contractor__contract__unit_type_id=ut_int)

        search = self.request.query_params.get('search')
        if search:
            search = search.strip()[:_MAX_POST_LABEL_SEARCH_LEN]
            if search:
                queryset = queryset.filter(
                    Q(contractor__name__icontains=search) |
                    Q(contractor__contract__serial_number__icontains=search) |
                    Q(id_zipcode__icontains=search) |
                    Q(dm_zipcode__icontains=search) |
                    Q(id_address1__icontains=search) |
                    Q(dm_address1__icontains=search) |
                    Q(contractor__contract__key_unit__houseunit__name__icontains=search)
                )

        return queryset

    @property
    def required_permission(self):
        return 'notice.read'


class EmailNoticeViewSet(viewsets.ReadOnlyModelViewSet):
    """이메일 발송 관리 ViewSet (조회 및 커스텀 발송 액션 전용)"""
    queryset = EmailNotice.objects.select_related('project', 'sent_by__profile').all()
    serializer_class = EmailNoticeSerializer
    permission_classes = (permissions.IsAuthenticated, IsProjectStaffOrReadOnly, IbsModulePermission)
    filter_backends = (DjangoFilterBackend, OrderingFilter)
    filterset_fields = ('project', 'status')
    ordering_fields = ('created', 'completed_at', 'total_recipients')
    ordering = ('-created',)

    def get_throttles(self):
        if self.action == 'send_email':
            self.throttle_scope = 'notice_email'
            return [ScopedRateThrottle()]
        return super().get_throttles()

    def get_serializer_class(self):
        if self.action == 'list':
            return EmailNoticeListSerializer
        return EmailNoticeSerializer

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().exclude(project__issue_project__status='9')
        if not _is_privileged(user):
            accessible_projects = get_accessible_project_ids(user, 'notice.read')
            queryset = queryset.filter(project_id__in=accessible_projects)

        if self.action != 'list':
            queryset = queryset.prefetch_related(
                Prefetch('send_logs', queryset=EmailSendLog.objects.select_related('contractor'))
            )
        return queryset

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve', 'recipients'):
            return 'notice.read'
        return 'notice.create'

    @staticmethod
    def _empty_recipients_response():
        return Response({
            'total_contractors': 0,
            'registered_count': 0,
            'unregistered_count': 0,
            'recipients': [],
            'unregistered_contractors': [],
        }, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='recipients')
    def recipients(self, request):
        """이메일 발송 대상자 목록 및 등록/미등록 집계 통계"""
        project_id = request.query_params.get('project')
        if not project_id:
            return Response({'error': 'project 파라미터가 필요합니다.'}, status=status.HTTP_400_BAD_REQUEST)

        p_int = _parse_int_param(project_id)
        if p_int is None or p_int < 1:
            return self._empty_recipients_response()

        proj = Project.objects.select_related('issue_project').filter(pk=p_int).first()
        if proj is None:
            return self._empty_recipients_response()
        if proj.issue_project and proj.issue_project.status == '9':
            return Response({'error': '잠금보관 상태의 프로젝트입니다.'}, status=status.HTTP_403_FORBIDDEN)
        if not _is_privileged(request.user):
            if p_int not in list(get_accessible_project_ids(request.user, 'notice.read')):
                return Response({'error': '해당 프로젝트에 대한 조회 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        order_group = request.query_params.get('order_group')
        building = request.query_params.get('building')

        base_filter = Q(
            contract__project_id=p_int,
            contract__is_active=True,
            is_active=True,
        )
        if order_group:
            og_int = _parse_int_param(order_group)
            if og_int is None:
                return self._empty_recipients_response()
            base_filter &= Q(contract__order_group_id=og_int)
        if building:
            b_int = _parse_int_param(building)
            if b_int is None:
                return self._empty_recipients_response()
            base_filter &= Q(contract__key_unit__houseunit__building_unit_id=b_int)

        contractors = Contractor.objects.filter(base_filter).select_related(
            'contract__key_unit__houseunit__building_unit',
            'contract__order_group',
            'contractorcontact',
        ).order_by(
            'contract__key_unit__houseunit__building_unit__name',
            'contract__key_unit__houseunit__name',
            'name',
        )

        registered_list = []
        unregistered_list = []

        for c in contractors:
            email = ''
            if hasattr(c, 'contractorcontact') and c.contractorcontact and c.contractorcontact.email:
                email = c.contractorcontact.email.strip()

            hu = getattr(getattr(c.contract, 'key_unit', None), 'houseunit', None)
            unit_info = f'{hu.building_unit.name} {hu.name}' if hu and hu.building_unit else ''

            item = {
                'contractor_id': c.pk,
                'name': c.name,
                'email': email,
                'unit_info': unit_info,
                'order_group_name': c.contract.order_group.name if c.contract.order_group else '',
                'has_email': bool(email),
            }

            if email:
                registered_list.append(item)
            else:
                unregistered_list.append(item)

        return Response({
            'total_contractors': len(registered_list) + len(unregistered_list),
            'registered_count': len(registered_list),
            'unregistered_count': len(unregistered_list),
            'recipients': registered_list,
            'unregistered_contractors': unregistered_list,
        }, status=status.HTTP_200_OK)

    @action(detail=False, methods=['post'], url_path='send-email')
    def send_email(self, request):
        """이메일 발송 생성 및 Celery 비동기 태스크 인큐 (원자적 생성 + 커밋 후 실행)"""
        if not isinstance(request.data, dict):
            return Response({'error': '올바른 요청 본문 형식이 아닙니다.'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = EmailSendRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        project_id = data['project']
        if project_id < 1 or project_id > _MAX_INT32:
            return Response({'error': '유효하지 않은 프로젝트 ID입니다.'}, status=status.HTTP_400_BAD_REQUEST)

        proj = Project.objects.select_related('issue_project').filter(pk=project_id).first()
        if proj is None:
            return Response({'error': '존재하지 않는 프로젝트입니다.'}, status=status.HTTP_400_BAD_REQUEST)

        ws_status = getattr(proj.issue_project, 'status', None) if proj.issue_project else None
        if ws_status in ('2', '9'):
            return Response({'error': '잠금 또는 닫힘 상태의 프로젝트에서는 발송할 수 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        if not _is_privileged(request.user):
            accessible_projects = list(get_accessible_project_ids(request.user, 'notice.create'))
            if project_id not in accessible_projects:
                return Response({'error': '해당 프로젝트에 대한 권한이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        custom_key_provided = 'custom_recipients' in request.data and request.data.get('custom_recipients') is not None
        contractor_ids_key_provided = 'contractor_ids' in request.data and request.data.get('contractor_ids') is not None

        custom_recipients = data.get('custom_recipients') or []
        contractor_ids = data.get('contractor_ids') or []

        if custom_key_provided and not custom_recipients:
            return Response({'error': '수동 수신자 목록(custom_recipients)이 비어 있습니다.'}, status=status.HTTP_400_BAD_REQUEST)
        if contractor_ids_key_provided and not contractor_ids:
            return Response({'error': '선택된 계약자 목록(contractor_ids)이 비어 있습니다.'}, status=status.HTTP_400_BAD_REQUEST)

        valid_recipients = []
        seen_emails = set()

        if custom_key_provided:
            contractor_id_map = {}
            c_ids = [r['contractor_id'] for r in custom_recipients if r.get('contractor_id')]
            if c_ids:
                for c in Contractor.objects.filter(
                    id__in=c_ids,
                    contract__project_id=project_id,
                    contract__is_active=True,
                    is_active=True,
                ):
                    contractor_id_map[c.id] = c

            for r in custom_recipients:
                email = (r.get('email') or '').strip()
                name = (r.get('name') or '').strip()
                if not email or not name:
                    continue
                email_key = email.lower()
                if email_key in seen_emails:
                    continue
                seen_emails.add(email_key)
                c_obj = contractor_id_map.get(r.get('contractor_id'))
                valid_recipients.append({
                    'contractor': c_obj,
                    'name': name,
                    'email': email,
                    'unit_info': (r.get('unit_info') or '')[:50],
                })
        else:
            base_filter = Q(
                contract__project_id=project_id,
                contract__is_active=True,
                is_active=True,
            )
            if data.get('order_group'):
                base_filter &= Q(contract__order_group_id=data['order_group'])
            if data.get('building'):
                base_filter &= Q(contract__key_unit__houseunit__building_unit_id=data['building'])
            if contractor_ids:
                base_filter &= Q(id__in=contractor_ids)

            contractors = Contractor.objects.filter(base_filter).select_related(
                'contract__key_unit__houseunit__building_unit',
                'contractorcontact',
            )
            for c in contractors:
                email = ''
                if hasattr(c, 'contractorcontact') and c.contractorcontact and c.contractorcontact.email:
                    email = c.contractorcontact.email.strip()
                if not email:
                    continue
                email_key = email.lower()
                if email_key in seen_emails:
                    continue
                seen_emails.add(email_key)
                hu = getattr(getattr(c.contract, 'key_unit', None), 'houseunit', None)
                unit_info = f'{hu.building_unit.name} {hu.name}' if hu and hu.building_unit else ''
                valid_recipients.append({
                    'contractor': c,
                    'name': c.name,
                    'email': email,
                    'unit_info': unit_info[:50],
                })

        if not valid_recipients:
            return Response({'error': '발송 가능한 이메일 수신자가 없습니다.'}, status=status.HTTP_400_BAD_REQUEST)

        sanitized_content = sanitize_email_html(data['content'])

        with transaction.atomic():
            notice = EmailNotice.objects.create(
                project_id=project_id,
                title=data['title'],
                content=sanitized_content,
                sender_name=data.get('sender_name', ''),
                sender_email=data.get('sender_email', ''),
                total_recipients=len(valid_recipients),
                status='pending',
                sent_by=request.user,
            )
            EmailSendLog.objects.bulk_create([
                EmailSendLog(
                    email_notice=notice,
                    contractor=item['contractor'],
                    recipient_name=item['name'],
                    recipient_email=item['email'],
                    unit_info=item['unit_info'],
                    status='pending',
                )
                for item in valid_recipients
            ])
            transaction.on_commit(lambda nid=notice.pk: send_mass_email_task.delay(nid))

        return Response({
            'detail': f'총 {len(valid_recipients)}명에게 이메일 발송이 접수되었습니다.',
            'notice_id': notice.pk,
            'total_recipients': len(valid_recipients),
        }, status=status.HTTP_201_CREATED)
