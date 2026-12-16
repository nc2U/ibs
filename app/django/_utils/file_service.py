import json
import logging
import os
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from rest_framework.exceptions import ValidationError

logger = logging.getLogger(__name__)

MAX_UPLOAD_FILE_SIZE = 50 * 1024 * 1024  # 50MB
BLOCKED_UPLOAD_EXTENSIONS = frozenset({
    '.html', '.htm', '.svg', '.svgz', '.xhtml', '.xml', '.shtml', '.mhtml',
    '.js', '.mjs', '.vbs', '.hta', '.jar', '.py',
    '.exe', '.sh', '.bat', '.cmd', '.ps1', '.php', '.phtml', '.jsp', '.asp', '.aspx',
})


def _validate_uploaded_file(upload_file):
    if not isinstance(upload_file, UploadedFile):
        raise ValidationError({'new_files': '파일 업로드 필드에는 실제 업로드 파일만 전송할 수 있습니다.'})
    if getattr(upload_file, 'size', 0) > MAX_UPLOAD_FILE_SIZE:
        raise ValidationError({'new_files': '업로드 파일 크기는 50MB를 초과할 수 없습니다.'})
    ext = os.path.splitext(getattr(upload_file, 'name', '') or '')[1].lower()
    if ext in BLOCKED_UPLOAD_EXTENSIONS:
        raise ValidationError({'new_files': f'보안상 허용되지 않는 파일 확장자({ext})입니다.'})


def _is_valid_pk(raw_pk) -> bool:
    if raw_pk is None or isinstance(raw_pk, bool):
        return False
    s = str(raw_pk).strip()
    return s.isdigit() and int(s) > 0


class FileService:
    @staticmethod
    def manage_files(instance, initial_data, creator=None, file_model=None,
                     related_name='meeting', new_files_key='new_files'):
        """
        Generic file management for models with associated file models.
        - instance: The model instance (e.g., Meeting, News, Post)
        - initial_data: The raw request data (QueryDict)
        - creator: The user performing the action (optional — only used if the model has a creator field)
        - file_model: The file model class (e.g., MeetingFile, NewsFile, PostFile)
        - related_name: The field name in the file model pointing to the instance
        - new_files_key: QueryDict key for new file uploads (default: 'new_files')
        """

        def get_list(data, key):
            if hasattr(data, 'getlist'):
                return data.getlist(key, [])
            val = data.get(key, [])
            return val if isinstance(val, list) else []

        # 1. Add new files (supports both descriptions and new_descs)
        new_files = get_list(initial_data, new_files_key)
        descriptions = get_list(initial_data, 'descriptions') or get_list(initial_data, 'new_descs')

        for i, upload_file in enumerate(new_files):
            _validate_uploaded_file(upload_file)
            file_data = {
                related_name: instance,
                'file': upload_file
            }
            if creator is not None:
                file_data['creator'] = creator
            if descriptions and hasattr(file_model, 'description'):
                file_data['description'] = descriptions[i] if i < len(descriptions) else ''
            file_model.objects.create(**file_data)

        # 2. Existing file modifications/deletions/replacements (via JSON)
        old_files = get_list(initial_data, 'files')
        cng_pks = get_list(initial_data, 'cngPks')
        cng_files = get_list(initial_data, 'cngFiles')
        cng_maps = dict(zip([str(pk) for pk in cng_pks], cng_files))

        for json_file in old_files:
            if not json_file:
                continue
            if isinstance(json_file, dict):
                file_data = json_file
            elif isinstance(json_file, str):
                if not json_file.strip():
                    continue
                try:
                    file_data = json.loads(json_file)
                except (json.JSONDecodeError, ValueError):
                    continue
            else:
                continue
            if not isinstance(file_data, dict):
                continue
            raw_pk = file_data.get('pk')
            if not _is_valid_pk(raw_pk):
                continue
            pk = str(raw_pk).strip()

            if file_data.get('del'):
                file_model.objects.filter(pk=pk, **{related_name: instance}).delete()
                continue

            cng_file = cng_maps.get(pk)
            if cng_file is not None and cng_file != '':
                _validate_uploaded_file(cng_file)
                try:
                    file_obj = file_model.objects.get(pk=pk, **{related_name: instance})
                    old_file_name = file_obj.file.name
                    file_obj.file = cng_file
                    if hasattr(file_obj, 'file_name'):
                        file_obj.file_name = ''
                    if creator is not None:
                        file_obj.creator = creator
                    file_obj.save()
                    if old_file_name:
                        transaction.on_commit(lambda name=old_file_name: default_storage.delete(name))
                except file_model.DoesNotExist:
                    pass
                except ValidationError:
                    raise
                except Exception as e:
                    logger.error("파일 처리 중 오류 발생: %s", e)

        # 3. Single file edit (Meeting/Issue pattern)
        edit_file = initial_data.get('edit_file')
        if _is_valid_pk(edit_file):
            try:
                meeting_file = file_model.objects.get(pk=str(edit_file).strip(), **{related_name: instance})
                old_file_name = None

                cng_file = initial_data.get('cng_file')
                if cng_file is not None and cng_file != '':
                    _validate_uploaded_file(cng_file)
                    old_file_name = meeting_file.file.name if meeting_file.file else None
                    meeting_file.file = cng_file
                    if hasattr(meeting_file, 'file_name'):
                        meeting_file.file_name = ''

                edit_file_desc = initial_data.get('edit_file_desc')
                if edit_file_desc is not None and hasattr(meeting_file, 'description'):
                    meeting_file.description = edit_file_desc

                if creator is not None:
                    meeting_file.creator = creator

                meeting_file.save()

                if old_file_name:
                    transaction.on_commit(lambda name=old_file_name: default_storage.delete(name))
            except file_model.DoesNotExist:
                pass
            except ValidationError:
                raise
            except Exception as e:
                logger.error("단일 파일 수정 중 오류 발생: %s", e)

        # 4. Single file deletion (direct)
        del_file = initial_data.get('del_file')
        if _is_valid_pk(del_file):
            file_model.objects.filter(pk=str(del_file).strip(), **{related_name: instance}).delete()

        # 5. Multi-file deletion (direct)
        files_del = [str(pk).strip() for pk in get_list(initial_data, 'files_del') if _is_valid_pk(pk)]
        if files_del:
            file_model.objects.filter(pk__in=files_del, **{related_name: instance}).delete()
