import re

from django.core.exceptions import ValidationError
from django.db import models

_SAFE_COLOR_RE = re.compile(r'^(?:#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{4}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})|[A-Za-z]{3,20})$')


def is_safe_css_color(value) -> bool:
    """HEX(#rgb, #rgba, #rrggbb, #rrggbbaa) 또는 안전한 CSS 색상 키워드 여부 검증"""
    if not isinstance(value, str):
        return False
    return bool(_SAFE_COLOR_RE.match(value.strip()))


UNIT_SORT_CHOICES = (
    ('1', '공동주택'),
    ('2', '오피스텔'),
    ('3', '숙박시설'),
    ('4', '지식산업센터'),
    ('5', '근린생활시설'),
    ('6', '기타'),
)


class UnitType(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.PROTECT, verbose_name='프로젝트', related_name='types')
    main_or_sub = models.CharField('종류', max_length=1, choices=(('1', '메인유닛'), ('2', '부대시설')), default='1')
    sort = models.CharField('타입종류', max_length=1, choices=UNIT_SORT_CHOICES)
    name = models.CharField('타입명칭', max_length=10, db_index=True)
    color = models.CharField('타입색상', max_length=20)
    actual_area = models.DecimalField('전용면적(㎡)', max_digits=7, decimal_places=4, null=True, blank=True)
    supply_area = models.DecimalField('공급면적(㎡)', max_digits=7, decimal_places=4, null=True, blank=True)
    contract_area = models.DecimalField('계약면적(㎡)', max_digits=7, decimal_places=4, null=True, blank=True)
    average_price = models.PositiveBigIntegerField('평균가격', null=True, blank=True)
    PRICE_SET_CHOICES = (('1', '타입별 설정'), ('2', '층타입별 설정'), ('3', '호별 설정'))
    price_setting = models.CharField('공급가 설정 옵션', max_length=1, choices=PRICE_SET_CHOICES, default='2')
    num_unit = models.PositiveSmallIntegerField('세대수')

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.pk:
            orig_project_id = UnitType.objects.filter(pk=self.pk).values_list('project_id', flat=True).first()
            if orig_project_id and self.project_id != orig_project_id:
                raise ValidationError({'project': '이미 등록된 타입의 프로젝트는 변경할 수 없습니다.'})
        if self.color and not is_safe_css_color(self.color):
            raise ValidationError({'color': '타입색상은 HEX 코드(#RRGGBB 등) 또는 영문 색상명만 허용됩니다.'})
        for field_name in ('actual_area', 'supply_area', 'contract_area'):
            val = getattr(self, field_name)
            if val is not None and val < 0:
                raise ValidationError({field_name: '면적은 0 이상이어야 합니다.'})
        if self.actual_area is not None and self.supply_area is not None and self.actual_area > self.supply_area:
            raise ValidationError({'supply_area': '공급면적은 전용면적보다 크거나 같아야 합니다.'})
        if self.supply_area is not None and self.contract_area is not None and self.supply_area > self.contract_area:
            raise ValidationError({'contract_area': '계약면적은 공급면적보다 크거나 같아야 합니다.'})
        if self.actual_area is not None and self.contract_area is not None and self.actual_area > self.contract_area:
            raise ValidationError({'contract_area': '계약면적은 전용면적보다 크거나 같아야 합니다.'})
        if self.project_id and self.name:
            qs = UnitType.objects.filter(project_id=self.project_id, name=self.name)
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            if qs.exists():
                raise ValidationError({'name': f'해당 프로젝트에 이미 동일한 타입 명칭({self.name})이 등록되어 있습니다.'})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['id']
        verbose_name = '01. 타입 정보'
        verbose_name_plural = '01. 타입 정보'
        constraints = [
            models.UniqueConstraint(fields=['project', 'name'], name='unique_unittype_project_name'),
        ]


class UnitFloorType(models.Model):  # 층별 타입
    project = models.ForeignKey('project.Project', on_delete=models.PROTECT, verbose_name='프로젝트', related_name='floors')
    sort = models.CharField('타입종류', max_length=1, choices=UNIT_SORT_CHOICES)
    start_floor = models.SmallIntegerField('시작 층')
    end_floor = models.SmallIntegerField('종료 층')
    extra_cond = models.CharField('방향/위치', max_length=20, blank=True,
                                  help_text='동일범위의 층범위를 방향/위치 등으로 구분해야 할 필요가 있는 경우 입력')
    alias_name = models.CharField('층별 범위 명칭', max_length=20, db_index=True)

    def __str__(self):
        return self.alias_name

    def clean(self):
        super().clean()
        if self.pk:
            orig_project_id = UnitFloorType.objects.filter(pk=self.pk).values_list('project_id', flat=True).first()
            if orig_project_id and self.project_id != orig_project_id:
                raise ValidationError({'project': '이미 등록된 층별 조건의 프로젝트는 변경할 수 없습니다.'})
        if self.start_floor is not None and self.end_floor is not None:
            if self.start_floor > self.end_floor:
                raise ValidationError({'end_floor': '종료 층은 시작 층보다 크거나 같아야 합니다.'})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['-project__id', 'sort', '-end_floor']
        verbose_name = '02. 층별 조건'
        verbose_name_plural = '02. 층별 조건'


class KeyUnit(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.PROTECT, verbose_name='프로젝트', related_name='units')
    unit_code = models.CharField('코드번호', max_length=8, db_index=True)
    unit_type = models.ForeignKey(UnitType, on_delete=models.PROTECT, verbose_name='타입')

    def __str__(self):
        return f'{self.unit_code}'

    def clean(self):
        if self.project_id and self.unit_type_id and self.project_id != self.unit_type.project_id:
            raise ValidationError({'unit_type': '계약 유닛의 프로젝트와 타입의 프로젝트가 일치하지 않습니다.'})
        if self.pk:
            has_contract = hasattr(self, 'contract') and self.contract is not None
            if has_contract:
                orig = KeyUnit.objects.filter(pk=self.pk).values('project_id', 'unit_type_id', 'unit_code').first()
                if orig:
                    if self.project_id != orig['project_id']:
                        raise ValidationError({'project': '이미 계약이 체결된 계약 유닛의 프로젝트는 변경할 수 없습니다.'})
                    if self.unit_type_id != orig['unit_type_id']:
                        raise ValidationError({'unit_type': '이미 계약이 체결된 계약 유닛의 타입은 변경할 수 없습니다.'})
                    if self.unit_code != orig['unit_code']:
                        raise ValidationError({'unit_code': '이미 계약이 체결된 계약 유닛의 코드는 변경할 수 없습니다.'})
            if hasattr(self, 'houseunit') and self.houseunit is not None:
                if self.houseunit.unit_type_id != self.unit_type_id:
                    raise ValidationError({'unit_type': '배정된 세대(호수)의 타입과 계약 유닛의 타입이 일치하지 않습니다.'})
                if self.houseunit.building_unit.project_id != self.project_id:
                    raise ValidationError({'project': '배정된 세대(호수)의 프로젝트와 계약 유닛의 프로젝트가 일치하지 않습니다.'})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if hasattr(self, 'contract') and self.contract is not None:
            raise ValidationError('계약이 체결된 계약 유닛은 삭제할 수 없습니다.')
        super().delete(*args, **kwargs)

    class Meta:
        ordering = ['-project', 'id']
        verbose_name = '03. 계약 유닛'
        verbose_name_plural = '03. 계약 유닛'
        unique_together = [('project', 'unit_code')]  # [C-1] 동일 프로젝트 내 unit_code 중복 방지


class BuildingUnit(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.PROTECT, verbose_name='프로젝트')
    name = models.CharField('동(건물)이름', max_length=10, db_index=True)

    class Meta:
        ordering = ('-project', 'id')
        verbose_name = '04. 동수'
        verbose_name_plural = '04. 동수'
        constraints = [
            models.UniqueConstraint(fields=['project', 'name'], name='unique_buildingunit_project_name'),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.pk:
            orig_project_id = BuildingUnit.objects.filter(pk=self.pk).values_list('project_id', flat=True).first()
            if orig_project_id and self.project_id != orig_project_id:
                raise ValidationError({'project': '이미 등록된 동의 프로젝트는 변경할 수 없습니다.'})
        if self.project_id and self.name:
            qs = BuildingUnit.objects.filter(project_id=self.project_id, name=self.name)
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            if qs.exists():
                raise ValidationError({'name': f'해당 프로젝트에 이미 동일한 동({self.name})이 등록되어 있습니다.'})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)


class HouseUnit(models.Model):
    unit_type = models.ForeignKey(UnitType, on_delete=models.PROTECT, verbose_name='타입')
    floor_type = models.ForeignKey(UnitFloorType, on_delete=models.SET_NULL, null=True, blank=True,
                                   verbose_name='층범위 타입')
    building_unit = models.ForeignKey(BuildingUnit, on_delete=models.PROTECT, verbose_name='동수')
    name = models.CharField('호수', max_length=5, blank=True, db_index=True)
    key_unit = models.OneToOneField(KeyUnit, on_delete=models.SET_NULL, null=True, blank=True,
                                    verbose_name='계약유닛')
    bldg_line = models.PositiveSmallIntegerField('라인')
    floor_no = models.SmallIntegerField('층수')
    is_hold = models.BooleanField('홀딩 여부', default=False)
    hold_reason = models.CharField('홀딩 사유', max_length=100, blank=True)

    def __str__(self):
        if self.name:
            return f'{self.building_unit}-{self.name}'
        return f'{self.building_unit}'

    def clean(self):
        errors = {}
        if self.building_unit_id and self.unit_type_id:
            if self.building_unit.project_id != self.unit_type.project_id:
                errors['unit_type'] = '동수와 타입의 프로젝트가 일치하지 않습니다.'
        if self.floor_type_id and self.building_unit_id:
            if self.floor_type.project_id != self.building_unit.project_id:
                errors['floor_type'] = '동수와 층범위 타입의 프로젝트가 일치하지 않습니다.'
        if self.floor_type_id and self.unit_type_id:
            if self.floor_type.sort and self.unit_type.sort and self.floor_type.sort != self.unit_type.sort:
                errors['floor_type'] = '호수의 타입종류와 층범위 타입의 타입종류가 일치하지 않습니다.'
        if self.key_unit_id:
            if self.building_unit_id and self.key_unit.project_id != self.building_unit.project_id:
                errors['key_unit'] = '동수와 계약유닛의 프로젝트가 일치하지 않습니다.'
            if self.unit_type_id and self.key_unit.unit_type_id != self.unit_type_id:
                errors['key_unit'] = '호수의 타입과 계약유닛의 타입이 일치하지 않습니다.'
        if self.pk:
            orig = HouseUnit.objects.select_related('key_unit').filter(pk=self.pk).first()
            if orig and orig.key_unit_id and hasattr(orig.key_unit, 'contract') and orig.key_unit.contract is not None:
                if self.key_unit_id != orig.key_unit_id and not (
                    self.key_unit_id is None and getattr(self, '_allow_contract_unit_change', False)
                ):
                    errors['key_unit'] = '이미 계약이 체결된 세대의 계약 유닛은 변경할 수 없습니다.'
                if self.unit_type_id != orig.unit_type_id:
                    errors['unit_type'] = '이미 계약이 체결된 세대의 타입은 변경할 수 없습니다.'
                if self.building_unit_id != orig.building_unit_id:
                    errors['building_unit'] = '이미 계약이 체결된 세대의 동수는 변경할 수 없습니다.'
        if self.building_unit_id and self.floor_no is not None and self.bldg_line is not None:
            qs_line = HouseUnit.objects.filter(
                building_unit_id=self.building_unit_id, floor_no=self.floor_no, bldg_line=self.bldg_line
            )
            if self.pk:
                qs_line = qs_line.exclude(pk=self.pk)
            if qs_line.exists():
                errors['bldg_line'] = f'해당 동({self.building_unit.name}) {self.floor_no}층 {self.bldg_line}라인에 이미 등록된 세대가 존재합니다.'
        if self.building_unit_id and self.name:
            qs_name = HouseUnit.objects.filter(building_unit_id=self.building_unit_id, name=self.name)
            if self.pk:
                qs_name = qs_name.exclude(pk=self.pk)
            if qs_name.exists():
                errors['name'] = f'해당 동({self.building_unit.name})에 이미 동일한 호수({self.name})가 등록되어 있습니다.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.key_unit and hasattr(self.key_unit, 'contract') and self.key_unit.contract is not None:
            raise ValidationError('계약이 체결된 세대(호수)는 삭제할 수 없습니다.')
        super().delete(*args, **kwargs)

    class Meta:
        ordering = ['-building_unit__project', 'building_unit', '-floor_no', 'bldg_line']
        verbose_name = '05. 호수'
        verbose_name_plural = '05. 호수'
        constraints = [
            models.UniqueConstraint(
                fields=['building_unit', 'floor_no', 'bldg_line'],
                name='unique_houseunit_bldg_floor_line',
            ),
            models.UniqueConstraint(
                fields=['building_unit', 'name'],
                condition=~models.Q(name=''),
                name='unique_houseunit_bldg_name',
            ),
        ]


class OptionItem(models.Model):
    project = models.ForeignKey('project.Project', on_delete=models.PROTECT, verbose_name='프로젝트')
    types = models.ManyToManyField('UnitType', verbose_name='타입구분')
    opt_code = models.CharField('품목코드', max_length=20, blank=True)
    opt_name = models.CharField('품목이름', max_length=100, db_index=True)
    opt_desc = models.CharField('세부옵션', max_length=200, blank=True)
    opt_maker = models.CharField('제조사', max_length=20, blank=True)
    opt_price = models.PositiveIntegerField(verbose_name='옵션가격')
    opt_deposit = models.PositiveIntegerField('계약금', null=True, blank=True)
    opt_balance = models.PositiveIntegerField('잔금', null=True, blank=True)

    def __str__(self):
        return self.opt_name

    def clean(self):
        super().clean()
        if self.pk:
            orig_project_id = OptionItem.objects.filter(pk=self.pk).values_list('project_id', flat=True).first()
            if orig_project_id and self.project_id != orig_project_id:
                raise ValidationError({'project': '이미 등록된 옵션 품목의 프로젝트는 변경할 수 없습니다.'})
        if self.opt_price is not None:
            if self.opt_deposit is not None and self.opt_balance is None:
                if self.opt_deposit > self.opt_price:
                    raise ValidationError({'opt_deposit': '계약금은 옵션가격을 초과할 수 없습니다.'})
                self.opt_balance = self.opt_price - self.opt_deposit
            elif self.opt_deposit is None and self.opt_balance is not None:
                if self.opt_balance > self.opt_price:
                    raise ValidationError({'opt_balance': '잔금은 옵션가격을 초과할 수 없습니다.'})
                self.opt_deposit = self.opt_price - self.opt_balance
            elif self.opt_deposit is not None and self.opt_balance is not None:
                if self.opt_deposit + self.opt_balance != self.opt_price:
                    raise ValidationError({'opt_deposit': '계약금 + 잔금의 합계가 옵션가격과 일치해야 합니다.'})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['-project', 'id']
        verbose_name = '06. 옵션 품목'
        verbose_name_plural = '06. 옵션 품목'
