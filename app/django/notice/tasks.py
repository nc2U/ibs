from email.utils import formataddr, parseaddr
import html
import logging
import re
import smtplib

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.html import strip_tags

from notice.utils import sanitize_email_html

logger = logging.getLogger(__name__)

_TEMPLATE_VAR_RE = re.compile(r'\{\{\s*([^{}]+?)\s*\}\}')
_SMTP_RECONNECT_INTERVAL = 100


def _render_template(template_text: str, context: dict, *, escape_html: bool = False) -> str:
    """단일 패스 치환으로 백슬래시 인젝션·2차 치환 및 HTML XSS를 방지하며 {{ 변수 }} 치환"""
    if not template_text:
        return ''
    lower_ctx = {str(k).lower(): str(v or '') for k, v in context.items()}

    def _replace(match):
        key = match.group(1).strip().lower()
        if key not in lower_ctx:
            return match.group(0)
        val = lower_ctx[key]
        return html.escape(val, quote=True) if escape_html else val

    return _TEMPLATE_VAR_RE.sub(_replace, template_text)


@shared_task(bind=True, max_retries=1)
def send_mass_email_task(self, email_notice_id: int):
    """
    대량 계약자 이메일 비동기 발송 태스크.
    각 계약자별 로그 레코드를 마스터 DB('default')에서 조회하여 개별 치환 후 전송.
    """
    from notice.models import EmailNotice, EmailSendLog

    try:
        notice = (
            EmailNotice.objects.using('default')
            .select_related('project__issue_project')
            .get(pk=email_notice_id)
        )
    except EmailNotice.DoesNotExist as exc:
        if self.request.retries < self.max_retries:
            raise self.retry(exc=exc, countdown=5)
        logger.error("EmailNotice %s not found in default DB.", email_notice_id)
        return {'status': 'error', 'message': 'EmailNotice not found.'}

    issue_project = getattr(notice.project, 'issue_project', None) if notice.project else None
    if issue_project and issue_project.status == '9':
        logger.warning("Aborting EmailNotice %s: workspace is locked (status='9').", email_notice_id)
        EmailNotice.objects.using('default').filter(pk=email_notice_id).update(
            status='failed',
            completed_at=timezone.now(),
        )
        return {'status': 'aborted', 'notice_id': email_notice_id}

    claimed = (
        EmailNotice.objects.using('default')
        .filter(pk=email_notice_id, status='pending')
        .update(status='sending')
    )
    if not claimed:
        logger.info("Skipping EmailNotice %s: already claimed or processed.", email_notice_id)
        return {'status': 'skipped', 'notice_id': email_notice_id}

    raw_default = getattr(settings, 'DEFAULT_FROM_EMAIL', 'no-reply@ibs.local')
    default_name, default_addr = parseaddr(raw_default)
    verified_addr = (default_addr or raw_default).strip()
    clean_sender_name = ' '.join((notice.sender_name or '').splitlines()).strip()
    actual_name = clean_sender_name or default_name
    from_email = formataddr((actual_name, verified_addr)) if actual_name else verified_addr

    custom_reply_email = ' '.join((notice.sender_email or '').splitlines()).strip()
    reply_to = [custom_reply_email] if custom_reply_email and custom_reply_email != verified_addr else None

    project_name = notice.project.name if notice.project else ''
    sanitized_html_template = sanitize_email_html(notice.content)

    connection = get_connection()
    try:
        connection.open()
    except Exception as exc:
        logger.exception("SMTP initial connection open failed for EmailNotice %s", email_notice_id)
        if self.request.retries < self.max_retries:
            EmailNotice.objects.using('default').filter(pk=email_notice_id, status='sending').update(
                status='pending'
            )
            raise self.retry(exc=exc, countdown=30)
        EmailNotice.objects.using('default').filter(pk=email_notice_id).update(
            status='failed',
            completed_at=timezone.now(),
        )
        return {'status': 'error', 'notice_id': email_notice_id}

    soft_timed_out = False
    sent_in_session = 0

    try:
        logs = (
            EmailSendLog.objects.using('default')
            .filter(email_notice_id=email_notice_id, status='pending')
            .order_by('id')
            .iterator(chunk_size=200)
        )
        for log in logs:
            try:
                context = {
                    '계약자명': log.recipient_name,
                    'name': log.recipient_name,
                    '동호수': log.unit_info,
                    'unit': log.unit_info,
                    '프로젝트명': project_name,
                    'project': project_name,
                }
                rendered_title = ' '.join(
                    _render_template(notice.title, context, escape_html=False).splitlines()
                ).strip()
                rendered_html = _render_template(sanitized_html_template, context, escape_html=True)
                text_content = strip_tags(rendered_html)

                if sent_in_session >= _SMTP_RECONNECT_INTERVAL:
                    try:
                        connection.close()
                    except Exception:
                        pass
                    connection.open()
                    sent_in_session = 0

                msg = EmailMultiAlternatives(
                    subject=rendered_title,
                    body=text_content,
                    from_email=from_email,
                    to=[log.recipient_email],
                    reply_to=reply_to,
                    connection=connection,
                )
                msg.attach_alternative(rendered_html, 'text/html')

                try:
                    msg.send(fail_silently=False)
                except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, OSError, TimeoutError):
                    try:
                        connection.close()
                    except Exception:
                        pass
                    connection.open()
                    sent_in_session = 0
                    msg.connection = connection
                    msg.send(fail_silently=False)

                sent_in_session += 1
                log.status = 'success'
                log.sent_at = timezone.now()
                log.save(update_fields=['status', 'sent_at'])
            except SoftTimeLimitExceeded:
                soft_timed_out = True
                logger.warning("SoftTimeLimitExceeded while processing EmailNotice %s", email_notice_id)
                raise
            except Exception as exc:
                logger.exception(
                    "Email send failed for EmailNotice %s log_id=%s", email_notice_id, log.pk
                )
                log.status = 'fail'
                log.error_message = f'{type(exc).__name__}: 이메일 전송 오류'
                log.sent_at = timezone.now()
                log.save(update_fields=['status', 'error_message', 'sent_at'])
    finally:
        if connection:
            try:
                connection.close()
            except Exception as close_exc:
                logger.warning("Error closing SMTP connection: %s", type(close_exc).__name__)

        counts = EmailSendLog.objects.using('default').filter(email_notice_id=email_notice_id).aggregate(
            success=Count('id', filter=Q(status='success')),
            fail=Count('id', filter=Q(status='fail')),
            pending=Count('id', filter=Q(status='pending')),
        )
        success_count = counts['success'] or 0
        fail_count = counts['fail'] or 0
        pending_count = counts['pending'] or 0

        notice.success_count = success_count
        notice.fail_count = fail_count
        if soft_timed_out and pending_count > 0:
            notice.status = 'pending'
            notice.completed_at = None
        else:
            notice.status = 'failed' if success_count == 0 and fail_count > 0 else 'completed'
            notice.completed_at = timezone.now()
        notice.save(update_fields=['success_count', 'fail_count', 'status', 'completed_at'])

    return {
        'notice_id': email_notice_id,
        'success': success_count,
        'fail': fail_count,
    }
