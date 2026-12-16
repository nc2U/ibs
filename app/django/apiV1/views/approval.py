import logging
from django.db import transaction
from django.db.models import Q, Count
from django.utils import timezone
from django_filters.rest_framework import FilterSet, CharFilter, NumberFilter, DateFilter
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.response import Response

from apiV1.pagination import PageNumberPaginationOneThousand
from apiV1.permissions.auth_perms import permissions
from apiV1.serializers.approval import (
    DocCategorySerializer, DocumentTypeSerializer, ApprovalDocumentSerializer,
    ApprovalDocumentListSerializer, ApprovalActionCreateSerializer,
    ApprovalAttachmentSerializer, RoutePreviewStepSerializer,
    ApprovalDelegationSerializer,
)
from apiV1.serializers.company import StaffAssignmentSerializer
from approval.models import (
    DocCategory, DocumentType, ApprovalDocument, ApprovalStep, ApprovalAction, ApprovalDelegation, ApprovalAttachment
)
from approval.services import (
    build_dynamic_approval_route,
    check_drafter_auto_approval,
    submit_document,
    finalize_approval,
    cancel_leave_approval,
)
from approval.tasks import notify_approvers_task, notify_drafter_task, notify_cancel_task, generate_approval_pdf_task
from company.models import Staff, StaffAssignment

logger = logging.getLogger(__name__)


def _safe_int_pk(val):
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (ValueError, TypeError):
        return None


def _schedule_after_commit(task, *args):
    """DB 트랜잭션 커밋 완료 후 Celery 태스크 발행 (미커밋 조회/유실 방지)"""
    def _dispatch():
        try:
            task.delay(*args)
        except Exception:
            try:
                task(*args)
            except Exception:
                pass

    transaction.on_commit(_dispatch)


def _get_user_company_ids(user) -> set[int]:
    """사용자가 소속된 회사 ID 집합 반환 (보직·Staff·본사 워크스페이스 기준)"""
    company_ids = set(
        StaffAssignment.objects.filter(
            staff__user=user, company_id__isnull=False
        ).values_list('company_id', flat=True)
    )
    staff = getattr(user, 'staff', None)
    if staff and getattr(staff, 'company_id', None):
        company_ids.add(staff.company_id)
    if not company_ids:
        from work.models.project import IssueProject
        company_ids.update(
            IssueProject.objects.filter(
                type='1', members__user=user, company_id__isnull=False
            ).values_list('company_id', flat=True)
        )
    return company_ids


def _get_explicit_drafter_company_id(document: ApprovalDocument):
    assignment = getattr(document, 'drafter_assignment', None)
    if assignment and getattr(assignment, 'company_id', None):
        return assignment.company_id
    drafter = getattr(document, 'drafter', None)
    staff = getattr(drafter, 'staff', None) if drafter else None
    return getattr(staff, 'company_id', None) if staff else None


def _get_authorized_official_letter(document: ApprovalDocument, official_letter_id: int | None):
    """결재 문서와 동일 회사이고 타 문서에 미연결된 공문만 반환 (IDOR 차단)"""
    if not official_letter_id:
        return None
    from docs.models import OfficialLetter
    letter = OfficialLetter.objects.select_related(
        'seal__final_approval_duty', 'seal__route_template__doc_type'
    ).filter(pk=official_letter_id).first()
    if not letter:
        return None
    is_super = bool(getattr(getattr(document, 'drafter', None), 'is_superuser', False))
    if not is_super:
        drafter_company_id = _get_explicit_drafter_company_id(document)
        if not drafter_company_id or letter.company_id != drafter_company_id:
            return None
    if letter.approval_document_id and letter.approval_document_id != document.pk:
        return None
    return letter


def _is_authorized_inbound_letter(document: ApprovalDocument, inbound, user=None) -> bool:
    """수신공문 연동 시 회사 일치 및 타 문서 중복 연결 방지"""
    if not inbound:
        return False
    if inbound.approval_document_id and inbound.approval_document_id != document.pk:
        return False
    is_super = bool((user and user.is_superuser) or getattr(getattr(document, 'drafter', None), 'is_superuser', False))
    if is_super:
        return True
    drafter_company_id = _get_explicit_drafter_company_id(document)
    if not drafter_company_id or inbound.company_id != drafter_company_id:
        return False
    return True


def get_active_delegator_ids(user):
    """현재 날짜 기준으로 해당 사용자에게 결재 권한을 위임한 위임자(원 결재자) ID 목록"""
    today = timezone.localdate()
    return list(ApprovalDelegation.objects.filter(
        delegatee=user,
        is_active=True,
        start_date__lte=today,
        end_date__gte=today,
    ).values_list('delegator_id', flat=True))


class ApprovalDelegationViewSet(viewsets.ModelViewSet):
    """결재 권한 위임 (부재 및 대결 설정) ViewSet"""
    serializer_class = ApprovalDelegationSerializer
    permission_classes = (permissions.IsAuthenticated,)
    pagination_class = PageNumberPaginationOneThousand

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return ApprovalDelegation.objects.none()
        user = self.request.user
        if user.is_superuser:
            return ApprovalDelegation.objects.all().select_related('delegator__profile', 'delegatee__profile')
        # 내가 위임했거나(delegator) 위임받은(delegatee) 내역 조회
        return ApprovalDelegation.objects.filter(
            Q(delegator=user) | Q(delegatee=user)
        ).select_related('delegator__profile', 'delegatee__profile')

    def perform_create(self, serializer):
        # 슈퍼유저가 명시적으로 다른 delegator를 지정한 경우를 제외하고는 항상 요청 유저를 delegator로 설정
        if not self.request.user.is_superuser or 'delegator' not in serializer.validated_data:
            serializer.save(delegator=self.request.user)
        else:
            serializer.save()

    def perform_update(self, serializer):
        instance = serializer.instance
        user = self.request.user
        if not user.is_superuser and instance.delegator != user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('위임자 본인만 결재 위임 설정을 수정할 수 있습니다.')
        # 일반 사용자가 PATCH로 delegator를 타인으로 변조하지 못하도록 고정
        if not user.is_superuser:
            serializer.save(delegator=instance.delegator)
        else:
            serializer.save()

    def perform_destroy(self, instance):
        user = self.request.user
        if not user.is_superuser and instance.delegator != user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('위임자 본인만 결재 위임을 취소할 수 있습니다.')
        instance.delete()


class DocCategoryViewSet(viewsets.ReadOnlyModelViewSet):
    """결재 문서 카테고리 조회"""
    queryset = DocCategory.objects.filter(is_active=True).order_by('order', 'id')
    serializer_class = DocCategorySerializer
    permission_classes = (permissions.IsAuthenticated,)
    pagination_class = PageNumberPaginationOneThousand


class DocumentTypeFilter(FilterSet):
    category = CharFilter(field_name='category__code', lookup_expr='exact')
    category_id = CharFilter(field_name='category__id', lookup_expr='exact')

    class Meta:
        model = DocumentType
        fields = ('category', 'category_id', 'is_active')


class DocumentTypeViewSet(viewsets.ReadOnlyModelViewSet):
    """결재 문서 유형 조회 (관리자 등록, 일반 사용자 읽기 전용)"""
    queryset = DocumentType.objects.filter(is_active=True).select_related(
        'category', 'final_approval_duty'
    ).prefetch_related(
        'policy_rules__final_approval_duty',
        'route_templates__approvers',
        'allowed_departments', 'allowed_duties', 'allowed_positions'
    )
    serializer_class = DocumentTypeSerializer
    permission_classes = (permissions.IsAuthenticated,)
    pagination_class = PageNumberPaginationOneThousand
    filterset_class = DocumentTypeFilter

    @action(detail=False, methods=['get'])
    def for_draft(self, request):
        """현재 사용자의 보직(소속 부서/직책)에 따라 기안 가능한 문서 유형만 필터링하여 반환"""
        assignment_id = request.query_params.get('assignment')
        user = request.user

        assignment = None
        if assignment_id:
            qs_assign = StaffAssignment.objects.filter(pk=assignment_id)
            if not user.is_superuser:
                qs_assign = qs_assign.filter(staff__user=user)
            assignment = qs_assign.select_related('staff__position', 'department', 'duty').first()
        if not assignment:
            assignment = StaffAssignment.objects.filter(
                staff__user=user, is_primary=True
            ).select_related('staff__position', 'department', 'duty').first() or \
                         StaffAssignment.objects.filter(
                             staff__user=user
                         ).select_related('staff__position', 'department', 'duty').first()

        qs = self.get_queryset()

        if assignment:
            dept = assignment.department
            duty = assignment.duty
            pos = assignment.staff.position if assignment.staff else None

            # prefetch_related 캐시를 활용한 Python set 비교로 N+1 쿼리 방지
            # (.exists()/.filter() 호출은 prefetch 캐시를 우회하여 DB 쿼리를 재발생시킴)
            dept_pk = dept.pk if dept else None
            duty_pk = duty.pk if duty else None
            pos_pk = pos.pk if pos else None

            available_types = []
            for dt in qs:
                allowed_dept_pks = {d.pk for d in dt.allowed_departments.all()}
                allowed_duty_pks = {d.pk for d in dt.allowed_duties.all()}
                allowed_pos_pks = {d.pk for d in dt.allowed_positions.all()}

                dept_allowed = not allowed_dept_pks or (dept_pk is not None and dept_pk in allowed_dept_pks)
                duty_allowed = not allowed_duty_pks or (duty_pk is not None and duty_pk in allowed_duty_pks)
                pos_allowed = not allowed_pos_pks or (pos_pk is not None and pos_pk in allowed_pos_pks)

                if dept_allowed and duty_allowed and pos_allowed:
                    available_types.append(dt)

            serializer = self.get_serializer(available_types, many=True)
            return Response(serializer.data)

        # 보직이 없는 경우 전사 공통(제한 없는) 문서만 반환 (prefetch 캐시 활용)
        common_types = [
            dt for dt in qs
            if not dt.allowed_departments.all() and not dt.allowed_duties.all() and not dt.allowed_positions.all()
        ]
        serializer = self.get_serializer(common_types, many=True)
        return Response(serializer.data)


class ApprovalDocumentFilter(FilterSet):
    category = NumberFilter(field_name='doc_type__category')
    doc_type = NumberFilter(field_name='doc_type')
    doc_type_code = CharFilter(field_name='doc_type__code', lookup_expr='exact')
    status = CharFilter(field_name='status', lookup_expr='exact')
    security_level = CharFilter(field_name='security_level', lookup_expr='exact')
    department = NumberFilter(field_name='drafter_assignment__department')
    drafter = CharFilter(field_name='drafter__username', lookup_expr='exact')
    drafter_name = CharFilter(field_name='drafter__profile__name', lookup_expr='icontains')
    start_date = DateFilter(field_name='created_at__date', lookup_expr='gte')
    end_date = DateFilter(field_name='created_at__date', lookup_expr='lte')
    search = CharFilter(method='filter_search')

    class Meta:
        model = ApprovalDocument
        fields = ('category', 'doc_type', 'doc_type_code', 'status', 'security_level', 'department',
                  'drafter', 'drafter_name', 'start_date', 'end_date', 'search')

    def filter_search(self, queryset, name, value):
        if not value:
            return queryset
        return queryset.filter(
            Q(title__icontains=value) |
            Q(doc_number__icontains=value) |
            Q(drafter__profile__name__icontains=value) |
            Q(drafter__username__icontains=value)
        )


class ApprovalDocumentViewSet(viewsets.ModelViewSet):
    """결재 문서 CRUD + 상신/결재 액션"""
    permission_classes = (permissions.IsAuthenticated,)
    parser_classes = (MultiPartParser, FormParser, JSONParser)
    filterset_class = ApprovalDocumentFilter

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return ApprovalDocument.objects.none()
        user = self.request.user
        is_list_action = self.action in (
            'list', 'my_pending', 'my_drafted', 'my_approved', 'my_observed', 'all_documents'
        )
        qs = ApprovalDocument.objects.select_related(
            'doc_type', 'doc_type__category', 'doc_type__target_doc_category', 'drafter', 'drafter__profile',
            'drafter_assignment__department', 'drafter_assignment__duty', 'drafter_assignment__staff__position',
            'workspace', 'related_inbound_letter'
        )
        if not is_list_action:
            qs = qs.prefetch_related(
                'attachments__creator__profile',
                'observers__profile',
                'steps__approvers__profile', 'steps__actions__approver__profile',
                'steps__actions__delegated_from__profile',
            )
        if not user.is_superuser:
            # 1. 직접 접근 권한: 기안자, 결재자(본인 또는 위임받은 대결자), 또는 참조자인 문서
            delegator_ids = get_active_delegator_ids(user)
            approver_q = Q(steps__approvers=user)
            if delegator_ids:
                approver_q |= Q(steps__approvers__in=delegator_ids)

            direct_access_q = Q(drafter=user) | approver_q | Q(observers=user)

            # 2. 3등급 (전사공개): 동일 회사 소속 구성원에게만 상신/완료된 문서 열람 허용 (다중 회사 격리)
            company_ids = _get_user_company_ids(user)
            if company_ids:
                company_scope_q = (
                    Q(drafter_assignment__company_id__in=company_ids) |
                    Q(drafter_assignment__isnull=True, drafter__staff__company_id__in=company_ids)
                )
                public_q = (
                    Q(security_level=ApprovalDocument.SECURITY_PUBLIC) &
                    ~Q(status=ApprovalDocument.STATUS_DRAFT) &
                    company_scope_q
                )
            else:
                public_q = Q(pk__in=[])

            # 3. 2등급 (부서공개): 기안자의 소속 부서와 동일한 부서 구성원 열람 허용
            dept_ids = list(
                StaffAssignment.objects.filter(staff__user=user, department__isnull=False).values_list('department_id', flat=True)
            )
            dept_q = Q()
            if dept_ids:
                dept_q = (
                    Q(security_level=ApprovalDocument.SECURITY_DEPT) &
                    Q(drafter_assignment__department_id__in=dept_ids) &
                    ~Q(status=ApprovalDocument.STATUS_DRAFT)
                )

            qs = qs.filter(direct_access_q | public_q | dept_q).distinct()

        if is_list_action:
            qs = qs.annotate(
                attachment_count=Count('attachments', distinct=True),
                observer_count=Count('observers', distinct=True)
            )

        return qs.order_by('-created_at', '-id')

    def get_serializer_class(self):
        if self.action == 'list':
            return ApprovalDocumentListSerializer
        return ApprovalDocumentSerializer

    def perform_create(self, serializer):
        user = self.request.user
        assignment = serializer.validated_data.get('drafter_assignment')
        if not assignment:
            # 주보직 자동 탐색
            assignment = StaffAssignment.objects.filter(
                staff__user=user, is_primary=True
            ).first() or StaffAssignment.objects.filter(
                staff__user=user
            ).first()

        doc = serializer.save(
            drafter=user,
            drafter_assignment=assignment,
            status=ApprovalDocument.STATUS_DRAFT
        )
        inbound = doc.related_inbound_letter
        inbound_id = _safe_int_pk((doc.content or {}).get('inbound_letter_id'))
        if not inbound and inbound_id:
            from docs.models import InboundLetter
            candidate_inbound = InboundLetter.objects.filter(pk=inbound_id).first()
            if candidate_inbound and _is_authorized_inbound_letter(doc, candidate_inbound, user=user):
                inbound = candidate_inbound
                doc.related_inbound_letter = inbound
                doc.save(update_fields=['related_inbound_letter'])
        if inbound and _is_authorized_inbound_letter(doc, inbound, user=user) and inbound.approval_document != doc:
            inbound.approval_document = doc
            inbound.save(update_fields=['approval_document'])

    def update(self, request, *args, **kwargs):
        """[C-2] 기안자 본인 및 수정 가능 상태 검증 (무단 변조 차단)"""
        instance = self.get_object()
        user = request.user
        if not user.is_superuser:
            if instance.drafter != user:
                return Response({'detail': '기안자 본인만 결재 문서를 수정할 수 있습니다.'}, status=status.HTTP_403_FORBIDDEN)
            if instance.status not in (ApprovalDocument.STATUS_DRAFT, ApprovalDocument.STATUS_REJECTED):
                return Response(
                    {'detail': '임시저장 또는 반려 상태의 문서만 수정할 수 있습니다.'},
                    status=status.HTTP_400_BAD_REQUEST
                )
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        """[C-2] 기안자 본인 및 수정 가능 상태 검증 (무단 변조 차단)"""
        instance = self.get_object()
        user = request.user
        if not user.is_superuser:
            if instance.drafter != user:
                return Response({'detail': '기안자 본인만 결재 문서를 수정할 수 있습니다.'}, status=status.HTTP_403_FORBIDDEN)
            if instance.status not in (ApprovalDocument.STATUS_DRAFT, ApprovalDocument.STATUS_REJECTED):
                return Response(
                    {'detail': '임시저장 또는 반려 상태의 문서만 수정할 수 있습니다.'},
                    status=status.HTTP_400_BAD_REQUEST
                )
        return super().partial_update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        """[C-2] 기안자 본인 및 삭제 가능 상태 검증 (무단 삭제 차단)"""
        instance = self.get_object()
        user = request.user
        if not user.is_superuser:
            if instance.drafter != user:
                return Response({'detail': '기안자 본인만 결재 문서를 삭제할 수 있습니다.'}, status=status.HTTP_403_FORBIDDEN)
            if instance.status not in (ApprovalDocument.STATUS_DRAFT, ApprovalDocument.STATUS_REJECTED):
                return Response(
                    {'detail': '임시저장 또는 반려 상태의 문서만 삭제할 수 있습니다.'},
                    status=status.HTTP_400_BAD_REQUEST
                )
        return super().destroy(request, *args, **kwargs)

    def perform_update(self, serializer):
        old_inbound = getattr(serializer.instance, 'related_inbound_letter', None) if serializer.instance else None
        doc = serializer.save()
        user = self.request.user
        inbound = doc.related_inbound_letter
        inbound_id = _safe_int_pk((doc.content or {}).get('inbound_letter_id'))
        if not inbound and inbound_id:
            from docs.models import InboundLetter
            candidate_inbound = InboundLetter.objects.filter(pk=inbound_id).first()
            if candidate_inbound and _is_authorized_inbound_letter(doc, candidate_inbound, user=user):
                inbound = candidate_inbound
                doc.related_inbound_letter = inbound
                doc.save(update_fields=['related_inbound_letter'])
        if old_inbound and old_inbound != inbound and old_inbound.approval_document_id == doc.pk:
            old_inbound.approval_document = None
            old_inbound.save(update_fields=['approval_document'])
        if inbound and _is_authorized_inbound_letter(doc, inbound, user=user) and inbound.approval_document != doc:
            inbound.approval_document = doc
            inbound.save(update_fields=['approval_document'])

    # ── GET /approval-document/my_assignments/ ───────────────
    @action(detail=False, methods=['get'])
    def my_assignments(self, request):
        """현재 로그인 사용자의 보직/겸직 목록 조회 (기안 폼 선택용)"""
        assignments = StaffAssignment.objects.filter(
            staff__user=request.user, staff__status='1'
        ).select_related('company', 'department', 'staff__position', 'duty')
        serializer = StaffAssignmentSerializer(assignments, many=True)
        return Response(serializer.data)

    # ── GET /approval-document/preview_route/ ────────────────
    @action(detail=False, methods=['get'])
    def preview_route(self, request):
        """문서 유형과 기안 보직 및 금액(amount)에 따른 결재선 실시간 미리보기"""
        doc_type_id = request.query_params.get('doc_type')
        assignment_id = request.query_params.get('assignment')
        amount = request.query_params.get('amount')

        if not doc_type_id:
            return Response({'detail': 'doc_type 파라미터가 필요합니다.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            doc_type = DocumentType.objects.prefetch_related(
                'policy_rules__final_approval_duty', 'route_templates__approvers'
            ).get(pk=doc_type_id)
        except DocumentType.DoesNotExist:
            return Response({'detail': '문서 유형을 찾을 수 없습니다.'}, status=status.HTTP_404_NOT_FOUND)

        assignment = None
        if assignment_id:
            assign_qs = StaffAssignment.objects.filter(pk=_safe_int_pk(assignment_id))
            if not request.user.is_superuser:
                assign_qs = assign_qs.filter(staff__user=request.user)
            assignment = assign_qs.select_related(
                'company', 'department', 'staff__position', 'duty'
            ).first()

        seal = None
        seal_id = _safe_int_pk(request.query_params.get('seal'))
        if seal_id:
            from company.models import CompanySeal
            seal_qs = CompanySeal.objects.select_related(
                'final_approval_duty', 'route_template__doc_type'
            ).filter(pk=seal_id, is_active=True)
            if not request.user.is_superuser:
                company_ids = _get_user_company_ids(request.user)
                if assignment and assignment.company_id:
                    seal_qs = seal_qs.filter(company_id=assignment.company_id)
                elif company_ids:
                    seal_qs = seal_qs.filter(company_id__in=company_ids)
                else:
                    seal_qs = seal_qs.none()
            seal = seal_qs.first()

        content = {'amount': amount} if amount else None
        steps_data = build_dynamic_approval_route(doc_type, request.user, assignment, content, seal=seal)
        serializer = RoutePreviewStepSerializer(steps_data, many=True)
        return Response(serializer.data)

    # ── POST /approval-document/{id}/submit/ ──────────────────
    @action(detail=True, methods=['post'])
    @transaction.atomic
    def submit(self, request, pk=None):
        """임시저장 → 상신. 조직도 또는 템플릿 기반으로 동적 결재선 생성 후 1단계 알림"""
        obj = self.get_object()
        document = ApprovalDocument.objects.select_for_update(of=('self',)).select_related(
            'doc_type', 'doc_type__target_doc_category', 'drafter',
            'drafter_assignment__company', 'drafter_assignment__department',
            'drafter_assignment__duty', 'related_inbound_letter'
        ).get(pk=obj.pk)

        if document.drafter != request.user:
            return Response({'detail': '기안자만 상신할 수 있습니다.'}, status=status.HTTP_403_FORBIDDEN)
        if document.status not in (ApprovalDocument.STATUS_DRAFT, ApprovalDocument.STATUS_REJECTED):
            return Response(
                {'detail': '임시저장 또는 반려 상태에서만 상신할 수 있습니다.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # 기안 보직 확인
        assignment = document.drafter_assignment
        if not assignment:
            assignment = StaffAssignment.objects.filter(
                staff__user=request.user, is_primary=True
            ).first() or StaffAssignment.objects.filter(
                staff__user=request.user
            ).first()
            if assignment:
                document.drafter_assignment = assignment
                document.save(update_fields=['drafter_assignment'])

        # 연동된 공문이 있는 경우 공문 및 인장(seal), 단독 결재(is_solo_approval) 여부 확인 (IDOR 검증 포함)
        official_letter_id = _safe_int_pk((document.content or {}).get('official_letter_id'))
        official_letter = _get_authorized_official_letter(document, official_letter_id)
        seal = None
        is_letter_solo = False
        if official_letter:
            seal = official_letter.seal
            if official_letter.is_solo_approval:
                is_letter_solo = True
        elif not official_letter_id:
            seal_id = _safe_int_pk((document.content or {}).get('seal_id'))
            if seal_id:
                from company.models import CompanySeal
                seal_qs = CompanySeal.objects.select_related(
                    'final_approval_duty', 'route_template__doc_type'
                ).filter(pk=seal_id, is_active=True)
                doc_company = document.company
                if doc_company:
                    seal_qs = seal_qs.filter(company=doc_company)
                seal = seal_qs.first()

        # 동적 결재선 단계 목록 산출 (금액/내용 및 공문 인장 기준 포함)
        route_steps = build_dynamic_approval_route(
            document.doc_type, document.drafter, assignment, document.content, seal=seal
        )

        if not route_steps:
            # 단독/각자 대표이사 또는 금액별 조건부 정책(ApprovalPolicyRule)·인장을 포함한 최종 전결권자 직접 기안 판별
            is_auto, auto_role_label = check_drafter_auto_approval(
                document.doc_type, request.user, assignment, document.content, seal=seal
            )

            if is_auto or (is_letter_solo and request.user.is_superuser):
                # 단독/각자 대표이사 또는 전결권자 직접 기안인 경우 → 승인된 Step + Action 생성 후 즉시 최종 승인 처리
                document.steps.all().delete()
                drafter_duty = assignment.duty if assignment and assignment.duty else None
                role_label = auto_role_label or (
                    f'{drafter_duty.name} 승인' if drafter_duty else '전결권자 승인'
                )
                step = ApprovalStep.objects.create(
                    document=document,
                    step_order=1,
                    role_label=role_label,
                    condition='OR',
                    status=ApprovalStep.STATUS_APPROVED,
                )
                step.approvers.set([request.user])

                now = timezone.now()
                document.submitted_at = now
                document.content_hash = document.compute_hash()
                document.save(update_fields=['submitted_at', 'content_hash'])

                ApprovalAction.objects.create(
                    step=step,
                    approver=request.user,
                    action=ApprovalAction.ACTION_APPROVED,
                    comment='자동 최종 승인',
                    content_hash=document.content_hash,
                )

                # finalize_approval을 통해 채번, 자료실 자동 아카이빙, 휴가 연차 차감(sync_leave_approval) 일원화 처리
                finalize_approval(document)

                # 연동 수신공문 동기화 (단순 접수/공람인 경우 즉시 종결)
                if document.related_inbound_letter and _is_authorized_inbound_letter(document, document.related_inbound_letter, user=request.user):
                    inbound = document.related_inbound_letter
                    inbound.approval_document = document
                    action_type = (document.content or {}).get('action_type')
                    inbound.status = 'closed' if action_type == 'RECEIPT_ONLY' else 'in_progress'
                    inbound.save(update_fields=['approval_document', 'status'])

                # 연동 공문 동기화 및 PDF 재생성 (기존 초안 PDF 제거)
                if official_letter:
                    from docs.utils import generate_official_letter_pdf
                    official_letter.approval_document = document
                    official_letter.approval_status = 'approved'
                    if official_letter.pdf_file:
                        official_letter.pdf_file = None
                    official_letter.save(update_fields=['approval_document', 'approval_status', 'pdf_file'])
                    try:
                        pdf_file = generate_official_letter_pdf(official_letter)
                        official_letter.pdf_file = pdf_file
                        official_letter.save(update_fields=['pdf_file'])
                    except Exception as e:
                        logger.warning('공문 PDF 자동 생성 실패 (letter pk=%s): %s', official_letter.pk, e)

                _schedule_after_commit(generate_approval_pdf_task, document.pk)
                serializer = ApprovalDocumentSerializer(document, context={'request': request})
                return Response(serializer.data)
            else:
                # 일반 직원의 결재선이 0단계로 나온 경우 (조직도/부서장/대표이사 계정 미연동) → 상신 차단
                return Response(
                    {'detail': '지정된 결재선이 없습니다. 소속 부서의 책임자(부서장) 또는 대표이사 계정 연동 상태를 확인해 주세요.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        # 서비스 레이어로 위임: 결재선 생성 + content_hash + 상태 전이 원자적 처리
        submit_document(document, route_steps)

        # 연동 발송공문 동기화 (다단계 결재 중 편집/삭제 차단)
        if official_letter:
            official_letter.approval_document = document
            official_letter.approval_status = 'pending'
            official_letter.save(update_fields=['approval_document', 'approval_status'])

        # 연동 수신공문 동기화
        if document.related_inbound_letter and _is_authorized_inbound_letter(document, document.related_inbound_letter, user=request.user):
            inbound = document.related_inbound_letter
            inbound.approval_document = document
            inbound.status = 'in_progress'
            inbound.save(update_fields=['approval_document', 'status'])

        # 1단계 결재자에게 알림 (커밋 완료 후 발송)
        first_step = document.steps.order_by('step_order').first()
        _schedule_after_commit(notify_approvers_task, document.pk, first_step.pk)

        serializer = ApprovalDocumentSerializer(document, context={'request': request})
        return Response(serializer.data)

    # ── POST /approval-document/{id}/act/ ────────────────────
    @action(detail=True, methods=['post'])
    @transaction.atomic
    def act(self, request, pk=None):
        """현재 결재 단계에서 승인 / 반려 / 의견 처리"""
        obj = self.get_object()
        document = ApprovalDocument.objects.select_for_update(of=('self',)).select_related(
            'doc_type', 'doc_type__target_doc_category', 'drafter', 'related_inbound_letter'
        ).get(pk=obj.pk)

        if document.status != ApprovalDocument.STATUS_PENDING:
            return Response({'detail': '결재 진행 중인 문서가 아닙니다.'}, status=status.HTTP_400_BAD_REQUEST)

        input_ser = ApprovalActionCreateSerializer(data=request.data)
        input_ser.is_valid(raise_exception=True)
        act_data = input_ser.validated_data

        try:
            current_step = document.steps.select_for_update().get(step_order=document.current_step)
        except ApprovalStep.DoesNotExist:
            return Response({'detail': '현재 결재 단계를 찾을 수 없습니다.'}, status=status.HTTP_400_BAD_REQUEST)

        is_direct_approver = current_step.approvers.filter(pk=request.user.pk).exists()
        is_delegated = False
        delegated_from = None

        if not is_direct_approver:
            # 대결 권한 확인 (다중 합의 단계에서 아직 승인/반려하지 않은 위임자를 우선 매칭)
            delegator_ids = get_active_delegator_ids(request.user)
            delegator_qs = current_step.approvers.filter(pk__in=delegator_ids)
            already_acted_ids = set(
                current_step.actions.filter(
                    action__in=[ApprovalAction.ACTION_APPROVED, ApprovalAction.ACTION_REJECTED]
                ).values_list('approver_id', flat=True)
            ) | set(
                current_step.actions.filter(
                    action__in=[ApprovalAction.ACTION_APPROVED, ApprovalAction.ACTION_REJECTED],
                    delegated_from_id__isnull=False,
                ).values_list('delegated_from_id', flat=True)
            )
            delegator_match = delegator_qs.exclude(pk__in=already_acted_ids).first() or delegator_qs.first()
            if delegator_match:
                is_delegated = True
                delegated_from = delegator_match
            else:
                return Response({'detail': '이 단계의 결재 권한(또는 대결 권한)이 없습니다.'}, status=status.HTTP_403_FORBIDDEN)

        # 이미 승인/반려 처리를 완료한 경우 재처리 불가 (단, 단순 의견 작성자는 추후 승인/반려 가능)
        # 대결 승인 및 원 결재권자 승인 간의 상호 중복 승인을 완벽히 차단하기 위해 대상 결재자 기준으로 검증
        target_approver = delegated_from if (is_delegated and delegated_from) else request.user
        if current_step.actions.filter(
            Q(approver=target_approver) | Q(delegated_from=target_approver),
            action__in=[ApprovalAction.ACTION_APPROVED, ApprovalAction.ACTION_REJECTED]
        ).exists():
            return Response({'detail': '이미 승인 또는 반려 처리하셨습니다.'}, status=status.HTTP_400_BAD_REQUEST)

        # 결재 행동 기록
        ApprovalAction.objects.create(
            step=current_step,
            approver=request.user,
            is_delegated=is_delegated,
            delegated_from=delegated_from,
            action=act_data['action'],
            comment=act_data.get('comment', ''),
            content_hash=document.content_hash,
        )

        # ── 단순 의견(commented) 등록인 경우: 문서 상태를 변경하지 않고 종료 ──
        if act_data['action'] == ApprovalAction.ACTION_COMMENTED:
            _schedule_after_commit(notify_drafter_task, document.pk, 'commented', act_data.get('comment', ''))
            return Response({'detail': '결재 의견이 성공적으로 등록되었습니다.'})

        # 승인/반려 행동 시 결재자(및 위임자)의 해당 문서 미확인 결재 요청 알림 읽음 처리
        from accounts.models import Notification
        read_user_ids = {request.user.id}
        if target_approver:
            read_user_ids.add(target_approver.id)

        # AND/OR 조건 처리
        completed, approved = current_step.is_completed()
        if completed:
            step_app_ids = list(current_step.approvers.values_list('id', flat=True))
            today = timezone.localdate()
            step_del_ids = list(ApprovalDelegation.objects.filter(
                delegator_id__in=step_app_ids,
                is_active=True,
                start_date__lte=today,
                end_date__gte=today,
            ).values_list('delegatee_id', flat=True))
            read_user_ids.update(step_app_ids)
            read_user_ids.update(step_del_ids)

        Notification.objects.filter(
            user_id__in=read_user_ids,
            target_type='approval_document',
            target_id=str(document.pk),
            is_read=False,
        ).update(is_read=True)

        if not completed:
            return Response({'detail': '결재가 처리되었습니다. 다른 결재자의 결재를 기다리고 있습니다.'})

        if not approved:
            # 반려
            current_step.status = ApprovalStep.STATUS_REJECTED
            current_step.save(update_fields=['status'])
            document.status = ApprovalDocument.STATUS_REJECTED
            document.save(update_fields=['status'])

            # 연동된 공문(OfficialLetter) 상태 동기화 (IDOR 차단)
            official_letter_id = _safe_int_pk((document.content or {}).get('official_letter_id'))
            official_letter = _get_authorized_official_letter(document, official_letter_id)
            if official_letter:
                official_letter.approval_status = 'rejected'
                official_letter.save(update_fields=['approval_status'])

            # 연동된 수신공문(InboundLetter) 상태 동기화 (반려 시 접수 상태로 복귀)
            if document.related_inbound_letter and _is_authorized_inbound_letter(document, document.related_inbound_letter):
                document.related_inbound_letter.status = 'received'
                document.related_inbound_letter.save(update_fields=['status'])

            # 연동된 휴가/근태 사용 내역 취소 동기화
            try:
                cancel_leave_approval(document)
            except Exception:
                pass

            _schedule_after_commit(notify_drafter_task, document.pk, 'rejected', act_data.get('comment', ''))
            return Response({'detail': '반려 처리되었습니다.'})

        # 단계 승인
        current_step.status = ApprovalStep.STATUS_APPROVED
        current_step.save(update_fields=['status'])

        next_step = document.steps.filter(step_order=document.current_step + 1).first()
        if next_step:
            document.current_step += 1
            document.save(update_fields=['current_step'])
            _schedule_after_commit(notify_approvers_task, document.pk, next_step.pk)
            return Response({'detail': f'{next_step.role_label} 결재자에게 요청이 전달되었습니다.'})

        # 최종 승인 — finalize_approval 서비스로 위임 (원자적 채번 + 상태 전이)
        finalize_approval(document)

        # 연동 수신공문 상태 동기화 (단순 접수/공람인 경우 최종 승인 시 종결 처리)
        if document.related_inbound_letter and _is_authorized_inbound_letter(document, document.related_inbound_letter):
            action_type = (document.content or {}).get('action_type')
            if action_type == 'RECEIPT_ONLY' and document.related_inbound_letter.status != 'closed':
                document.related_inbound_letter.status = 'closed'
                document.related_inbound_letter.save(update_fields=['status'])

        # 연동된 공문(OfficialLetter) 상태 동기화 및 최종 승인 공문 PDF 자동 생성 (IDOR 차단)
        official_letter_id = _safe_int_pk((document.content or {}).get('official_letter_id'))
        official_letter = _get_authorized_official_letter(document, official_letter_id)
        if official_letter:
            from docs.utils import generate_official_letter_pdf
            official_letter.approval_document = document
            official_letter.approval_status = 'approved'
            if official_letter.pdf_file:
                official_letter.pdf_file = None
            official_letter.save(update_fields=['approval_document', 'approval_status', 'pdf_file'])
            try:
                pdf_file = generate_official_letter_pdf(official_letter)
                official_letter.pdf_file = pdf_file
                official_letter.save(update_fields=['pdf_file'])
            except Exception as e:
                logger.warning('공문 PDF 자동 생성 실패 (letter pk=%s): %s', official_letter.pk, e)

        _schedule_after_commit(notify_drafter_task, document.pk, 'approved')
        _schedule_after_commit(generate_approval_pdf_task, document.pk)
        return Response({'detail': '최종 승인되었습니다.'})

    # ── POST /approval-document/{id}/cancel/ ─────────────────
    @action(detail=True, methods=['post'])
    @transaction.atomic
    def cancel(self, request, pk=None):
        """기안자가 결재를 회수 (임시저장 상태로 복귀하여 수정 및 재상신 가능)"""
        obj = self.get_object()
        document = ApprovalDocument.objects.select_for_update(of=('self',)).select_related(
            'related_inbound_letter'
        ).get(pk=obj.pk)
        if document.drafter != request.user and not request.user.is_superuser:
            return Response({'detail': '기안자만 회수할 수 있습니다.'}, status=status.HTTP_403_FORBIDDEN)
        if document.status == ApprovalDocument.STATUS_APPROVED:
            return Response({'detail': '최종 승인된 문서는 회수할 수 없습니다.'}, status=status.HTTP_400_BAD_REQUEST)
        if document.status != ApprovalDocument.STATUS_PENDING:
            return Response({'detail': '결재 진행 중인 문서만 회수할 수 있습니다.'}, status=status.HTTP_400_BAD_REQUEST)

        # 1차 결재자가 이미 승인한 경우 회수 제한
        first_step = document.steps.filter(step_order=1).first()
        if first_step and first_step.actions.filter(action=ApprovalAction.ACTION_APPROVED).exists():
            return Response(
                {'detail': '1차 결재자가 이미 승인을 완료하여 결재가 진행 중인 문서는 회수할 수 없습니다. 결재자에게 반려를 요청해 주세요.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # 1차 결재자(및 활성 대결자) ID 추출 (회수 알림 및 이전 요청 알림 정리용)
        active_step_order = document.current_step or 1
        step_approver_ids = list(filter(None,
            ApprovalStep.objects.filter(
                document=document, step_order__lte=active_step_order
            ).values_list('approvers__id', flat=True)
        ))
        today = timezone.localdate()
        delegation_ids = list(ApprovalDelegation.objects.filter(
            delegator_id__in=step_approver_ids,
            is_active=True,
            start_date__lte=today,
            end_date__gte=today,
        ).values_list('delegatee_id', flat=True))
        approver_ids = list(set(step_approver_ids + delegation_ids))

        # 기존 결재선 단계 초기화 후 임시저장(DRAFT) 상태로 복귀
        document.steps.all().delete()
        document.status = ApprovalDocument.STATUS_DRAFT
        document.current_step = 0
        document.submitted_at = None
        document.save(update_fields=['status', 'current_step', 'submitted_at'])

        # 연동된 공문(OfficialLetter) 상태 동기화 (기안 회수 시 미상신/임시 상태로 복귀, IDOR 차단)
        official_letter_id = _safe_int_pk((document.content or {}).get('official_letter_id'))
        official_letter = _get_authorized_official_letter(document, official_letter_id)
        if official_letter:
            official_letter.approval_status = 'none'
            official_letter.save(update_fields=['approval_status'])

        # 연동된 수신공문(InboundLetter) 상태 동기화 (기안 회수 시 접수 상태로 복귀)
        if document.related_inbound_letter and _is_authorized_inbound_letter(document, document.related_inbound_letter):
            inbound = document.related_inbound_letter
            inbound.approval_document = None
            inbound.status = 'received'
            inbound.save(update_fields=['approval_document', 'status'])

        # 연동된 휴가/근태 사용 내역 취소 동기화
        try:
            cancel_leave_approval(document)
        except Exception:
            pass

        # 결재자들에게 회수 알림 비동기 발송 (커밋 완료 후)
        if approver_ids:
            _schedule_after_commit(notify_cancel_task, document.pk, approver_ids)

        return Response({'detail': '기안 문서가 성공적으로 회수되었습니다. 내용을 수정하여 다시 상신할 수 있습니다.'})

    # ── GET /approval-document/{id}/print_pdf/ ────────────────
    @action(detail=True, methods=['get'])
    def print_pdf(self, request, pk=None):
        """결재 문서 공식 PDF 렌더링 및 다운로드/미리보기"""
        from django.conf import settings
        from django.http import HttpResponse, FileResponse
        from django.template.loader import render_to_string
        from urllib.parse import quote

        document = self.get_object()
        filename = f'전자결재_{document.doc_type.name}_{document.doc_number or document.pk}.pdf'
        encoded_filename = quote(filename.encode('utf-8'))

        # 이미 생성되어 저장된 PDF 파일이 있으면 파일명 헤더와 함께 바로 반환
        if document.pdf_file:
            try:
                response = FileResponse(document.pdf_file.open('rb'), content_type='application/pdf')
                response['Content-Disposition'] = f"inline; filename*=UTF-8''{encoded_filename}"
                return response
            except Exception:
                pass

        try:
            from weasyprint import HTML
        except ImportError:
            return Response({'detail': 'WeasyPrint PDF 렌더러가 설정되지 않았습니다.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        html_string = render_to_string('approval/pdf_document.html', {
            'document': document,
            'steps': document.steps.all().prefetch_related('actions__approver__profile', 'approvers__profile'),
            'company': document.company,
            'logo_url': document.logo_url,
            'settings': settings,
        })
        base_url = getattr(settings, 'DOMAIN_HOST', 'http://localhost')
        pdf_bytes = HTML(string=html_string, base_url=base_url).write_pdf()

        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f"inline; filename*=UTF-8''{encoded_filename}"
        return response

    # ── GET /approval-document/my_pending/ ───────────────────
    @action(detail=False, methods=['get'])
    def my_pending(self, request):
        """현재 사용자가 결재해야 할 대기 문서 목록 (대결 권한 포함, 순번 미도래 및 기승인 건 제외)"""
        from django.db.models import F
        delegator_ids = set(get_active_delegator_ids(request.user))
        step_approver_q = Q(approvers=request.user)
        if delegator_ids:
            step_approver_q |= Q(approvers__in=delegator_ids)

        candidate_steps = ApprovalStep.objects.filter(
            document__status=ApprovalDocument.STATUS_PENDING,
            status=ApprovalStep.STATUS_PENDING,
            step_order=F('document__current_step'),
        ).filter(step_approver_q).distinct().prefetch_related('approvers', 'actions')

        pending_doc_ids = []
        user_id = request.user.id
        for step in candidate_steps:
            acted_target_ids = {
                a.delegated_from_id or a.approver_id
                for a in step.actions.all()
                if a.action in (ApprovalAction.ACTION_APPROVED, ApprovalAction.ACTION_REJECTED)
            }
            step_approver_ids = {u.id for u in step.approvers.all()}
            can_act_directly = user_id in step_approver_ids and user_id not in acted_target_ids
            can_act_as_delegate = bool((delegator_ids & step_approver_ids) - acted_target_ids)
            if can_act_directly or can_act_as_delegate:
                pending_doc_ids.append(step.document_id)

        qs = self.filter_queryset(self.get_queryset()).filter(pk__in=pending_doc_ids)

        serializer = ApprovalDocumentListSerializer(qs, many=True, context={'request': request})
        return Response(serializer.data)

    # ── GET /approval-document/my_drafted/ ───────────────────
    @action(detail=False, methods=['get'])
    def my_drafted(self, request):
        """내가 기안한 문서 목록"""
        qs = self.filter_queryset(self.get_queryset()).filter(
            drafter=request.user
        ).order_by('-created_at', '-id')

        serializer = ApprovalDocumentListSerializer(qs, many=True, context={'request': request})
        return Response(serializer.data)

    # ── GET /approval-document/my_approved/ ──────────────────
    @action(detail=False, methods=['get'])
    def my_approved(self, request):
        """내가 결재에 참여하여 최종 승인된 문서 목록 (대결 참여 승인 건 포함)"""
        qs = self.filter_queryset(self.get_queryset()).filter(
            status=ApprovalDocument.STATUS_APPROVED,
        ).filter(
            Q(steps__approvers=request.user) | Q(steps__actions__approver=request.user)
        ).distinct().order_by('-completed_at', '-id')

        serializer = ApprovalDocumentListSerializer(qs, many=True, context={'request': request})
        return Response(serializer.data)

    # ── GET /approval-document/my_observed/ ──────────────────
    @action(detail=False, methods=['get'])
    def my_observed(self, request):
        """내가 참조자로 지정된 문서 목록"""
        qs = self.filter_queryset(self.get_queryset()).filter(
            observers=request.user
        ).distinct().order_by('-created_at', '-id')

        serializer = ApprovalDocumentListSerializer(qs, many=True, context={'request': request})
        return Response(serializer.data)

    # ── GET /approval-document/all_documents/ ────────────────
    @action(detail=False, methods=['get'])
    def all_documents(self, request):
        """전사 결재 문서 목록 조회 (보안 등급 기반 권한 필터링 자동 적용, 페이지네이션 및 필터 지원)"""
        qs = self.filter_queryset(self.get_queryset()).order_by('-created_at', '-id')
        page = self.paginate_queryset(qs)
        if page is not None:
            serializer = ApprovalDocumentListSerializer(page, many=True, context={'request': request})
            return self.get_paginated_response(serializer.data)

        serializer = ApprovalDocumentListSerializer(qs, many=True, context={'request': request})
        return Response(serializer.data)


class ApprovalAttachmentViewSet(viewsets.ModelViewSet):
    """결재 문서 첨부파일 개별 관리 (업로드 / 삭제)"""
    queryset = ApprovalAttachment.objects.all().select_related('document', 'creator')
    serializer_class = ApprovalAttachmentSerializer
    permission_classes = (permissions.IsAuthenticated,)
    parser_classes = (MultiPartParser, FormParser, JSONParser)
    filterset_fields = ('document',)

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return ApprovalAttachment.objects.none()
        user = self.request.user
        if user.is_superuser:
            return ApprovalAttachment.objects.all().select_related('document', 'creator')
        # 열람 권한이 있는 결재 문서의 첨부파일만 반환 (BOLA 취약점 차단 및 본사 보안 격리)
        doc_view = ApprovalDocumentViewSet(request=self.request, action='list')
        accessible_docs = doc_view.get_queryset()
        return ApprovalAttachment.objects.filter(document__in=accessible_docs).select_related('document', 'creator')

    def update(self, request, *args, **kwargs):
        """결재 첨부파일 임의 수정/교체/문서이동 차단 (무결성 보호)"""
        return Response({'detail': '결재 첨부파일은 수정할 수 없습니다. 삭제 후 재등록하세요.'}, status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def partial_update(self, request, *args, **kwargs):
        """결재 첨부파일 임의 수정/교체/문서이동 차단 (무결성 보호)"""
        return Response({'detail': '결재 첨부파일은 수정할 수 없습니다. 삭제 후 재등록하세요.'}, status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def perform_create(self, serializer):
        document = serializer.validated_data.get('document')
        user = self.request.user
        if not user.is_superuser and document.drafter != user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('기안자 본인만 결재 문서에 첨부파일을 등록할 수 있습니다.')
        if document.status not in (ApprovalDocument.STATUS_DRAFT, ApprovalDocument.STATUS_REJECTED):
            from rest_framework.exceptions import ValidationError
            raise ValidationError('임시저장 또는 반려 상태의 문서에만 첨부파일을 등록할 수 있습니다.')
        serializer.save(creator=user)

    def perform_destroy(self, instance):
        doc = instance.document
        user = self.request.user
        if not user.is_superuser and doc.drafter != user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('기안자 본인만 첨부파일을 삭제할 수 있습니다.')
        if doc.status not in (ApprovalDocument.STATUS_DRAFT, ApprovalDocument.STATUS_REJECTED):
            from rest_framework.exceptions import ValidationError
            raise ValidationError('임시저장 또는 반려 상태의 문서에서만 첨부파일을 삭제할 수 있습니다.')
        instance.delete()
