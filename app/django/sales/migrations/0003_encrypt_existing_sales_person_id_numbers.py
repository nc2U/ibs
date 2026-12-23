import logging

from django.core.exceptions import ValidationError
from django.db import migrations

from _utils.rrn_crypto import encrypt_rrn, hash_rrn, normalize_and_parse_rrn

logger = logging.getLogger(__name__)


def encrypt_existing_id_numbers(apps, schema_editor):
    """기존 평문 SalesPerson.id_number를 Fernet 암호화 + HMAC 해시 + 마스킹 표시값으로 전환"""
    SalesPerson = apps.get_model('sales', 'SalesPerson')
    qs = SalesPerson.objects.exclude(id_number='').filter(encrypted_id_number='')
    for sp in qs.iterator():
        raw = str(sp.id_number or '').strip()
        if not raw or '*' in raw:
            continue
        try:
            digits, _, _, masked = normalize_and_parse_rrn(raw)
        except ValidationError as exc:
            logger.warning(
                'SalesPerson(id=%s) 기존 주민등록번호가 정규 형식이 아니어서 암호화를 건너뜁니다: %s',
                sp.pk,
                exc.messages,
            )
            continue
        sp.id_number = masked
        sp.encrypted_id_number = encrypt_rrn(digits)
        sp.id_number_hash = hash_rrn(digits)
        sp.save(update_fields=['id_number', 'encrypted_id_number', 'id_number_hash'])


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0002_salespersonsensitiveaccesslog_and_more'),
    ]

    operations = [
        migrations.RunPython(encrypt_existing_id_numbers, reverse_code=migrations.RunPython.noop),
    ]
