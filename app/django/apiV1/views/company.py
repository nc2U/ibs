from django.db.models import Prefetch
from django.db.models.deletion import ProtectedError
from django_filters.rest_framework import FilterSet, CharFilter, DateFilter
from rest_framework import status, viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from company.models import (
    Company, Logo, CompanySeal, Department, JobGrade, Position, DutyTitle,
    ExecutiveRank, Executive, Staff, StaffAssignment,
    PersonnelOrder, StaffCareer, StaffCertificate, StaffRewardPunishment,
    StaffLeaveQuota, StaffLeaveUsage,
    PromotionPolicy, StaffEvaluation, PromotionCandidate
)
from ..pagination import PageNumberPaginationOneThousand
from apiV1.permissions.auth_perms import permissions, IsSuperUserOrReadOnly, IsStaffOrReadOnly
from apiV1.permissions.ibs_perms import HqProjectModulePermission
from ..serializers.company import (
    CompanySerializer, LogoSerializer, CompanySealSerializer, DepartmentSerializer,
    JobGradeSerializer, PositionSerializer, DutyTitleSerializer,
    ExecutiveRankSerializer, ExecutiveSerializer,
    StaffSerializer, StaffAssignmentSerializer,
    PersonnelOrderSerializer, StaffCareerSerializer, StaffCertificateSerializer, StaffRewardPunishmentSerializer,
    StaffLeaveQuotaSerializer, StaffLeaveUsageSerializer,
    PromotionPolicySerializer, StaffEvaluationSerializer, PromotionCandidateSerializer,
)


class CompanyDataFilterMixin:
    """
    인사/조직 데이터의 소속 회사(user.staff.company 또는 본사 워크스페이스 멤버십) 격리 필터 믹스인.
    슈퍼유저는 모든 회사 데이터를 조회/관리할 수 있으며,
    일반 사용자는 자신이 소속된 회사의 데이터만 조회/관리할 수 있습니다.
    소속 회사가 없는 경우 빈 쿼리셋을 반환합니다.
    """

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if not user or not user.is_authenticated:
            return qs.none()
        if user.is_superuser:
            return qs

        company_ids = set()
        staff = getattr(user, 'staff', None)
        if staff and staff.company_id:
            company_ids.add(staff.company_id)

        from work.models.project import IssueProject
        member_companies = IssueProject.objects.filter(
            type='1',
            members__user=user
        ).values_list('company_id', flat=True)
        company_ids.update(member_companies)

        if company_ids:
            return qs.filter(company_id__in=company_ids)
        return qs.none()

    def perform_create(self, serializer):
        user = self.request.user
        if not user.is_superuser:
            allowed_company_ids = set()
            staff = getattr(user, 'staff', None)
            if staff and staff.company_id:
                allowed_company_ids.add(staff.company_id)

            from work.models.project import IssueProject
            member_companies = list(
                IssueProject.objects.filter(
                    type='1',
                    members__user=user,
                    company_id__isnull=False,
                ).values_list('company_id', flat=True).distinct()
            )
            allowed_company_ids.update(member_companies)

            req_company = serializer.validated_data.get('company')
            if req_company is not None:
                if req_company.pk not in allowed_company_ids:
                    raise PermissionDenied('소속되지 않은 회사의 데이터를 생성할 권한이 없습니다.')
                serializer.save()
                return

            if staff and staff.company:
                serializer.save(company=staff.company)
                return
            if len(allowed_company_ids) == 1:
                comp = Company.objects.filter(pk=next(iter(allowed_company_ids))).first()
                if comp:
                    serializer.save(company=comp)
                    return
            raise PermissionDenied('소속 회사 정보를 확인할 수 없어 생성할 수 없습니다.')
        serializer.save()

    def perform_update(self, serializer):
        user = self.request.user
        if not user.is_superuser:
            # 비슈퍼유저는 객체의 소속 회사를 임의로 변경할 수 없음
            instance = serializer.instance
            if hasattr(instance, 'company') and 'company' in serializer.validated_data:
                serializer.validated_data['company'] = instance.company
        serializer.save()


def _get_accessible_company_ids(user) -> set[int]:
    company_ids = set()
    staff = getattr(user, 'staff', None)
    if staff and staff.company_id:
        company_ids.add(staff.company_id)
    from work.models.project import IssueProject
    company_ids.update(
        IssueProject.objects.filter(
            members__user=user, company_id__isnull=False
        ).values_list('company_id', flat=True)
    )
    return company_ids


# Company --------------------------------------------------------------------------
class CompanyViewSet(viewsets.ModelViewSet):
    queryset = Company.objects.all()
    serializer_class = CompanySerializer
    permission_classes = (permissions.IsAuthenticated, IsSuperUserOrReadOnly)
    ordering = ['id']

    def get_queryset(self):
        from work.models.project import IssueProject
        qs = super().get_queryset().prefetch_related(
            'departments', 'ranks', 'executives__staff', 'executives__rank',
            Prefetch(
                'issueproject_set',
                queryset=IssueProject.objects.filter(type='1').order_by('id'),
                to_attr='_hq_issue_projects',
            ),
        )
        user = self.request.user
        if not user or not user.is_authenticated:
            return qs.none()
        if user.is_superuser:
            return qs
        company_ids = _get_accessible_company_ids(user)
        if company_ids:
            return qs.filter(pk__in=company_ids)
        return qs.filter(is_default=True)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        try:
            self.perform_destroy(instance)
        except ProtectedError:
            return Response(
                {'detail': '연결된 관계회사/회계 이력 등 보호 데이터가 존재하여 회사 정보를 삭제할 수 없습니다.'},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class LogoViewSet(viewsets.ModelViewSet):
    queryset = Logo.objects.all().select_related('company')
    serializer_class = LogoSerializer
    permission_classes = (permissions.IsAuthenticated, IsSuperUserOrReadOnly)

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if not user or not user.is_authenticated:
            return qs.none()
        if user.is_superuser:
            return qs
        company_ids = _get_accessible_company_ids(user)
        if company_ids:
            return qs.filter(company_id__in=company_ids)
        return qs.filter(company__is_default=True)


class CompanySealViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = CompanySeal.objects.all().select_related(
        'company', 'final_approval_duty', 'route_template',
        'internal_manager__position'
    ).prefetch_related(
        'internal_manager__assignments__duty',
        'internal_manager__assignments__department',
    )
    serializer_class = CompanySealSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company', 'seal_type', 'is_active')
    search_fields = ('name', 'custodian')

    @property
    def required_permission(self):
        # 공문서 작성 및 전자결재 시 일반 임직원도 소속 회사 인장을 조회할 수 있도록
        # 조회(list, retrieve)는 인증 및 소속 회사 필터(CompanyDataFilterMixin)만 통과하면 허용
        if self.action in ('list', 'retrieve'):
            return None
        return 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else None


class DepartmentViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = Department.objects.all().select_related('company', 'manager', 'upper_depart')
    serializer_class = DepartmentSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company', 'upper_depart')
    search_fields = ('name', 'task')

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return None
        return 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else None


class JobGradeViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = JobGrade.objects.all().select_related('company').prefetch_related('positions')
    serializer_class = JobGradeSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company',)
    search_fields = ('code', 'role', 'min_promotion_years', 'positions__name', 'promotion_criteria')

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return None
        return 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else None


class PositionViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = Position.objects.all().select_related('company').prefetch_related('grades')
    serializer_class = PositionSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company',)
    search_fields = ('name',)

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return None
        return 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else None


class DutyTitleViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = DutyTitle.objects.all().select_related('company')
    serializer_class = DutyTitleSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company',)
    search_fields = ('code', 'name', 'desc')

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return None
        return 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else None


class ExecutiveRankViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = ExecutiveRank.objects.all().select_related('company')
    serializer_class = ExecutiveRankSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company',)
    search_fields = ('code', 'name', 'role_desc')

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return None
        return 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else None


class ExecutiveViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = Executive.objects.all().select_related('company', 'staff', 'rank')
    serializer_class = ExecutiveSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company', 'rank', 'executive_type', 'is_registered', 'is_standing', 'represent_type')
    search_fields = ('staff__name', 'name', 'rank__name', 'note')

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return None
        return 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else None


class StaffFilter(FilterSet):
    department = CharFilter(field_name='assignments__department', lookup_expr='exact', distinct=True)
    position = CharFilter(field_name='position', lookup_expr='exact')
    duty = CharFilter(field_name='assignments__duty', lookup_expr='exact', distinct=True)

    class Meta:
        model = Staff
        fields = ('company', 'sort', 'employment_type', 'department', 'grade', 'position', 'duty', 'user', 'status')


class StaffViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = Staff.objects.all().select_related(
        'position', 'grade', 'company', 'user', 'executive__rank'
    ).prefetch_related(
        'assignments__department', 'assignments__duty'
    )
    serializer_class = StaffSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_class = StaffFilter
    search_fields = ('name', 'personal_phone', 'email')

    def filter_queryset(self, queryset):
        # 최고관리자(superuser)만 주민등록번호(id_number) 검색 허용 (블라인드 유추 및 work_manager 격리)
        user = getattr(self.request, 'user', None)
        if user and user.is_superuser:
            self.search_fields = ('name', 'id_number', 'personal_phone', 'email')
        else:
            self.search_fields = ('name', 'personal_phone', 'email')
        return super().filter_queryset(queryset)

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return None
        return 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else None


class StaffAssignmentViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = StaffAssignment.objects.all().select_related(
        'company', 'staff__position', 'department', 'duty'
    )
    serializer_class = StaffAssignmentSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company', 'staff', 'department', 'duty', 'is_primary')
    search_fields = ('staff__name', 'department__name', 'assigned_tasks')

    @property
    def required_permission(self):
        if self.action in ('list', 'retrieve'):
            return None
        return 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else None


class PersonnelOrderViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = PersonnelOrder.objects.all().select_related(
        'company', 'staff', 'prev_department', 'prev_grade', 'prev_position', 'prev_duty',
        'new_department', 'new_grade', 'new_position', 'new_duty'
    )
    serializer_class = PersonnelOrderSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company', 'staff', 'order_type', 'is_processed', 'new_department')
    search_fields = ('staff__name', 'order_no', 'description')

    @property
    def required_permission(self):
        return 'hq.hr_work.read' if self.action in ('list',
                                                    'retrieve') else 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else 'hq.hr_work.read'


class StaffCareerViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = StaffCareer.objects.all().select_related('company', 'staff')
    serializer_class = StaffCareerSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company', 'staff')
    search_fields = ('staff__name', 'company_name', 'assigned_tasks')

    @property
    def required_permission(self):
        return 'hq.hr_work.read' if self.action in ('list',
                                                    'retrieve') else 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else 'hq.hr_work.read'


class StaffCertificateViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = StaffCertificate.objects.all().select_related('company', 'staff')
    serializer_class = StaffCertificateSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company', 'staff', 'has_allowance')
    search_fields = ('staff__name', 'name', 'grade', 'cert_number', 'issuer')

    @property
    def required_permission(self):
        return 'hq.hr_work.read' if self.action in ('list',
                                                    'retrieve') else 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else 'hq.hr_work.read'


class StaffRewardPunishmentViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = StaffRewardPunishment.objects.all().select_related('company', 'staff')
    serializer_class = StaffRewardPunishmentSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company', 'staff', 'sort')
    search_fields = ('staff__name', 'type_name', 'reason', 'organization')

    @property
    def required_permission(self):
        return 'hq.hr_work.read' if self.action in ('list',
                                                    'retrieve') else 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else 'hq.hr_work.read'


class StaffLeaveQuotaViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = StaffLeaveQuota.objects.all().select_related(
        'company', 'staff'
    ).prefetch_related('staff__leave_usages')
    serializer_class = StaffLeaveQuotaSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company', 'staff', 'year')
    search_fields = ('staff__name', 'note')

    @property
    def required_permission(self):
        return 'hq.hr_work.read' if self.action in ('list',
                                                    'retrieve') else 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else 'hq.hr_work.read'


class StaffLeaveUsageFilter(FilterSet):
    start_date = DateFilter(field_name='start_date', lookup_expr='gte')
    end_date = DateFilter(field_name='end_date', lookup_expr='lte')

    class Meta:
        model = StaffLeaveUsage
        fields = ('company', 'staff', 'leave_type', 'is_cancelled', 'start_date', 'end_date')


class StaffLeaveUsageViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = StaffLeaveUsage.objects.all().select_related('company', 'staff', 'approval_doc')
    serializer_class = StaffLeaveUsageSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_class = StaffLeaveUsageFilter
    search_fields = ('staff__name', 'reason')

    @property
    def required_permission(self):
        return 'hq.hr_work.read' if self.action in ('list',
                                                    'retrieve') else 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else 'hq.hr_work.read'


# Promotion & Evaluation -----------------------------------------------------------
class PromotionPolicyViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = PromotionPolicy.objects.all().select_related(
        'company', 'current_grade', 'target_grade'
    )
    serializer_class = PromotionPolicySerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company', 'current_grade', 'target_grade', 'is_active')
    search_fields = ('current_grade__code', 'target_grade__code', 'required_credentials', 'disqualification_conditions')

    @property
    def required_permission(self):
        return 'hq.hr_work.read' if self.action in ('list',
                                                    'retrieve') else 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else 'hq.hr_work.read'


class StaffEvaluationViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = StaffEvaluation.objects.all().select_related(
        'company', 'staff', 'evaluator', 'reviewer'
    )
    serializer_class = StaffEvaluationSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company', 'staff', 'eval_year', 'eval_period', 'grade')
    search_fields = ('staff__name', 'achievement_summary', 'notes')

    @property
    def required_permission(self):
        return 'hq.hr_work.read' if self.action in ('list',
                                                    'retrieve') else 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else 'hq.hr_work.read'


class PromotionCandidateViewSet(CompanyDataFilterMixin, viewsets.ModelViewSet):
    queryset = PromotionCandidate.objects.all().select_related(
        'company', 'policy__current_grade', 'policy__target_grade', 'staff'
    )
    serializer_class = PromotionCandidateSerializer
    permission_classes = (permissions.IsAuthenticated, IsStaffOrReadOnly, HqProjectModulePermission)
    pagination_class = PageNumberPaginationOneThousand
    filterset_fields = ('company', 'policy', 'staff', 'eval_year', 'status')
    search_fields = ('staff__name', 'committee_review')

    @property
    def required_permission(self):
        return 'hq.hr_work.read' if self.action in ('list',
                                                    'retrieve') else 'hq.hr_work.create' if self.action == 'create' else 'hq.hr_work.update' if self.action in (
            'update', 'partial_update') else 'hq.hr_work.delete' if self.action == 'destroy' else 'hq.hr_work.read'
