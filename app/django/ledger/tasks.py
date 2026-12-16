import logging
import os
import tempfile

from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from apiV1.permissions._utils import (
    get_company_ids_with_permission,
    get_locked_hq_company_ids,
    get_project_ids_with_permission,
)
from ledger.services.sync_payment_contract import bulk_import_context
from .models import (
    CompanyAccount, ProjectAccount,
    CompanyBankTransaction, ProjectBankTransaction,
    CompanyAccountingEntry, ProjectAccountingEntry,
    ImportJob,
)
from .resources import (
    CompanyAccountResource, ProjectAccountResource,
    CompanyBankTransactionResource, ProjectBankTransactionResource,
    CompanyAccountingEntryResource, ProjectAccountingEntryResource
)

logger = logging.getLogger(__name__)
User = get_user_model()
MAX_EXPORT_RECORDS = 100000


def _authorize_export_queryset(model_class, queryset_ids, user):
    """호출자 권한(HQ 격리 및 status='9' 잠금 제외 포함)에 맞게 Export 대상을 재필터링"""
    qs = model_class.objects.filter(id__in=queryset_ids[:MAX_EXPORT_RECORDS])

    if model_class in (CompanyBankTransaction, CompanyAccountingEntry):
        qs = qs.exclude(company_id__in=get_locked_hq_company_ids())
        if not user.is_superuser:
            qs = qs.filter(company_id__in=get_company_ids_with_permission(user, 'hq.ledger.read'))
    elif model_class in (ProjectBankTransaction, ProjectAccountingEntry):
        qs = qs.exclude(project__issue_project__status='9')
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            qs = qs.filter(project_id__in=get_project_ids_with_permission(user, 'ledger.read'))

    if model_class is CompanyBankTransaction:
        qs = qs.select_related('company', 'bank_account', 'sort', 'creator')
    elif model_class is ProjectBankTransaction:
        qs = qs.select_related('project', 'bank_account', 'sort', 'creator')
    elif model_class is CompanyAccountingEntry:
        qs = qs.select_related('company', 'account', 'affiliate')
    elif model_class is ProjectAccountingEntry:
        qs = qs.select_related('project', 'account', 'contract')
    elif model_class in (CompanyAccount, ProjectAccount):
        qs = qs.select_related('parent')

    return qs


def _detect_import_format(file_path: str) -> str:
    ext = os.path.splitext(file_path or '')[1].lower()
    if ext == '.csv':
        return 'csv'
    if ext == '.xls':
        return 'xls'
    return 'xlsx'


def _update_import_job(job_id, **fields):
    if not job_id:
        return
    try:
        ImportJob.objects.filter(pk=job_id).update(**fields)
    except Exception:
        logger.warning(f"Failed to update ImportJob(pk={job_id})", exc_info=True)


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=300,  # 5분 최대 지연
    max_retries=3,
    retry_jitter=True
)
def async_import_ledger_account(
    self,
    file_path: str,
    user_id: int,
    resource_type: str = 'company_bank_transaction',
    job_id: int = None,
) -> dict:
    """Ledger 관련 데이터를 비동기로 가져오기"""
    try:
        user = User.objects.get(id=user_id)

        resource_mapping = {
            'company_account': (CompanyAccountResource, 'CompanyAccount'),
            'project_account': (ProjectAccountResource, 'ProjectAccount'),
            'company_bank_transaction': (CompanyBankTransactionResource, 'CompanyBankTransaction'),
            'project_bank_transaction': (ProjectBankTransactionResource, 'ProjectBankTransaction'),
            'company_accounting_entry': (CompanyAccountingEntryResource, 'CompanyAccountingEntry'),
            'project_accounting_entry': (ProjectAccountingEntryResource, 'ProjectAccountingEntry'),
        }

        if resource_type not in resource_mapping:
            raise ValueError(f"Unknown resource_type: {resource_type}")

        resource_class, model_name = resource_mapping[resource_type]
        if issubclass(resource_class, (CompanyBankTransactionResource, ProjectBankTransactionResource,
                                       CompanyAccountingEntryResource, ProjectAccountingEntryResource)):
            resource = resource_class(user=user)
        else:
            resource = resource_class()

        file_format = _detect_import_format(file_path)
        with default_storage.open(file_path, 'rb') as uploaded_file:
            raw_bytes = uploaded_file.read()

        from tablib import Dataset
        dataset = Dataset()
        dataset.load(raw_bytes, format=file_format)

        original_row_count = len(dataset)
        cleaned_dataset = Dataset(headers=dataset.headers)
        removed_rows = 0

        for row in dataset:
            has_data = False
            for field in row:
                if field is not None:
                    field_str = str(field).strip()
                    if field_str and field_str not in ['', 'None', 'null', 'NaN']:
                        has_data = True
                        break

            if has_data:
                cleaned_dataset.append(row)
            else:
                removed_rows += 1

        dataset = cleaned_dataset
        logger.info(f"Removed {removed_rows} empty rows from {original_row_count} total rows. Final dataset: {len(dataset)} rows")

        # 1. Dry run 검증 (django-import-export 4.4.1 에러 API 준수)
        dry_run_result = resource.import_data(dataset, dry_run=True, raise_errors=False)

        if dry_run_result.has_errors() or dry_run_result.has_validation_errors():
            base_errors = [str(getattr(e, 'error', e))[:200] for e in dry_run_result.base_errors]
            row_errors = [
                {'row_number': num, 'errors': [str(getattr(err, 'error', err))[:200] for err in errs]}
                for num, errs in dry_run_result.row_errors()
            ]
            invalid_errors = [
                {'row_number': getattr(inv, 'number', None), 'errors': [str(inv.error)[:200]]}
                for inv in getattr(dry_run_result, 'invalid_rows', [])
            ]
            all_row_errors = row_errors + invalid_errors
            error_summary = base_errors + [
                f"Row {item['row_number']}: {', '.join(item['errors'])}" for item in all_row_errors[:10]
            ]

            import_result = {
                'success': False,
                'model': model_name,
                'total_rows': len(dataset),
                'new_records': 0,
                'updated_records': 0,
                'skipped_records': len(dataset),
                'error_count': len(base_errors) + len(all_row_errors),
                'errors': error_summary,
                'row_errors': all_row_errors[:100],
            }
            _update_import_job(
                job_id,
                status=ImportJob.FAILED,
                total_records=len(dataset),
                error_count=import_result['error_count'],
                error_message='\n'.join(error_summary[:10]),
                error_details=import_result['row_errors'],
                completed_at=timezone.now(),
            )
            logger.warning(f"Import validation failed for user {user.username}: {error_summary[:5]}")
            if hasattr(settings, 'EMAIL_HOST') and settings.EMAIL_HOST:
                send_import_error_email(user.email, '\n'.join(error_summary[:5]))
            return import_result

        # 2. 검증 통과 시 원자적 실행 (bulk_import_context로 예외 시 플래그 안전 복구)
        with bulk_import_context():
            with transaction.atomic():
                result = resource.import_data(dataset, dry_run=False, raise_errors=True)

        success_count = result.totals.get('new', 0) + result.totals.get('update', 0)
        import_result = {
            'success': True,
            'model': model_name,
            'total_rows': len(dataset),
            'new_records': result.totals.get('new', 0),
            'updated_records': result.totals.get('update', 0),
            'skipped_records': result.totals.get('skip', 0),
            'error_count': 0,
            'errors': [],
        }
        _update_import_job(
            job_id,
            status=ImportJob.COMPLETED,
            total_records=len(dataset),
            processed_records=success_count,
            success_count=success_count,
            error_count=0,
            completed_at=timezone.now(),
        )

        if hasattr(settings, 'EMAIL_HOST') and settings.EMAIL_HOST:
            send_import_success_email(user.email, import_result)

        logger.info(f"Import completed successfully for user {user.username}: {import_result}")
        return import_result

    except Exception as e:
        error_msg = f"Import failed for user {user_id}: {str(e)}"
        logger.error(error_msg, exc_info=True)

        if self.request.retries < self.max_retries:
            countdown = 2 ** self.request.retries
            logger.warning(
                f"Retrying import task in {countdown} seconds (attempt {self.request.retries + 1}/{self.max_retries})"
            )
            raise self.retry(exc=e, countdown=countdown)

        _update_import_job(
            job_id,
            status=ImportJob.FAILED,
            error_message='데이터 가져오기 중 오류가 발생했습니다. 관리자에게 문의하세요.',
            completed_at=timezone.now(),
        )
        try:
            user = User.objects.get(id=user_id)
            if hasattr(settings, 'EMAIL_HOST') and settings.EMAIL_HOST:
                send_import_error_email(user.email, '데이터 가져오기 처리 중 오류가 발생했습니다.')
        except Exception as email_err:
            logger.warning(f"Failed to send import error email: {email_err}")

        return {
            'success': False,
            'error': '데이터 가져오기 처리 중 오류가 발생했습니다.',
            'user_id': user_id,
        }


@shared_task(bind=True)
def async_export_ledger_account(
    self,
    queryset_ids: list,
    user_id: int,
    resource_type: str = 'company_bank_transaction',
    job_id: int = None,
) -> dict:
    """Ledger 관련 데이터를 비동기로 내보내기 (호출자 RLS 재검증 및 ImportJob 결과 저장)"""
    try:
        user = User.objects.get(id=user_id)

        resource_model_mapping = {
            'company_account': (CompanyAccountResource, CompanyAccount, 'CompanyAccount'),
            'project_account': (ProjectAccountResource, ProjectAccount, 'ProjectAccount'),
            'company_bank_transaction': (CompanyBankTransactionResource, CompanyBankTransaction,
                                         'CompanyBankTransaction'),
            'project_bank_transaction': (ProjectBankTransactionResource, ProjectBankTransaction,
                                         'ProjectBankTransaction'),
            'company_accounting_entry': (CompanyAccountingEntryResource, CompanyAccountingEntry,
                                         'CompanyAccountingEntry'),
            'project_accounting_entry': (ProjectAccountingEntryResource, ProjectAccountingEntry,
                                         'ProjectAccountingEntry'),
        }

        if resource_type not in resource_model_mapping:
            raise ValueError(f"Unknown resource_type: {resource_type}")

        resource_class, model_class, model_name = resource_model_mapping[resource_type]

        # 태스크 내부에서 호출자 권한/잠금 재필터링 + select_related 적용 + 최대 건수 제한
        queryset = _authorize_export_queryset(model_class, queryset_ids, user)
        record_count = queryset.count()

        resource = resource_class()
        dataset = resource.export(queryset)

        file_format = 'xlsx'
        export_data = dataset.export(file_format)
        file_name = f'{model_name.lower()}_{user_id}_{self.request.id or "sync"}.{file_format}'

        if job_id:
            job = ImportJob.objects.filter(pk=job_id).first()
            if job:
                job.result_file.save(file_name, ContentFile(export_data), save=False)
                job.status = ImportJob.COMPLETED
                job.total_records = record_count
                job.processed_records = record_count
                job.success_count = record_count
                job.completed_at = timezone.now()
                job.save()
                saved_path = job.result_file.name
            else:
                saved_path = default_storage.save(f'exports/{file_name}', ContentFile(export_data))
        else:
            saved_path = default_storage.save(f'exports/{file_name}', ContentFile(export_data))

        export_result = {
            'success': True,
            'model': model_name,
            'file_path': saved_path,
            'file_url': default_storage.url(saved_path) if hasattr(default_storage, 'url') else None,
            'record_count': record_count,
        }

        if hasattr(settings, 'EMAIL_HOST') and settings.EMAIL_HOST:
            send_export_success_email(user.email, export_result)

        logger.info(f"Export completed successfully for user {user.username}: {model_name} ({record_count} rows)")
        return export_result

    except Exception as e:
        logger.error(f"Export failed for user {user_id}: {str(e)}", exc_info=True)
        _update_import_job(
            job_id,
            status=ImportJob.FAILED,
            error_message='데이터 내보내기 처리 중 오류가 발생했습니다.',
            completed_at=timezone.now(),
        )
        try:
            user = User.objects.get(id=user_id)
            if hasattr(settings, 'EMAIL_HOST') and settings.EMAIL_HOST:
                send_export_error_email(user.email, '데이터 내보내기 처리 중 오류가 발생했습니다.')
        except Exception as email_err:
            logger.warning(f"Failed to send export error email: {email_err}")

        return {
            'success': False,
            'error': '데이터 내보내기 처리 중 오류가 발생했습니다.',
            'user_id': user_id
        }


def send_import_success_email(user_email: str, result: dict):
    """가져오기 성공 이메일 발송"""
    subject = f"[IBS] {result['model']} 데이터 가져오기 완료"
    message = f"""
안녕하세요,

{result['model']} 데이터 가져오기가 성공적으로 완료되었습니다.

처리 결과:
- 전체 행: {result['total_rows']}
- 새로 생성: {result['new_records']}
- 업데이트: {result['updated_records']}
- 건너뜀: {result['skipped_records']}
- 오류: {result['error_count']}

{f"오류 내용: {', '.join(result['errors'][:5])}" if result['errors'] else ""}

감사합니다.
IBS 시스템
    """

    send_mail(
        subject,
        message,
        settings.DEFAULT_FROM_EMAIL,
        [user_email],
        fail_silently=True
    )


def send_import_error_email(user_email: str, error_msg: str):
    """가져오기 오류 이메일 발송"""
    subject = "[IBS] 데이터 가져오기 오류 발생"
    message = f"""
안녕하세요,

데이터 가져오기 중 오류가 발생했습니다.

오류 내용: {error_msg}

관리자에게 문의하시기 바랍니다.

감사합니다.
IBS 시스템
    """

    send_mail(
        subject,
        message,
        settings.DEFAULT_FROM_EMAIL,
        [user_email],
        fail_silently=True
    )


def send_export_success_email(user_email: str, result: dict):
    """내보내기 성공 이메일 발송"""
    subject = f"[IBS] {result['model']} 데이터 내보내기 완료"
    message = f"""
안녕하세요,

{result['model']} 데이터 내보내기가 성공적으로 완료되었습니다.

처리 결과:
- 내보낸 레코드: {result['record_count']}개
- 파일 경로: {result['file_path']}
{f"- 다운로드 링크: {result['file_url']}" if result['file_url'] else ""}

감사합니다.
IBS 시스템
    """

    send_mail(
        subject,
        message,
        settings.DEFAULT_FROM_EMAIL,
        [user_email],
        fail_silently=True
    )


def send_export_error_email(user_email: str, error_msg: str):
    """내보내기 오류 이메일 발송"""
    subject = "[IBS] 데이터 내보내기 오류 발생"
    message = f"""
안녕하세요,

데이터 내보내기 중 오류가 발생했습니다.

오류 내용: {error_msg}

관리자에게 문의하시기 바랍니다.

감사합니다.
IBS 시스템
    """

    send_mail(
        subject,
        message,
        settings.DEFAULT_FROM_EMAIL,
        [user_email],
        fail_silently=True
    )

