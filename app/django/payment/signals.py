from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_save
from django.dispatch import receiver

from _utils.contract_price import bump_payment_summary_cache_version
from payment.models import (
    DownPayment,
    InstallmentPaymentOrder,
    PaymentPerInstallment,
    SalesPriceByGT,
)
from project.models import ProjectIncBudget


def invalidate_payment_pricing_cache(project_id, order_group_id=None, unit_type_id=None):
    """가격·회차 설정 변경 시 ContractPrice 캐시와 요약 캐시 버전을 무효화합니다."""
    if not project_id:
        return
    ContractPrice = apps.get_model('contract', 'ContractPrice')
    qs = ContractPrice.objects.using('default').filter(
        Q(contract__project_id=project_id) | Q(house_unit__unit_type__project_id=project_id),
        is_cache_valid=True,
    )
    if order_group_id is not None:
        qs = qs.filter(
            Q(contract__order_group_id=order_group_id) | Q(order_group_id=order_group_id)
        )
    if unit_type_id is not None:
        qs = qs.filter(
            Q(contract__unit_type_id=unit_type_id) | Q(house_unit__unit_type_id=unit_type_id)
        )
    qs.update(is_cache_valid=False)
    transaction.on_commit(lambda pid=project_id: bump_payment_summary_cache_version(pid))


@receiver([post_save, post_delete], sender=InstallmentPaymentOrder)
def on_installment_order_changed(sender, instance, **kwargs):
    invalidate_payment_pricing_cache(instance.project_id)


@receiver(m2m_changed, sender=InstallmentPaymentOrder.excluded_order_groups.through)
def on_installment_excluded_order_groups_changed(sender, instance, action, pk_set, **kwargs):
    if action == 'pre_add' and pk_set:
        OrderGroup = apps.get_model('contract', 'OrderGroup')
        invalid_exists = OrderGroup.objects.filter(pk__in=pk_set).exclude(
            project_id=instance.project_id
        ).exists()
        if invalid_exists:
            raise ValidationError({'excluded_order_groups': '제외 차수의 프로젝트가 납입회차의 프로젝트와 일치해야 합니다.'})
    elif action in ('post_add', 'post_remove', 'post_clear'):
        invalidate_payment_pricing_cache(instance.project_id)


@receiver([post_save, post_delete], sender=SalesPriceByGT)
def on_sales_price_changed(sender, instance, **kwargs):
    invalidate_payment_pricing_cache(
        instance.project_id,
        order_group_id=instance.order_group_id,
        unit_type_id=instance.unit_type_id,
    )


@receiver([post_save, post_delete], sender=PaymentPerInstallment)
def on_payment_per_installment_changed(sender, instance, **kwargs):
    project_id = None
    order_group_id = None
    unit_type_id = None
    if instance.sales_price_id:
        sp = SalesPriceByGT.objects.using('default').filter(pk=instance.sales_price_id).first()
        if sp is not None:
            project_id = sp.project_id
            order_group_id = sp.order_group_id
            unit_type_id = sp.unit_type_id
    if project_id is None and instance.pay_order_id:
        po = InstallmentPaymentOrder.objects.using('default').filter(pk=instance.pay_order_id).first()
        if po is not None:
            project_id = po.project_id
    invalidate_payment_pricing_cache(project_id, order_group_id=order_group_id, unit_type_id=unit_type_id)


@receiver([post_save, post_delete], sender=DownPayment)
def on_down_payment_changed(sender, instance, **kwargs):
    invalidate_payment_pricing_cache(
        instance.project_id,
        order_group_id=instance.order_group_id,
        unit_type_id=instance.unit_type_id,
    )


@receiver(pre_save, sender=ProjectIncBudget)
def cache_prev_project_inc_budget_keys(sender, instance, raw=False, **kwargs):
    if raw or not instance.pk:
        return
    prev = (
        ProjectIncBudget.objects.using('default')
        .filter(pk=instance.pk)
        .values_list('project_id', 'order_group_id', 'unit_type_id')
        .first()
    )
    if prev:
        instance._prev_cache_keys = prev


@receiver([post_save, post_delete], sender=ProjectIncBudget)
def on_project_inc_budget_changed(sender, instance, **kwargs):
    if kwargs.get('raw'):
        return
    prev = getattr(instance, '_prev_cache_keys', None)
    if prev:
        old_proj_id, old_og_id, old_ut_id = prev
        if (old_proj_id, old_og_id, old_ut_id) != (
            instance.project_id,
            instance.order_group_id,
            instance.unit_type_id,
        ):
            invalidate_payment_pricing_cache(
                old_proj_id,
                order_group_id=old_og_id,
                unit_type_id=old_ut_id,
            )
    invalidate_payment_pricing_cache(
        instance.project_id,
        order_group_id=instance.order_group_id,
        unit_type_id=instance.unit_type_id,
    )
