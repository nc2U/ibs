import re
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.contrib.postgres.indexes import GinIndex
from django.db import models

from _utils.file_cleanup import file_cleanup_signals
from _utils.file_upload import get_meeting_file_path, populate_file_meta
from work.models.issue import validate_work_upload_file
from work.models.project import IssueProject


def parse_other_attendees(text: str) -> list[str]:
    """
    외부 참석자 텍스트를 개별 참석자 명단 리스트로 정규화 파싱합니다.
    - 쉼표(,), 세미콜론(;), 줄바꿈(\n)을 구분자로 처리하되,
      괄호 ( ) 또는 [ ] 내부의 쉼표는 구분자로 처리하지 않고 보존합니다.
    - 각 항목의 양끝 공백을 제거하고 빈 항목은 제외합니다.
    """
    if not text or not text.strip():
        return []
    pattern = r'[,;\n\r]+(?![^(\[]*[)\]])'
    tokens = re.split(pattern, text)
    return [t.strip() for t in tokens if t.strip()]


class MeetingCategory(models.Model):
    project = models.ForeignKey(IssueProject, on_delete=models.CASCADE, verbose_name='워크스페이스',
                                related_name='meeting_categories', null=True, blank=True,
                                help_text='미지정 시 전체 워크스페이스 공용 카테고리로 사용')
    name = models.CharField('카테고리명', max_length=100)
    description = models.CharField('설명', max_length=255, blank=True, default='')
    color = models.CharField('색상', max_length=20, blank=True, default='')
    order = models.PositiveSmallIntegerField('정렬', default=1)

    class Meta:
        ordering = ('order', 'id')
        verbose_name = '07. 회의 카테고리'
        verbose_name_plural = '07. 회의 카테고리'

    def __str__(self):
        return self.name


class Meeting(models.Model):
    project = models.ForeignKey(IssueProject, on_delete=models.PROTECT, verbose_name='워크스페이스',
                                related_name='meetings')
    title = models.CharField('회의 제목', max_length=255)
    category = models.ForeignKey(MeetingCategory, on_delete=models.SET_NULL, null=True, blank=True,
                                 verbose_name='카테고리', related_name='meetings')
    MEETING_STATUS_CHOICES = (('1', '준비'), ('2', '종료'), ('3', '취소'))
    status = models.CharField('회의 상태', max_length=1, choices=MEETING_STATUS_CHOICES, default='1')
    is_confirmed = models.BooleanField('확정 여부', default=False)
    agenda = models.TextField('회의 의제', blank=True, default='',
                              help_text='회의에서 논의할 주요 의제 (사전 공유용)')
    content = models.TextField('회의 내용', blank=True, default='')
    decisions = models.TextField('주요 결정 사항', blank=True, default='',
                                 help_text='회의를 통해 확정된 합의 내용')
    action_items = models.TextField('후속 조치 사항', blank=True, default='',
                                    help_text='누가, 언제까지, 무엇을 할 것인가?')
    meeting_date = models.DateTimeField('회의 일시', null=True, blank=True)
    location = models.CharField('회의 장소', max_length=255, blank=True, default='',
                                help_text='회의가 진행된 장소 (예: 본사 대회의실, 구청 미팅룸, Zoom 링크 등)')
    attendees = models.ManyToManyField(settings.AUTH_USER_MODEL, verbose_name='참석자', related_name='meetings_attended',
                                       blank=True)
    other_attendees = models.CharField('기타 참석자', max_length=255, blank=True, default='',
                                       help_text='사용자(멤버)가 아닌 외부 참석자 명단')

    created = models.DateTimeField('등록일', auto_now_add=True)
    updated = models.DateTimeField('수정일', auto_now=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, verbose_name='작성자',
                                related_name='created_meetings')
    updater = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                verbose_name='수정자', related_name='updated_meetings')

    class Meta:
        ordering = ('-meeting_date', '-created')
        verbose_name = '08. 회의록'
        verbose_name_plural = '08. 회의록'
        indexes = [
            GinIndex(fields=['title'], opclasses=['gin_trgm_ops'], name='work_meeting_title_trgm'),
            GinIndex(fields=['agenda'], opclasses=['gin_trgm_ops'], name='work_meeting_agenda_trgm'),
            GinIndex(fields=['decisions'], opclasses=['gin_trgm_ops'], name='work_meeting_dec_trgm'),
        ]

    def __str__(self):
        return self.title

    @property
    def attendees_count(self) -> int:
        """시스템 사용자 참석자 수 (메모리 캐시를 활용하여 N+1 쿼리 방지)"""
        return len(self.attendees.all())

    @property
    def other_attendees_list(self) -> list[str]:
        """외부 참석자 명단 리스트"""
        return parse_other_attendees(self.other_attendees)

    @property
    def other_attendees_count(self) -> int:
        """외부 참석자 수"""
        return len(self.other_attendees_list)

    @property
    def total_attendees_count(self) -> int:
        """총 참석자 수 (시스템 사용자 참석자 + 외부 참석자)"""
        return self.attendees_count + self.other_attendees_count

    def clean(self):
        super().clean()
        errors = {}
        if self.category and self.category.project_id:
            if self.project_id and self.category.project_id != self.project_id:
                errors['category'] = '지정된 카테고리는 현재 워크스페이스에 속한 카테고리가 아닙니다.'

        if self.is_confirmed and self.status != '2':
            errors['is_confirmed'] = '회의가 종료 상태일 때만 확정할 수 있습니다.'

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)


class MeetingFile(models.Model):
    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, default=None, verbose_name='회의록',
                                related_name='files')
    file = models.FileField(
        upload_to=get_meeting_file_path, max_length=255,
        validators=[validate_work_upload_file], verbose_name='파일',
    )
    file_name = models.CharField('파일명', max_length=255, blank=True, db_index=True)
    file_type = models.CharField('타입', max_length=100, blank=True)
    file_size = models.PositiveBigIntegerField('사이즈', blank=True, null=True)
    description = models.CharField('부가설명', max_length=255, blank=True, default='')
    created = models.DateTimeField('등록일', auto_now_add=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                verbose_name='작성자')

    def __str__(self):
        return self.file_name or (self.file.name if self.file else '')

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        should_populate = False
        if self.file and (update_fields is None or 'file' in update_fields):
            if self._state.adding or not self.file_name or isinstance(getattr(self.file, '_file', None), UploadedFile):
                should_populate = True
            else:
                prev_name = MeetingFile.objects.filter(pk=self.pk).values_list('file', flat=True).first()
                if prev_name != self.file.name:
                    should_populate = True
        if should_populate:
            populate_file_meta(self)
        super().save(*args, **kwargs)


file_cleanup_signals(MeetingFile)  # 파일인스턴스 직접 삭제시


class MeetingLink(models.Model):
    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, default=None, verbose_name='회의록',
                                related_name='links')
    link = models.URLField('링크 URL', max_length=500)
    name = models.CharField('링크 이름(파일명)', max_length=255)
    hit = models.PositiveIntegerField('클릭수', default=0)
    created = models.DateTimeField('등록일', auto_now_add=True)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                verbose_name='작성자')

    def __str__(self):
        return self.name
