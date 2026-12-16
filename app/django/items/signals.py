from django.core.exceptions import ValidationError
from django.db.models.signals import m2m_changed, pre_delete
from django.dispatch import receiver

from .models import HouseUnit, KeyUnit, OptionItem, UnitType


@receiver(pre_delete, sender=KeyUnit)
def prevent_delete_contracted_key_unit(sender, instance, **kwargs):
    """QuerySet.delete() 등 일괄 삭제 경로에서도 계약 체결 KeyUnit 삭제를 차단합니다."""
    if hasattr(instance, 'contract') and instance.contract is not None:
        raise ValidationError('계약이 체결된 계약 유닛은 삭제할 수 없습니다.')


@receiver(pre_delete, sender=HouseUnit)
def prevent_delete_contracted_house_unit(sender, instance, **kwargs):
    """QuerySet.delete() 등 일괄 삭제 경로에서도 계약 체결 세대(호수) 삭제를 차단합니다."""
    if instance.key_unit_id and instance.key_unit and hasattr(instance.key_unit, 'contract') and instance.key_unit.contract is not None:
        raise ValidationError('계약이 체결된 세대(호수)는 삭제할 수 없습니다.')


@receiver(m2m_changed, sender=OptionItem.types.through)
def validate_option_item_types_project(sender, instance, action, pk_set, **kwargs):
    """OptionItem.types M2M 추가 시 옵션 품목과 타입의 프로젝트 일치를 검증합니다."""
    if action == 'pre_add' and pk_set and getattr(instance, 'project_id', None):
        if UnitType.objects.filter(pk__in=pk_set).exclude(project_id=instance.project_id).exists():
            raise ValidationError('옵션 품목의 프로젝트와 타입 구분의 프로젝트가 일치해야 합니다.')
