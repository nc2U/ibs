from decimal import Decimal
from django.db import transaction
from rest_framework import serializers

from company.models import (
    Company, Logo, CompanySeal, Department, JobGrade, Position, DutyTitle,
    ExecutiveRank, Executive, Staff, StaffAssignment,
    PersonnelOrder, StaffCareer, StaffCertificate, StaffRewardPunishment,
    StaffLeaveQuota, StaffLeaveUsage,
    PromotionPolicy, StaffEvaluation, PromotionCandidate
)
from work.models.project import IssueProject


# Company --------------------------------------------------------------------------
class DepartsInCompanySerializer(serializers.ModelSerializer):
    class Meta:
        model = Department
        fields = ('pk', 'upper_depart', 'name', 'task')


class GradesInCompanySerializer(serializers.ModelSerializer):
    class Meta:
        model = JobGrade
        fields = ('pk', 'code', 'role', 'min_promotion_years', 'promotion_criteria')


class CompanySerializer(serializers.ModelSerializer):
    departments = DepartsInCompanySerializer(many=True, read_only=True)
    grades = GradesInCompanySerializer(source='ranks', many=True, read_only=True)
    com_issue_project = serializers.SerializerMethodField(read_only=True)
    com_issue_projects = serializers.SerializerMethodField(read_only=True)
    is_hq_locked = serializers.SerializerMethodField(read_only=True)

    representative_name = serializers.CharField(source='get_representative_staff_name', read_only=True)

    class Meta:
        model = Company
        fields = ('pk', 'name', 'en_name', 'short_name', 'ceo', 'representative_name', 'tax_number', 'org_number',
                  'business_cond', 'business_even', 'es_date', 'op_date', 'zipcode', 'address1',
                  'address2', 'address3', 'phone', 'fax', 'email', 'departments', 'grades',
                  'com_issue_project', 'com_issue_projects', 'is_hq_locked', 'is_default')

    @staticmethod
    def _get_hq_issue_projects(obj):
        prefetched = getattr(obj, '_hq_issue_projects', None)
        if prefetched is not None:
            return prefetched
        return list(IssueProject.objects.filter(company=obj, type='1').order_by('id'))

    @classmethod
    def get_com_issue_project(cls, obj):
        projects = cls._get_hq_issue_projects(obj)
        active = [p for p in projects if p.status != '9']
        if active:
            return active[0].pk
        return projects[0].pk if projects else None

    @classmethod
    def get_com_issue_projects(cls, obj):
        projects = cls._get_hq_issue_projects(obj)
        return [p.pk for p in projects if p.status != '9']

    @classmethod
    def get_is_hq_locked(cls, obj):
        projects = cls._get_hq_issue_projects(obj)
        return bool(projects) and all(p.status == '9' for p in projects)


class LogoSerializer(serializers.ModelSerializer):
    class Meta:
        model = Logo
        fields = ('pk', 'company', 'generic_logo', 'dark_logo', 'simple_logo')


class CompanySealSerializer(serializers.ModelSerializer):
    seal_type_desc = serializers.CharField(source='get_seal_type_display', read_only=True)
    custody_type_desc = serializers.CharField(source='get_custody_type_display', read_only=True)
    internal_manager_name = serializers.CharField(source='internal_manager.name', read_only=True, allow_null=True)
    internal_manager_duty = serializers.SerializerMethodField(read_only=True)
    final_approval_duty_name = serializers.CharField(source='final_approval_duty.name', read_only=True, allow_null=True)
    route_template_name = serializers.CharField(source='route_template.role_label', read_only=True, allow_null=True)

    class Meta:
        model = CompanySeal
        fields = ('pk', 'company', 'seal_type', 'seal_type_desc', 'name', 'purpose', 'seal_image',
                  'custody_type', 'custody_type_desc', 'custodian',
                  'internal_manager', 'internal_manager_name', 'internal_manager_duty',
                  'valid_from', 'valid_until', 'final_approval_duty', 'final_approval_duty_name',
                  'final_dept_level', 'route_template', 'route_template_name',
                  'is_active', 'description', 'created', 'manager')

    def get_internal_manager_duty(self, obj):
        if obj.internal_manager:
            duty = getattr(obj.internal_manager, 'duty', None)
            if duty:
                return duty.name
            pos = getattr(obj.internal_manager, 'position', None)
            if pos:
                return pos.name
        return ''

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        internal_manager = attrs.get(
            'internal_manager', getattr(self.instance, 'internal_manager', None) if self.instance else None
        )
        final_duty = attrs.get(
            'final_approval_duty', getattr(self.instance, 'final_approval_duty', None) if self.instance else None
        )
        valid_from = attrs.get('valid_from', getattr(self.instance, 'valid_from', None) if self.instance else None)
        valid_until = attrs.get('valid_until', getattr(self.instance, 'valid_until', None) if self.instance else None)

        if company:
            if internal_manager and internal_manager.company_id != company.pk:
                raise serializers.ValidationError({'internal_manager': '사내 총괄 관리책임자의 소속 회사가 일치하지 않습니다.'})
            if final_duty and final_duty.company_id != company.pk:
                raise serializers.ValidationError({'final_approval_duty': '전결 직책 자격의 소속 회사가 일치하지 않습니다.'})
        if valid_from and valid_until and valid_from > valid_until:
            raise serializers.ValidationError({'valid_until': '교부 만료일은 시작일 이후여야 합니다.'})
        return attrs


class StaffsInDepartmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Staff
        fields = ('pk', 'grade', 'name')


class DepartmentSerializer(serializers.ModelSerializer):
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')
    manager_name = serializers.CharField(source='manager.name', read_only=True, allow_null=True)

    class Meta:
        model = Department
        fields = ('pk', 'company', 'upper_depart', 'level', 'name', 'task', 'manager', 'manager_name')
        read_only_fields = ('level',)

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        upper = attrs.get('upper_depart', getattr(self.instance, 'upper_depart', None) if self.instance else None)
        manager = attrs.get('manager', getattr(self.instance, 'manager', None) if self.instance else None)

        if upper:
            if company and upper.company_id != company.pk:
                raise serializers.ValidationError({'upper_depart': '상위 부서의 소속 회사가 일치하지 않습니다.'})
            if self.instance and upper.pk == self.instance.pk:
                raise serializers.ValidationError({'upper_depart': '자기 자신을 상위 부서로 지정할 수 없습니다.'})
            parent = upper
            visited = {self.instance.pk} if self.instance else set()
            while parent:
                if parent.pk in visited:
                    raise serializers.ValidationError({'upper_depart': '상위 부서 지정 시 순환 참조가 발생합니다.'})
                visited.add(parent.pk)
                parent = parent.upper_depart

        if manager and company and manager.company_id != company.pk:
            raise serializers.ValidationError({'manager': '부서 책임자의 소속 회사가 일치하지 않습니다.'})

        return attrs


class PositionsInGradeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Position
        fields = ('name',)


class JobGradeSerializer(serializers.ModelSerializer):
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')

    class Meta:
        model = JobGrade
        fields = ('pk', 'company', 'code', 'role', 'min_promotion_years', 'promotion_criteria', 'positions')

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        positions = attrs.get('positions')
        if company and positions:
            for pos in positions:
                if pos.company_id != company.pk:
                    raise serializers.ValidationError({'positions': '허용 직위의 소속 회사가 일치하지 않습니다.'})
        return attrs


class GradesInPositionSerializer(serializers.ModelSerializer):
    class Meta:
        model = JobGrade
        fields = ('code',)


class PositionSerializer(serializers.ModelSerializer):
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')

    class Meta:
        model = Position
        fields = ('pk', 'company', 'name', 'grades', 'desc')

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        grades = attrs.get('grades')
        if company and grades:
            for grade in grades:
                if grade.company_id != company.pk:
                    raise serializers.ValidationError({'grades': '직급의 소속 회사가 일치하지 않습니다.'})
        return attrs


class DutyTitleSerializer(serializers.ModelSerializer):
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')

    class Meta:
        model = DutyTitle
        fields = ('pk', 'company', 'code', 'name', 'desc')


class ExecutiveRankSerializer(serializers.ModelSerializer):
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')

    class Meta:
        model = ExecutiveRank
        fields = ('pk', 'company', 'code', 'name', 'sort_order', 'role_desc')


class ExecutiveSerializer(serializers.ModelSerializer):
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')
    staff_name = serializers.CharField(source='staff.name', read_only=True)
    full_name = serializers.ReadOnlyField()  # 응답용
    rank_name = serializers.CharField(source='rank.name', read_only=True, allow_null=True)
    executive_type_desc = serializers.CharField(source='get_executive_type_display', read_only=True)
    represent_type_desc = serializers.CharField(source='get_represent_type_display', read_only=True)

    class Meta:
        model = Executive
        fields = ('pk', 'company', 'staff', 'staff_name', 'name', 'full_name', 'contact', 'rank', 'rank_name',
                  'executive_type', 'executive_type_desc', 'is_registered', 'is_standing', 'represent_type',
                  'represent_type_desc', 'term_start', 'term_end', 'appointed_date', 'note')

    def validate(self, attrs):
        staff = attrs.get('staff', getattr(self.instance, 'staff', None) if self.instance else None)
        name = attrs.get('name', getattr(self.instance, 'name', '') if self.instance else '')
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        rank = attrs.get('rank', getattr(self.instance, 'rank', None) if self.instance else None)

        if not staff and (not name or not name.strip()):
            raise serializers.ValidationError({
                'non_field_errors': ["시스템 계정(Staff) 또는 이름 중 하나는 반드시 입력해야 합니다."]
            })

        if company:
            if staff and staff.company_id != company.pk:
                raise serializers.ValidationError({'staff': '선택한 임원 직원의 회사와 임원 정보의 회사가 일치하지 않습니다.'})
            if rank and rank.company_id != company.pk:
                raise serializers.ValidationError({'rank': '선택한 임원 직위의 회사와 임원 정보의 회사가 일치하지 않습니다.'})
        term_start = attrs.get('term_start', getattr(self.instance, 'term_start', None) if self.instance else None)
        term_end = attrs.get('term_end', getattr(self.instance, 'term_end', None) if self.instance else None)
        if term_start and term_end and term_start > term_end:
            raise serializers.ValidationError({'term_end': '현재 임기 만료일은 시작일 이후여야 합니다.'})
        return attrs


# Staff & Details ------------------------------------------------------------------
class StaffAssignmentSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(source='pk', read_only=True)
    company_name = serializers.CharField(source='company.name', read_only=True)
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')
    department_name = serializers.CharField(source='department.name', read_only=True)
    duty_name = serializers.CharField(source='duty.name', read_only=True, allow_null=True)
    position_name = serializers.CharField(source='staff.position.name', read_only=True, allow_null=True)

    class Meta:
        model = StaffAssignment
        fields = ('id', 'pk', 'company', 'company_name', 'staff', 'department', 'department_name',
                  'duty', 'duty_name', 'position_name', 'is_primary', 'assigned_tasks')

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        staff = attrs.get('staff', getattr(self.instance, 'staff', None) if self.instance else None)
        department = attrs.get('department', getattr(self.instance, 'department', None) if self.instance else None)
        duty = attrs.get('duty', getattr(self.instance, 'duty', None) if self.instance else None)

        if company:
            if staff and staff.company_id != company.pk:
                raise serializers.ValidationError({'staff': '직원의 소속 회사와 보직 정보의 소속 회사가 일치하지 않습니다.'})
            if department and department.company_id != company.pk:
                raise serializers.ValidationError({'department': '소속 부서의 회사와 보직 정보의 소속 회사가 일치하지 않습니다.'})
            if duty and duty.company_id != company.pk:
                raise serializers.ValidationError({'duty': '직책의 소속 회사와 보직 정보의 소속 회사가 일치하지 않습니다.'})
        return attrs


class PersonnelOrderSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(source='pk', read_only=True)
    company_name = serializers.CharField(source='company.name', read_only=True)
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')
    staff_name = serializers.CharField(source='staff.name', read_only=True)
    order_type_desc = serializers.CharField(source='get_order_type_display', read_only=True)
    prev_department_name = serializers.CharField(source='prev_department.name', read_only=True, allow_null=True)
    prev_grade_code = serializers.CharField(source='prev_grade.code', read_only=True, allow_null=True)
    prev_position_name = serializers.CharField(source='prev_position.name', read_only=True, allow_null=True)
    prev_duty_name = serializers.CharField(source='prev_duty.name', read_only=True, allow_null=True)
    new_department_name = serializers.CharField(source='new_department.name', read_only=True, allow_null=True)
    new_grade_code = serializers.CharField(source='new_grade.code', read_only=True, allow_null=True)
    new_position_name = serializers.CharField(source='new_position.name', read_only=True, allow_null=True)
    new_duty_name = serializers.CharField(source='new_duty.name', read_only=True, allow_null=True)

    class Meta:
        model = PersonnelOrder
        fields = ('id', 'pk', 'company', 'company_name', 'staff', 'staff_name', 'order_type', 'order_type_desc',
                  'order_date', 'effective_end_date', 'order_no',
                  'prev_department', 'prev_department_name', 'prev_grade', 'prev_grade_code',
                  'prev_position', 'prev_position_name', 'prev_duty', 'prev_duty_name',
                  'new_department', 'new_department_name', 'new_grade', 'new_grade_code',
                  'new_position', 'new_position_name', 'new_duty', 'new_duty_name',
                  'description', 'is_processed')

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        staff = attrs.get('staff', getattr(self.instance, 'staff', None) if self.instance else None)
        prev_dept = attrs.get('prev_department', getattr(self.instance, 'prev_department', None) if self.instance else None)
        prev_grade = attrs.get('prev_grade', getattr(self.instance, 'prev_grade', None) if self.instance else None)
        prev_pos = attrs.get('prev_position', getattr(self.instance, 'prev_position', None) if self.instance else None)
        prev_duty = attrs.get('prev_duty', getattr(self.instance, 'prev_duty', None) if self.instance else None)
        new_dept = attrs.get('new_department', getattr(self.instance, 'new_department', None) if self.instance else None)
        new_grade = attrs.get('new_grade', getattr(self.instance, 'new_grade', None) if self.instance else None)
        new_pos = attrs.get('new_position', getattr(self.instance, 'new_position', None) if self.instance else None)
        new_duty = attrs.get('new_duty', getattr(self.instance, 'new_duty', None) if self.instance else None)

        if company:
            if staff and staff.company_id != company.pk:
                raise serializers.ValidationError({'staff': '발령 대상 직원의 소속 회사와 발령 정보의 소속 회사가 일치하지 않습니다.'})
            if prev_dept and prev_dept.company_id != company.pk:
                raise serializers.ValidationError({'prev_department': '이전 부서의 소속 회사가 일치하지 않습니다.'})
            if prev_grade and prev_grade.company_id != company.pk:
                raise serializers.ValidationError({'prev_grade': '이전 직급의 소속 회사가 일치하지 않습니다.'})
            if prev_pos and prev_pos.company_id != company.pk:
                raise serializers.ValidationError({'prev_position': '이전 직위의 소속 회사가 일치하지 않습니다.'})
            if prev_duty and prev_duty.company_id != company.pk:
                raise serializers.ValidationError({'prev_duty': '이전 직책의 소속 회사가 일치하지 않습니다.'})
            if new_dept and new_dept.company_id != company.pk:
                raise serializers.ValidationError({'new_department': '발령 부서의 소속 회사가 일치하지 않습니다.'})
            if new_grade and new_grade.company_id != company.pk:
                raise serializers.ValidationError({'new_grade': '발령 직급의 소속 회사가 일치하지 않습니다.'})
            if new_pos and new_pos.company_id != company.pk:
                raise serializers.ValidationError({'new_position': '발령 직위의 소속 회사가 일치하지 않습니다.'})
            if new_duty and new_duty.company_id != company.pk:
                raise serializers.ValidationError({'new_duty': '발령 직책의 소속 회사가 일치하지 않습니다.'})
        order_date = attrs.get('order_date', getattr(self.instance, 'order_date', None) if self.instance else None)
        effective_end_date = attrs.get(
            'effective_end_date', getattr(self.instance, 'effective_end_date', None) if self.instance else None
        )
        if order_date and effective_end_date and order_date > effective_end_date:
            raise serializers.ValidationError({'effective_end_date': '종료 일자는 발령 일자 이후여야 합니다.'})
        return attrs


class StaffCareerSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(source='pk', read_only=True)
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')
    staff_name = serializers.CharField(source='staff.name', read_only=True)

    class Meta:
        model = StaffCareer
        fields = ('id', 'pk', 'company', 'staff', 'staff_name', 'company_name', 'department_name',
                  'position_title', 'assigned_tasks', 'start_date', 'end_date', 'recognized_ratio', 'note')

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        staff = attrs.get('staff', getattr(self.instance, 'staff', None) if self.instance else None)
        start_date = attrs.get('start_date', getattr(self.instance, 'start_date', None) if self.instance else None)
        end_date = attrs.get('end_date', getattr(self.instance, 'end_date', None) if self.instance else None)
        if company and staff and staff.company_id != company.pk:
            raise serializers.ValidationError({'staff': '직원의 소속 회사와 경력 사항의 소속 회사가 일치하지 않습니다.'})
        if start_date and end_date and start_date > end_date:
            raise serializers.ValidationError({'end_date': '종료일은 시작일 이후여야 합니다.'})
        recognized_ratio = attrs.get(
            'recognized_ratio', getattr(self.instance, 'recognized_ratio', None) if self.instance else None
        )
        if recognized_ratio is not None and recognized_ratio > 100:
            raise serializers.ValidationError({'recognized_ratio': '경력 인정률은 100%를 초과할 수 없습니다.'})
        return attrs


class StaffCertificateSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(source='pk', read_only=True)
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')
    staff_name = serializers.CharField(source='staff.name', read_only=True)

    class Meta:
        model = StaffCertificate
        fields = ('id', 'pk', 'company', 'staff', 'staff_name', 'name', 'grade',
                  'cert_number', 'issuer', 'acquired_date', 'expire_date', 'has_allowance', 'note')

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        staff = attrs.get('staff', getattr(self.instance, 'staff', None) if self.instance else None)
        acquired_date = attrs.get('acquired_date', getattr(self.instance, 'acquired_date', None) if self.instance else None)
        expire_date = attrs.get('expire_date', getattr(self.instance, 'expire_date', None) if self.instance else None)
        if company and staff and staff.company_id != company.pk:
            raise serializers.ValidationError({'staff': '직원의 소속 회사와 자격/면허의 소속 회사가 일치하지 않습니다.'})
        if acquired_date and expire_date and acquired_date > expire_date:
            raise serializers.ValidationError({'expire_date': '만료/갱신일자는 취득일자 이후여야 합니다.'})
        return attrs


class StaffRewardPunishmentSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(source='pk', read_only=True)
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')
    staff_name = serializers.CharField(source='staff.name', read_only=True)
    sort_desc = serializers.CharField(source='get_sort_display', read_only=True)

    class Meta:
        model = StaffRewardPunishment
        fields = ('id', 'pk', 'company', 'staff', 'staff_name', 'sort', 'sort_desc',
                  'type_name', 'action_date', 'expire_date', 'reason', 'organization', 'note')

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        staff = attrs.get('staff', getattr(self.instance, 'staff', None) if self.instance else None)
        if company and staff and staff.company_id != company.pk:
            raise serializers.ValidationError({'staff': '직원의 소속 회사와 상벌 이력의 소속 회사가 일치하지 않습니다.'})
        action_date = attrs.get('action_date', getattr(self.instance, 'action_date', None) if self.instance else None)
        expire_date = attrs.get('expire_date', getattr(self.instance, 'expire_date', None) if self.instance else None)
        if action_date and expire_date and action_date > expire_date:
            raise serializers.ValidationError({'expire_date': '효력 만료일은 처분/수여 일자 이후여야 합니다.'})
        return attrs


class StaffLeaveQuotaSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(source='pk', read_only=True)
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')
    staff_name = serializers.CharField(source='staff.name', read_only=True)
    total_granted_days = serializers.DecimalField(max_digits=6, decimal_places=2, read_only=True)
    used_days = serializers.DecimalField(max_digits=6, decimal_places=2, read_only=True)
    remaining_days = serializers.DecimalField(max_digits=6, decimal_places=2, read_only=True)

    class Meta:
        model = StaffLeaveQuota
        fields = ('id', 'pk', 'company', 'staff', 'staff_name', 'year',
                  'granted_days', 'carry_over_days', 'reward_days',
                  'total_granted_days', 'used_days', 'remaining_days',
                  'valid_start', 'valid_end', 'note')

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        staff = attrs.get('staff', getattr(self.instance, 'staff', None) if self.instance else None)
        valid_start = attrs.get('valid_start', getattr(self.instance, 'valid_start', None) if self.instance else None)
        valid_end = attrs.get('valid_end', getattr(self.instance, 'valid_end', None) if self.instance else None)
        if company and staff and staff.company_id != company.pk:
            raise serializers.ValidationError({'staff': '직원의 소속 회사와 연차 관리의 소속 회사가 일치하지 않습니다.'})
        if valid_start and valid_end and valid_start > valid_end:
            raise serializers.ValidationError({'valid_end': '사용 가능 만료일은 시작일 이후여야 합니다.'})
        return attrs


class StaffLeaveUsageSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(source='pk', read_only=True)
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')
    staff_name = serializers.CharField(source='staff.name', read_only=True)
    leave_type_desc = serializers.CharField(source='get_leave_type_display', read_only=True)

    class Meta:
        model = StaffLeaveUsage
        fields = ('id', 'pk', 'company', 'staff', 'staff_name', 'leave_type', 'leave_type_desc',
                  'start_date', 'end_date', 'deduction_days', 'approval_doc', 'reason',
                  'is_cancelled', 'created')

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        staff = attrs.get('staff', getattr(self.instance, 'staff', None) if self.instance else None)
        start_date = attrs.get('start_date', getattr(self.instance, 'start_date', None) if self.instance else None)
        end_date = attrs.get('end_date', getattr(self.instance, 'end_date', None) if self.instance else None)
        if company and staff and staff.company_id != company.pk:
            raise serializers.ValidationError({'staff': '직원의 소속 회사와 휴가 사용의 소속 회사가 일치하지 않습니다.'})
        if start_date and end_date and start_date > end_date:
            raise serializers.ValidationError({'end_date': '종료일은 시작일 이후여야 합니다.'})
        deduction_days = attrs.get(
            'deduction_days', getattr(self.instance, 'deduction_days', None) if self.instance else None
        )
        if deduction_days is not None and deduction_days < Decimal('0'):
            raise serializers.ValidationError({'deduction_days': '차감 일수는 0 이상이어야 합니다.'})
        approval_doc = attrs.get(
            'approval_doc', getattr(self.instance, 'approval_doc', None) if self.instance else None
        )
        if company and approval_doc and approval_doc.company and approval_doc.company.pk != company.pk:
            raise serializers.ValidationError({'approval_doc': '연관 전자결재 문서의 소속 회사가 일치하지 않습니다.'})
        return attrs


class CompanyScopedSlugRelatedField(serializers.SlugRelatedField):
    """
    멀티테넌트 환경에서 회사별로 중복될 수 있는 이름/코드(직위명, 직급 코드 등)를
    대상 회사의 스코프 내에서 안전하게 조회하는 SlugRelatedField (MultipleObjectsReturned 방지)
    """
    def to_internal_value(self, data):
        qs = self.get_queryset()
        parent = self.parent
        company = None
        if parent is not None:
            initial = getattr(parent, 'initial_data', None) or {}
            comp_val = initial.get('company') if isinstance(initial, dict) else None
            if comp_val:
                if isinstance(comp_val, int) or (isinstance(comp_val, str) and comp_val.isdigit()):
                    company = Company.objects.filter(pk=int(comp_val)).first()
                elif isinstance(comp_val, str):
                    company = Company.objects.filter(name=comp_val).first()
            if not company and getattr(parent, 'instance', None) is not None:
                company = getattr(parent.instance, 'company', None)
            if not company and hasattr(parent, 'context') and isinstance(parent.context, dict):
                request = parent.context.get('request')
                req_user = getattr(request, 'user', None) if request else None
                if req_user and req_user.is_authenticated:
                    req_staff = getattr(req_user, 'staff', None)
                    if req_staff and req_staff.company_id:
                        company = req_staff.company
        try:
            if company is not None:
                obj = qs.filter(company=company, **{self.slug_field: data}).first()
                if obj is not None:
                    return obj
                self.fail('does_not_exist', slug_name=self.slug_field, value=str(data))
            obj = qs.filter(**{self.slug_field: data}).first()
            if obj is not None:
                return obj
            self.fail('does_not_exist', slug_name=self.slug_field, value=str(data))
        except (TypeError, ValueError):
            self.fail('invalid')


class StaffSerializer(serializers.ModelSerializer):
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')
    sort = serializers.ChoiceField(choices=Staff.SORT_CHOICES)
    sort_desc = serializers.CharField(source='get_sort_display', read_only=True)
    employment_type_desc = serializers.CharField(source='get_employment_type_display', read_only=True)
    department = serializers.CharField(source='department.name', read_only=True, allow_null=True)
    position = CompanyScopedSlugRelatedField(queryset=Position.objects.all(), slug_field='name', allow_null=True,
                                             required=False)
    duty = serializers.CharField(source='duty.name', read_only=True, allow_null=True)
    department_name = serializers.CharField(write_only=True, required=False, allow_null=True, allow_blank=True)
    position_name = serializers.CharField(write_only=True, required=False, allow_null=True, allow_blank=True)
    duty_name = serializers.CharField(write_only=True, required=False, allow_null=True, allow_blank=True)
    grade = CompanyScopedSlugRelatedField(queryset=JobGrade.objects.all(), slug_field='code', allow_null=True,
                                          required=False)
    status = serializers.ChoiceField(choices=Staff.STATUS_CHOICES)
    status_desc = serializers.CharField(source='get_status_display', read_only=True)
    assignments = StaffAssignmentSerializer(many=True, read_only=True)
    executive = ExecutiveSerializer(read_only=True)

    class Meta:
        model = Staff
        fields = ('pk', 'company', 'sort', 'sort_desc', 'employment_type', 'employment_type_desc',
                  'contract_end_date', 'probation_end_date', 'name', 'id_number', 'direct_phone', 'direct_fax',
                  'personal_phone', 'email', 'department', 'position', 'duty', 'department_name', 'position_name',
                  'duty_name', 'grade', 'date_join', 'status', 'status_desc', 'date_leave', 'user',
                  'assignments', 'executive')

    @staticmethod
    def _mask_id_number(id_num):
        cleaned = str(id_num or '').replace('-', '').strip()
        if len(cleaned) >= 7:
            return f"{cleaned[:6]}-{'*' * (len(cleaned) - 6)}"
        return '*******'

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        position = attrs.get('position', getattr(self.instance, 'position', None) if self.instance else None)
        grade = attrs.get('grade', getattr(self.instance, 'grade', None) if self.instance else None)
        if company:
            if position and position.company_id != company.pk:
                raise serializers.ValidationError({'position': '직위의 소속 회사가 직원의 소속 회사와 일치하지 않습니다.'})
            if grade and grade.company_id != company.pk:
                raise serializers.ValidationError({'grade': '직급의 소속 회사가 직원의 소속 회사와 일치하지 않습니다.'})
        if 'id_number' in attrs:
            raw_id = attrs['id_number']
            if raw_id and '*' in str(raw_id):
                if self.instance and raw_id == self._mask_id_number(self.instance.id_number):
                    attrs.pop('id_number')
                else:
                    raise serializers.ValidationError({'id_number': '유효한 주민등록번호를 입력하세요.'})
        date_join = attrs.get('date_join', getattr(self.instance, 'date_join', None) if self.instance else None)
        date_leave = attrs.get('date_leave', getattr(self.instance, 'date_leave', None) if self.instance else None)
        if date_join and date_leave and date_leave < date_join:
            raise serializers.ValidationError({'date_leave': '퇴사일은 입사일 이후여야 합니다.'})
        user_obj = attrs.get('user')
        if user_obj and getattr(user_obj, 'is_system', False):
            raise serializers.ValidationError({'user': '시스템 계정은 임직원 정보에 연동할 수 없습니다.'})
        return attrs

    def to_representation(self, instance):
        """[H-2] 본인 또는 최고관리자(슈퍼유저)가 아닌 경우 주민등록번호 마스킹 처리 (work_manager 격리)"""
        data = super().to_representation(instance)
        request = self.context.get('request')
        user = request.user if request else None

        is_owner = user and instance.user_id == user.pk
        is_admin = bool(user and user.is_superuser)

        if not (is_owner or is_admin):
            id_num = data.get('id_number')
            if id_num:
                data['id_number'] = self._mask_id_number(id_num)
        return data

    def create(self, validated_data):
        dept_name = validated_data.pop('department_name', None) or self.initial_data.get('department')
        pos_name = validated_data.pop('position_name', None) or self.initial_data.get('position')
        duty_name = validated_data.pop('duty_name', None) or self.initial_data.get('duty')

        with transaction.atomic():
            if not validated_data.get('position') and pos_name:
                company = validated_data.get('company')
                validated_data['position'] = Position.objects.filter(company=company, name=pos_name).first()

            staff = Staff.objects.create(**validated_data)

            # 주보직 자동 생성
            self._sync_primary_assignment(staff, dept_name, duty_name)
            return staff

    def update(self, instance, validated_data):
        dept_name = validated_data.pop('department_name', None) or self.initial_data.get('department')
        pos_name = validated_data.pop('position_name', None) or self.initial_data.get('position')
        duty_name = validated_data.pop('duty_name', None) or self.initial_data.get('duty')

        with transaction.atomic():
            if 'position' not in validated_data and pos_name is not None:
                company = validated_data.get('company') or instance.company
                validated_data['position'] = Position.objects.filter(company=company, name=pos_name).first()

            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()

            # 주보직 자동 동기화
            if dept_name is not None or duty_name is not None:
                self._sync_primary_assignment(instance, dept_name, duty_name)
            return instance

    def _sync_primary_assignment(self, staff, dept_name, duty_name):
        company = staff.company
        dept = Department.objects.filter(company=company, name=dept_name).first() if dept_name else None
        duty = DutyTitle.objects.filter(company=company, name=duty_name).first() if duty_name else None

        if not dept:
            # 부서명이 없으면 기존 주보직 유지 혹은 아무 작업 안 함
            return

        primary = staff.assignments.filter(is_primary=True).first()
        if primary:
            existing_dup = StaffAssignment.objects.filter(
                staff=staff, department=dept, duty=duty
            ).exclude(pk=primary.pk).first()
            if existing_dup:
                existing_dup.is_primary = True
                existing_dup.save()
            else:
                primary.department = dept
                primary.duty = duty
                primary.save()
        else:
            existing_assign = StaffAssignment.objects.filter(
                staff=staff, department=dept, duty=duty
            ).first()
            if existing_assign:
                existing_assign.is_primary = True
                existing_assign.save()
            else:
                StaffAssignment.objects.create(
                    company=company,
                    staff=staff,
                    department=dept,
                    duty=duty,
                    is_primary=True,
                    assigned_tasks='기본 주보직',
                )


# Promotion & Evaluation -----------------------------------------------------------
class PromotionPolicySerializer(serializers.ModelSerializer):
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')
    current_grade_code = serializers.CharField(source='current_grade.code', read_only=True)
    target_grade_code = serializers.CharField(source='target_grade.code', read_only=True)

    class Meta:
        model = PromotionPolicy
        fields = ('pk', 'company', 'current_grade', 'current_grade_code', 'target_grade', 'target_grade_code',
                  'min_years', 'min_avg_grade_point', 'required_eval_grade', 'required_credentials',
                  'disqualification_conditions', 'description', 'is_active')

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        current_grade = attrs.get('current_grade', getattr(self.instance, 'current_grade', None) if self.instance else None)
        target_grade = attrs.get('target_grade', getattr(self.instance, 'target_grade', None) if self.instance else None)
        if company:
            if current_grade and current_grade.company_id != company.pk:
                raise serializers.ValidationError({'current_grade': '현재 직급의 소속 회사가 일치하지 않습니다.'})
            if target_grade and target_grade.company_id != company.pk:
                raise serializers.ValidationError({'target_grade': '승급 대상 직급의 소속 회사가 일치하지 않습니다.'})
        if current_grade and target_grade and current_grade.pk == target_grade.pk:
            raise serializers.ValidationError({'target_grade': '현재 직급과 승급 대상 직급이 동일할 수 없습니다.'})
        return attrs


class StaffEvaluationSerializer(serializers.ModelSerializer):
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')
    staff_name = serializers.CharField(source='staff.name', read_only=True)
    eval_period_desc = serializers.CharField(source='get_eval_period_display', read_only=True)
    evaluator_name = serializers.CharField(source='evaluator.name', read_only=True, allow_null=True)
    reviewer_name = serializers.CharField(source='reviewer.name', read_only=True, allow_null=True)

    class Meta:
        model = StaffEvaluation
        fields = ('pk', 'company', 'staff', 'staff_name', 'eval_year', 'eval_period', 'eval_period_desc',
                  'grade', 'score', 'achievement_summary', 'evaluator', 'evaluator_name',
                  'reviewer', 'reviewer_name', 'notes')

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        staff = attrs.get('staff', getattr(self.instance, 'staff', None) if self.instance else None)
        evaluator = attrs.get('evaluator', getattr(self.instance, 'evaluator', None) if self.instance else None)
        reviewer = attrs.get('reviewer', getattr(self.instance, 'reviewer', None) if self.instance else None)

        if company:
            if staff and staff.company_id != company.pk:
                raise serializers.ValidationError({'staff': '피평가자의 소속 회사가 일치하지 않습니다.'})
            if evaluator and evaluator.company_id != company.pk:
                raise serializers.ValidationError({'evaluator': '1차 평가자의 소속 회사가 일치하지 않습니다.'})
            if reviewer and reviewer.company_id != company.pk:
                raise serializers.ValidationError({'reviewer': '2차 평가자의 소속 회사가 일치하지 않습니다.'})
        score = attrs.get('score', getattr(self.instance, 'score', None) if self.instance else None)
        if score is not None and (score < Decimal('0') or score > Decimal('100')):
            raise serializers.ValidationError({'score': '평가 점수는 0에서 100 사이여야 합니다.'})
        if staff and evaluator and staff.pk == evaluator.pk:
            raise serializers.ValidationError({'evaluator': '본인을 1차 평가자로 지정할 수 없습니다.'})
        return attrs


class PromotionCandidateSerializer(serializers.ModelSerializer):
    company = serializers.SlugRelatedField(queryset=Company.objects.all(), slug_field='name')
    staff_name = serializers.CharField(source='staff.name', read_only=True)
    current_grade_code = serializers.CharField(source='policy.current_grade.code', read_only=True)
    target_grade_code = serializers.CharField(source='policy.target_grade.code', read_only=True)
    status_desc = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = PromotionCandidate
        fields = ('pk', 'company', 'policy', 'staff', 'staff_name', 'current_grade_code', 'target_grade_code',
                  'eval_year', 'tenure_years', 'avg_eval_score', 'status', 'status_desc',
                  'committee_review', 'promoted_date')

    def validate(self, attrs):
        company = attrs.get('company') or getattr(self.instance, 'company', None)
        staff = attrs.get('staff', getattr(self.instance, 'staff', None) if self.instance else None)
        policy = attrs.get('policy', getattr(self.instance, 'policy', None) if self.instance else None)

        if company:
            if staff and staff.company_id != company.pk:
                raise serializers.ValidationError({'staff': '승급 대상자의 소속 회사가 일치하지 않습니다.'})
            if policy and policy.company_id != company.pk:
                raise serializers.ValidationError({'policy': '승급 정책의 소속 회사가 일치하지 않습니다.'})
        return attrs
