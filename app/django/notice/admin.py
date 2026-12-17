from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db.models import Q

from apiV1.permissions._utils import get_project_ids_with_permission
from contract.models import Contractor
from payment.models import InstallmentPaymentOrder
from project.models import Project
from .models import (
    SalesBillIssue, RegisteredSenderNumber, MessageTemplate, MessageSendHistory,
    EmailNotice, EmailSendLog,
)


def _is_privileged(user):
    return bool(user and user.is_authenticated and (user.is_superuser or getattr(user, 'work_manager', False)))


class ProjectScopedNoticeAdminMixin:
    """프로젝트 소속 notice Admin 공통 RLS·잠금('9')·닫힘('2') 및 FK 스코핑 믹스인"""

    project_lookup = 'project'
    required_read_perm = 'notice.read'
    required_create_perm = 'notice.create'
    required_update_perm = 'notice.update'
    required_delete_perm = 'notice.delete'

    def _get_target_project_id(self, obj):
        if obj is None:
            return None
        if self.project_lookup == 'email_notice__project':
            notice = getattr(obj, 'email_notice', None)
            return getattr(notice, 'project_id', None) if notice else None
        return getattr(obj, 'project_id', None)

    @staticmethod
    def _is_project_writable(project_id):
        if not project_id:
            return False
        return Project.objects.filter(pk=project_id).exclude(
            issue_project__status__in=('2', '9')
        ).exists()

    def _get_writable_project_ids(self, user):
        active_qs = Project.objects.exclude(issue_project__status__in=('2', '9'))
        if _is_privileged(user):
            return list(active_qs.values_list('pk', flat=True))
        return list(
            active_qs.filter(pk__in=get_project_ids_with_permission(user, self.required_create_perm))
            .values_list('pk', flat=True)
        )

    def get_queryset(self, request):
        qs = super().get_queryset(request).exclude(
            **{f'{self.project_lookup}__issue_project__status': '9'}
        )
        if _is_privileged(request.user):
            return qs
        accessible_projects = get_project_ids_with_permission(request.user, self.required_read_perm)
        return qs.filter(**{f'{self.project_lookup}_id__in': accessible_projects})

    def has_module_permission(self, request):
        if _is_privileged(request.user):
            return True
        if not request.user.is_authenticated or not request.user.is_staff:
            return False
        return bool(get_project_ids_with_permission(request.user, self.required_read_perm))

    def has_view_permission(self, request, obj=None):
        if not request.user.is_authenticated or not request.user.is_staff:
            return False
        if _is_privileged(request.user):
            if obj is not None:
                proj_id = self._get_target_project_id(obj)
                if proj_id and Project.objects.filter(pk=proj_id, issue_project__status='9').exists():
                    return False
            return True
        accessible = set(get_project_ids_with_permission(request.user, self.required_read_perm))
        if not accessible:
            return False
        if obj is not None:
            return self._get_target_project_id(obj) in accessible
        return True

    def has_add_permission(self, request):
        if not request.user.is_authenticated or not request.user.is_staff:
            return False
        return bool(self._get_writable_project_ids(request.user))

    def has_change_permission(self, request, obj=None):
        if not request.user.is_authenticated or not request.user.is_staff:
            return False
        if obj is not None:
            proj_id = self._get_target_project_id(obj)
            if not self._is_project_writable(proj_id):
                return False
            if _is_privileged(request.user):
                return True
            return proj_id in set(get_project_ids_with_permission(request.user, self.required_update_perm))
        if _is_privileged(request.user):
            return Project.objects.exclude(issue_project__status__in=('2', '9')).exists()
        return Project.objects.exclude(issue_project__status__in=('2', '9')).filter(
            pk__in=get_project_ids_with_permission(request.user, self.required_update_perm)
        ).exists()

    def has_delete_permission(self, request, obj=None):
        if not request.user.is_authenticated or not request.user.is_staff:
            return False
        if obj is not None:
            proj_id = self._get_target_project_id(obj)
            if not self._is_project_writable(proj_id):
                return False
            if _is_privileged(request.user):
                return True
            return proj_id in set(get_project_ids_with_permission(request.user, self.required_delete_perm))
        if _is_privileged(request.user):
            return Project.objects.exclude(issue_project__status__in=('2', '9')).exists()
        return Project.objects.exclude(issue_project__status__in=('2', '9')).filter(
            pk__in=get_project_ids_with_permission(request.user, self.required_delete_perm)
        ).exists()

    def save_model(self, request, obj, form, change):
        proj_id = self._get_target_project_id(obj)
        if not self._is_project_writable(proj_id):
            raise PermissionDenied('잠금 또는 닫힘 상태의 프로젝트 데이터는 변경할 수 없습니다.')
        if not _is_privileged(request.user):
            perm = self.required_update_perm if change else self.required_create_perm
            if proj_id not in set(get_project_ids_with_permission(request.user, perm)):
                raise PermissionDenied('해당 프로젝트에 대한 쓰기 권한이 없습니다.')
        super().save_model(request, obj, form, change)

    def delete_model(self, request, obj):
        if not self.has_delete_permission(request, obj):
            raise PermissionDenied('삭제 권한이 없거나 잠금/닫힘 상태의 프로젝트입니다.')
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            if not self.has_delete_permission(request, obj):
                raise PermissionDenied('선택된 항목 중 삭제할 수 없는 프로젝트 데이터가 포함되어 있습니다.')
        super().delete_queryset(request, queryset)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if _is_privileged(request.user):
            non_locked_projects = Project.objects.exclude(issue_project__status='9')
            if db_field.name == 'project':
                kwargs['queryset'] = non_locked_projects.exclude(issue_project__status='2')
            elif db_field.name == 'now_payment_order':
                kwargs['queryset'] = InstallmentPaymentOrder.objects.exclude(
                    project__issue_project__status='9'
                )
            elif db_field.name == 'email_notice':
                kwargs['queryset'] = EmailNotice.objects.exclude(
                    project__issue_project__status='9'
                )
            elif db_field.name == 'contractor':
                kwargs['queryset'] = Contractor.objects.exclude(
                    Q(contract__project__issue_project__status='9')
                    | Q(prev_contract__project__issue_project__status='9')
                )
            return super().formfield_for_foreignkey(db_field, request, **kwargs)

        read_ids = list(get_project_ids_with_permission(request.user, self.required_read_perm))
        write_ids = self._get_writable_project_ids(request.user)
        if db_field.name == 'project':
            kwargs['queryset'] = Project.objects.filter(pk__in=write_ids)
        elif db_field.name == 'now_payment_order':
            kwargs['queryset'] = InstallmentPaymentOrder.objects.filter(project_id__in=write_ids)
        elif db_field.name == 'email_notice':
            kwargs['queryset'] = EmailNotice.objects.filter(project_id__in=read_ids)
        elif db_field.name == 'contractor':
            kwargs['queryset'] = Contractor.objects.filter(
                Q(contract__project_id__in=read_ids) | Q(prev_contract__project_id__in=read_ids)
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class ReadOnlyAuditNoticeAdminMixin(ProjectScopedNoticeAdminMixin):
    """감사 로그 성격의 발송 이력 Admin 불변성 보장 믹스인"""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        if not request.user.is_authenticated or not request.user.is_superuser:
            return False
        if obj is not None and isinstance(obj, EmailNotice) and obj.status == 'sending':
            return False
        return super().has_delete_permission(request, obj)

    def get_actions(self, request):
        actions = super().get_actions(request)
        if not request.user.is_superuser and 'delete_selected' in actions:
            del actions['delete_selected']
        return actions


@admin.register(SalesBillIssue)
class SalesBillIssueAdmin(ProjectScopedNoticeAdminMixin, admin.ModelAdmin):
    list_display = ('project', 'now_payment_order', 'host_name', 'host_tel', 'agency', 'agency_tel')
    list_filter = ('project',)
    search_fields = ('project__name', 'title', 'host_name', 'agency')
    list_select_related = ('project', 'now_payment_order', 'creator')
    raw_id_fields = ('now_payment_order', 'creator')
    readonly_fields = ('creator', 'created', 'updated')

    def save_model(self, request, obj, form, change):
        if not change and not obj.creator_id:
            obj.creator = request.user
        super().save_model(request, obj, form, change)


@admin.register(RegisteredSenderNumber)
class RegisteredSenderNumberAdmin(admin.ModelAdmin):
    list_display = ('phone_number', 'label', 'is_active', 'created_at')
    list_filter = ('is_active', 'created_at')
    search_fields = ('phone_number', 'label')
    readonly_fields = ('created_at', 'updated_at')

    def has_module_permission(self, request):
        if _is_privileged(request.user):
            return True
        return bool(
            request.user.is_authenticated
            and request.user.is_staff
            and get_project_ids_with_permission(request.user, 'notice.read')
        )

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return _is_privileged(request.user)

    def has_change_permission(self, request, obj=None):
        return _is_privileged(request.user)

    def has_delete_permission(self, request, obj=None):
        return _is_privileged(request.user)

    def delete_model(self, request, obj):
        if not self.has_delete_permission(request, obj):
            raise PermissionDenied
        obj.is_active = False
        obj.save(update_fields=['is_active', 'updated_at'])

    def delete_queryset(self, request, queryset):
        if not self.has_delete_permission(request):
            raise PermissionDenied
        queryset.update(is_active=False)


@admin.register(MessageTemplate)
class MessageTemplateAdmin(admin.ModelAdmin):
    list_display = ('title', 'message_type', 'is_active', 'created_by', 'created_at')
    list_filter = ('message_type', 'is_active', 'created_at')
    search_fields = ('title', 'content')
    list_select_related = ('created_by',)
    readonly_fields = ('created_by', 'created_at', 'updated_at')

    def has_module_permission(self, request):
        if _is_privileged(request.user):
            return True
        return bool(
            request.user.is_authenticated
            and request.user.is_staff
            and get_project_ids_with_permission(request.user, 'notice.read')
        )

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return _is_privileged(request.user)

    def has_change_permission(self, request, obj=None):
        return _is_privileged(request.user)

    def has_delete_permission(self, request, obj=None):
        return _is_privileged(request.user)

    def save_model(self, request, obj, form, change):
        if not change and not obj.created_by_id:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)

    def delete_model(self, request, obj):
        if not self.has_delete_permission(request, obj):
            raise PermissionDenied
        obj.is_active = False
        obj.save(update_fields=['is_active', 'updated_at'])

    def delete_queryset(self, request, queryset):
        if not self.has_delete_permission(request):
            raise PermissionDenied
        queryset.update(is_active=False)


@admin.register(MessageSendHistory)
class MessageSendHistoryAdmin(ReadOnlyAuditNoticeAdminMixin, admin.ModelAdmin):
    list_display = ('company_id', 'project', 'request_no', 'message_type',
                    'sender_number', 'title', 'recipient_count', 'sent_at', 'sent_by')
    list_filter = ('message_type', 'scheduled_send')
    search_fields = ('request_no', 'title', 'message_content')
    list_select_related = ('project', 'sent_by')
    raw_id_fields = ('project', 'sent_by')
    readonly_fields = (
        'company_id', 'project', 'request_no', 'message_type', 'sender_number',
        'title', 'message_content', 'recipients_summary', 'recipient_count',
        'scheduled_send', 'schedule_datetime', 'sent_at', 'sent_by', 'created',
    )
    exclude = ('recipients',)

    @admin.display(description='수신번호 요약')
    def recipients_summary(self, obj):
        if not isinstance(obj.recipients, list) or not obj.recipients:
            return '-'
        if len(obj.recipients) == 1:
            num = str(obj.recipients[0])
            return f'{num[:3]}****{num[-4:]}' if len(num) >= 8 else '****'
        return f'총 {len(obj.recipients)}건 (개인정보 마스킹됨)'


@admin.register(EmailNotice)
class EmailNoticeAdmin(ReadOnlyAuditNoticeAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'project', 'title', 'sender_name', 'status',
                    'total_recipients', 'success_count', 'fail_count', 'sent_by', 'created')
    list_filter = ('status',)
    search_fields = ('title', 'sender_name', 'sender_email')
    list_select_related = ('project', 'sent_by')
    raw_id_fields = ('project', 'sent_by')
    readonly_fields = (
        'project', 'title', 'content', 'sender_name', 'sender_email',
        'total_recipients', 'success_count', 'fail_count', 'status',
        'sent_by', 'created', 'completed_at',
    )


@admin.register(EmailSendLog)
class EmailSendLogAdmin(ReadOnlyAuditNoticeAdminMixin, admin.ModelAdmin):
    project_lookup = 'email_notice__project'
    list_display = ('id', 'email_notice', 'contractor', 'recipient_name',
                    'recipient_email', 'unit_info', 'status', 'sent_at')
    list_filter = ('status',)
    search_fields = ('recipient_name', 'recipient_email', 'unit_info')
    list_select_related = ('email_notice__project', 'contractor__contract', 'contractor__prev_contract')
    raw_id_fields = ('email_notice', 'contractor')
    readonly_fields = (
        'email_notice', 'contractor', 'recipient_name', 'recipient_email',
        'unit_info', 'status', 'error_message', 'sent_at',
    )

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            'email_notice',
            'email_notice__project',
            'contractor',
            'contractor__contract',
            'contractor__prev_contract',
        )
