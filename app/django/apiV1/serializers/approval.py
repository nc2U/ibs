import logging
from drf_spectacular.utils import extend_schema_serializer
from rest_framework import serializers
from approval.models import (
    DocCategory, DocumentType, ApprovalPolicyRule,
    RouteTemplate, ApprovalDocument, ApprovalStep, ApprovalAction, ApprovalDelegation, ApprovalAttachment
)
from django.contrib.auth import get_user_model
from company.models import StaffAssignment
import json

User = get_user_model()
logger = logging.getLogger(__name__)
MAX_APPROVAL_FILE_SIZE = 50 * 1024 * 1024  # 50MB


@extend_schema_serializer(component_name='ApprovalSimpleUser')
class SimpleUserSerializer(serializers.ModelSerializer):
    full_name = serializers.SerializerMethodField()
    sign_image = serializers.SerializerMethodField()
    sign_type = serializers.SerializerMethodField()

    def get_full_name(self, obj) -> str:
        # Profile.name 우선, 없으면 username 반환
        try:
            return obj.profile.name or obj.username
        except Exception:
            return obj.username

    def get_sign_image(self, obj) -> str | None:
        try:
            profile = getattr(obj, 'profile', None)
            if profile and profile.sign_image:
                return profile.sign_image.url
        except Exception:
            pass
        return None

    def get_sign_type(self, obj) -> str:
        try:
            profile = getattr(obj, 'profile', None)
            if profile:
                return profile.sign_type
        except Exception:
            pass
        return 'STAMP'

    class Meta:
        model = User
        fields = ('id', 'username', 'full_name', 'sign_image', 'sign_type')


class ApprovalDelegationSerializer(serializers.ModelSerializer):
    """결재 권한 위임 (대결) Serializer"""
    delegator = SimpleUserSerializer(read_only=True)
    delegator_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(), source='delegator', write_only=True, required=False
    )
    delegatee = SimpleUserSerializer(read_only=True)
    delegatee_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(), source='delegatee', write_only=True
    )
    is_valid_now = serializers.BooleanField(source='is_currently_valid', read_only=True)

    def validate(self, attrs):
        start_date = attrs.get('start_date', self.instance.start_date if self.instance else None)
        end_date = attrs.get('end_date', self.instance.end_date if self.instance else None)
        if start_date and end_date and start_date > end_date:
            raise serializers.ValidationError({'end_date': '위임 종료일은 시작일 이후여야 합니다.'})

        request = self.context.get('request')
        delegator = attrs.get('delegator') or (self.instance.delegator if self.instance else (request.user if request else None))
        delegatee = attrs.get('delegatee') or (self.instance.delegatee if self.instance else None)
        if delegator and delegatee and delegator == delegatee:
            raise serializers.ValidationError({'delegatee': '본인에게 결재 권한을 위임할 수 없습니다.'})

        return attrs

    class Meta:
        model = ApprovalDelegation
        fields = (
            'id', 'delegator', 'delegator_id', 'delegatee', 'delegatee_id',
            'start_date', 'end_date', 'reason', 'is_active', 'is_valid_now',
            'created_at', 'updated_at'
        )
        read_only_fields = ('created_at', 'updated_at')


class DocCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = DocCategory
        fields = ('id', 'name', 'code', 'description', 'order', 'is_active')


class ApprovalPolicyRuleSerializer(serializers.ModelSerializer):
    final_approval_duty_name = serializers.CharField(source='final_approval_duty.name', read_only=True)

    class Meta:
        model = ApprovalPolicyRule
        fields = ('id', 'name', 'min_amount', 'max_amount',
                  'final_approval_duty', 'final_approval_duty_name', 'final_dept_level', 'priority')


class RouteTemplateSerializer(serializers.ModelSerializer):
    approvers = SimpleUserSerializer(many=True, read_only=True)
    approver_ids = serializers.PrimaryKeyRelatedField(
        many=True, queryset=User.objects.all(),
        source='approvers', write_only=True
    )

    class Meta:
        model = RouteTemplate
        fields = ('id', 'step_order', 'role_label', 'approvers', 'approver_ids', 'condition')


class DocumentTypeSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source='category.name', read_only=True)
    target_doc_category_name = serializers.CharField(source='target_doc_category.name', read_only=True, allow_null=True)
    route_templates = RouteTemplateSerializer(many=True, read_only=True)
    policy_rules = ApprovalPolicyRuleSerializer(many=True, read_only=True)
    route_type_desc = serializers.CharField(source='get_route_type_display', read_only=True)
    default_security_level_desc = serializers.CharField(source='get_default_security_level_display', read_only=True)
    final_approval_duty_name = serializers.CharField(source='final_approval_duty.name', read_only=True)

    class Meta:
        model = DocumentType
        fields = ('id', 'category', 'category_name', 'target_doc_category', 'target_doc_category_name',
                  'name', 'code', 'description',
                  'form_template_key', 'default_security_level', 'default_security_level_desc',
                  'route_type', 'route_type_desc',
                  'final_approval_duty', 'final_approval_duty_name', 'final_dept_level',
                  'policy_rules', 'allowed_departments', 'allowed_duties', 'allowed_positions',
                  'is_active', 'route_templates')


class ApprovalActionSerializer(serializers.ModelSerializer):
    approver = SimpleUserSerializer(read_only=True)
    delegated_from = SimpleUserSerializer(read_only=True)

    class Meta:
        model = ApprovalAction
        fields = ('id', 'approver', 'is_delegated', 'delegated_from', 'action', 'comment', 'acted_at')
        read_only_fields = ('approver', 'is_delegated', 'delegated_from', 'acted_at')


class ApprovalAttachmentSerializer(serializers.ModelSerializer):
    file_url = serializers.SerializerMethodField()
    creator_name = serializers.CharField(source='creator.profile.name', read_only=True, default='')

    def get_file_url(self, obj):
        if obj.file:
            request = self.context.get('request')
            return request.build_absolute_uri(obj.file.url) if request else obj.file.url
        return None

    def validate_file(self, value):
        if value and getattr(value, 'size', 0) > MAX_APPROVAL_FILE_SIZE:
            raise serializers.ValidationError('첨부파일 크기는 최대 50MB를 초과할 수 없습니다.')
        return value

    class Meta:
        model = ApprovalAttachment
        fields = ('id', 'document', 'file', 'file_url', 'file_name', 'file_type', 'file_size',
                  'creator', 'creator_name', 'created_at')
        read_only_fields = ('file_name', 'file_type', 'file_size', 'creator', 'created_at')


class ApprovalStepSerializer(serializers.ModelSerializer):
    approvers = SimpleUserSerializer(many=True, read_only=True)
    actions = ApprovalActionSerializer(many=True, read_only=True)

    class Meta:
        model = ApprovalStep
        fields = ('id', 'step_order', 'role_label', 'approvers', 'condition', 'status', 'actions')


def _get_doc_drafter_name(obj) -> str:
    if obj.drafter:
        profile = getattr(obj.drafter, 'profile', None)
        if profile and profile.name:
            return profile.name
        return obj.drafter.username
    return ''


def _get_doc_assignment_desc(obj) -> str:
    if obj.drafter_assignment:
        dept = obj.drafter_assignment.department.name if obj.drafter_assignment.department else ''
        duty = obj.drafter_assignment.duty.name if obj.drafter_assignment.duty else (
            obj.drafter_assignment.staff.position.name if obj.drafter_assignment.staff and obj.drafter_assignment.staff.position else ''
        )
        return f'{dept} {duty}'.strip()
    return ''


def _get_doc_pdf_url(obj, context) -> str | None:
    if hasattr(obj, 'pdf_file') and obj.pdf_file and obj.pdf_file.name:
        request = context.get('request')
        return request.build_absolute_uri(obj.pdf_file.url) if request else obj.pdf_file.url
    # PDF가 아직 없는 경우 null 반환 (동기 렌더링 제거: 목록 조회 시 타임아웃·과부하 위험)
    # PDF 생성은 최종 승인 시 generate_approval_pdf_task.delay()로 비동기 처리됨
    return None


class ApprovalDocumentListSerializer(serializers.ModelSerializer):
    drafter = SimpleUserSerializer(read_only=True)
    drafter_name = serializers.SerializerMethodField()
    category_name = serializers.CharField(source='doc_type.category.name', read_only=True, allow_null=True)
    doc_type_name = serializers.CharField(source='doc_type.name', read_only=True)
    department_name = serializers.CharField(source='drafter_assignment.department.name', read_only=True, allow_null=True)
    drafter_assignment_desc = serializers.SerializerMethodField()
    status_desc = serializers.CharField(source='get_status_display', read_only=True)
    security_level_desc = serializers.CharField(source='get_security_level_display', read_only=True)
    attachment_count = serializers.SerializerMethodField()
    observer_count = serializers.SerializerMethodField()
    pdf_url = serializers.SerializerMethodField()

    def get_attachment_count(self, obj):
        if hasattr(obj, 'attachment_count'):
            return obj.attachment_count
        return obj.attachments.count()

    def get_observer_count(self, obj):
        if hasattr(obj, 'observer_count'):
            return obj.observer_count
        return obj.observers.count()

    def get_drafter_name(self, obj):
        return _get_doc_drafter_name(obj)

    def get_drafter_assignment_desc(self, obj):
        return _get_doc_assignment_desc(obj)

    def get_pdf_url(self, obj):
        return _get_doc_pdf_url(obj, self.context)

    class Meta:
        model = ApprovalDocument
        fields = ('id', 'doc_number', 'title', 'doc_type', 'doc_type_name', 'category_name', 'drafter',
                  'drafter_name', 'drafter_assignment', 'department_name', 'drafter_assignment_desc',
                  'attachment_count', 'observer_count', 'security_level', 'security_level_desc',
                  'status', 'status_desc', 'current_step', 'related_inbound_letter', 'pdf_url',
                  'created_at', 'submitted_at', 'completed_at')


class ApprovalDocumentSerializer(serializers.ModelSerializer):
    drafter = SimpleUserSerializer(read_only=True)
    drafter_name = serializers.SerializerMethodField()
    category_name = serializers.CharField(source='doc_type.category.name', read_only=True, allow_null=True)
    doc_type_name = serializers.CharField(source='doc_type.name', read_only=True)
    department_name = serializers.CharField(source='drafter_assignment.department.name', read_only=True, allow_null=True)
    status_desc = serializers.CharField(source='get_status_display', read_only=True)
    security_level_desc = serializers.CharField(source='get_security_level_display', read_only=True)
    doc_type_detail = DocumentTypeSerializer(source='doc_type', read_only=True)
    steps = ApprovalStepSerializer(many=True, read_only=True)
    attachments = ApprovalAttachmentSerializer(many=True, read_only=True)
    observers = SimpleUserSerializer(many=True, read_only=True)
    observer_ids = serializers.PrimaryKeyRelatedField(
        many=True, queryset=User.objects.all(), source='observers', required=False, write_only=True
    )
    drafter_assignment_desc = serializers.SerializerMethodField()
    content = serializers.DictField(required=False, default=dict)
    pdf_url = serializers.SerializerMethodField()
    related_inbound_letter_detail = serializers.SerializerMethodField(read_only=True)

    def get_related_inbound_letter_detail(self, obj):
        if obj.related_inbound_letter:
            return {
                'pk': obj.related_inbound_letter.pk,
                'receipt_number': obj.related_inbound_letter.receipt_number,
                'document_number': obj.related_inbound_letter.document_number,
                'title': obj.related_inbound_letter.title,
                'sender_name': obj.related_inbound_letter.sender_name,
                'status': obj.related_inbound_letter.status,
                'status_desc': obj.related_inbound_letter.get_status_display(),
            }
        return None

    def get_drafter_name(self, obj):
        return _get_doc_drafter_name(obj)

    def get_drafter_assignment_desc(self, obj):
        return _get_doc_assignment_desc(obj)

    def get_pdf_url(self, obj):
        return _get_doc_pdf_url(obj, self.context)

    def to_internal_value(self, data):
        # multipart/form-data 요청 시 Django QueryDict가 전달되면 DRF의 DictField가
        # HTML form input으로 인식하여 content 필드를 빈 딕셔너리로 초기화하는 문제가 발생함.
        # 따라서 QueryDict인 경우 일반 Python dict로 정규화(flatten)하여 전달함.
        if hasattr(data, 'lists'):
            mutable_data = {}
            for k, v in data.lists():
                if k in ('observer_ids', 'observers'):
                    mutable_data[k] = v
                elif len(v) == 1:
                    mutable_data[k] = v[0]
                else:
                    mutable_data[k] = v
        else:
            mutable_data = data.copy() if hasattr(data, 'copy') else dict(data)

        if 'content' in mutable_data:
            content_val = mutable_data.get('content')
            if isinstance(content_val, (list, tuple)):
                content_val = content_val[0] if content_val else '{}'
            if content_val is None:
                mutable_data['content'] = {}
            elif isinstance(content_val, str):
                content_val = content_val.strip()
                if not content_val:
                    mutable_data['content'] = {}
                else:
                    try:
                        parsed_content = json.loads(content_val)
                    except Exception as e:
                        logger.warning(f'Failed to parse approval content JSON: {e}, val={content_val[:100]}')
                        raise serializers.ValidationError({'content': '결재 내용(JSON) 형식이 올바르지 않습니다.'})
                    if not isinstance(parsed_content, dict):
                        raise serializers.ValidationError({'content': '결재 내용(JSON)은 객체 형식이어야 합니다.'})
                    mutable_data['content'] = parsed_content
            elif isinstance(content_val, dict):
                mutable_data['content'] = content_val

        # observer_ids가 문자열/JSON 또는 multipart-formdata로 넘어온 경우 처리
        observer_val = mutable_data.get('observer_ids')
        if isinstance(observer_val, str):
            try:
                parsed = json.loads(observer_val)
                if isinstance(parsed, list):
                    mutable_data['observer_ids'] = parsed
            except Exception:
                pass
        elif isinstance(observer_val, list):
            if len(observer_val) == 1 and isinstance(observer_val[0], str):
                s = observer_val[0].strip()
                if s.startswith('['):
                    try:
                        parsed = json.loads(s)
                        if isinstance(parsed, list):
                            mutable_data['observer_ids'] = parsed
                    except Exception:
                        pass

        return super().to_internal_value(mutable_data)

    def validate(self, attrs):
        request = self.context.get('request')
        user = request.user if request else None

        assignment = attrs.get('drafter_assignment') or (
            self.instance.drafter_assignment if self.instance else None
        )
        doc_type = attrs.get('doc_type') or (
            self.instance.doc_type if self.instance else None
        )

        # 기안자의 보직(drafter_assignment) 소유권 및 존재 여부 검증
        if user:
            if not self.instance and not assignment:
                assignment = StaffAssignment.objects.filter(
                    staff__user=user, is_primary=True
                ).first() or StaffAssignment.objects.filter(
                    staff__user=user
                ).first()
                if assignment:
                    attrs['drafter_assignment'] = assignment
                else:
                    raise serializers.ValidationError(
                        {'drafter_assignment': '임직원(Staff) 보직 정보가 등록되지 않은 사용자는 전자결재 문서를 기안할 수 없습니다.'}
                    )

            if assignment and not user.is_superuser:
                expected_user_id = self.instance.drafter_id if self.instance else user.id
                if assignment.staff.user_id != expected_user_id:
                    raise serializers.ValidationError(
                        {'drafter_assignment': '본인의 임직원 보직 정보만 기안 보직으로 지정할 수 있습니다.'}
                    )

            if doc_type:
                if not doc_type.is_active and (not self.instance or self.instance.doc_type_id != doc_type.id):
                    raise serializers.ValidationError(
                        {'doc_type': '비활성화된 결재 서식은 기안할 수 없습니다.'}
                    )
                if assignment and not user.is_superuser:
                    if doc_type.allowed_departments.exists() and (
                        not assignment.department_id
                        or not doc_type.allowed_departments.filter(pk=assignment.department_id).exists()
                    ):
                        raise serializers.ValidationError(
                            {'doc_type': '소속 부서에서 기안할 수 없는 결재 서식입니다.'}
                        )
                    if doc_type.allowed_duties.exists() and (
                        not assignment.duty_id
                        or not doc_type.allowed_duties.filter(pk=assignment.duty_id).exists()
                    ):
                        raise serializers.ValidationError(
                            {'doc_type': '현재 직책에서 기안할 수 없는 결재 서식입니다.'}
                        )
                    staff_position_id = assignment.staff.position_id if assignment.staff else None
                    if doc_type.allowed_positions.exists() and (
                        not staff_position_id
                        or not doc_type.allowed_positions.filter(pk=staff_position_id).exists()
                    ):
                        raise serializers.ValidationError(
                            {'doc_type': '현재 직급에서 기안할 수 없는 결재 서식입니다.'}
                        )

            # 첨부파일 크기 제한 검증 (대표 첨부 + 다중 첨부)
            attachment_file = attrs.get('attachment')
            if attachment_file and getattr(attachment_file, 'size', 0) > MAX_APPROVAL_FILE_SIZE:
                raise serializers.ValidationError({'attachment': '첨부파일 크기는 최대 50MB를 초과할 수 없습니다.'})
            if request and request.FILES:
                extra_files = request.FILES.getlist('files') or request.FILES.getlist('attachments')
                for f in extra_files:
                    if getattr(f, 'size', 0) > MAX_APPROVAL_FILE_SIZE:
                        raise serializers.ValidationError({'files': '첨부파일 크기는 최대 50MB를 초과할 수 없습니다.'})

            # 연동 공문(수신공문/발송공문) 회사 일치 및 타 문서 중복 연결 방지 (IDOR 차단)
            drafter_company_id = (
                assignment.company_id if assignment and assignment.company_id
                else getattr(getattr(user, 'staff', None), 'company_id', None)
            )
            current_doc_id = self.instance.pk if self.instance else None

            inbound = attrs.get('related_inbound_letter')
            if inbound:
                if not user.is_superuser and (not drafter_company_id or inbound.company_id != drafter_company_id):
                    raise serializers.ValidationError(
                        {'related_inbound_letter': '타 회사의 수신공문을 결재 문서에 연결할 수 없습니다.'}
                    )
                if inbound.approval_document_id and inbound.approval_document_id != current_doc_id:
                    raise serializers.ValidationError(
                        {'related_inbound_letter': '이미 다른 결재 문서에 연결된 수신공문입니다.'}
                    )

            content_data = attrs.get('content')
            if isinstance(content_data, dict) and content_data.get('official_letter_id') not in (None, ''):
                try:
                    ol_id = int(content_data.get('official_letter_id'))
                except (ValueError, TypeError):
                    raise serializers.ValidationError({'content': '잘못된 연동 공문 ID 형식입니다.'})
                from docs.models import OfficialLetter
                ol = OfficialLetter.objects.filter(pk=ol_id).first()
                if not ol:
                    raise serializers.ValidationError({'content': '연결하려는 공문을 찾을 수 없습니다.'})
                if not user.is_superuser and (not drafter_company_id or ol.company_id != drafter_company_id):
                    raise serializers.ValidationError({'content': '타 회사의 공문을 결재 문서에 연결할 수 없습니다.'})
                if ol.approval_document_id and ol.approval_document_id != current_doc_id:
                    raise serializers.ValidationError({'content': '이미 다른 결재 문서에 연결된 공문입니다.'})
        return attrs

    def create(self, validated_data):
        request = self.context.get('request')
        observers_data = validated_data.pop('observers', None)
        document = super().create(validated_data)

        if observers_data is not None:
            document.observers.set(observers_data)

        # 다중 첨부파일 업로드 처리
        if request and request.FILES:
            files = request.FILES.getlist('files') or request.FILES.getlist('attachments')
            for f in files:
                ApprovalAttachment.objects.create(
                    document=document,
                    file=f,
                    creator=request.user if request.user.is_authenticated else None,
                )
        return document

    def update(self, instance, validated_data):
        request = self.context.get('request')
        observers_data = validated_data.pop('observers', None)
        document = super().update(instance, validated_data)

        if observers_data is not None:
            document.observers.set(observers_data)

        # 다중 첨부파일 추가 업로드 처리
        if request and request.FILES:
            files = request.FILES.getlist('files') or request.FILES.getlist('attachments')
            for f in files:
                ApprovalAttachment.objects.create(
                    document=document,
                    file=f,
                    creator=request.user if request.user.is_authenticated else None,
                )
        return document

    class Meta:
        model = ApprovalDocument
        fields = ('id', 'doc_number', 'title', 'doc_type', 'doc_type_name', 'category_name',
                  'doc_type_detail', 'content', 'attachment', 'attachments', 'observers', 'observer_ids',
                  'drafter', 'drafter_name', 'drafter_assignment', 'department_name', 'drafter_assignment_desc',
                  'workspace', 'related_inbound_letter', 'related_inbound_letter_detail',
                  'security_level', 'security_level_desc',
                  'status', 'status_desc', 'current_step', 'content_hash',
                  'pdf_url', 'created_at', 'submitted_at', 'completed_at',
                  'steps')
        read_only_fields = ('doc_number', 'drafter', 'status', 'current_step',
                            'content_hash', 'pdf_url', 'submitted_at', 'completed_at', 'steps')


class RoutePreviewStepSerializer(serializers.Serializer):
    step_order = serializers.IntegerField()
    role_label = serializers.CharField()
    approvers = SimpleUserSerializer(many=True)
    condition = serializers.CharField()


class ApprovalActionCreateSerializer(serializers.Serializer):
    """결재 행동 요청 (승인/반려/의견)"""
    action = serializers.ChoiceField(choices=ApprovalAction.ACTION_CHOICES)
    comment = serializers.CharField(required=False, allow_blank=True, default='')
