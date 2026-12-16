import os

from celery.result import AsyncResult
from django.contrib import admin
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseNotAllowed, JsonResponse
from django.shortcuts import redirect, get_object_or_404
from django.template.response import TemplateResponse
from django.urls import path
from django.utils import timezone
from django.utils.html import format_html
from import_export.admin import ImportExportMixin

from .models import (
    CompanyAccount, ProjectAccount,
    CompanyBankTransaction, ProjectBankTransaction,
    CompanyAccountingEntry, ProjectAccountingEntry,
    ImportJob
)
from .tasks import async_import_ledger_account, async_export_ledger_account


MAX_IMPORT_FILE_SIZE = 20 * 1024 * 1024  # 20MB
ALLOWED_IMPORT_EXTENSIONS = ('.xlsx', '.xls', '.csv')


class AsyncImportExportMixin(ImportExportMixin):
    """
    ImportExportMixin을 확장하여 비동기 가져오기/내보내기 기능 추가
    """
    async_import_template = 'admin/ledger/async_import.html'
    async_status_template = 'admin/ledger/async_status.html'

    # 파일 크기 임계값 (바이트) - 1MB 이상의 파일을 비동기 처리
    async_threshold_size = 0.5 * 1024 * 1024  # 0.5MB

    def import_action(self, request, *args, **kwargs):
        """기존 import 버튼을 async-import로 리다이렉트 (GET 요청 시에만)"""
        if request.method == 'GET':
            return redirect('admin:%s_%s_async_import' % (
                self.model._meta.app_label,
                self.model._meta.model_name
            ))
        return super().import_action(request, *args, **kwargs)

    def get_urls(self):
        urls = super().get_urls()
        info = self.model._meta.app_label, self.model._meta.model_name

        custom_urls = [
            path('async-import/',
                 self.admin_site.admin_view(self.async_import_view),
                 name='%s_%s_async_import' % info),
            path('async-status/<int:job_id>/',
                 self.admin_site.admin_view(self.async_status_view),
                 name='%s_%s_async_status' % info),
            path('async-progress/<int:job_id>/',
                 self.admin_site.admin_view(self.async_progress_api),
                 name='%s_%s_async_progress' % info),
            path('async-export/',
                 self.admin_site.admin_view(self.async_export_view),
                 name='%s_%s_async_export' % info),
        ]
        return custom_urls + urls

    def async_import_view(self, request):
        """비동기 가져오기 페이지"""
        if not self.has_import_permission(request):
            raise PermissionDenied

        context = {
            **self.admin_site.each_context(request),
            'title': f'{self.model._meta.verbose_name} 비동기 가져오기',
            'app_label': self.model._meta.app_label,
            'opts': self.model._meta,
            'has_view_permission': self.has_view_permission(request),
            'async_threshold_mb': self.async_threshold_size / (1024 * 1024),
        }

        if request.method == 'POST':
            if 'import_file' not in request.FILES:
                messages.error(request, '파일을 선택해주세요.')
                return TemplateResponse(request, self.async_import_template, context)

            import_file = request.FILES['import_file']
            ext = os.path.splitext(import_file.name or '')[1].lower()
            if ext not in ALLOWED_IMPORT_EXTENSIONS:
                messages.error(request, '허용되지 않는 파일 형식입니다. (.xlsx, .xls, .csv만 허용)')
                return TemplateResponse(request, self.async_import_template, context)
            if import_file.size > MAX_IMPORT_FILE_SIZE:
                messages.error(request, '파일 크기가 너무 큽니다. (최대 20MB)')
                return TemplateResponse(request, self.async_import_template, context)

            # 파일 크기 확인
            if import_file.size > self.async_threshold_size:
                # 비동기 처리
                return self._handle_async_import(request, import_file)
            else:
                # 동기 처리 (리다이렉트 대신 부모의 로직을 직접 실행하여 POST 데이터 유지)
                messages.info(request, '파일 크기가 작아 일반 가져오기로 처리됩니다.')
                return super().import_action(request)

        return TemplateResponse(request, self.async_import_template, context)

    def _handle_async_import(self, request, import_file):
        """비동기 가져오기 처리"""
        resource_type_mapping = {
            CompanyAccount: 'company_account',
            ProjectAccount: 'project_account',
            CompanyBankTransaction: 'company_bank_transaction',
            ProjectBankTransaction: 'project_bank_transaction',
            CompanyAccountingEntry: 'company_accounting_entry',
            ProjectAccountingEntry: 'project_accounting_entry',
        }
        resource_type = resource_type_mapping.get(self.model, 'unknown')

        job = ImportJob.objects.create(
            job_type='import',
            resource_type=resource_type,
            file=import_file,
            status=ImportJob.PENDING,
            creator=request.user
        )

        # 비동기 태스크 시작
        task = async_import_ledger_account.delay(
            file_path=job.file.name,
            user_id=request.user.id,
            resource_type=resource_type,
            job_id=job.id,
        )

        job.task_id = task.id
        job.status = ImportJob.PROCESSING
        job.started_at = timezone.now()
        job.save(update_fields=['task_id', 'status', 'started_at'])

        messages.success(
            request,
            f'비동기 가져오기가 시작되었습니다. 작업 ID: {job.id}'
        )

        return redirect('admin:%s_%s_async_status' % (
            self.model._meta.app_label,
            self.model._meta.model_name
        ), job_id=job.id)

    def async_status_view(self, request, job_id):
        """비동기 작업 상태 페이지"""
        job = get_object_or_404(ImportJob, id=job_id, creator=request.user)

        context = {
            **self.admin_site.each_context(request),
            'title': f'작업 상태: {job}',
            'job': job,
            'app_label': self.model._meta.app_label,
            'opts': self.model._meta,
            'has_view_permission': self.has_view_permission(request),
        }

        return TemplateResponse(request, self.async_status_template, context)

    @staticmethod
    def async_progress_api(request, job_id):
        """비동기 작업 진행률 API (완료 상태에서는 DB 쓰기 없이 조회만 수행)"""
        job = get_object_or_404(ImportJob, id=job_id, creator=request.user)

        if job.task_id and job.status not in (ImportJob.COMPLETED, ImportJob.FAILED):
            task_result = AsyncResult(job.task_id)

            if task_result.state == 'SUCCESS':
                result = task_result.result if isinstance(task_result.result, dict) else {}
                if result.get('success'):
                    job.status = ImportJob.COMPLETED
                    if job.job_type == 'export':
                        record_count = result.get('record_count', 0)
                        job.total_records = record_count
                        job.processed_records = record_count
                        job.success_count = record_count
                    else:
                        job.total_records = result.get('total_rows', 0)
                        job.processed_records = result.get('new_records', 0) + result.get('updated_records', 0)
                        job.success_count = job.processed_records
                        job.error_count = result.get('error_count', 0)
                        if result.get('errors'):
                            job.error_message = '\n'.join(str(e)[:200] for e in result['errors'][:10])
                else:
                    job.status = ImportJob.FAILED
                    job.error_count = result.get('error_count', 0)
                    raw_errors = result.get('errors') or ([result['error']] if result.get('error') else [])
                    job.error_message = '\n'.join(str(e)[:200] for e in raw_errors[:10])
                job.completed_at = timezone.now()
                job.save()

            elif task_result.state == 'FAILURE':
                job.status = ImportJob.FAILED
                job.completed_at = timezone.now()
                job.error_message = '작업 처리 중 오류가 발생했습니다. 관리자에게 문의하세요.'
                job.save()

        download_url = None
        if job.result_file:
            try:
                download_url = job.result_file.url
            except Exception:
                download_url = None

        return JsonResponse({
            'status': job.status,
            'progress': job.progress,
            'processed': job.processed_records,
            'total': job.total_records,
            'success_count': job.success_count,
            'error_count': job.error_count,
            'error_message': job.error_message,
            'download_url': download_url,
            'completed': job.status in [ImportJob.COMPLETED, ImportJob.FAILED],
            'duration': str(job.duration) if job.duration else None,
        })

    def async_export_view(self, request):
        """비동기 내보내기 처리 (POST 전용 + 호출자 RLS 교차 검증)"""
        if not self.has_export_permission(request):
            raise PermissionDenied
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])

        raw_ids = request.POST.getlist('ids')
        if not raw_ids:
            messages.error(request, '내보낼 항목을 선택해주세요.')
            return redirect('admin:%s_%s_changelist' % (
                self.model._meta.app_label,
                self.model._meta.model_name
            ))

        parsed_ids = []
        for raw_id in raw_ids:
            try:
                parsed_ids.append(int(raw_id))
            except (ValueError, TypeError):
                continue

        # 호출자의 get_queryset(request)로 교차 필터링하여 크로스-테넌트 IDOR 차단
        authorized_ids = list(
            self.get_queryset(request).filter(pk__in=parsed_ids).values_list('pk', flat=True)
        ) if parsed_ids else []

        if not authorized_ids:
            raise PermissionDenied('내보내기 권한이 있는 항목이 없습니다.')

        if len(authorized_ids) >= 1000:
            resource_type_mapping = {
                CompanyAccount: 'company_account',
                ProjectAccount: 'project_account',
                CompanyBankTransaction: 'company_bank_transaction',
                ProjectBankTransaction: 'project_bank_transaction',
                CompanyAccountingEntry: 'company_accounting_entry',
                ProjectAccountingEntry: 'project_accounting_entry',
            }
            resource_type = resource_type_mapping.get(self.model, 'unknown')

            job = ImportJob.objects.create(
                job_type='export',
                resource_type=resource_type,
                status=ImportJob.PENDING,
                creator=request.user,
                total_records=len(authorized_ids)
            )

            task = async_export_ledger_account.delay(
                queryset_ids=authorized_ids,
                user_id=request.user.id,
                resource_type=resource_type,
                job_id=job.id,
            )

            job.task_id = task.id
            job.status = ImportJob.PROCESSING
            job.started_at = timezone.now()
            job.save(update_fields=['task_id', 'status', 'started_at'])

            messages.success(
                request,
                f'비동기 내보내기가 시작되었습니다. 작업 ID: {job.id}'
            )

            return redirect('admin:%s_%s_async_status' % (
                self.model._meta.app_label,
                self.model._meta.model_name
            ), job_id=job.id)
        else:
            return redirect('admin:%s_%s_export' % (
                self.model._meta.app_label,
                self.model._meta.model_name
            ))


@admin.register(ImportJob)
class ImportJobAdmin(admin.ModelAdmin):
    """가져오기/내보내기 작업 관리"""
    list_select_related = ('creator',)
    list_display = ('id', 'job_type', 'resource_type', 'status', 'progress_bar',
                    'success_count', 'error_count', 'creator', 'created_at', 'duration_display')
    list_filter = ('job_type', 'resource_type', 'status', 'created_at')
    search_fields = ('task_id', 'creator__username', 'error_message')
    readonly_fields = ('task_id', 'created_at', 'started_at', 'completed_at', 'duration_display')

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        return qs.filter(creator=request.user)

    def progress_bar(self, obj):
        """진행률 표시"""
        if obj.total_records > 0:
            percentage = (obj.processed_records / obj.total_records) * 100
            color = 'green' if obj.status == ImportJob.COMPLETED else 'blue' if obj.status == ImportJob.PROCESSING else 'red'
            return format_html(
                '<div style="width: 100px; background-color: #f0f0f0; border-radius: 3px;">'
                '<div style="width: {}px; height: 20px; background-color: {}; border-radius: 3px; text-align: center; line-height: 20px; color: white; font-size: 12px;">'
                '{}%</div></div>',
                int(percentage), color, int(percentage)
            )
        return '-'

    progress_bar.short_description = '진행률'

    def duration_display(self, obj):
        """작업 소요 시간 표시"""
        duration = obj.duration
        if duration:
            total_seconds = int(duration.total_seconds())
            hours, remainder = divmod(total_seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            if hours:
                return f'{hours}시간 {minutes}분 {seconds}초'
            elif minutes:
                return f'{minutes}분 {seconds}초'
            else:
                return f'{seconds}초'
        return '-'

    duration_display.short_description = '소요 시간'
